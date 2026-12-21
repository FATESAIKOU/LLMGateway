"""#505：lgw-probe-cli 在 skip unknown 時多印一行類別日誌；只印類別名，不印容器輸出原文。

沿用 tests/test_probe_cli_419.py 的假 docker harness；全部用假 token、假路徑，不碰真容器。
"""
import re

import pytest

try:
    from .test_probe_cli_419 import CANARY_TOKEN, OK, Env, _plan, cli
except ImportError:  # python3 -m pytest tests/test_probe_cli_unknown_class_505.py
    from test_probe_cli_419 import CANARY_TOKEN, OK, Env, _plan, cli

# 固定格式：只有管名、exit、布林與類別名，沒有其他欄位（夾帶原文就會 fullmatch 失敗）
CLASS_LINE_RE = re.compile(
    r'lgw-probe-cli (?P<sub>\S+) skip unknown exit=(?P<code>\d+) '
    r'stdout_empty=(?P<empty>true|false) class=(?P<cls>[a-z]+)')
CLASSES = {'refresh', 'reused', 'signin', 'expired', 'login', 'timeout', 'other'}
FAKE_SECRET = CANARY_TOKEN
FAKE_PATH = '/home/worker/.local/state/mlp/secret/auth.json'  # 假路徑，不是真的登入檔


def _config_env(env):
    cfg = env.cfg
    return {
        'LGW_PROBE_DOCKER': cfg.docker,
        'LGW_PROBE_IMAGE': cfg.image,
        'LGW_PROBE_USER': cfg.user,
        'LGW_PROBE_CODEX_DIR': cfg.codex_dir,
        'LGW_PROBE_AGY_TOKEN_FILE': cfg.agy_token,
        'LGW_PROBE_AGY_ONBOARD_DIR': cfg.agy_onboard_dir,
        'LGW_PROBE_CLAUDE_ENV_FILE': cfg.claude_env_file,
        'LGW_PROBE_RUN_DIR': cfg.run_dir,
        'LGW_PROBE_HANDOFF_GROUP': cfg.handoff_group,
    }


def _class_lines(stream):
    parsed = {}
    for line in stream.splitlines():
        match = CLASS_LINE_RE.fullmatch(line)
        if match:
            parsed[match['sub'] + '@' + match['code']] = (match['empty'], match['cls'])
    return parsed


@pytest.mark.parametrize('stdout, stderr, expected', [
    ('', 'Your refresh token could not be refreshed', 'refresh'),
    ('', 'refresh_token_reused: this token was already used', 'refresh'),  # refresh 先命中
    ('', 'please sign in again', 'signin'),
    ('', 'token EXPIRED at 2026-12-21', 'expired'),
    ('', 'Not logged in · Please run /login', 'login'),
    ('', 'dial tcp 10.0.0.1:443: i/o timeout', 'timeout'),
    ('refresh required', '', 'refresh'),  # stdout 也參與合併比對
    ('', 'something unexpected happened', 'other'),
    ('', 'docker: Error response from daemon: pull access denied', 'other'),
    ('', '', 'other'),
])
def test_unknown_class_uses_fixed_keywords_only(stdout, stderr, expected):
    assert cli.unknown_class(stdout, stderr) == expected
    assert cli.unknown_class(stdout, stderr) in CLASSES


def test_unknown_class_is_case_insensitive():
    assert cli.unknown_class('', 'SIGN IN REQUIRED') == 'signin'
    assert cli.unknown_class('', 'REUSED') == 'reused'
    assert cli.unknown_class('', 'Expired') == 'expired'


def test_skip_unknown_prints_class_line_without_container_text(tmp_path, monkeypatch, capsys):
    plan = _plan(
        codex={'rc': 1, 'stdout': '',
               'stderr': f'ERROR refresh token {FAKE_SECRET} rejected at {FAKE_PATH}'},
        agy={'rc': 2, 'stdout': 'prose from the CLI',
             'stderr': f'please sign in again ({FAKE_SECRET}) at {FAKE_PATH}'},
        claude={'rc': 1, 'stdout': '',
                'stderr': f'connection reset {FAKE_SECRET} while reading {FAKE_PATH}'},
    )
    env = Env(tmp_path, monkeypatch, plan)
    assert env.rows() == []
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if 'skip unknown' in line]
    assert len(lines) == 4  # 四管各一行：兩次 agy、codex、claude
    parsed = _class_lines(err)
    assert parsed == {
        'chatgpt-personal@1': ('true', 'refresh'),
        'antigravity-gemini@2': ('false', 'signin'),
        'antigravity-claude-oss@2': ('false', 'signin'),
        'claude-personal@1': ('true', 'other'),
    }
    # 拒絕條件：原文、假 token、假路徑一律不出現在日誌
    for leaked in (FAKE_SECRET, FAKE_PATH, 'prose from the CLI', 'connection reset',
                   'please sign in again'):
        assert leaked not in err


def test_docker_layer_unknown_also_prints_a_class_line(tmp_path, monkeypatch, capsys):
    plan = _plan(codex={'rc': 125, 'stdout': '',
                        'stderr': 'docker: Error response from daemon: pull access denied'},
                 agy=OK, claude=OK)
    env = Env(tmp_path, monkeypatch, plan)
    assert [row.split('\t')[0] for row in env.rows()] == [
        'antigravity-gemini', 'antigravity-claude-oss', 'claude-personal']
    parsed = _class_lines(capsys.readouterr().err)
    assert parsed == {'chatgpt-personal@125': ('true', 'other')}


def test_known_verdicts_print_their_old_lines_without_class(tmp_path, monkeypatch, capsys):
    plan = _plan(codex={'rc': 1, 'stderr': 'ERROR: usage limit reached for this account'},
                 agy=OK,
                 claude={'rc': 1, 'stderr': 'Invalid API key · Please run the setup'})
    env = Env(tmp_path, monkeypatch, plan)
    assert len(env.rows()) == 4
    lines = sorted(capsys.readouterr().err.splitlines())
    assert lines == sorted([
        'lgw-probe-cli chatgpt-personal no rate_limit',
        'lgw-probe-cli antigravity-gemini yes ok',
        'lgw-probe-cli antigravity-claude-oss yes ok',
        'lgw-probe-cli claude-personal no auth',
    ])


def test_container_start_failure_path_keeps_plain_skip_unknown(tmp_path, monkeypatch, capsys):
    # 既有的 failure 路徑（docker 不存在 → _run 回 'unknown'）不得加上類別欄位
    env = Env(tmp_path, monkeypatch)
    env.cfg = cli.Config(**{**env.cfg.__dict__, 'docker': str(tmp_path / 'absent-docker')})
    assert env.rows() == []
    lines = sorted(capsys.readouterr().err.splitlines())
    assert lines == sorted([
        'lgw-probe-cli chatgpt-personal skip unknown',
        'lgw-probe-cli antigravity-gemini skip unknown',
        'lgw-probe-cli antigravity-claude-oss skip unknown',
        'lgw-probe-cli claude-personal skip unknown',
    ])


def test_unknown_only_round_writes_no_handoff_file(tmp_path, monkeypatch, capsys):
    plan = _plan(codex={'rc': 1, 'stderr': 'something unexpected'},
                 agy={'rc': 1, 'stderr': 'unexpected'},
                 claude={'rc': 2, 'stdout': 'text', 'stderr': 'unexpected'})
    env = Env(tmp_path, monkeypatch, plan)
    assert cli.main([], env=_config_env(env)) == 0
    assert not (env.run_dir / 'cli.tsv').exists()
    assert not [p for p in env.run_dir.iterdir() if p.name.startswith('.cli.tsv.')]
    assert len([line for line in capsys.readouterr().err.splitlines()
                if 'skip unknown' in line]) == 4
