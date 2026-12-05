"""Single-round availability checker runner with per-subscription isolation."""

from __future__ import annotations

import fcntl
import logging
import os
from typing import Mapping

from .adapters import check_go, check_ollama
from .client import SocketClient
from .config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_LOCK_PATH,
    DEFAULT_SOCKET_PATH,
    KNOWN_NON_ZEN_SUBSCRIPTIONS,
    SUBSCRIPTION_SOURCES,
    load_checker_config,
)

_LOG = logging.getLogger(__name__)

_ADAPTERS = {
    "ollama-cloud": check_ollama,
    "opencode-go": check_go,
}


def _env_key_for(subscription: str, env: Mapping[str, str]) -> str | None:
    if subscription == "ollama-cloud":
        return env.get("OLLAMA_API_KEY")
    if subscription == "opencode-go":
        return env.get("OPENCODE_ZEN_API_KEY") or env.get("OPENCODE_GO_API_KEY")
    return None


def _acquire_lock(lock_path: str) -> int | None:
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise


def _handle_special(client: SocketClient, sub: str, source: str, reason: str) -> None:
    resp = client.commit_special(sub, source, reason)
    if not resp.get("ok"):
        err = resp.get("error", "unknown")
        if err in ("unknown_subscription", "unauthorized"):
            _LOG.info("checker_skip subscription=%s reason=%s", sub, err)
        else:
            _LOG.warning("checker_commit_failed subscription=%s reason=%s", sub, err)
    else:
        _LOG.info("checker_committed subscription=%s available=false reason=%s", sub, reason)


def _diag_suffix(result) -> str:
    """Fixed-token diagnostics for 401／403 only; never carries upstream text."""
    if result.http_status is None:
        return ""
    if result.error_type is None:
        return f" http_status={result.http_status}"
    return f" http_status={result.http_status} error_type={result.error_type}"


def _check_one(
    sub: str,
    entry: object,
    client: SocketClient,
    env: Mapping[str, str],
    http_get,
) -> None:
    if sub == "opencode-zen":
        return
    source = SUBSCRIPTION_SOURCES.get(sub, "api")
    if not isinstance(entry, dict) or type(entry.get("probe_enabled")) is not bool:
        _handle_special(client, sub, source, "not_checked")
        return
    if entry["probe_enabled"] is False:
        _handle_special(client, sub, source, "disabled")
        return

    adapter = _ADAPTERS.get(sub)
    if adapter is None:
        _LOG.info("checker_no_adapter subscription=%s", sub)
        return

    start_resp = client.start(sub)
    if not start_resp.get("ok"):
        err = start_resp.get("error", "unknown")
        if err in ("unknown_subscription", "unauthorized"):
            _LOG.info("checker_skip subscription=%s reason=%s", sub, err)
        else:
            _LOG.warning("checker_start_failed subscription=%s reason=%s", sub, err)
        return

    start_seq = start_resp["start_seq"]
    key = _env_key_for(sub, env)
    result = adapter(key, http_get=http_get)
    commit_resp = client.commit_result(
        sub,
        source,
        result.available,
        result.reason,
        start_seq,
        cooldown_until=result.cooldown_until,
        probe_stats=None,
    )
    if not commit_resp.get("ok"):
        err = commit_resp.get("error", "unknown")
        if err in ("unknown_subscription", "unauthorized"):
            _LOG.info("checker_skip subscription=%s reason=%s", sub, err)
        else:
            _LOG.warning("checker_commit_failed subscription=%s reason=%s", sub, err)
        return
    _LOG.info(
        "checker_committed subscription=%s available=%s reason=%s%s",
        sub,
        "true" if result.available else "false",
        result.reason or "none",
        _diag_suffix(result),
    )


def run_once(
    *,
    config_path: str = DEFAULT_CONFIG_PATH,
    socket_path: str = DEFAULT_SOCKET_PATH,
    lock_path: str = DEFAULT_LOCK_PATH,
    env: Mapping[str, str] | None = None,
    http_get=None,
    client: SocketClient | None = None,
) -> int:
    """Execute one availability check round under a non-blocking single-instance lock."""
    lock_fd = _acquire_lock(lock_path)
    if lock_fd is None:
        _LOG.info("checker_locked")
        return 0
    try:
        sock_client = client or SocketClient(socket_path)
        active_env = os.environ if env is None else env
        subs = load_checker_config(config_path)
        if subs is None:
            _LOG.warning("checker_config_invalid")
            for sub in KNOWN_NON_ZEN_SUBSCRIPTIONS:
                try:
                    _handle_special(
                        sock_client,
                        sub,
                        SUBSCRIPTION_SOURCES.get(sub, "api"),
                        "not_checked",
                    )
                except Exception:
                    _LOG.warning("checker_subscription_error subscription=%s", sub)
            return 0

        for sub, entry in subs.items():
            if not isinstance(sub, str) or not sub:
                continue
            try:
                _check_one(sub, entry, sock_client, active_env, http_get)
            except Exception:
                _LOG.warning("checker_subscription_error subscription=%s", sub)
        return 0
    finally:
        os.close(lock_fd)
