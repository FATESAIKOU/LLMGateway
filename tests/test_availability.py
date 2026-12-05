"""Read-side snapshot contracts, with a deterministic clock and no upstream calls."""
import datetime as dt
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from lgwd.clock import to_rfc3339
from lgwd.policy import PolicyError, _parse_subscription
from tests.test_registry import RegistryCase


def test_subscription_policy_rejects_unknown_and_bad_enabled():
    spec = {"priority": 1, "agents": ["opencode"], "models": {"allow": ["*"]}}
    assert _parse_subscription("opencode-go", spec).availability_enabled is True
    assert not _parse_subscription("opencode-go", {**spec, "availability_enabled": False}).availability_enabled
    with pytest.raises(PolicyError):
        _parse_subscription("opencode-go", {**spec, "availability_enabled": 0})
    with pytest.raises(PolicyError):
        _parse_subscription("opencode-go", {**spec, "unexpected": 1})


class TestAvailability(RegistryCase):
    def rows(self):
        return {x['id']: x for x in self.service.availability()['items']}

    def snapshot(self, name, offset, source='api', available=1, reason=None, cooldown=None):
        stamp = to_rfc3339(self.clock.now() + dt.timedelta(seconds=offset))
        with self.service._store.txn() as cur:
            cur.execute('INSERT OR REPLACE INTO availability_snapshots VALUES (?, ?, ?, ?, ?, ?)',
                        (name, available, stamp, source, reason, cooldown))

    def test_initial_and_no_upstream(self):
        self.service._usage = Mock()
        rows = self.rows()
        assert all(not x['available'] and x['reason'] == 'not_checked' and x['checked_at'] is None for x in rows.values())
        assert rows['opencode-zen']['source'] == 'manual'
        assert 'cooldown_until' not in rows['opencode-zen']
        self.service._usage.assert_not_called()
        assert not self.service._usage.method_calls

    def test_window_and_clock_rollback(self):
        for offset, expected in [(-3601, False), (-3600, True), (60, True), (61, False)]:
            with self.subTest(offset=offset):
                self.snapshot('opencode-go', offset)
                item = self.rows()['opencode-go']
                assert item['available'] is expected
                assert item.get('reason') == (None if expected else 'stale')
        self.snapshot('opencode-go', 0)
        self.clock.advance(seconds=-60)
        assert self.rows()['opencode-go']['available']
        self.clock.advance(seconds=-1)
        assert self.rows()['opencode-go']['reason'] == 'stale'
        self.snapshot('opencode-zen', -100000, source='manual')
        assert self.rows()['opencode-zen']['available']

    def test_disabled_overrides_snapshot_and_stale(self):
        self.snapshot('opencode-go', -5000)
        sub = self.policy.subscriptions['opencode-go']
        self.policy.subscriptions['opencode-go'] = replace(sub, availability_enabled=False)
        item = self.rows()['opencode-go']
        assert not item['available'] and item['reason'] == 'disabled'
        assert item['checked_at'] is not None and item['source'] == 'api'

    def test_cooldowns_maximum(self):
        self.snapshot('opencode-go', 0, cooldown=to_rfc3339(self.clock.now() + dt.timedelta(seconds=200)))
        with self.service._store.txn() as cur:
            self.service._store.cooldown_set(cur, 'opencode-go', to_rfc3339(self.clock.now() + dt.timedelta(seconds=300)))
            self.service._store.cooldown_set_model(cur, 'opencode-go', 'm', to_rfc3339(self.clock.now() + dt.timedelta(seconds=400)))
        assert self.rows()['opencode-go']['cooldown_until'] == to_rfc3339(self.clock.now() + dt.timedelta(seconds=400))

    def test_snapshot_cooldown_expired_and_invalid(self):
        for cooldown in (to_rfc3339(self.clock.now() - dt.timedelta(seconds=500)),
                         to_rfc3339(self.clock.now()), 'invalid'):
            with self.subTest(cooldown=cooldown):
                self.snapshot('opencode-go', 0, cooldown=cooldown)
                assert 'cooldown_until' not in self.rows()['opencode-go']

    def test_snapshot_cooldown_compared_with_whole_cooldown(self):
        with self.service._store.txn() as cur:
            self.service._store.cooldown_set(cur, 'opencode-go', to_rfc3339(self.clock.now() + dt.timedelta(seconds=300)))
        for seconds, expected in [(400, 400), (200, 300)]:
            with self.subTest(seconds=seconds):
                self.snapshot('opencode-go', 0, cooldown=to_rfc3339(self.clock.now() + dt.timedelta(seconds=seconds)))
                assert self.rows()['opencode-go']['cooldown_until'] == to_rfc3339(self.clock.now() + dt.timedelta(seconds=expected))

    def test_unknown_reason_is_not_exposed(self):
        self.snapshot('opencode-go', 0, reason='secret-xyz')
        assert self.rows()['opencode-go']['reason'] == 'unknown'


def test_client_and_cli():
    from lgw.client import Client, Result
    from lgwctl.usage import run_availability
    from unittest.mock import Mock
    client = Client('http://127.0.0.1:1')
    client._send = Mock(return_value=Result(ok=True, status=200, data={'schema': 1, 'items': []}))
    assert client.availability().ok
    client._send.assert_called_once_with('GET', '/v1/availability', None)
    output = []
    assert run_availability(Mock(), client=client, out=output.append) == 0
    assert json.loads(output[0]) == {'schema': 1, 'items': []}


def test_old_database_creates_snapshot_table(tmp_path):
    import sqlite3
    from lgwd.store import Store
    path = str(tmp_path / 'old.db')
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE cooldowns (subscription TEXT PRIMARY KEY, until TEXT NOT NULL)')
        conn.execute("INSERT INTO cooldowns VALUES ('opencode-go', '2030-01-01T00:00:00Z')")
    store = Store(path)
    with store.txn() as cur:
        assert cur.execute('SELECT count(*) FROM availability_snapshots').fetchone()[0] == 0
        assert store.cooldown_get(cur, 'opencode-go')['until'] == '2030-01-01T00:00:00Z'
    store.close()
