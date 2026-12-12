"""#473：探測確定額度滿（rate_limit＋cooldown_until）時，提交同一交易內登記整管冷卻。

只用注入的假時鐘（FakeClock），不靠牆鐘。Writer 與 RegistryService 都是真的。
"""
import datetime as dt

import pytest
from lgwd.availability_socket import Writer
from lgwd.clock import to_rfc3339
from lgwd.errors import ApiError
from lgwd.http import _resolve_query
from tests.test_n13a_pr3a import service  # noqa: F401  (service 是 pytest fixture)

CHECKER_UID = 12345
QUERY = 'role=impl&task_length=short&data=public'


def _sub_of_first_pick(service):
    """沒有任何冷卻時，role open 會選的那一把（後面要驗它被略過）。"""
    return service.resolve_role(_resolve_query(QUERY))['meta']['subscription']


def _start(writer, sub):
    return writer.handle({'op': 'start', 'subscription': sub}, CHECKER_UID)['start_seq']


def _commit(writer, sub, seq, **extra):
    msg = {'op': 'commit', 'subscription': sub, 'source': 'probe', 'available': False,
           'reason': 'rate_limit', 'start_seq': seq, 'cooldown_until': None, 'probe_stats': None}
    return writer.handle({**msg, **extra}, CHECKER_UID)


def _at(service, **kwargs):
    return to_rfc3339(service._clock.now() + dt.timedelta(**kwargs))


def _whole_rows(service, sub):
    with service._store.txn() as cur:
        return [tuple(r) for r in cur.execute('SELECT subscription, until FROM cooldowns WHERE subscription=?', (sub,))]


def _cooldown_audits(service, sub):
    with service._store.txn() as cur:
        return [dict(r) for r in cur.execute(
            "SELECT * FROM audit WHERE subscription=? AND action='cooldown' ORDER BY seq", (sub,))]


def _snapshot(service, sub):
    with service._store.txn() as cur:
        return tuple(cur.execute(
            'SELECT available, reason, cooldown_until FROM availability_snapshots WHERE subscription=?', (sub,)).fetchone())


@pytest.fixture
def writer(service):  # noqa: F811
    return Writer(service, CHECKER_UID)


@pytest.fixture
def sub(service):  # noqa: F811
    return _sub_of_first_pick(service)


def test_rate_limit_failure_registers_whole_cooldown_and_audit(service, writer, sub):  # noqa: F811
    until = _at(service, seconds=600)
    res = _commit(writer, sub, _start(writer, sub), cooldown_until=until)
    assert res['ok'] and res['available'] is False and res['reason'] == 'rate_limit'
    assert _whole_rows(service, sub) == [(sub, until)]
    audits = _cooldown_audits(service, sub)
    assert len(audits) == 1
    assert audits[0]['model'] is None
    assert audits[0]['principal'] == audits[0]['os_user'] == 'llmgw-checker'
    assert audits[0]['until'] == until
    assert audits[0]['cooldown_mode'] == 'extend' and audits[0]['prev_until'] is None
    assert _snapshot(service, sub) == (0, 'rate_limit', until)


def test_role_open_skips_cooled_subscription(service, writer, sub):  # noqa: F811
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=_at(service, seconds=600))['ok']
    meta = service.resolve_role(_resolve_query(QUERY))['meta']
    assert meta['subscription'] != sub
    skipped = [x for x in meta['skipped'] if x['subscription'] == sub]
    assert skipped and all(x['reason'] == 'subscription_cooling' for x in skipped)


@pytest.mark.parametrize('reason', ['auth', 'network', 'timeout', 'parse', 'upstream_error', 'unknown'])
def test_non_rate_limit_failures_do_not_register(service, writer, sub, reason):  # noqa: F811
    res = _commit(writer, sub, _start(writer, sub), reason=reason, cooldown_until=_at(service, seconds=600))
    assert res['ok'] and res['reason'] == reason
    assert _whole_rows(service, sub) == []
    assert _cooldown_audits(service, sub) == []


def test_api_source_rate_limit_registers_too(service, writer, sub):  # noqa: F811
    until = _at(service, seconds=600)
    res = _commit(writer, sub, _start(writer, sub), source='api', cooldown_until=until)
    assert res['ok'] and res['reason'] == 'rate_limit'
    assert _whole_rows(service, sub) == [(sub, until)]


def test_earlier_until_does_not_shorten_existing_cooldown(service, writer, sub):  # noqa: F811
    later = _at(service, seconds=1200)
    service.register_cooldown(sub, {'until': later})
    audits_before = len(_cooldown_audits(service, sub))
    res = _commit(writer, sub, _start(writer, sub), cooldown_until=_at(service, seconds=600))
    assert res['ok']
    assert _whole_rows(service, sub) == [(sub, later)]
    assert len(_cooldown_audits(service, sub)) == audits_before  # 沒有延長就不寫 audit


def test_later_until_extends_and_records_prev_until(service, writer, sub):  # noqa: F811
    first = _at(service, seconds=600)
    later = _at(service, seconds=1800)
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=first)['ok']
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=later)['ok']
    assert _whole_rows(service, sub) == [(sub, later)]
    audit = _cooldown_audits(service, sub)[-1]
    assert audit['until'] == later and audit['prev_until'] == first


@pytest.mark.parametrize('when', ['past', 'too_far'])
def test_out_of_bounds_until_skips_registration_but_commit_succeeds(service, writer, sub, when):  # noqa: F811
    if when == 'past':
        until = _at(service, seconds=-1)
    else:
        until = _at(service, seconds=service._policy.until_max_ahead_seconds + 1)
    res = _commit(writer, sub, _start(writer, sub), cooldown_until=until)
    assert res['ok'] and res['available'] is False and res['reason'] == 'rate_limit'
    assert _whole_rows(service, sub) == []
    assert _cooldown_audits(service, sub) == []
    assert _snapshot(service, sub) == (0, 'rate_limit', until)


def test_next_round_success_probe_clears_probe_cooldown(service, writer, sub):  # noqa: F811
    # ⑦：同一輪失敗登記的冷卻，下一輪（probe_time 更晚）的成功探測要清掉，不能被自己寫的事件擋成 rate_limit。
    t0 = service._clock.now()
    until = _at(service, seconds=3600)
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=until, probed_at=to_rfc3339(t0))['ok']
    assert _whole_rows(service, sub) == [(sub, until)]
    service._clock.advance(seconds=1800)  # 下一輪（30 分鐘後）；冷卻還沒到期
    res = _commit(writer, sub, _start(writer, sub), available=True, reason=None, cooldown_until=None,
                  probe_stats=None, probed_at=to_rfc3339(service._clock.now()))
    assert res['ok'] and res['available'] is True and res['reason'] is None
    assert res['cooldown_cleared'] is True
    assert _whole_rows(service, sub) == []
    assert _snapshot(service, sub) == (1, None, None)


def test_next_round_success_probe_clears_without_probed_at(service, writer, sub):  # noqa: F811
    # 舊 checker（不帶 probed_at）：start_seq 在失敗登記之後取得，成功不被自己的事件擋。
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=_at(service, seconds=3600))['ok']
    service._clock.advance(seconds=1800)
    res = _commit(writer, sub, _start(writer, sub), available=True, reason=None, cooldown_until=None, probe_stats=None)
    assert res['ok'] and res['available'] is True and res['reason'] is None
    assert _whole_rows(service, sub) == []


def test_replayed_commit_does_not_register_again(service, writer, sub):  # noqa: F811
    seq = _start(writer, sub)
    probed = to_rfc3339(service._clock.now())
    until = _at(service, seconds=600)
    assert _commit(writer, sub, seq, cooldown_until=until, probed_at=probed)['ok']
    before = _cooldown_audits(service, sub)
    replay = _commit(writer, sub, seq, cooldown_until=until, probed_at=probed)
    assert replay == {'ok': False, 'error': 'stale_seq'}
    assert _cooldown_audits(service, sub) == before


def test_model_cooldown_is_not_touched(service, writer, sub):  # noqa: F811
    service.register_cooldown(sub, {'until': _at(service, seconds=300), 'model': _model_of(service, sub)})
    with service._store.txn() as cur:
        model_before = [tuple(r) for r in cur.execute('SELECT * FROM model_cooldowns')]
    assert _commit(writer, sub, _start(writer, sub), cooldown_until=_at(service, seconds=600))['ok']
    with service._store.txn() as cur:
        assert [tuple(r) for r in cur.execute('SELECT * FROM model_cooldowns')] == model_before
    audits = _cooldown_audits(service, sub)
    assert [a['model'] for a in audits] == [_model_of(service, sub), None]  # 模型層那筆是 setup 寫的，整管那筆是本次新增的


def _model_of(service, sub):
    return service._policy.subscriptions[sub].models_default
