import json
from dataclasses import replace
from pathlib import Path

import pytest

from lgwd.clock import to_rfc3339
from lgwd.http import _resolve_query
from lgwd.policy import PolicyError, load_policy
from tests.test_availability_probe_cooldown_473 import (
    CHECKER_UID, QUERY, _at, _commit, _cooldown_audits, _snapshot, _start,
    _whole_rows, service, sub, writer,
)


def test_default_registration_snapshot_and_audit(service, writer, sub):
    now = to_rfc3339(service._clock.now())
    until = _at(service, seconds=1800)
    assert _commit(writer, sub, _start(writer, sub))['ok']
    assert _whole_rows(service, sub) == [(sub, until)]
    assert _snapshot(service, sub) == (0, 'rate_limit', None)
    audits = _cooldown_audits(service, sub)
    assert len(audits) == 1
    assert (audits[0]['ts'], audits[0]['until'], audits[0]['principal'], audits[0]['model']) == (now, until, 'llmgw-checker', None)


@pytest.mark.parametrize('existing', [600, 3600])
def test_takes_later_until(service, writer, sub, existing):
    old = _at(service, seconds=existing)
    service.register_cooldown(sub, {'until': old})
    before = len(_cooldown_audits(service, sub))
    assert _commit(writer, sub, _start(writer, sub))['ok']
    assert _whole_rows(service, sub) == [(sub, _at(service, seconds=max(existing, 1800)))]
    assert len(_cooldown_audits(service, sub)) == before + (existing < 1800)


@pytest.mark.parametrize('with_time', [False, True])
def test_replay_does_not_extend_even_after_expiry(service, writer, sub, with_time):
    seq = _start(writer, sub)
    extra = {'probed_at': to_rfc3339(service._clock.now())} if with_time else {}
    assert _commit(writer, sub, seq, **extra)['ok']
    rows, audits = _whole_rows(service, sub), _cooldown_audits(service, sub)
    service._clock.advance(seconds=1801)
    result = _commit(writer, sub, seq, **extra)
    assert result == {'ok': False, 'error': 'stale_seq'} if with_time else result['ok']
    assert _whole_rows(service, sub) == rows
    assert _cooldown_audits(service, sub) == audits


def test_next_round_failure_extends_and_success_clears(service, writer, sub):
    assert _commit(writer, sub, _start(writer, sub))['ok']
    service._clock.advance(seconds=60)
    assert _commit(writer, sub, _start(writer, sub))['ok']
    assert _whole_rows(service, sub) == [(sub, _at(service, seconds=1800))]
    assert len(_cooldown_audits(service, sub)) == 2
    service._clock.advance(seconds=60)
    result = _commit(writer, sub, _start(writer, sub), available=True, reason=None)
    assert result['cooldown_cleared'] and _whole_rows(service, sub) == []


@pytest.mark.parametrize('reason', ['auth', 'network', 'timeout', 'parse', 'unknown'])
def test_other_failures_do_not_register(service, writer, sub, reason):
    assert _commit(writer, sub, _start(writer, sub), reason=reason)['ok']
    assert not _whole_rows(service, sub) and not _cooldown_audits(service, sub)


def test_manual_and_special_do_not_register(service, writer):
    sub = 'opencode-zen'
    assert writer.handle({'op': 'commit', 'subscription': sub, 'source': 'manual', 'available': False}, 0)['ok']
    for reason in ('disabled', 'not_checked'):
        assert writer.handle({'op': 'commit', 'subscription': sub, 'source': 'probe', 'available': False, 'reason': reason}, CHECKER_UID)['ok']
    assert not _whole_rows(service, sub) and not _cooldown_audits(service, sub)


def test_role_resolve_skips_cooling_subscription(service, writer, sub):
    assert _commit(writer, sub, _start(writer, sub))['ok']
    meta = service.resolve_role(_resolve_query(QUERY))['meta']
    assert meta['subscription'] != sub
    assert any(x['subscription'] == sub and x['reason'] == 'subscription_cooling' for x in meta['skipped'])


def test_custom_duration(service, writer, sub):
    service._policy = replace(service._policy, probe_rate_limit_default_cooldown_seconds=42)
    assert _commit(writer, sub, _start(writer, sub))['ok']
    assert _whole_rows(service, sub) == [(sub, _at(service, seconds=42))]


@pytest.mark.parametrize('value', [0, -1, True, 1.5, '30', None, 691201])
def test_invalid_policy_rejected(tmp_path, value):
    data = json.loads((Path(__file__).resolve().parents[1] / 'policy/default.json').read_text())
    data['probe_rate_limit_default_cooldown_seconds'] = value
    path = tmp_path / 'policy.json'
    path.write_text(json.dumps(data))
    with pytest.raises(PolicyError):
        load_policy(str(path))


def test_policy_custom_and_default(tmp_path):
    data = json.loads((Path(__file__).resolve().parents[1] / 'policy/default.json').read_text())
    path = tmp_path / 'policy.json'
    path.write_text(json.dumps(data))
    assert load_policy(str(path)).probe_rate_limit_default_cooldown_seconds == 1800
    data['probe_rate_limit_default_cooldown_seconds'] = 42
    path.write_text(json.dumps(data))
    assert load_policy(str(path)).probe_rate_limit_default_cooldown_seconds == 42
    data['until_max_ahead_seconds'] = 1799
    del data['probe_rate_limit_default_cooldown_seconds']
    path.write_text(json.dumps(data))
    with pytest.raises(PolicyError):
        load_policy(str(path))
