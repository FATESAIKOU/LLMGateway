"""#419 PR-B：CLI 探測 wrapper（ops-scripts/lgw-probe-cli）的測試；只用假 docker，不碰真容器。"""
import datetime as dt
import fcntl
import grp
import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import time
from pathlib import Path

import pytest

from lgwd.checker.handoff import read_handoff
from lgwd.checker import runner

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops-scripts' / 'lgw-probe-cli'
CANARY_TOKEN = 'CANARY_TOKEN_VALUE_419'
QUOTA_STDERR = ('error: Third-party quota reached. Please switch to Gemini models or upgrade your '
                'subscription…\n')
FAKE_DOCKER = '''#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ['FAKE_LOG'], 'a') as fh:
    fh.write(json.dumps(argv) + '\\n')
if argv and argv[0] == 'kill':
    sys.exit(0)
with open(os.environ['FAKE_PIDS'], 'a') as fh:
    fh.write(str(os.getpid()) + '\\n')
entry = argv[argv.index('--entrypoint') + 1]
key = 'claude' if 'claude' in entry else entry
plan = json.loads(os.environ.get('FAKE_PLAN', '{}')).get(key, {})
if plan.get('sleep'):
    time.sleep(plan['sleep'])
sys.stdout.write(plan.get('stdout', ''))
sys.stderr.write(plan.get('stderr', ''))
sys.exit(plan.get('rc', 0))
'''


def load_script():
    loader = importlib.machinery.SourceFileLoader('lgw_probe_cli', str(SCRIPT))
    spec = importlib.util.spec_from_loader('lgw_probe_cli', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cli = load_script()


class Env:
    """假 docker、假登入目錄、假 env file；全部在 tmp_path 底下。"""

    def __init__(self, tmp_path, monkeypatch, plan=None):
        self.dir = tmp_path
        self.log = tmp_path / 'docker.log'
        self.pids = tmp_path / 'pids'
        self.run_dir = tmp_path / 'run'
        self.run_dir.mkdir(mode=0o750)
        self.docker = tmp_path / 'docker'
        self.docker.write_text(FAKE_DOCKER)
        self.docker.chmod(0o755)
        self.codex = tmp_path / 'codex-home'
        self.codex.mkdir()
        (self.codex / 'auth.json').write_text('{"fake": true}')
        self.onboard = tmp_path / 'agy-onboard'
        for rel in cli.AGY_ONBOARD_REL:
            (self.onboard / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.onboard / rel).write_text('{}')
        self.token = tmp_path / 'antigravity-oauth-token'
        self.token.write_text('{"fake": true}')
        self.claude_env = tmp_path / 'probe-cli-keys.env'
        self.claude_env.write_text(f'CLAUDE_CODE_OAUTH_TOKEN={CANARY_TOKEN}\n')
        monkeypatch.setenv('FAKE_LOG', str(self.log))
        monkeypatch.setenv('FAKE_PIDS', str(self.pids))
        monkeypatch.setenv('FAKE_PLAN', json.dumps(plan or {}))
        group = grp.getgrgid(os.getgid()).gr_name
        self.cfg = cli.Config(
            docker=str(self.docker), image='fake-image', user=f'{os.getuid()}:{os.getgid()}',
            codex_dir=str(self.codex), agy_token=str(self.token), agy_onboard_dir=str(self.onboard),
            claude_env_file=str(self.claude_env), run_dir=str(self.run_dir), handoff_group=group,
        )

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def runs(self):
        return [argv for argv in self.calls() if argv and argv[0] == 'run']

    def run_for(self, key):
        return [argv for argv in self.runs() if key in os.path.basename(argv[argv.index('--entrypoint') + 1])]

    def rows(self, **kwargs):
        return cli.run_round(self.cfg, **kwargs)


def _plan(**entries):
    return {entry: value for entry, value in entries.items()}


OK = {'rc': 0, 'stdout': 'OK\n', 'stderr': 'Reading additional input from stdin...\nOpenAI Codex v1\n'}


def test_success_rows_have_six_fields_and_utc_stamp(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    rows = env.rows()
    assert [row.split('\t')[0] for row in rows] == [
        'chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal']
    for row in rows:
        fields = row.split('\t')
        assert len(fields) == 6
        assert fields[1:5] == ['yes', '-', 'ok', '-']
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', fields[5])


def test_quota_and_auth_failures_map_to_fixed_codes(tmp_path, monkeypatch):
    plan = _plan(codex={'rc': 1, 'stderr': 'ERROR: usage limit reached for this account'},
                 agy={'rc': 3, 'stdout': '', 'stderr': QUOTA_STDERR},
                 claude={'rc': 1, 'stderr': 'Invalid API key · Please run the setup'})
    env = Env(tmp_path, monkeypatch, plan)
    by_sub = {row.split('\t')[0]: row.split('\t') for row in env.rows()}
    assert by_sub['chatgpt-personal'][1:4] == ['no', '-', 'rate_limit']
    assert by_sub['antigravity-claude-oss'][1:4] == ['no', '-', 'rate_limit']
    assert by_sub['antigravity-gemini'][1:4] == ['no', '-', 'rate_limit']
    assert by_sub['claude-personal'][1:4] == ['no', '-', 'auth']


def test_unknown_outcomes_write_no_row(tmp_path, monkeypatch):
    plan = _plan(codex={'rc': 0, 'stdout': 'hello'},  # exit 0 但沒有 OK
                 agy={'rc': 1, 'stderr': 'something unexpected happened'},
                 claude={'rc': 2, 'stderr': 'at capacity, try later'})
    env = Env(tmp_path, monkeypatch, plan)
    assert env.rows() == []
    assert len(env.runs()) == 4


def test_missing_docker_and_missing_agy_token_write_no_row(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.cfg = cli.Config(**{**env.cfg.__dict__, 'docker': str(tmp_path / 'absent-docker')})
    assert env.rows() == []
    env2_dir = tmp_path / 'no-token'
    env2_dir.mkdir()
    env2 = Env(env2_dir, monkeypatch, _plan(codex=OK, claude=OK))
    env2.cfg = cli.Config(**{**env2.cfg.__dict__, 'agy_token': None})
    rows = env2.rows()
    assert [row.split('\t')[0] for row in rows] == ['chatgpt-personal', 'claude-personal']
    assert env2.run_for('agy') == []


def test_timeout_kills_the_process_group_and_writes_nothing_for_it(tmp_path, monkeypatch):
    plan = _plan(codex={'sleep': 30}, agy=OK, claude=OK)
    env = Env(tmp_path, monkeypatch, plan)
    started = time.monotonic()
    rows = env.rows(timeout=1)
    assert time.monotonic() - started < 15
    assert [row.split('\t')[0] for row in rows] == [
        'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal']
    assert any(argv[0] == 'kill' for argv in env.calls())
    pids = [int(p) for p in env.pids.read_text().split()]
    codex_pid = pids[0]
    for _ in range(50):
        try:
            os.kill(codex_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError('timed-out docker process is still alive')


def test_flock_contention_is_per_login(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    held = os.open(env.run_dir / 'codex.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        rows = env.rows()
    finally:
        os.close(held)
    assert env.run_for('codex') == []  # 同登入已被佔用：不跑、不重試
    assert env.run_for('agy') and env.run_for('claude')  # 其他登入不受影響
    assert 'chatgpt-personal' not in [row.split('\t')[0] for row in rows]


def test_two_agy_containers_share_one_lock_key(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    jobs = cli.build_jobs(env.cfg)
    keys = {sub: key for sub, key, _ in jobs}
    assert keys['antigravity-gemini'] == keys['antigravity-claude-oss'] == 'agy'
    assert keys['chatgpt-personal'] == 'codex' and keys['claude-personal'] == 'claude'
    held = os.open(env.run_dir / 'agy.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        env.rows()
    finally:
        os.close(held)
    assert env.run_for('agy') == []


def test_codex_mount_is_read_write_agy_read_only_and_claude_has_no_login_dir(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.rows()
    codex_argv = env.run_for('codex')[0]
    mounts = [codex_argv[i + 1] for i, a in enumerate(codex_argv) if a == '-v']
    # #506：容器內的 codex 會刷新 token 並寫回，所以 codex 目錄是 :rw（改回 :ro 這裡就紅）。
    assert mounts == [f'{env.codex}:{cli.CODEX_MOUNT}:rw']
    for argv in env.run_for('agy'):
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == '-v']
        assert len(mounts) == 1 + len(cli.AGY_ONBOARD_REL)
        assert f'{env.token}:{cli.GEMINI_HOME}/{cli.AGY_TOKEN_REL}:ro' in mounts
        assert all(m.endswith(':ro') for m in mounts)
    claude_argv = env.run_for('claude')[0]
    assert '-v' not in claude_argv
    assert not any(str(cli.GEMINI_HOME) in a or str(cli.CODEX_HOME) in a for a in claude_argv)


def test_only_codex_mount_is_read_write(tmp_path, monkeypatch):
    """#506：codex 掛載被改回 `:ro`、或任何 agy 掛載被改成 `:rw`，這支都要轉紅。"""
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.rows()
    specs = [argv[i + 1] for argv in env.runs() for i, a in enumerate(argv) if a == '-v']
    assert specs and all(s.endswith((':ro', ':rw')) for s in specs)
    readable = [s for s in specs if s.endswith(':rw')]
    assert readable == [f'{env.codex}:{cli.CODEX_MOUNT}:rw']
    assert len([s for s in specs if s.endswith(':ro')]) == len(specs) - 1


def test_claude_token_value_never_in_argv(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.rows()
    for argv in env.runs():
        assert not any(CANARY_TOKEN in arg for arg in argv)
    claude_argv = env.run_for('claude')[0]
    assert '--env-file' in claude_argv
    assert claude_argv[claude_argv.index('--env-file') + 1] == str(env.claude_env)


def test_no_unknown_rows_and_no_login_commands_in_argv(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.rows()
    for argv in env.runs():
        joined = ' '.join(argv).lower()
        assert 'login' not in joined and 'logout' not in joined and 'claude-onboarding' not in joined


def test_write_handoff_is_atomic_and_readable_by_checker(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    rows = env.rows()
    cli.write_handoff(env.cfg, rows)
    path = env.run_dir / 'cli.tsv'
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert path.stat().st_gid == os.getgid()
    assert not [p for p in env.run_dir.iterdir() if p.name.startswith('.cli.tsv.')]
    now = dt.datetime.now(dt.timezone.utc)
    checked = read_handoff(str(path), now=now, uid=os.getuid(), gid=os.getgid())
    assert sorted(r.subscription for r in checked) == sorted(
        ['chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal'])


def test_no_rows_writes_nothing(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex={'rc': 1, 'stderr': 'boom'},
                                             agy={'rc': 1, 'stderr': 'boom'},
                                             claude={'rc': 1, 'stderr': 'boom'}))
    assert env.rows() == []
    assert not (env.run_dir / 'cli.tsv').exists()


def test_end_to_end_wrapper_file_to_checker_submission(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex={'rc': 1, 'stderr': 'usage limit reached'},
                                             agy=OK,
                                             claude={'rc': 1, 'stderr': 'Invalid API key'}))
    cli.write_handoff(env.cfg, env.rows())
    path = str(env.run_dir / 'cli.tsv')
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(runner, 'read_handoff',
                        lambda: read_handoff(path, now=now, uid=os.getuid(), gid=os.getgid()))

    class Client:
        def __init__(self):
            self.calls = []

        def start(self, sub):
            self.calls.append(('start', sub))
            return {'ok': True, 'start_seq': 3}

        def commit_result(self, sub, source, available, reason, seq, **kwargs):
            self.calls.append(('commit', sub, source, available, reason, kwargs['probed_at']))
            return {'ok': True}

    config = tmp_path / 'checker.json'
    config.write_text(json.dumps({'subscriptions': {
        'claude-personal': {'probe_enabled': True}, 'chatgpt-personal': {'probe_enabled': True},
        'antigravity-gemini': {'probe_enabled': True}}}))
    client = Client()
    assert runner.run_once(config_path=str(config), lock_path=str(tmp_path / 'lock'),
                           client=client, env={}) == 0
    commits = {c[1]: c for c in client.calls if c[0] == 'commit'}
    assert commits['chatgpt-personal'][2:5] == ('probe', False, 'rate_limit')
    assert commits['antigravity-gemini'][2:5] == ('probe', True, None)  # ok→null（C-4）
    assert commits['claude-personal'] is not None and commits['claude-personal'][4] == 'auth'
    assert all(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', c[5]) for c in commits.values())


def test_wrapper_refuses_arguments_and_never_prints_container_output(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, _plan(codex={'rc': 0, 'stdout': 'OK CANARY_OUT'},
                                             agy={'rc': 0, 'stdout': 'OK'},
                                             claude={'rc': 0, 'stdout': 'OK'}))
    assert cli.main(['extra']) == 2
    env.rows()
    captured = capsys.readouterr()
    assert 'CANARY_OUT' not in captured.out + captured.err
    assert captured.out == ''


def test_probed_at_is_taken_before_each_container_starts(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    original = cli._utc_now

    def stamped():
        with open(env.log, 'a') as fh:
            fh.write(json.dumps(['clock']) + '\n')
        return original()

    monkeypatch.setattr(cli, '_utc_now', stamped)
    env.rows()
    kinds = [argv[0] for argv in env.calls() if argv and argv[0] in ('clock', 'run')]
    assert kinds == ['clock', 'run'] * 4


# --- W1：classify_result 保守判定（審查 REPORT-419-prb-rev 的誤判情境）---

@pytest.mark.parametrize('sub, rc, stdout, stderr', [
    # docker 層：映像拉取被 registry 拒絕（exit 125）
    ('chatgpt-personal', 125, '', 'docker: Error response from daemon: pull access denied for mlp-worker-default, '
                                  'repository does not exist or may require authentication: unauthorized: '
                                  'authentication required.'),
    ('chatgpt-personal', 125, '', 'docker: ... Head "https://registry/v2/x/manifests/latest": unauthorized'),
    # CLI 輸出含 401 的 proxy 雜訊（exit 1）
    ('chatgpt-personal', 1, '', 'ERROR: stream error: http 401 Unauthorized from proxy while fetching update'),
    # MCP 工具的 401 與認證無關（exit 1）
    ('antigravity-gemini', 1, '', 'tool call failed: file not found (HTTP 401 from MCP server) -- unrelated'),
])
def test_classify_false_positive_scenarios_are_unknown(sub, rc, stdout, stderr):
    assert cli.classify_result(sub, rc, stdout, stderr) is None


@pytest.mark.parametrize('rc', [125, 126, 127])
def test_docker_layer_exit_codes_are_always_unknown(rc):
    assert cli.classify_result('chatgpt-personal', rc, '', 'usage limit reached') is None
    assert cli.classify_result('claude-personal', rc, '', 'Invalid API key · Please run /login') is None
    assert cli.classify_result('antigravity-gemini', rc, '', QUOTA_STDERR) is None


def test_claude_quota_in_stdout_is_judged():
    assert cli.classify_result('claude-personal', 1, 'You have reached your spend limit', '') == 'rate_limit'


def test_claude_auth_message_in_stdout_is_unknown_not_auth():
    # stdout 有內容就不下認證結論（PM 裁定 (b)）；寧可 unknown 也不誤標 no auth
    assert cli.classify_result('claude-personal', 1, 'Invalid API key · Please run /login', '') is None
    assert cli.classify_result('claude-personal', 1, 'some output', 'Invalid API key') is None


def test_strong_auth_patterns_still_map_to_auth_when_stdout_empty():
    assert cli.classify_result('claude-personal', 1, '', 'Not logged in · Please run /login') == 'auth'
    assert cli.classify_result('claude-personal', 1, '', '{"type":"error","error":{"type":"authentication_error"}}') == 'auth'


def test_agy_third_party_quota_stays_rate_limit():
    assert cli.classify_result('antigravity-gemini', 3, '', QUOTA_STDERR) == 'rate_limit'
    assert cli.classify_result('antigravity-claude-oss', 3, '', QUOTA_STDERR) == 'rate_limit'


# --- M12／M14／M15：容器 argv 硬化與掛載白名單 ---

FORBIDDEN_PREFIXES = ('--privileged', '--cap-add', '--pid', '--network', '--net', '--ipc', '--uts',
                      '--userns', '--device', '--security-opt')


def test_every_container_argv_is_hardened_and_mounts_only_login_paths(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.rows()
    allowed_sources = {str(env.codex), str(env.token)} | {
        str(env.onboard / rel) for rel in cli.AGY_ONBOARD_REL}
    assert env.runs()
    for argv in env.runs():
        assert '--rm' in argv
        assert argv[argv.index('--user') + 1] == env.cfg.user
        assert not any(arg.startswith(FORBIDDEN_PREFIXES) for arg in argv)
        assert not any(arg == '/' or arg.startswith('/:') for arg in argv)
        for i, arg in enumerate(argv):
            if arg == '-v':
                assert argv[i + 1].split(':')[0] in allowed_sources


# --- M17：交接檔確實 chown 到 handoff 群組 ---

def test_write_handoff_chowns_to_handoff_group(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    rows = env.rows()
    calls = []
    real_chown = os.chown

    def record(path, uid, gid, *args, **kwargs):
        calls.append((path, uid, gid))
        return real_chown(path, uid, gid)

    monkeypatch.setattr(cli.os, 'chown', record)
    cli.write_handoff(env.cfg, rows)
    expected_gid = grp.getgrnam(env.cfg.handoff_group).gr_gid
    assert len(calls) == 1
    path, uid, gid = calls[0]
    assert os.path.dirname(path) == str(env.run_dir)
    assert uid == -1 and gid == expected_gid


def _handoff_run(tmp_path, monkeypatch, subscriptions):
    """跑一輪 checker：交接檔四管各一列（codex 額度、其餘 ok），回傳被提交的訂閱集合。"""
    env = Env(tmp_path, monkeypatch, _plan(codex={'rc': 1, 'stderr': 'usage limit reached'}, agy=OK, claude=OK))
    cli.write_handoff(env.cfg, env.rows())
    path = str(env.run_dir / 'cli.tsv')
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(runner, 'read_handoff', lambda: read_handoff(path, now=now, uid=os.getuid(), gid=os.getgid()))

    class Client:
        def __init__(self):
            self.committed = []

        def start(self, sub):
            return {'ok': True, 'start_seq': 1}

        def commit_result(self, sub, *args, **kwargs):
            self.committed.append(sub)
            return {'ok': True}

    config = tmp_path / 'checker.json'
    config.write_text(json.dumps({'subscriptions': subscriptions}))
    client = Client()
    assert runner.run_once(config_path=str(config), lock_path=str(tmp_path / 'lock'), client=client, env={}) == 0
    return set(client.committed)


CLI_SUBS = {'chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal'}


def test_handoff_rows_are_submitted_without_checker_json_entries(tmp_path, monkeypatch):
    # v0.11.7 上線踩到：checker.json 沒有 CLI 管項目時交接檔被安靜丟掉。交接檔本身就是啟用，沒項目＝提交。
    assert _handoff_run(tmp_path, monkeypatch, {'opencode-go': {'probe_enabled': False}}) == CLI_SUBS


def test_explicit_probe_enabled_false_is_a_per_subscription_off_switch(tmp_path, monkeypatch):
    committed = _handoff_run(tmp_path, monkeypatch, {'antigravity-gemini': {'probe_enabled': False}})
    assert 'antigravity-gemini' not in committed
    assert {'chatgpt-personal', 'claude-personal'} <= committed


def test_malformed_checker_json_entry_does_not_submit_that_subscription(tmp_path, monkeypatch):
    committed = _handoff_run(tmp_path, monkeypatch, {'claude-personal': 'on', 'chatgpt-personal': {'model': 'x'},
                                                     'antigravity-claude-oss': None})
    assert not ({'claude-personal', 'chatgpt-personal', 'antigravity-claude-oss'} & committed)  # 含 JSON null
    assert 'antigravity-gemini' in committed


# --- #507：LGW_PROBE_SKIP 只停單一管 ---

ALL_SUBS = ['chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal']


def _with_skip(cfg, value):
    return cli.Config(**{**cfg.__dict__, 'skip': cli.parse_skip(value)})


def _row_subs(rows):
    return [row.split('\t')[0] for row in rows]


def test_skip_value_is_comma_separated_and_trimmed():
    assert cli.parse_skip(None) == frozenset()
    assert cli.parse_skip('') == frozenset()
    assert cli.parse_skip(' , ,, ') == frozenset()
    assert cli.parse_skip(' chatgpt-personal , claude-personal ,') == frozenset(
        {'chatgpt-personal', 'claude-personal'})
    # 大小寫不同不算命中（精確比對，不做模糊）
    assert cli.parse_skip('ChatGPT-Personal') == frozenset({'ChatGPT-Personal'})


def test_skip_is_read_from_env_only(tmp_path, monkeypatch):
    cfg = cli.Config.from_env({'LGW_PROBE_SKIP': ' claude-personal , antigravity-gemini ',
                               'HOME': str(tmp_path)})
    assert cfg.skip == frozenset({'claude-personal', 'antigravity-gemini'})
    assert cli.Config.from_env({'HOME': str(tmp_path)}).skip == frozenset()
    assert cli.Config.from_env({'HOME': str(tmp_path), 'LGW_PROBE_SKIP': ''}).skip == frozenset()


def test_skipped_subscription_runs_no_container_and_writes_no_row(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.cfg = _with_skip(env.cfg, ' claude-personal , chatgpt-personal ')
    rows = env.rows()
    assert _row_subs(rows) == ['antigravity-gemini', 'antigravity-claude-oss']
    assert env.run_for('codex') == [] and env.run_for('claude') == []
    assert len(env.runs()) == 2
    err = capsys.readouterr().err
    assert 'lgw-probe-cli claude-personal skip disabled' in err
    assert 'lgw-probe-cli chatgpt-personal skip disabled' in err


def test_skip_unset_or_empty_keeps_current_behaviour(tmp_path, monkeypatch, capsys):
    for index, value in enumerate((None, '', '   ', ' , ')):
        (tmp_path / f'case{index}').mkdir()
        env = Env(tmp_path / f'case{index}', monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
        if value is not None:
            env.cfg = _with_skip(env.cfg, value)
        rows = env.rows()
        assert _row_subs(rows) == ALL_SUBS, value
        assert len(env.runs()) == 4, value
        assert 'skip disabled' not in capsys.readouterr().err, value


def test_unknown_skip_names_are_ignored_and_round_still_succeeds(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.cfg = _with_skip(env.cfg, ' nosuch-sub , CHATGPT-PERSONAL ')
    rows = env.rows()
    assert _row_subs(rows) == ALL_SUBS
    assert len(env.runs()) == 4
    err = capsys.readouterr().err
    assert 'nosuch-sub' not in err and 'CHATGPT-PERSONAL' not in err and 'skip disabled' not in err


def test_skip_log_prints_only_the_fixed_code(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.cfg = _with_skip(env.cfg, 'claude-personal, CANARY_SKIP_507')
    rows = env.rows()
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'CANARY_SKIP_507' not in captured.err
    assert 'lgw-probe-cli claude-personal skip disabled' in captured.err
    assert _row_subs(rows) == ['chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss']


def test_agy_pipes_are_skipped_individually(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.cfg = _with_skip(env.cfg, 'antigravity-gemini')
    rows = env.rows()
    assert _row_subs(rows) == ['chatgpt-personal', 'antigravity-claude-oss', 'claude-personal']
    agy_runs = env.run_for('agy')
    assert len(agy_runs) == 1
    argv = agy_runs[0]
    assert argv[argv.index('--model') + 1] == cli.AGY_MODEL['antigravity-claude-oss']


def test_skipped_agy_pipe_still_shares_the_one_flock(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    env.cfg = _with_skip(env.cfg, 'antigravity-gemini')
    held = os.open(env.run_dir / 'agy.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        rows = env.rows()
    finally:
        os.close(held)
    assert env.run_for('agy') == []
    assert 'antigravity-claude-oss' not in _row_subs(rows)
    err = capsys.readouterr().err
    assert 'lgw-probe-cli antigravity-gemini skip disabled' in err
    assert 'lgw-probe-cli antigravity-claude-oss skip lock_busy' in err


def test_main_applies_skip_env_to_handoff(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, _plan(codex=OK, agy=OK, claude=OK))
    envvars = {
        'LGW_PROBE_DOCKER': str(env.docker),
        'LGW_PROBE_IMAGE': 'fake-image',
        'LGW_PROBE_USER': f'{os.getuid()}:{os.getgid()}',
        'LGW_PROBE_CODEX_DIR': str(env.codex),
        'LGW_PROBE_AGY_TOKEN_FILE': str(env.token),
        'LGW_PROBE_AGY_ONBOARD_DIR': str(env.onboard),
        'LGW_PROBE_CLAUDE_ENV_FILE': str(env.claude_env),
        'LGW_PROBE_RUN_DIR': str(env.run_dir),
        'LGW_PROBE_HANDOFF_GROUP': env.cfg.handoff_group,
        'LGW_PROBE_SKIP': 'claude-personal',
    }
    assert cli.main([], env=envvars) == 0
    written = (env.run_dir / 'cli.tsv').read_text().splitlines()
    assert _row_subs(written) == ['chatgpt-personal', 'antigravity-gemini', 'antigravity-claude-oss']
    # 新環境變數不引入 CLI 參數：main 對 args 仍回 usage_error 2
    assert cli.main(['--skip', 'claude-personal'], env=envvars) == 2
