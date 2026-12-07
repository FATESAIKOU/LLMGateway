"""Single-round availability checker runner with per-subscription isolation."""

from __future__ import annotations

import fcntl
import logging
import os
from typing import Mapping

from .adapters import check_go, check_ollama
from .client import SocketClient
from .probe import probe
from .handoff import read_handoff
from .config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_LOCK_PATH,
    DEFAULT_SOCKET_PATH,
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


def _diag_suffix(result) -> str:
    """Fixed-token diagnostics for 401／403 only; never carries upstream text."""
    if result.http_status is None:
        return ""
    if result.error_type is None:
        return f" http_status={result.http_status}"
    return f" http_status={result.http_status} error_type={result.error_type}"


def _check_legacy_go(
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
        # #419：非法 entry 不再提交特殊結果，也不呼叫 socket；既有快照留給讀取端推算。
        _LOG.info("checker_skip_config subscription=%s", sub)
        return
    if entry["probe_enabled"] is False:
        _LOG.info("checker_probe_disabled subscription=%s", sub)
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


def _submit(result, client, source, start=None):
    skip = {"no_cred", "bad_ref", "network", "timeout", "parse", "unknown"}
    if result.reason in skip:
        _LOG.info("checker_skip subscription=%s reason=%s", result.subscription, result.reason)
        return
    if start is None:
        start = client.start(result.subscription)
    if not start.get("ok"):
        _LOG.info("checker_start_failed")
        return
    submitted_reason = None if result.reason == "ok" else result.reason
    response = client.commit_result(result.subscription, source, result.available,
        submitted_reason, start["start_seq"],
        cooldown_until=result.cooldown_until, probe_stats=None, probed_at=result.probed_at)
    if not response.get("ok"):
        _LOG.info("checker_commit_failed subscription=%s reason=%s",
            result.subscription, response.get("error", "unknown"))
        return
    # #435：舊 daemon 回應沒有 available 鍵時記 unknown；downgraded 只在「送出成功、寫入非成功」時為 true。
    if "available" in response:
        stored_available = "true" if response["available"] else "false"
        stored_reason = response.get("reason") or "none"
        downgraded = "true" if result.available and not response["available"] else "false"
    else:
        stored_available = stored_reason = downgraded = "unknown"
    _LOG.info(
        "checker_committed subscription=%s submitted_available=%s submitted_reason=%s stored_available=%s stored_reason=%s downgraded=%s",
        result.subscription,
        "true" if result.available else "false",
        submitted_reason or "none",
        stored_available,
        stored_reason,
        downgraded,
    )


def _check_one(sub, entry, client, env, http_get):
    if not isinstance(entry, dict) or entry.get("probe_enabled") is not True:
        return
    if sub in ("ollama-cloud", "opencode-go"):
        _check_legacy_go(sub, entry, client, env, http_get)
        return
    if sub != "opencode-zen":
        return
    default = "env:OPENCODE_ZEN_API_KEY"
    start = client.start(sub)
    if not start.get("ok"):
        return
    result = probe(sub, entry.get("credential", default), env=env, http_get=http_get)
    _submit(result, client, "api", start)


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
            # #419：缺檔／壞檔時整輪不提交、不呼叫 socket、不清冷卻；既有快照不抹。
            _LOG.warning("checker_config_invalid")
            return 0

        for sub, entry in subs.items():
            if not isinstance(sub, str) or not sub:
                continue
            try:
                _check_one(sub, entry, sock_client, active_env, http_get)
            except Exception:
                _LOG.warning("checker_subscription_error subscription=%s", sub)
        _LOG.info("checker_handoff_read")
        for result in read_handoff():
            entry = subs.get(result.subscription)
            # CLI 管的交接檔本身就是明確啟用（要 enable probe-cli timer）：checker.json 沒有該管項目＝提交；
            # 有項目時只有 probe_enabled 為 true 才提交（false／缺鍵／非 dict 都不提交，當作每管的關閉開關）。
            if result.subscription in subs:
                # 鍵存在：值必須是 dict 且 probe_enabled 為 true（null／字串／缺鍵都不提交）。
                enabled = isinstance(entry, dict) and entry.get("probe_enabled") is True
            else:
                enabled = True  # 沒有該管項目＝提交
            if enabled:
                try:
                    _submit(result, sock_client, "probe")
                except Exception:
                    _LOG.warning("checker_subscription_error")
        return 0
    finally:
        os.close(lock_fd)
