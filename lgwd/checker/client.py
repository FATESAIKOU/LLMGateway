"""Unix domain socket client for writing availability snapshots to lgwd."""

from __future__ import annotations

import json
import logging
import socket
import time

from .config import DEFAULT_SOCKET_PATH

MAX_MESSAGE_BYTES = 8192
DEFAULT_TIMEOUT = 3.0
DEFAULT_MAX_RETRIES = 3

_LOG = logging.getLogger(__name__)


class SocketClient:
    """Bounded newline-JSON client for ``availability.sock``."""

    def __init__(
        self,
        socket_path: str = DEFAULT_SOCKET_PATH,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        sleep=time.sleep,
    ):
        self._socket_path = socket_path
        self._timeout = timeout
        self._max_retries = max(1, max_retries)
        self._sleep = sleep

    def _send_once(self, payload: bytes) -> dict:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self._timeout)
            sock.connect(self._socket_path)
            sock.sendall(payload)
            buf = bytearray()
            while len(buf) <= MAX_MESSAGE_BYTES:
                chunk = sock.recv(min(1024, MAX_MESSAGE_BYTES + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
                if buf.endswith(b"\n"):
                    break
            if not buf:
                raise EOFError("empty_response")
            if len(buf) > MAX_MESSAGE_BYTES or not buf.endswith(b"\n"):
                return {"ok": False, "error": "invalid_response"}
            data = json.loads(buf.decode("utf-8"))
            if not isinstance(data, dict):
                return {"ok": False, "error": "invalid_response"}
            return data
        finally:
            sock.close()

    def _request(self, msg: dict) -> dict:
        payload = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > MAX_MESSAGE_BYTES:
            return {"ok": False, "error": "invalid_request"}
        last_code = "socket_error"
        for attempt in range(self._max_retries):
            try:
                return self._send_once(payload)
            except (ConnectionResetError, BrokenPipeError, EOFError):
                last_code = "socket_reset"
            except (TimeoutError, socket.timeout):
                last_code = "socket_timeout"
            except OSError:
                last_code = "socket_error"
            except (ValueError, UnicodeError):
                return {"ok": False, "error": "invalid_response"}
            if attempt + 1 < self._max_retries:
                self._sleep(0.05 * (attempt + 1))
        _LOG.warning("availability_socket_failed code=%s", last_code)
        return {"ok": False, "error": last_code}

    def start(self, subscription: str) -> dict:
        return self._request({"op": "start", "subscription": subscription})

    def commit_result(
        self,
        subscription: str,
        source: str,
        available: bool,
        reason: str | None,
        start_seq: int,
        cooldown_until: str | None = None,
        probe_stats: dict | None = None,
    ) -> dict:
        return self._request({
            "op": "commit",
            "subscription": subscription,
            "source": source,
            "available": available,
            "reason": reason,
            "start_seq": start_seq,
            "cooldown_until": cooldown_until,
            "probe_stats": probe_stats,
        })

    def commit_special(self, subscription: str, source: str, reason: str) -> dict:
        """Commit ``disabled`` or ``not_checked`` without ``start_seq``."""
        return self._request({
            "op": "commit",
            "subscription": subscription,
            "source": source,
            "available": False,
            "reason": reason,
        })
