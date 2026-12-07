import datetime as dt
import grp
import json
import os
import socket
import threading
from types import SimpleNamespace
from unittest.mock import patch

from lgwd.availability_socket import Writer, start
from lgwd.clock import to_rfc3339
from lgwctl.install import availability_preflight
from tests.test_registry import RegistryCase


class TestWriter(RegistryCase):
    def setUp(self):
        super().setUp()
        self.writer = Writer(self.service, 12345)
        self.sub = 'opencode-zen'

    def start_seq(self):
        return self.writer.handle({'op':'start','subscription':self.sub}, 12345)['start_seq']

    def commit(self, seq, **extra):
        msg = {'op':'commit','subscription':self.sub,'source':'api','available':True,'reason':None,'start_seq':seq,'cooldown_until':None,'probe_stats':None}
        return self.writer.handle({**msg, **extra}, 12345)

    def cooldown(self, model=None):
        body = {'until':to_rfc3339(self.clock.now() + dt.timedelta(seconds=300))}
        if model: body['model'] = model
        self.service.register_cooldown(self.sub, body)

    def test_access_and_validation(self):
        startmsg = {'op':'start','subscription':self.sub}
        assert self.writer.handle(startmsg, 1000)['error'] == 'unauthorized'
        assert self.writer.handle(startmsg, 0)['error'] == 'unauthorized'
        assert self.writer.handle({'op':'bad'}, 12345)['error'] == 'invalid_request'
        assert self.writer.handle({**startmsg, 'subscription':'missing'}, 12345)['error'] == 'unknown_subscription'
        assert self.commit('1')['error'] == 'stale_seq'
        assert self.commit(999)['error'] == 'stale_seq'
        assert self.writer.handle({'op':'commit','subscription':'opencode-zen','source':'manual','available':True}, 12345)['error'] == 'unauthorized'
        assert self.writer.handle({'op':'commit','subscription':'opencode-zen','source':'manual','available':True}, 0)['ok']
        assert self.commit(self.start_seq(), injected='secret')['error'] == 'invalid_request'

    def test_clear_all_and_audit(self):
        # #436：成功只清整管冷卻；model_cooldowns 不清（自然到期），audit 只記整管那一筆。
        self.cooldown()
        self.cooldown('beam-free')
        assert self.commit(self.start_seq())['cooldown_cleared']
        with self.service._store.txn() as cur:
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 0
            assert cur.execute('SELECT count(*) FROM model_cooldowns').fetchone()[0] == 1
            rows = cur.execute("SELECT * FROM audit WHERE action='cooldown_clear' ORDER BY seq").fetchall()
            assert {r['model'] for r in rows} == {None}
            assert all(r['principal'] == r['os_user'] == 'llmgw-checker' and r['cooldown_mode'] == 'clear' and r['prev_until'] for r in rows)

    def test_commit_response_reports_stored_values(self):
        # #435：回應回傳實際寫入的 available／reason；舊 checker 忽略多出的鍵。
        res = self.commit(self.start_seq())
        assert res['ok'] and res['available'] is True and res['reason'] is None
        seq = self.start_seq()
        self.cooldown()  # 探測開始後才登記的整管冷卻 → 成功被轉成 rate_limit
        res = self.commit(seq)
        assert res['ok'] and res['available'] is False and res['reason'] == 'rate_limit'
        res = self.writer.handle({'op':'commit','subscription':self.sub,'source':'api','available':False,'reason':'disabled'}, 12345)
        assert res == {'ok': True, 'checked_at': res['checked_at'], 'cooldown_cleared': False, 'available': False, 'reason': 'disabled'}

    def test_new_registration_and_failure_precedence(self):
        for action in ('cooldown', 'cooldown_replace'):
            seq = self.start_seq()
            with self.service._store.txn() as cur:
                cur.execute('INSERT INTO audit (ts,subscription,action,model) VALUES (?,?,?,?)', (to_rfc3339(self.clock.now()),self.sub,action,'beam-free'))
            result = self.commit(seq, available=False, reason='network')
            assert result['ok'] and not result['cooldown_cleared']
            assert next(x for x in self.service.availability()['items'] if x['id']==self.sub)['reason'] == 'rate_limit'

    def test_success_after_new_model_cooldown_preserves_rows(self):
        self.cooldown()
        seq = self.start_seq()
        self.cooldown('beam-free')
        assert not self.commit(seq)['cooldown_cleared']
        with self.service._store.txn() as cur:
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1
            assert cur.execute('SELECT count(*) FROM model_cooldowns').fetchone()[0] == 1
        assert next(x for x in self.service.availability()['items'] if x['id']==self.sub)['reason'] == 'rate_limit'

    def test_probe_stats(self):
        stats = {'outcome':'success','attempt_count':1,'input_tokens':3,'output_tokens':2,'cost_usd':0.01}
        assert self.commit(self.start_seq(), source='probe', probe_stats=stats)['ok']
        with self.service._store.txn() as cur:
            assert dict(cur.execute('SELECT * FROM availability_probe_stats').fetchone())['cost_usd'] == 0.01

    def test_manual_clear_does_not_block(self):
        # #436：model 冷卻不被整管成功清除（cooldown_cleared=false）；手動清除的 audit 不擋成功提交。
        self.cooldown('beam-free')
        seq = self.start_seq()
        with self.service._store.txn() as cur:
            cur.execute("INSERT INTO audit (ts,subscription,action) VALUES (?,?,'cooldown_clear')", (to_rfc3339(self.clock.now()),self.sub))
        result = self.commit(seq)
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (1, None)
            assert cur.execute('SELECT count(*) FROM model_cooldowns').fetchone()[0] == 1

    def test_legacy_special_commit_accepted_and_projected(self):
        # C-6／C-2：舊 checker 的 disabled／not_checked 無 start_seq 提交仍受理（至少一個
        # release），但讀取端不再外露這些 reason；有未到期整管冷卻時依冷卻推算 false。
        self.cooldown()
        for reason in ('disabled','not_checked'):
            before = self.service._store.audit_all()
            res = self.writer.handle({'op':'commit','subscription':self.sub,'source':'api','available':False,'reason':reason},12345)
            assert res['ok'] and not res['cooldown_cleared']
            assert self.service._store.audit_all() == before
            item = next(x for x in self.service.availability()['items'] if x['id']==self.sub)
            assert item['available'] is False
            assert item['checked_at'] is None
            assert item['source'] == 'cooldown'
            assert 'reason' not in item
            with self.service._store.txn() as cur:
                row = cur.execute('SELECT * FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            # 舊列仍原樣保存（不清除、不遷移）；換掉的只是讀取投影。
            assert row['reason'] == reason

    def test_probed_at_replay_and_stats(self):
        stamp = to_rfc3339(self.clock.now() - dt.timedelta(seconds=10))
        stats = {'outcome':'success','attempt_count':1,'input_tokens':3,'output_tokens':2,'cost_usd':0.01}
        seq = self.start_seq()
        assert self.commit(seq, source='probe', probe_stats=stats, probed_at=stamp)['checked_at'] == stamp
        with self.service._store.txn() as cur:
            before = [tuple(r) for r in cur.execute('SELECT * FROM availability_probe_stats')]
        assert self.commit(seq, source='probe', probe_stats=stats, probed_at=stamp)['error'] == 'stale_seq'
        with self.service._store.txn() as cur:
            assert [tuple(r) for r in cur.execute('SELECT * FROM availability_probe_stats')] == before
            assert before[0][1] == stamp

    def test_older_failure_preserves_success_snapshot_and_stats(self):
        seq = self.start_seq()
        t2 = to_rfc3339(self.clock.now() - dt.timedelta(seconds=10))
        t1 = to_rfc3339(self.clock.now() - dt.timedelta(seconds=11))
        stats = {'outcome':'success','attempt_count':1,'input_tokens':3,'output_tokens':2,'cost_usd':0.01}
        assert self.commit(seq, source='probe', probe_stats=stats, probed_at=t2)['ok']
        with self.service._store.txn() as cur:
            snapshot = [tuple(r) for r in cur.execute('SELECT * FROM availability_snapshots')]
            before_stats = [tuple(r) for r in cur.execute('SELECT * FROM availability_probe_stats')]
        failure_stats = {**stats, 'outcome':'network'}
        result = self.commit(seq, source='probe', available=False, reason='network', probe_stats=failure_stats, probed_at=t1)
        assert result == {'ok': False, 'error': 'stale_seq'}
        with self.service._store.txn() as cur:
            assert [tuple(r) for r in cur.execute('SELECT * FROM availability_snapshots')] == snapshot
            assert [tuple(r) for r in cur.execute('SELECT * FROM availability_probe_stats')] == before_stats

    def test_invalid_cooldown_audit_time_preserves_cooldown(self):
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='not-a-time' WHERE subscription=? AND action='cooldown'", (self.sub,))
            before = [tuple(r) for r in cur.execute('SELECT * FROM cooldowns')]
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            assert [tuple(r) for r in cur.execute('SELECT * FROM cooldowns')] == before
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')

    def test_invalid_cooldown_audit_time_does_not_block_after_cooldown_expires(self):
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='not-a-time' WHERE subscription=? AND action='cooldown'", (self.sub,))
        self.clock.advance(seconds=400)  # 冷卻（300 秒）已到期；壞列仍在 audit
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (1, None)

    def test_invalid_cooldown_audit_time_before_probe_time_still_blocks(self):
        """#431：非定長 ts 的列字串比較會排在門檻前，行為仍要保守擋下（SQL 外另撈）。"""
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='0000-bad-time' WHERE subscription=? AND action='cooldown'", (self.sub,))
            before = [tuple(r) for r in cur.execute('SELECT * FROM cooldowns')]
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            assert [tuple(r) for r in cur.execute('SELECT * FROM cooldowns')] == before
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')

    def test_fractional_cooldown_audit_ts_before_probe_time_compares_as_time(self):
        """#431：帶小數秒的 ts 字串排序在整秒門檻前，仍要照時間解析出「較新」。"""
        self.cooldown()
        stamp = to_rfc3339(self.clock.now())
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts=? WHERE subscription=? AND action='cooldown'", (stamp[:-1] + '.500Z', self.sub))
        result = self.commit(self.start_seq(), probed_at=stamp)
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_invalid_calendar_cooldown_ts_before_probe_time_still_blocks(self):
        """#431：形狀像定長字串但日期不合法（2/30）的列也要保守擋下。"""
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='2026-02-30T00:00:00Z' WHERE subscription=? AND action='cooldown'", (self.sub,))
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_out_of_range_calendar_cooldown_ts_still_blocks(self):
        """#431：SQLite 的 strftime 規範化為 NULL 的日期（13 月 45 日）仍要保守擋下。

        舊程式用 from_rfc3339 解析失敗 → 視為「有無法解析的事件」；SQL 條件若對
        NULL 不安全，這列會兩條查詢都撈不到而被靜默丟掉。
        """
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='2026-13-45T00:00:00Z' WHERE subscription=? AND action='cooldown'", (self.sub,))
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_leap_second_cooldown_ts_still_blocks(self):
        """#431：秒數 60（閏秒寫法）在 SQLite 是 NULL、Python 解析失敗，照舊保守擋下。"""
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='2026-06-01T23:59:60Z' WHERE subscription=? AND action='cooldown'", (self.sub,))
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_year_zero_cooldown_ts_still_blocks(self):
        """#431：year 0000 的列 SQLite 解析得出來（字串排在最前），但 Python 拒絕 year 0；
        要和舊行為一樣視為無法解析，不能在 SQL 端當成「可解析且較舊」而丟掉。"""
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='0000-01-01T00:00:00Z' WHERE subscription=? AND action='cooldown'", (self.sub,))
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_hour_24_cooldown_ts_still_blocks(self):
        """#431：時數 24 的列 SQLite 接受並原樣回傳，但 Python 只收 0..23；
        要和舊行為一樣視為無法解析（保守擋下），不能在 SQL 端當成「可解析且較舊」而丟掉。"""
        self.cooldown()
        with self.service._store.txn() as cur:
            cur.execute("UPDATE audit SET ts='2026-01-01T24:00:00Z' WHERE subscription=? AND action='cooldown'", (self.sub,))
        result = self.commit(self.start_seq(), probed_at=to_rfc3339(self.clock.now()))
        assert result['ok'] and not result['cooldown_cleared']
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (0, 'rate_limit')
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 1

    def test_probed_at_inclusive_time_bounds(self):
        seq = self.start_seq()
        for seconds in (-3600, 60):
            stamp = to_rfc3339(self.clock.now() + dt.timedelta(seconds=seconds))
            assert self.commit(seq, probed_at=stamp)['checked_at'] == stamp

    def test_probed_at_fractional_second_replay(self):
        seq = self.start_seq()
        stamp = to_rfc3339(self.clock.now() - dt.timedelta(seconds=10))
        assert self.commit(seq, probed_at=stamp)['checked_at'] == stamp
        assert self.commit(seq, probed_at=stamp[:-1] + '.500Z')['error'] == 'stale_seq'

    def test_probed_at_cooldown_scopes_and_same_second(self):
        # 整管事件（含同一秒）在探測開始之後仍降級成 rate_limit。
        for delay in (1, 0):
            with self.subTest(delay=delay):
                stamp = to_rfc3339(self.clock.now())
                self.clock.advance(seconds=delay)
                self.cooldown(None)
                seq = self.start_seq()  # checker may start after the probe and registration
                result = self.commit(seq, probed_at=stamp)
                assert result['ok'] and not result['cooldown_cleared']
                with self.service._store.txn() as cur:
                    row = cur.execute('SELECT * FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
                    assert (row['available'], row['reason'], row['checked_at']) == (0, 'rate_limit', stamp)
                    assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] > 0
                    cur.execute('DELETE FROM availability_snapshots')
                    cur.execute('DELETE FROM cooldowns WHERE subscription=?', (self.sub,))
                    cur.execute("DELETE FROM audit WHERE subscription=? AND action IN ('cooldown','cooldown_replace')", (self.sub,))
                self.clock.advance(seconds=2)

    def test_probed_at_model_event_does_not_downgrade(self):
        # #436：探測開始後才登記的 model 層冷卻，不把整管的成功探測降成 rate_limit；model 冷卻保留。
        stamp = to_rfc3339(self.clock.now())
        self.clock.advance(seconds=1)
        self.cooldown('beam-free')
        result = self.commit(self.start_seq(), probed_at=stamp)
        assert result['ok'] and result['available'] is True and result['reason'] is None
        with self.service._store.txn() as cur:
            row = cur.execute('SELECT available, reason, checked_at FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()
            assert tuple(row) == (1, None, stamp)
            assert cur.execute('SELECT count(*) FROM model_cooldowns').fetchone()[0] == 1
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 0

    def test_probed_at_validation(self):
        seq = self.start_seq()
        for value in (to_rfc3339(self.clock.now() + dt.timedelta(seconds=61)), to_rfc3339(self.clock.now() - dt.timedelta(seconds=3601)), '2026-10-11T00:00:00+00:00', None):
            assert self.commit(seq, probed_at=value)['error'] == 'invalid_request'
        for msg, uid in (({'op':'commit','subscription':'opencode-zen','source':'manual','available':True}, 0), ({'op':'commit','subscription':self.sub,'source':'api','available':False,'reason':'disabled'}, 12345)):
            assert self.writer.handle({**msg, 'probed_at':to_rfc3339(self.clock.now())}, uid)['error'] == 'invalid_request'
        with self.service._store.txn() as cur:
            assert cur.execute('SELECT count(*) FROM availability_snapshots').fetchone()[0] == 0

    def test_zen_probe_manual_race(self):
        self.sub = 'opencode-zen'
        manual = {'op':'commit','subscription':self.sub,'source':'manual','available':True}
        assert self.writer.handle(manual, 0)['ok']
        seq = self.start_seq()
        assert self.commit(seq, probed_at=to_rfc3339(self.clock.now()))['error'] == 'stale_seq'
        self.clock.advance(seconds=1)
        assert self.commit(seq, source='probe', probed_at=to_rfc3339(self.clock.now()))['ok']
        self.clock.advance(seconds=3601)
        item = next(x for x in self.service.availability()['items'] if x['id'] == self.sub)
        assert item['source'] == 'cooldown'
        assert self.writer.handle(manual, 0)['ok']
        self.clock.advance(seconds=7200)
        item = next(x for x in self.service.availability()['items'] if x['id'] == self.sub)
        assert item['source'] == 'manual' and item['available']
        assert self.writer.handle({'op':'commit','subscription':self.sub,'source':'api','available':True,'reason':None,'start_seq':seq,'cooldown_until':None,'probe_stats':None}, 999)['error'] == 'unauthorized'

    def test_probed_at_old_cooldown_clear_and_replacement(self):
        self.cooldown()
        self.clock.advance(seconds=1)
        stamp = to_rfc3339(self.clock.now())
        with self.service._store.txn() as cur:
            cur.execute("INSERT INTO audit (ts,subscription,action) VALUES (?,?,'cooldown_clear')", (stamp, self.sub))
        assert self.commit(self.start_seq(), probed_at=stamp)['cooldown_cleared']
        self.clock.advance(seconds=1)
        stamp = to_rfc3339(self.clock.now())
        with self.service._store.txn() as cur:
            cur.execute("INSERT INTO audit (ts,subscription,action) VALUES (?,?,'cooldown_replace')", (stamp, self.sub))
        assert self.commit(self.start_seq(), probed_at=stamp, available=False, reason='network')['ok']
        with self.service._store.txn() as cur:
            assert cur.execute('SELECT reason FROM availability_snapshots WHERE subscription=?', (self.sub,)).fetchone()[0] == 'rate_limit'

    def test_future_snapshot_does_not_block_and_old_checker(self):
        with self.service._store.txn() as cur:
            cur.execute('INSERT INTO availability_snapshots VALUES (?,?,?,?,?,?)', (self.sub, 1, to_rfc3339(self.clock.now()+dt.timedelta(seconds=61)), 'api', None, None))
        stamp = to_rfc3339(self.clock.now()-dt.timedelta(seconds=3600))
        assert self.commit(self.start_seq(), probed_at=stamp)['checked_at'] == stamp
        assert self.commit(self.start_seq())['checked_at'] == to_rfc3339(self.clock.now())

    def test_zen_probe_cooldown_projection(self):
        self.sub = 'opencode-zen'
        assert self.commit(self.start_seq(), source='probe', probed_at=to_rfc3339(self.clock.now()))['ok']
        self.cooldown()
        item = next(x for x in self.service.availability()['items'] if x['id'] == self.sub)
        assert not item['available'] and item['source'] == 'probe' and item['cooldown_until']
        self.clock.advance(seconds=3601)
        item = next(x for x in self.service.availability()['items'] if x['id'] == self.sub)
        assert item['source'] == 'cooldown'

    def test_real_socket(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/socket'
            server, thread = start(self.service, path, os.getuid(), grp.getgrgid(os.getgid()).gr_name)
            try:
                assert os.stat(path).st_mode & 0o777 == 0o660
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(path)
                    client.sendall(json.dumps({'op':'start','subscription':self.sub}).encode()+b'\n')
                    assert json.loads(client.recv(1024))['ok']
            finally:
                server.shutdown(); server.server_close(); thread.join()

    def test_transaction_blocks_register(self):
        self.cooldown()
        seq = self.start_seq()
        entered, done = threading.Event(), threading.Event()
        def register():
            entered.set()
            self.cooldown('beam-free')
            done.set()
        with self.service._store.txn():
            t = threading.Thread(target=register)
            t.start(); assert entered.wait(2)
            assert not done.is_set()
        t.join(2)
        assert done.is_set()
        assert not self.commit(seq)['cooldown_cleared']


def test_preflight_conditions():
    report = SimpleNamespace(fail=lambda *args: None)
    layout = SimpleNamespace(prefix='')
    group = SimpleNamespace(gr_gid=42, gr_mem=['llmgw'])
    user = SimpleNamespace(pw_gid=10)
    with patch('lgwctl.install.grp.getgrnam', return_value=group), patch('lgwctl.install.pwd.getpwnam', return_value=user):
        assert availability_preflight(layout, report)
        group.gr_mem = []
        assert not availability_preflight(layout, report)
    with patch('lgwctl.install.grp.getgrnam', side_effect=KeyError):
        assert not availability_preflight(layout, report)
    with patch('lgwctl.install.grp.getgrnam', return_value=group), patch('lgwctl.install.pwd.getpwnam', side_effect=KeyError):
        assert not availability_preflight(layout, report)


def test_unit_lines():
    from pathlib import Path
    content = Path('deploy/units/llmgateway.service').read_text()
    for line in ('RuntimeDirectory=llmgateway', 'RuntimeDirectoryMode=0711', 'SupplementaryGroups=llmgw-avail'):
        assert line in content.splitlines()


def test_socket_start_failure_keeps_gateway_running():
    from lgwd.main import Gateway
    gateway = object.__new__(Gateway)
    gateway._service = object()
    gateway._config = SimpleNamespace(availability_socket_path='/unwritable/socket')
    gateway.api_server = SimpleNamespace(serve_forever=lambda **kwargs: None)
    gateway.keysync = None
    gateway._availability_server = None
    with patch('lgwd.main.availability_socket.start', side_effect=OSError):
        gateway.start()
    gateway._thread.join(2)
    assert gateway._availability_server is None


def test_socket_start_failure_projection_reads_cooldown():
    # C-8：socket 建立失敗不拖垮 lgwd；無有效快照時依整管冷卻推算，未冷卻的管仍可讀。
    from lgwd.main import Gateway
    case = RegistryCase(methodName='runTest')
    case.setUp()
    try:
        case.service.register_cooldown(
            'opencode-zen',
            {'until': to_rfc3339(case.clock.now() + dt.timedelta(seconds=300))})
        gateway = object.__new__(Gateway)
        gateway._service = case.service
        gateway._config = SimpleNamespace(availability_socket_path='/unwritable/socket')
        gateway.api_server = SimpleNamespace(serve_forever=lambda **kwargs: None)
        gateway.keysync = None
        gateway._availability_server = None
        with patch('lgwd.main.availability_socket.start', side_effect=OSError):
            gateway.start()
        gateway._thread.join(2)
        assert gateway._availability_server is None
        items = {x['id']: x for x in case.service.availability()['items']}
        assert items['opencode-zen']['available'] is False
        assert items['opencode-zen']['source'] == 'cooldown'
        assert items['ollama-cloud']['available'] is True
        assert items['ollama-cloud']['source'] == 'cooldown'
    finally:
        case.tearDown()
        case.doCleanups()


def test_socket_permissions_and_chown(tmp_path):
    path = str(tmp_path / 'socket')
    previous = os.umask(0)
    try:
        with patch('lgwd.availability_socket.grp.getgrnam', return_value=SimpleNamespace(gr_gid=4242)), \
             patch('lgwd.availability_socket.os.chown') as chown, \
             patch('lgwd.availability_socket.os.chmod') as chmod:
            server, thread = start(None, path, 123, 'configured-group')
            try:
                chown.assert_called_once_with(path, -1, 4242)
                chmod.assert_called_once_with(path, 0o660)
                assert os.stat(path).st_mode & 0o117 == 0
                current = os.umask(0)
                assert current == 0
            finally:
                server.shutdown(); server.server_close(); thread.join()
    finally:
        os.umask(previous)


def test_socket_does_not_replace_regular_file(tmp_path):
    import pytest
    path = tmp_path / 'socket'
    path.write_text('keep me')
    with pytest.raises(OSError, match='socket path occupied'):
        start(None, str(path), os.getuid(), grp.getgrgid(os.getgid()).gr_name)
    assert path.read_text() == 'keep me'


def test_manual_rejects_non_zen():
    # Use a real policy and store so accepting the request cannot pass silently.
    case = TestWriter(methodName='test_access_and_validation')
    case.setUp()
    try:
        result = case.writer.handle({'op': 'commit', 'subscription': 'ollama-cloud',
                                     'source': 'manual', 'available': True}, 0)
        assert result == {'ok': False, 'error': 'invalid_request'}
    finally:
        case.tearDown()
        case.doCleanups()


def test_gateway_stop_unlinks_socket(tmp_path):
    from unittest.mock import MagicMock
    from lgwd.main import Gateway
    path = str(tmp_path / 'socket')
    server, thread = start(None, path, os.getuid(), grp.getgrgid(os.getgid()).gr_name)
    gateway = object.__new__(Gateway)
    gateway._availability_server = (server, thread)
    gateway._config = SimpleNamespace(availability_socket_path=path)
    gateway.rolesync = gateway.keysync = gateway._thread = gateway._auth_runtime = None
    gateway._usage = MagicMock()
    gateway.api_server = MagicMock()
    gateway._service = MagicMock()
    gateway._inflight = MagicMock()
    gateway.stop()
    assert not os.path.lexists(path)
    assert gateway._availability_server is None


def test_availability_set_cli_root_and_manual():
    from unittest.mock import MagicMock
    from lgwctl.cli import main
    argv = ['availability-set', 'opencode-zen', '--available', 'true']
    with patch('lgwctl.availability_set.os.geteuid', return_value=1000), \
         patch('lgwctl.availability_set.socket.socket') as sock:
        assert main(argv, env={}) == 1
        sock.assert_not_called()
    connection = MagicMock()
    connection.makefile.return_value.__enter__.return_value.readline.return_value = b'{"ok": true}\n'
    with patch('lgwctl.availability_set.os.geteuid', return_value=0), \
         patch('lgwctl.availability_set.socket.socket') as sock:
        sock.return_value.__enter__.return_value = connection
        assert main(argv, env={'LGWD_AVAILABILITY_SOCKET': '/tmp/test-availability'}) == 0
        connection.connect.assert_called_once_with('/tmp/test-availability')
        request = json.loads(connection.sendall.call_args.args[0])
        assert request == {'op': 'commit', 'subscription': 'opencode-zen',
                           'source': 'manual', 'available': True}


def test_install_and_upgrade_preflight_before_fetch():
    from unittest.mock import MagicMock
    from lgwctl import install, upgrade
    for operation in ('install', 'upgrade'):
        for allowed in (False, True):
            events = []
            report = MagicMock()
            report.exit_code.return_value = 1
            layout = MagicMock()
            layout.current_tag.return_value = None
            def preflight(*args):
                events.append('preflight')
                return allowed
            def fetch(*args):
                events.append('fetch')
                return None
            with patch('lgwctl.install.availability_preflight', side_effect=preflight), \
                 patch('lgwctl.release.fetch', side_effect=fetch), \
                 patch('lgwctl.install._step_root', return_value=True), \
                 patch('lgwctl.install._step_refuse_migration', return_value=True), \
                 patch('lgwctl.install._step_account', return_value=True), \
                 patch('lgwctl.install._step_dirs', return_value=True), \
                 patch('lgwctl.upgrade.runmod.require_root', return_value=True):
                fn = install.run if operation == 'install' else upgrade.upgrade
                assert fn(layout, tag='lgw-v1.2.3', report=report) == 1
            assert events == (['preflight', 'fetch'] if allowed else ['preflight'])
            if operation == 'upgrade':
                layout.current_tag.assert_not_called()
