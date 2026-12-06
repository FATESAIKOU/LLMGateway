"""Stateless availability probes; upstream data never reaches output or logs."""
import datetime as dt
import http.client
import json
import multiprocessing
import os
import re
import socket
import sys
from dataclasses import dataclass

from .adapters import check_ollama, MAX_BODY, TIMEOUT_SECONDS

API_IDS = {'ollama-cloud', 'opencode-zen'}
CLI_IDS = {'claude-personal', 'chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss'}
ZEN_HOST = 'opencode.ai'
ZEN_PATH = '/zen/v1/chat/completions'
ZEN_MODEL = 'deepseek-v4.1-flash-free'  # 輪換表現役的 Zen 免費模型（不用可能已退出的舊 id）
REF = re.compile(r'env:([A-Z_][A-Z0-9_]*)\Z')

@dataclass(frozen=True)
class Result:
    subscription: str
    available: bool
    reason: str
    cooldown_until: str | None
    probed_at: str
    def line(self):
        return '\t'.join((self.subscription, 'yes' if self.available else 'no', '-', self.reason, self.cooldown_until or '-', self.probed_at))

def now_utc():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def _zen_request(key):
    conn = http.client.HTTPSConnection(ZEN_HOST, timeout=TIMEOUT_SECONDS)
    try:
        body = json.dumps({'model': ZEN_MODEL, 'messages': [{'role': 'user', 'content': 'OK'}], 'max_tokens': 1}).encode()
        conn.request('POST', ZEN_PATH, body, {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            return False, 'parse'
        if response.status in (401, 403): return False, 'auth'
        if response.status == 429: return False, 'rate_limit'
        # 5xx 才是上游故障；其餘非 200（400／404／422、3xx 等，例如模型 id 失效）不明確，不得當成「不可用」提交。
        if response.status >= 500: return False, 'upstream_error'
        if response.status != 200: return False, 'unknown'
        try:
            obj = json.loads(data)
            choices = obj.get('choices') if isinstance(obj, dict) else None
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict) or not isinstance(choices[0].get('message'), dict) or not isinstance(choices[0]['message'].get('content'), str) or not choices[0]['message']['content']:
                return False, 'parse'
        except (ValueError, UnicodeError, RecursionError):
            return False, 'parse'
        return True, 'ok'
    finally:
        conn.close()

def _zen_worker(key, send):
    try:
        try:
            result = _zen_request(key)
        except (TimeoutError, socket.timeout):
            result = (False, 'timeout')
        except (OSError, http.client.HTTPException):
            result = (False, 'network')
        except Exception:
            result = (False, 'unknown')
        send.send(result)
    finally:
        send.close()

def zen_request(key):
    # A separate process makes the deadline cover DNS, TLS and slow body reads.
    ctx = multiprocessing.get_context('fork')
    receive, send = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=_zen_worker, args=(key, send), daemon=True)
    try:
        worker.start()
        send.close()
        if not receive.poll(TIMEOUT_SECONDS):
            return False, 'timeout'
        try:
            return receive.recv()
        except EOFError:
            return False, 'unknown'
    finally:
        receive.close()
        send.close()
        if worker.pid is not None:
            if worker.is_alive():
                worker.kill()
            worker.join()

def probe(sub, ref, *, env=None, http_get=None, zen=zen_request, clock=now_utc):
    stamp = clock()
    if sub in CLI_IDS or sub not in API_IDS:
        return Result(sub, False, 'bad_ref', None, stamp)
    match = REF.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        return Result(sub, False, 'bad_ref', None, stamp)
    key = (os.environ if env is None else env).get(match.group(1))
    if not key:
        return Result(sub, False, 'no_cred', None, stamp)
    try:
        if sub == 'ollama-cloud':
            result = check_ollama(key, http_get=http_get)
            return Result(sub, result.available, result.reason or 'ok', result.cooldown_until, stamp)
        available, reason = zen(key)
        return Result(sub, available, reason, None, stamp)
    except (TimeoutError, socket.timeout):
        return Result(sub, False, 'timeout', None, stamp)
    except (OSError, http.client.HTTPException):
        return Result(sub, False, 'network', None, stamp)
    except Exception:
        return Result(sub, False, 'unknown', None, stamp)

def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    pairs = [arg.split(':', 1) for arg in args]
    if not pairs or any(len(p) != 2 or p[0] not in API_IDS | CLI_IDS for p in pairs) or len({p[0] for p in pairs}) != len(pairs):
        print('usage_error', file=sys.stderr)
        return 2
    for sub, ref in pairs:
        print(probe(sub, ref).line())
    return 0
