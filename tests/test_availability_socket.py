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
        self.sub = 'opencode-go'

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
        self.cooldown()
        self.cooldown('beam-free')
        assert self.commit(self.start_seq())['cooldown_cleared']
        with self.service._store.txn() as cur:
            assert cur.execute('SELECT count(*) FROM cooldowns').fetchone()[0] == 0
            assert cur.execute('SELECT count(*) FROM model_cooldowns').fetchone()[0] == 0
            rows = cur.execute("SELECT * FROM audit WHERE action='cooldown_clear' ORDER BY seq").fetchall()
            assert {r['model'] for r in rows} == {None, 'beam-free'}
            assert all(r['principal'] == r['os_user'] == 'llmgw-checker' and r['cooldown_mode'] == 'clear' and r['prev_until'] for r in rows)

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
        self.cooldown('beam-free')
        seq = self.start_seq()
        with self.service._store.txn() as cur:
            cur.execute("INSERT INTO audit (ts,subscription,action) VALUES (?,?,'cooldown_clear')", (to_rfc3339(self.clock.now()),self.sub))
        assert self.commit(seq)['cooldown_cleared']

    def test_disabled_not_checked(self):
        self.cooldown()
        for reason in ('disabled','not_checked'):
            before = self.service._store.audit_all()
            res = self.writer.handle({'op':'commit','subscription':self.sub,'source':'api','available':False,'reason':reason},12345)
            assert res['ok'] and not res['cooldown_cleared']
            assert self.service._store.audit_all() == before
            assert next(x for x in self.service.availability()['items'] if x['id']==self.sub)['reason'] == reason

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
