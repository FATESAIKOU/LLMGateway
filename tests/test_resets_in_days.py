from datetime import datetime, timedelta, timezone

import pytest

from lgw.signals import classify
from lgw.cooldown import compute_cooldown_until


@pytest.mark.parametrize(
    ("duration", "delta"),
    [
        ("5d0h0m0s", timedelta(days=5)),
        ("2d", timedelta(days=2)),
        ("1h30m55s", timedelta(hours=1, minutes=30, seconds=55)),
        ("2d3h4m5s", timedelta(days=2, hours=3, minutes=4, seconds=5)),
        ("1d30m", timedelta(days=1, minutes=30)),
    ],
)
def test_resets_in_duration(duration, delta):
    now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
    result = classify("agy", f"RESOURCE_EXHAUSTED: Resets in {duration}.", now=now)
    assert result.resets_at == now + delta


def test_unparseable_duration_uses_default_cooldown():
    now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
    result = classify("agy", "RESOURCE_EXHAUSTED: Resets in unknown.", now=now)
    assert result.resets_at is None
    assert compute_cooldown_until(result, now=now) == now + timedelta(hours=1)


@pytest.mark.parametrize("duration", ["0d0h0m0s", "0h0m0s"])
def test_zero_duration_uses_default_cooldown(duration):
    now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
    result = classify("agy", f"RESOURCE_EXHAUSTED: Resets in {duration}.", now=now)
    assert result.resets_at is None
    assert compute_cooldown_until(result, now=now) == now + timedelta(hours=1)


@pytest.mark.parametrize(
    "duration", ["4000000d", "99999999h", "9" * 5000 + "d"],
    ids=["large-days", "large-hours", "long-number"],
)
def test_oversized_duration_returns_no_reset(duration):
    now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
    result = classify("agy", f"RESOURCE_EXHAUSTED: Resets in {duration}.", now=now)
    assert result.resets_at is None
