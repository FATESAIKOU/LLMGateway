import datetime as dt
import os
from lgwd.checker.probe import probe, main
from lgwd.checker.handoff import read_handoff

STAMP = '2026-12-06T12:00:00Z'
def test_probe_refs_and_isolation(capsys):
    assert probe('ollama-cloud', 'env:MISSING', env={}, clock=lambda: STAMP).reason == 'no_cred'
    assert probe('ollama-cloud', 'env:bad', env={}, clock=lambda: STAMP).reason == 'bad_ref'
    assert probe('claude-personal', 'none', clock=lambda: STAMP).reason == 'bad_ref'
    assert main(['ollama-cloud:env:ABSENT', 'opencode-zen:env:ABSENT']) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2
    assert main(['ollama-cloud:env:X', 'ollama-cloud:env:Y']) == 2

def test_fake_upstream_and_secret(capsys):
    secret = 'CANARY_SECRET'
    result = probe('ollama-cloud', 'env:KEY', env={'KEY': secret}, http_get=lambda *a: (200, {}, b'{"included":{"balance_usd":1}}'), clock=lambda: STAMP)
    assert result.available and result.probed_at == STAMP and secret not in result.line()
    assert probe('opencode-zen', 'env:KEY', env={'KEY': secret}, zen=lambda key: (False, 'auth')).reason == 'auth'

def test_handoff_validation(tmp_path):
    path = tmp_path / 'cli.tsv'
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    path.write_text('claude-personal\tyes\t-\tok\t-\t' + STAMP + '\n')
    path.chmod(0o640)
    read = lambda: read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    assert len(read()) == 1
    path.write_text(path.read_text() * 2)
    assert read() == []
    path.write_text('unknown\tyes\t-\tok\t-\t' + STAMP + '\n')
    assert read() == []

def test_zen_fixed_endpoint_status_and_deadline(monkeypatch):
    import time
    import lgwd.checker.probe as mod
    seen = []
    class Response:
        status = 200
        def read(self, size): return b'{"choices":[{"message":{"role":"assistant","content":"OK"}}]}'
    class Connection:
        def __init__(self, host, timeout): seen.append((host, timeout))
        def request(self, method, path, body, headers): seen.append((method, path))
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(mod.http.client, 'HTTPSConnection', Connection)
    assert mod._zen_request('secret') == (True, 'ok')
    assert seen[0][0] == 'opencode.ai' and seen[1] == ('POST', '/zen/v1/chat/completions')
    assert mod.ZEN_MODEL == 'deepseek-v4.1-flash-free'
    Response.status = 302
    assert mod._zen_request('secret') == (False, 'unknown')  # 轉址不跟隨；不明確不當成不可用
    for status in (400, 404, 422):  # 例如模型 id 失效：不明確，不得提交為不可用
        Response.status = status
        assert mod._zen_request('secret') == (False, 'unknown')
    Response.status = 503
    assert mod._zen_request('secret') == (False, 'upstream_error')
    Response.status = 401
    assert mod._zen_request('secret') == (False, 'auth')
    Response.status = 403
    assert mod._zen_request('secret') == (False, 'auth')
    Response.status = 429
    assert mod._zen_request('secret') == (False, 'rate_limit')
    Response.status = 503
    assert mod._zen_request('secret') == (False, 'upstream_error')
    monkeypatch.setattr(mod, '_zen_request', lambda key: time.sleep(3))
    monkeypatch.setattr(mod, 'TIMEOUT_SECONDS', 0.1)
    before = time.monotonic()
    assert mod.zen_request('secret') == (False, 'timeout')
    assert time.monotonic() - before < 2

def test_handoff_boundaries_and_symlink(tmp_path):
    from datetime import timedelta
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    path = tmp_path / 'cli.tsv'
    def check(delta):
        stamp = (now + timedelta(seconds=delta)).strftime('%Y-%m-%dT%H:%M:%SZ')
        path.write_text('claude-personal\tyes\t-\tok\t-\t' + stamp + '\n')
        path.chmod(0o640)
        return read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    assert check(-3600) and not check(-3601)
    assert check(60) and not check(61)
    path.unlink()
    path.symlink_to(tmp_path / 'missing')
    assert not read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())

def test_submit_skips_untrusted_and_does_not_retry():
    from lgwd.checker.runner import _submit
    from lgwd.checker.probe import Result
    class Client:
        def __init__(self): self.calls = []
        def start(self, sub): self.calls.append(('start', sub)); return {'ok': True, 'start_seq': 2}
        def commit_result(self, *args, **kwargs): self.calls.append(('commit', args, kwargs)); return {'ok': False, 'error': 'invalid_request'}
    client = Client()
    _submit(Result('opencode-zen', False, 'no_cred', None, STAMP), client, 'api')
    assert client.calls == []
    _submit(Result('opencode-zen', True, 'ok', None, STAMP), client, 'api')
    assert len(client.calls) == 2 and client.calls[1][2]['probed_at'] == STAMP

def test_handoff_rejects_malformed_rows_and_permissions(tmp_path):
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    path = tmp_path / 'cli.tsv'
    base = 'claude-personal\tyes\t-\tok\t-\t' + STAMP + '\n'
    def check(text):
        path.write_text(text)
        path.chmod(0o640)
        return read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    for bad in (base.rstrip(), base.replace('\tyes\t', '\tmaybe\t'), base.replace('\tok\t', '\tauth\t'), base.replace(STAMP, '2026-12-06T12:00:00+00:00'), base.replace('\t-\tok', '\tbad\tok'), base + base, base.replace('claude-personal', 'ollama-cloud'), base + '\n', base.replace('\n', '\r\n')):
        assert not check(bad)
    assert not check('x' * 16385)
    assert check(base)
    path.chmod(0o666)
    assert not read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    path.chmod(0o640)
    assert not read_handoff(str(path), now=now, uid=os.getuid() + 1, gid=os.getgid())

def test_ollama_failure_codes_and_no_secret(capsys):
    secret = 'SECRET_CANARY'
    env = {'KEY': secret}
    for status, reason in ((401, 'auth'), (429, 'rate_limit'), (500, 'upstream_error'), (302, 'upstream_error')):
        result = probe('ollama-cloud', 'env:KEY', env=env, http_get=lambda *args: (status, {}, b'CANARY'))
        assert result.reason == reason and secret not in result.line()
    assert probe('ollama-cloud', 'env:KEY', env=env, http_get=lambda *args: (200, {}, b'garbage')).reason == 'parse'
    def timeout(*args): raise TimeoutError()
    def network(*args): raise OSError()
    assert probe('ollama-cloud', 'env:KEY', env=env, http_get=timeout).reason == 'timeout'
    assert probe('ollama-cloud', 'env:KEY', env=env, http_get=network).reason == 'network'
    assert secret not in str(capsys.readouterr())

def test_no_login_commands_in_probe_path():
    from pathlib import Path
    import ast
    root = Path(__file__).resolve().parents[1]
    paths = list((root / 'lgwd/checker').rglob('*.py')) + [root / 'ops-scripts/lgw-probe', root / 'ops-scripts/lgw-probe-cli']
    for path in paths:
        tree = ast.parse(path.read_text())
        # #505：lgw-probe-cli 的 skip unknown 類別關鍵字表是唯一允許出現 login 字樣的地方
        # （只是比對用的字串，不執行任何登入子命令）；例外只限這張寫死的表，內容逐項釘死。
        allowed = set()
        if path.name == 'lgw-probe-cli':
            table = [node for node in tree.body if isinstance(node, ast.Assign) and [
                target.id for target in node.targets if isinstance(target, ast.Name)] == ['UNKNOWN_CLASS_KEYWORDS']]
            assert len(table) == 1, path
            assert [(entry.elts[0].value, entry.elts[1].value) for entry in table[0].value.elts] == [
                ('refresh', 'refresh'), ('reused', 'reused'), ('sign in', 'signin'),
                ('expired', 'expired'), ('login', 'login'), ('timeout', 'timeout')], path
            allowed = {node for node in ast.walk(table[0].value) if isinstance(node, ast.Constant)}
        bad = [node.value for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str)
               and any(word in node.value.lower() for word in ('login', 'logout', 'claude-onboarding'))
               and node not in allowed]
        assert not bad, (path, bad)

def test_checker_zen_and_handoff_submission(tmp_path, monkeypatch):
    import json
    import lgwd.checker.runner as runner
    from lgwd.checker.probe import Result
    config = tmp_path / 'checker.json'
    config.write_text(json.dumps({'subscriptions': {'opencode-zen': {'probe_enabled': True}, 'claude-personal': {'probe_enabled': True}}}))
    class Client:
        def __init__(self): self.calls = []
        def start(self, sub): self.calls.append(('start', sub)); return {'ok': True, 'start_seq': 3}
        def commit_result(self, sub, source, available, reason, seq, **kwargs):
            self.calls.append(('commit', sub, source, available, reason, kwargs['probed_at']))
            return {'ok': False, 'error': 'stale_seq'}
    monkeypatch.setattr(runner, 'probe', lambda sub, ref, **kwargs: Result(sub, True, 'ok', None, STAMP))
    monkeypatch.setattr(runner, 'read_handoff', lambda: [Result('claude-personal', False, 'rate_limit', None, STAMP)])
    client = Client()
    assert runner.run_once(config_path=str(config), lock_path=str(tmp_path / 'lock'), client=client, env={}) == 0
    assert client.calls == [('start', 'opencode-zen'), ('commit', 'opencode-zen', 'api', True, None, STAMP), ('start', 'claude-personal'), ('commit', 'claude-personal', 'probe', False, 'rate_limit', STAMP)]


def test_probe_reference_injection_and_timestamp_order():
    events = []
    def clock():
        events.append('clock')
        return STAMP
    def zen(key):
        events.append('request')
        return True, 'ok'
    assert probe('opencode-zen', 'env:KEY', env={'KEY': 'x'}, clock=clock, zen=zen).probed_at == STAMP
    assert events == ['clock', 'request']
    for ref in ('env:A:B', 'env:A;id', 'env:A\n', 'env:$(id)', 'env:A B'):
        assert probe('opencode-zen', ref, env={'A': 'x'}, clock=clock, zen=zen).reason == 'bad_ref'

def test_handoff_valid_symlink_and_default_permissions(tmp_path, monkeypatch):
    import lgwd.checker.handoff as handoff
    from types import SimpleNamespace
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(handoff.grp, 'getgrnam', lambda name: SimpleNamespace(gr_gid=os.getgid()))
    tmp_path.chmod(0o750)
    path = tmp_path / 'cli.tsv'
    path.write_text('claude-personal\tyes\t-\tok\t-\t' + STAMP + '\n')
    path.chmod(0o640)
    link = tmp_path / 'link'
    link.symlink_to(path)
    assert read_handoff(str(link), now=now) == []
    assert len(read_handoff(str(path), now=now)) == 1
    path.chmod(0o644)
    assert read_handoff(str(path), now=now) == []
    path.chmod(0o640)
    tmp_path.chmod(0o755)
    assert read_handoff(str(path), now=now) == []

def test_handoff_rejection_logs_are_fixed(tmp_path, caplog):
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    path = tmp_path / 'cli.tsv'
    valid = 'claude-personal\tyes\t-\tok\t-\t' + STAMP + '\n'
    def check(data, reason, mode=0o640, uid=None):
        caplog.clear()
        path.write_text(data)
        path.chmod(mode)
        read_handoff(str(path), now=now, uid=os.getuid() if uid is None else uid, gid=os.getgid())
        assert caplog.messages == ['handoff_rejected reason=' + reason]
        assert 'CANARY' not in caplog.text
    check('CANARY', 'format')
    check('CANARY\tONE\n', 'format')
    check(valid * 2, 'duplicate')
    check('CANARY' * 4000, 'size')
    check(valid, 'mode', mode=0o644)
    check(valid, 'owner', uid=os.getuid() + 1)
    check(valid.replace(STAMP, '2026-12-06T10:00:00Z'), 'window')
    path.unlink()
    target = tmp_path / 'target'
    target.write_text(valid)
    target.chmod(0o640)
    path.symlink_to(target)
    caplog.clear()
    assert not read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    assert caplog.messages == ['handoff_rejected reason=symlink']

def test_handoff_missing_is_silent(tmp_path, caplog):
    for path in (tmp_path / 'missing.tsv', tmp_path / 'missing' / 'cli.tsv'):
        caplog.clear()
        assert read_handoff(str(path), uid=os.getuid(), gid=os.getgid()) == []
        assert caplog.messages == []

def test_handoff_os_errors_and_missing_group(tmp_path, monkeypatch, caplog):
    import errno
    import lgwd.checker.handoff as handoff
    def fail_open(error):
        def fail(*args, **kwargs):
            raise OSError(error, 'CANARY')
        return fail
    for error, reason in ((errno.EACCES, 'permission'), (errno.EPERM, 'permission'), (errno.EIO, 'io')):
        caplog.clear()
        with monkeypatch.context() as patch:
            patch.setattr(handoff.os, 'open', fail_open(error))
            assert read_handoff(str(tmp_path / 'cli.tsv'), uid=os.getuid(), gid=os.getgid()) == []
        assert caplog.messages == ['handoff_rejected reason=' + reason]
    def missing_group(name):
        raise KeyError('CANARY')
    caplog.clear()
    monkeypatch.setattr(handoff.grp, 'getgrnam', missing_group)
    assert read_handoff(str(tmp_path / 'cli.tsv')) == []
    assert caplog.messages == ['handoff_rejected reason=owner']

def test_submit_reason_policy():
    from lgwd.checker.runner import _submit
    from lgwd.checker.probe import Result
    class Client:
        def __init__(self): self.calls = []
        def start(self, sub): self.calls.append('start'); return {'ok': True, 'start_seq': 1}
        def commit_result(self, *args, **kwargs): self.calls.append('commit'); return {'ok': True}
    for source in ('api', 'probe'):
        for reason in ('no_cred', 'bad_ref', 'network', 'timeout', 'parse', 'unknown'):
            client = Client()
            _submit(Result('claude-personal', False, reason, None, STAMP), client, source)
            assert client.calls == []
        for reason in ('ok', 'auth', 'rate_limit', 'upstream_error'):
            client = Client()
            _submit(Result('claude-personal', reason == 'ok', reason, None, STAMP), client, source)
            assert client.calls == ['start', 'commit']

def test_submit_logs_committed_skip_and_failure(caplog):
    # #435：提交成功記 submitted／stored／downgraded；舊 daemon 無 available 鍵記 unknown；skip 與失敗記固定碼。
    import logging
    from lgwd.checker.runner import _submit
    from lgwd.checker.probe import Result
    class Client:
        def __init__(self, response): self.response = response
        def start(self, sub): return {'ok': True, 'start_seq': 1}
        def commit_result(self, *args, **kwargs): return self.response
    caplog.set_level(logging.INFO)
    _submit(Result('opencode-zen', True, 'ok', None, STAMP), Client({'ok': True, 'checked_at': STAMP, 'cooldown_cleared': False, 'available': False, 'reason': 'rate_limit'}), 'api')
    assert 'checker_committed subscription=opencode-zen submitted_available=true submitted_reason=none stored_available=false stored_reason=rate_limit downgraded=true\n' in caplog.text
    caplog.clear()
    _submit(Result('opencode-zen', True, 'ok', None, STAMP), Client({'ok': True, 'checked_at': STAMP, 'cooldown_cleared': True, 'available': True, 'reason': None}), 'api')
    assert 'checker_committed subscription=opencode-zen submitted_available=true submitted_reason=none stored_available=true stored_reason=none downgraded=false\n' in caplog.text
    caplog.clear()
    _submit(Result('opencode-zen', True, 'ok', None, STAMP), Client({'ok': True, 'checked_at': STAMP, 'cooldown_cleared': False}), 'probe')
    assert 'checker_committed subscription=opencode-zen submitted_available=true submitted_reason=none stored_available=unknown stored_reason=unknown downgraded=unknown\n' in caplog.text
    caplog.clear()
    _submit(Result('claude-personal', False, 'rate_limit', None, STAMP), Client({'ok': False, 'error': 'stale_seq'}), 'probe')
    assert 'checker_commit_failed subscription=claude-personal reason=stale_seq\n' in caplog.text
    assert 'checker_committed' not in caplog.text
    caplog.clear()
    _submit(Result('opencode-zen', False, 'network', None, STAMP), Client({'ok': True}), 'api')
    assert 'checker_skip subscription=opencode-zen reason=network\n' in caplog.text
    assert 'checker_committed' not in caplog.text

def test_submit_log_downgraded_requires_submitted_success_and_fixed_format(caplog):
    # 審查補強：送出 false、寫入 false → downgraded=false（不因結果同為 false 而誤報降級）；
    # 所有 checker log 紀錄都符合固定格式（不夾帶額外內容，例如整個回應或 cooldown_until）。
    import logging, re
    from lgwd.checker.runner import _submit
    from lgwd.checker.probe import Result
    class Client:
        def start(self, sub): return {'ok': True, 'start_seq': 1}
        def commit_result(self, *args, **kwargs):
            return {'ok': True, 'checked_at': STAMP, 'cooldown_cleared': False, 'available': False, 'reason': 'rate_limit',
                    'canary': 'SECRET-CANARY', 'cooldown_until': '2030-01-01T00:00:00Z'}
    caplog.set_level(logging.INFO)
    _submit(Result('opencode-zen', False, 'rate_limit', '2030-01-01T00:00:00Z', STAMP), Client(), 'api')
    assert 'submitted_available=false submitted_reason=rate_limit stored_available=false stored_reason=rate_limit downgraded=false' in caplog.text
    fixed = re.compile(r'^(checker_committed|checker_skip|checker_commit_failed) subscription=[a-z-]+( [a-z_]+=[A-Za-z_]+)+$')
    for record in caplog.records:
        message = record.getMessage()
        assert fixed.match(message), message
        assert 'CANARY' not in message and '2030' not in message

def test_zen_timeout_kills_worker(monkeypatch, tmp_path):
    import time
    import lgwd.checker.probe as mod
    pidfile = tmp_path / 'pid'
    def slow(key):
        pidfile.write_text(str(os.getpid()))
        time.sleep(3)
    ctx = mod.multiprocessing.get_context('fork')
    processes = []
    class Context:
        Pipe = staticmethod(ctx.Pipe)
        @staticmethod
        def Process(*args, **kwargs):
            process = ctx.Process(*args, **kwargs)
            processes.append(process)
            return process
    monkeypatch.setattr(mod.multiprocessing, 'get_context', lambda _: Context())
    monkeypatch.setattr(mod, '_zen_request', slow)
    monkeypatch.setattr(mod, 'TIMEOUT_SECONDS', 0.3)
    assert mod.zen_request('x') == (False, 'timeout')
    pid = int(pidfile.read_text())
    import signal
    assert processes[0].exitcode == -signal.SIGKILL
    import pytest
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)

def test_zen_uses_verified_tls(monkeypatch):
    import ssl
    import lgwd.checker.probe as mod
    original = mod.http.client.HTTPSConnection
    contexts = []
    class Connection(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            contexts.append(self._context)
        def request(self, *args, **kwargs): pass
        def getresponse(self):
            class Response:
                status = 401
                def read(self, size): return b''
            return Response()
    from types import SimpleNamespace
    monkeypatch.setattr(mod, 'http', SimpleNamespace(client=SimpleNamespace(HTTPSConnection=Connection)))
    assert mod._zen_request('x') == (False, 'auth')
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED
    assert contexts[0].check_hostname is True

def test_handoff_rows_feed_submission_policy(tmp_path, monkeypatch, caplog):
    import json
    import lgwd.checker.runner as runner
    now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
    path = tmp_path / 'cli.tsv'
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'subscriptions': {'claude-personal': {'probe_enabled': True}}}))
    class Client:
        def __init__(self): self.calls = []
        def start(self, sub): self.calls.append('start'); return {'ok': True, 'start_seq': 1}
        def commit_result(self, *args, **kwargs): self.calls.append(('commit', args[3])); return {'ok': True}
    monkeypatch.setattr(runner, 'read_handoff', lambda: read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid()))
    for reason in ('timeout', 'unknown', 'network', 'parse', 'auth', 'rate_limit'):
        path.write_text('claude-personal\tno\t-\t' + reason + '\t-\t' + STAMP + '\n')
        path.chmod(0o640)
        client = Client()
        with caplog.at_level('INFO'):
            assert runner.run_once(config_path=str(config), lock_path=str(tmp_path / 'lock'), client=client, env={}) == 0
        assert 'checker_handoff_read' in caplog.text
        assert client.calls == (['start', ('commit', reason)] if reason in ('auth', 'rate_limit') else [])
