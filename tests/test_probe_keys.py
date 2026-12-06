import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lgwctl import cli, probe_keys


@pytest.fixture
def setup(tmp_path, monkeypatch):
    etc = tmp_path / 'etc' / 'llmgateway'
    state = tmp_path / 'var' / 'lib' / 'llmgateway'
    etc.mkdir(parents=True)
    state.mkdir(parents=True)
    source = state / 'keys.env'
    source.write_text('OLLAMA_API_KEY=VALUE_CANARY\nOPENCODE_ZEN_API_KEY=zen-value\nCLAUDE_PERSONAL_OAUTH_TOKEN=cli-value\nOPENROUTER_API_KEY=OTHER_CANARY\n')
    monkeypatch.setattr(probe_keys.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(probe_keys.grp, 'getgrnam', lambda name: SimpleNamespace(gr_gid=os.getgid()))
    monkeypatch.setattr(probe_keys, '_owner_ok', lambda info: info.st_uid == os.getuid())
    monkeypatch.setattr(probe_keys.os, 'fchown', lambda fd, uid, gid: None)
    return source, etc, {'LLMGW_PREFIX': str(tmp_path), 'LLMGW_PROBE_CLI_GROUP': 'provider'}


def test_extraction_no_leaks_rotation_and_unchanged(setup, capsys):
    source, etc, env = setup
    assert cli.main(['probe-keys', 'sync'], env=env) == 0
    api = etc / 'checker-keys.env'
    cli_file = etc / 'probe-cli-keys.env'
    assert api.read_text() == 'OLLAMA_API_KEY=VALUE_CANARY\nOPENCODE_ZEN_API_KEY=zen-value\n'
    assert cli_file.read_text() == 'CLAUDE_CODE_OAUTH_TOKEN=cli-value\n'
    assert all('OTHER_CANARY' not in p.read_text() for p in (api, cli_file))
    assert api.stat().st_mode & 0o777 == 0o640
    output = capsys.readouterr()
    assert all(v not in output.out + output.err for v in ('VALUE_CANARY', 'OTHER_CANARY', 'zen-value', 'cli-value'))
    old = (api.stat().st_ino, api.stat().st_mtime_ns)
    assert probe_keys.run(env=env) == 0
    assert old == (api.stat().st_ino, api.stat().st_mtime_ns)
    assert '未變' in capsys.readouterr().out
    source.write_text('OLLAMA_API_KEY=rotated\n')
    assert probe_keys.run(env=env) == 0
    assert api.read_text() == 'OLLAMA_API_KEY=rotated\n'
    assert cli_file.read_text() == ''
    assert api.stat().st_ino != old[0]


def test_non_root_never_reads(monkeypatch, capsys):
    monkeypatch.setattr(probe_keys.os, 'geteuid', lambda: 123)
    with patch('builtins.open', side_effect=AssertionError('read')):
        assert cli.main(['probe-keys', 'sync'], env={}) == 2
    assert capsys.readouterr().err == 'PROBE_KEYS_ROOT_REQUIRED\n'


def test_bad_source_does_not_touch_outputs(setup, capsys):
    source, etc, env = setup
    assert probe_keys.run(env=env) == 0
    paths = [etc / 'checker-keys.env', etc / 'probe-cli-keys.env']
    before = [(p.read_bytes(), p.stat().st_ino) for p in paths]
    for bad in ('bad line\n', 'OLLAMA_API_KEY=x\nOLLAMA_API_KEY=y\n'):
        source.write_text(bad)
        assert probe_keys.run(env=env) == 1
        assert [(p.read_bytes(), p.stat().st_ino) for p in paths] == before
    source.unlink()
    assert probe_keys.run(env=env) == 1
    assert [(p.read_bytes(), p.stat().st_ino) for p in paths] == before
    assert 'PROBE_KEYS_SOURCE_ERROR' in capsys.readouterr().err


def test_invalid_chars_missing_group_and_extra_warning(setup, capsys):
    source, etc, env = setup
    source.write_text('OLLAMA_API_KEY=bad value\nOPENCODE_ZEN_API_KEY=good\n')
    (etc / 'checker-keys.env').write_text('EXTRA=EXTRA_CANARY\n')
    env.pop('LLMGW_PROBE_CLI_GROUP')
    assert probe_keys.run(env=env) == 0
    assert (etc / 'checker-keys.env').read_text() == 'OPENCODE_ZEN_API_KEY=good\n'
    assert not (etc / 'probe-cli-keys.env').exists()
    out = capsys.readouterr()
    assert '拒絕' in out.out and 'PROBE_KEYS_CLI_GROUP_MISSING' in out.err
    assert 'PROBE_KEYS_EXTRA_LINES' in out.err and 'EXTRA_CANARY' not in out.err


def test_mode_drift_and_interrupted_write(setup, monkeypatch):
    source, etc, env = setup
    assert probe_keys.run(env=env) == 0
    api = etc / 'checker-keys.env'
    os.chmod(api, 0o600)
    assert probe_keys.run(env=env) == 0
    assert api.stat().st_mode & 0o777 == 0o640
    before = api.read_bytes()
    source.write_text('OLLAMA_API_KEY=new\n')
    monkeypatch.setattr(probe_keys.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('failure')))
    assert probe_keys.run(env=env) == 1
    assert api.read_bytes() == before
    assert not list(etc.glob('.probe-keys-*'))


def test_concurrent_sync_and_owner_drift(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    source, etc, env = setup
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: probe_keys.run(env=env), range(2))) == [0, 0]
    api = etc / 'checker-keys.env'
    assert api.read_text() == 'OLLAMA_API_KEY=VALUE_CANARY\nOPENCODE_ZEN_API_KEY=zen-value\n'
    old = api.stat().st_ino
    monkeypatch.setattr(probe_keys, '_owner_ok', lambda info: False)
    calls = []
    monkeypatch.setattr(probe_keys.os, 'fchown', lambda fd, uid, gid: calls.append((uid, gid)))
    assert probe_keys.run(env=env) == 0
    assert api.stat().st_ino != old
    assert calls == [(0, os.getgid()), (0, os.getgid())]


def test_parser_rejects_extra_arguments():
    with pytest.raises(SystemExit) as error:
        cli.main(['probe-keys', 'sync', 'unexpected'], env={})
    assert error.value.code == 2
