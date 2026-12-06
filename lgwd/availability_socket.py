"""Authenticated, bounded local availability writer."""
import datetime as dt
import grp
import re
import json
import logging
import math
import os
import pwd
import socket
import socketserver
import struct
import threading
import time

from .clock import from_rfc3339, to_rfc3339

PATH = '/run/llmgateway/availability.sock'
REASONS = {'auth', 'network', 'timeout', 'parse', 'rate_limit', 'upstream_error', 'unknown', 'disabled', 'not_checked'}

class RequestError(Exception):
    pass

class Writer:
    def __init__(self, service, checker_uid):
        self.service, self.checker_uid = service, checker_uid

    def handle(self, msg, uid):
        try:
            return self._handle(msg, uid)
        except RequestError as exc:
            return {'ok': False, 'error': str(exc)}
        except Exception:
            logging.getLogger(__name__).warning('availability_write_internal')
            return {'ok': False, 'error': 'internal'}

    def _handle(self, m, uid):
        if not isinstance(m, dict) or m.get('op') not in ('start', 'commit'):
            raise RequestError('invalid_request')
        op, source = m['op'], m.get('source')
        if uid != (0 if op == 'commit' and source == 'manual' else self.checker_uid) or (op == 'start' and uid != self.checker_uid):
            raise RequestError('unauthorized')
        if op == 'commit' and source not in ('manual', 'api', 'probe'):
            raise RequestError('invalid_request')
        sub = m.get('subscription')
        if not isinstance(sub, str) or not sub:
            raise RequestError('invalid_request')
        if sub not in self.service._policy.subscriptions:
            raise RequestError('unknown_subscription')
        if op == 'start':
            if set(m) != {'op', 'subscription'}:
                raise RequestError('invalid_request')
            with self.service._store.txn() as cur:
                seq = cur.execute('SELECT COALESCE(MAX(seq),0) FROM audit').fetchone()[0]
            return {'ok': True, 'start_seq': seq}
        if type(m.get('available')) is not bool:
            raise RequestError('invalid_request')
        available, reason = m['available'], m.get('reason')
        if reason is not None and (not isinstance(reason, str) or reason not in REASONS):
            raise RequestError('invalid_request')
        special = source != 'manual' and reason in ('disabled', 'not_checked')
        if source == 'manual':
            if sub != 'opencode-zen' or set(m) != {'op','subscription','source','available'}:
                raise RequestError('invalid_request')
        elif special:
            if available or set(m) != {'op','subscription','source','available','reason'}:
                raise RequestError('invalid_request')
        else:
            required = {'op','subscription','source','available','reason','start_seq','cooldown_until','probe_stats'}
            if set(m) not in (required, required | {'probed_at'}) or (reason is not None and reason not in REASONS) or (available != (reason is None)):
                raise RequestError('invalid_request')
            if type(m['start_seq']) is not int or m['start_seq'] < 0:
                raise RequestError('stale_seq')
            until = m['cooldown_until']
            if until is not None:
                try:
                    if not isinstance(until, str) or not until.endswith('Z'):
                        raise ValueError()
                    from_rfc3339(until)
                except (ValueError, TypeError):
                    raise RequestError('invalid_request') from None
            stats = m['probe_stats']
            if stats is not None:
                if source != 'probe' or not isinstance(stats, dict) or set(stats) != {'outcome','attempt_count','input_tokens','output_tokens','cost_usd'} or not isinstance(stats['outcome'], str) or stats['outcome'] not in ({'success'} | REASONS) or type(stats['attempt_count']) is not int or stats['attempt_count'] < 0:
                    raise RequestError('invalid_request')
                if any(v is not None and (type(v) is not int or v < 0) for v in (stats['input_tokens'], stats['output_tokens'])) or (stats['cost_usd'] is not None and (type(stats['cost_usd']) not in (int,float) or not math.isfinite(stats['cost_usd']) or stats['cost_usd'] < 0)):
                    raise RequestError('invalid_request')
        now = self.service._clock.now()
        stamp = to_rfc3339(now)
        probe_time = None
        if 'probed_at' in m:
            value = m['probed_at']
            try:
                if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z', value):
                    raise ValueError()
                probe_time = from_rfc3339(value)
                if probe_time > now + dt.timedelta(seconds=60) or probe_time < now - dt.timedelta(seconds=3600):
                    raise ValueError()
                probe_time = probe_time.replace(microsecond=0)
            except (ValueError, TypeError, OverflowError):
                raise RequestError('invalid_request') from None
            stamp = to_rfc3339(probe_time)
        cleared = False
        with self.service._store.txn() as cur:
            if source != 'manual' and not special:
                maximum = cur.execute('SELECT COALESCE(MAX(seq),0) FROM audit').fetchone()[0]
                if m['start_seq'] > maximum:
                    raise RequestError('stale_seq')
                if probe_time is not None:
                    existing = cur.execute('SELECT checked_at FROM availability_snapshots WHERE subscription=?', (sub,)).fetchone()
                    if existing:
                        checked = from_rfc3339(existing['checked_at'])
                        if checked <= now + dt.timedelta(seconds=60) and probe_time <= checked:
                            raise RequestError('stale_seq')
                    events = cur.execute("SELECT ts FROM audit WHERE subscription=? AND action IN ('cooldown','cooldown_replace')", (sub,)).fetchall()
                    unparseable = False
                    newer = False
                    for event in events:
                        try:
                            if from_rfc3339(event['ts']) >= probe_time:
                                newer = True
                        except (ValueError, TypeError, OverflowError):
                            unparseable = True
                    if unparseable and not newer:
                        # 無法解析的 audit 時間：只在該管仍有未到期冷卻時保守視為較新（不清冷卻）；
                        # 冷卻都到期後不再擋，避免一筆壞列讓健康探測永久被寫成 rate_limit。
                        live = [r['until'] for r in cur.execute('SELECT until FROM cooldowns WHERE subscription=?', (sub,)).fetchall()]
                        live += [r['until'] for r in cur.execute('SELECT until FROM model_cooldowns WHERE subscription=?', (sub,)).fetchall()]
                        for until in live:
                            try:
                                if from_rfc3339(until) > now:
                                    newer = True
                            except (ValueError, TypeError, OverflowError):
                                newer = True
                else:
                    newer = cur.execute("SELECT 1 FROM audit WHERE subscription=? AND seq>? AND action IN ('cooldown','cooldown_replace') LIMIT 1", (sub,m['start_seq'])).fetchone()
                if newer:
                    available, reason = False, 'rate_limit'
                elif available:
                    rows = [(None, r['until']) for r in cur.execute('SELECT until FROM cooldowns WHERE subscription=?', (sub,)).fetchall()]
                    rows += [(r['model'], r['until']) for r in cur.execute('SELECT model,until FROM model_cooldowns WHERE subscription=?', (sub,)).fetchall()]
                    for model, until in rows:
                        if from_rfc3339(until) > now:
                            cur.execute("INSERT INTO audit (ts,subscription,action,model,principal,cooldown_mode,prev_until,os_user) VALUES (?,?,'cooldown_clear',?,'llmgw-checker','clear',?,'llmgw-checker')", (to_rfc3339(now),sub,model,until))
                            cleared = True
                    cur.execute('DELETE FROM cooldowns WHERE subscription=?', (sub,))
                    cur.execute('DELETE FROM model_cooldowns WHERE subscription=?', (sub,))
                stats = m['probe_stats']
                if stats is not None:
                    cur.execute('INSERT INTO availability_probe_stats (subscription,checked_at,outcome,attempt_count,input_tokens,output_tokens,cost_usd) VALUES (?,?,?,?,?,?,?)', (sub,stamp,stats['outcome'],stats['attempt_count'],stats['input_tokens'],stats['output_tokens'],stats['cost_usd']))
            until = m.get('cooldown_until') if source != 'manual' and not special and not available else None
            cur.execute('INSERT INTO availability_snapshots VALUES (?,?,?,?,?,?) ON CONFLICT(subscription) DO UPDATE SET available=excluded.available,checked_at=excluded.checked_at,source=excluded.source,reason=excluded.reason,cooldown_until=excluded.cooldown_until', (sub,int(available),stamp,source,reason,until))
        return {'ok': True, 'checked_at': stamp, 'cooldown_cleared': cleared}

class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 16
    def __init__(self, path, writer):
        self.writer = writer
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(path, _Handler)
    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.close_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(3)
        try:
            uid = struct.unpack('3i', self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))[1]
            deadline = time.monotonic() + 3
            data = bytearray()
            while len(data) <= 8192 and not data.endswith(b'\n'):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.connection.settimeout(remaining)
                part = self.connection.recv(min(1024, 8193 - len(data)))
                if not part:
                    break
                data.extend(part)
            data = bytes(data)
            if len(data) > 8192 or not data.endswith(b'\n'):
                result = {'ok': False, 'error': 'invalid_request'}
            else:
                try:
                    msg = json.loads(data, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    result = self.server.writer.handle(msg, uid)
                except (ValueError, UnicodeError):
                    result = {'ok': False, 'error': 'invalid_request'}
            self.wfile.write(json.dumps(result).encode() + b'\n')
        except (OSError, TimeoutError):
            pass

def start(service, path=PATH, checker_uid=None, group='llmgw-avail'):
    if checker_uid is None:
        checker_uid = pwd.getpwnam('llmgw-checker').pw_uid
    gid = grp.getgrnam(group).gr_gid
    # Only remove a stale socket, never an arbitrary file.
    if os.path.lexists(path):
        import stat
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise OSError('socket path occupied')
        os.unlink(path)
    # umask is process-wide; restore even if bind fails.
    previous_umask = os.umask(0o177)
    try:
        server = _Server(path, Writer(service, checker_uid))
    finally:
        os.umask(previous_umask)
    try:
        os.chown(path, -1, gid)
        os.chmod(path, 0o660)
    except BaseException:
        server.server_close()
        os.unlink(path)
        raise
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread
