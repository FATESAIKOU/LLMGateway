"""role-sync 同步角色名冊（#417 PR 2；design C-4、C-5、C-16）。

假 gh 依 argv 分流：含 ``role-roster.json`` 的呼叫走 ``ROSTER_CMD``，其餘走
``ROTATION_CMD``；兩者都是 shell 片段，用 ``eval`` 執行、長時間的片段以 ``exec``
取代假 gh 行程，免得孤兒行程握住 pipe。只用合成資料與暫存目錄。
"""

import base64
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from lgwd.rolesync import RoleSyncTimer
from lgwd.rolesync_limits import FETCH_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
ROLE_SYNC = str(ROOT / "ops-scripts/role-sync")
RAW = (ROOT / "policy/role-rotation.default.json").read_bytes()
ROSTER = json.dumps({"schema": 1, "roles": [
    {"name": "PM", "single": True, "default_harness": "atelier:worker-team-pm@v11", "harness_required": True},
    {"name": "impl", "single": False, "default_harness": None, "harness_required": False},
]}).encode()
OLD_ROSTER = b'{"schema":1,"roles":[{"name":"OLD","single":false,"default_harness":null,"harness_required":false}]}'

FIXED_MISSING = "role-sync: roster missing in keys repo; previous roster kept\n"
FIXED_FAILED = "role-sync: roster not updated; previous roster kept\n"


def _resp(raw, sha="testsha"):
    return json.dumps({"content": base64.b64encode(raw).decode(), "sha": sha})


def _cat(tmp_path, name, data):
    f = tmp_path / name
    f.write_bytes(data if isinstance(data, bytes) else data.encode())
    return "cat '%s'" % f


def _gh(tmp_path):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\ncase "$*" in\n  *role-roster.json*) CMD="$ROSTER_CMD" ;;\n  *) CMD="$ROTATION_CMD" ;;\nesac\neval "$CMD"\n')
    gh.chmod(0o755)
    return str(gh)


def _env(tmp_path, rotation, roster):
    return dict(os.environ, LLMGW_PREFIX=str(tmp_path), LGWSYNC_GH=_gh(tmp_path),
                ROTATION_CMD=rotation, ROSTER_CMD=roster)


def _var(tmp_path):
    d = tmp_path / "var/lib/llmgateway"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run(env):
    return subprocess.run([ROLE_SYNC], env=env, capture_output=True, text=True, timeout=30)


def _status(d):
    return json.loads((d / ".rolesync.status").read_text())


def _wait_for(path, limit=15):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline and not path.exists():
        time.sleep(0.02)
    assert path.exists(), "role-sync never reached the stage under test"


def test_bad_roster_keeps_old_roster_and_rotation_still_updates(tmp_path):  # C-4 兩方向隔離
    d = _var(tmp_path)
    (d / "role-roster.json").write_bytes(OLD_ROSTER)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)),
               _cat(tmp_path, "ros.json", _resp(b'{"schema":2,"roles":[]}')))
    p = _run(env)
    assert p.returncode == 0
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert (d / "role-roster.json").read_bytes() == OLD_ROSTER
    assert p.stderr == FIXED_FAILED
    s = _status(d)
    assert s["ok"] is True and s["reason"] == "ok" and s["ever_ok"] is True


def test_bad_rotation_still_installs_roster_and_keeps_rotation_status(tmp_path):  # C-4 兩方向隔離
    d = _var(tmp_path)
    (d / "role-rotation.json").write_bytes(RAW)
    (d / ".rolesync.sha").write_text("old\n")
    env = _env(tmp_path, "echo auth >&2; exit 1", _cat(tmp_path, "ros.json", _resp(ROSTER)))
    p = _run(env)
    assert p.returncode == 1
    assert (d / "role-roster.json").read_bytes() == ROSTER
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert (d / ".rolesync.sha").read_text() == "old\n"
    s = _status(d)
    assert s["reason"] == "gh_auth" and s["ok"] is False and s["ever_ok"] is False
    assert p.stderr == ""


def test_initial_missing_roster_is_not_a_failure(tmp_path):  # C-4 初次缺檔
    d = _var(tmp_path)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), 'echo "gh: Not Found (HTTP 404)" >&2; exit 1')
    p = _run(env)
    assert p.returncode == 0
    assert not (d / "role-roster.json").exists()
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert p.stderr == FIXED_MISSING
    assert _status(d)["ok"] is True


def test_missing_roster_keeps_existing_roster(tmp_path):  # C-4 keys 缺檔不刪舊檔
    d = _var(tmp_path)
    (d / "role-roster.json").write_bytes(OLD_ROSTER)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), 'echo "gh: Not Found (HTTP 404)" >&2; exit 1')
    p = _run(env)
    assert p.returncode == 0
    assert (d / "role-roster.json").read_bytes() == OLD_ROSTER
    assert p.stderr == FIXED_MISSING


BAD_ROSTERS = {
    "not_json": b"{",
    "utf8_bom": b"\xef\xbb\xbf" + ROSTER,
    "utf16_bom": ROSTER.decode().encode("utf-16"),
    "duplicate_key": b'{"schema":1,"schema":1,"roles":[]}',
    "invalid_utf8": b'{"schema":1,"roles":[{"name":"\xff"}]}',
    "oversize": b" " * 1048576 + ROSTER,
}


@pytest.mark.parametrize("raw", list(BAD_ROSTERS.values()), ids=list(BAD_ROSTERS))
def test_invalid_roster_keeps_old_roster_and_leaves_no_temp_file(tmp_path, raw):  # C-1、C-4
    d = _var(tmp_path)
    (d / "role-roster.json").write_bytes(OLD_ROSTER)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), _cat(tmp_path, "ros.json", _resp(raw)))
    p = _run(env)
    assert p.returncode == 0
    assert (d / "role-roster.json").read_bytes() == OLD_ROSTER
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert p.stderr == FIXED_FAILED
    assert not [n for n in os.listdir(d) if n.startswith(".rolesync-")]


def test_sigterm_during_roster_stage_keeps_status_and_files(tmp_path):  # C-5 直接 SIGTERM
    d = _var(tmp_path)
    (d / "role-roster.json").write_bytes(OLD_ROSTER)
    started = tmp_path / "started"
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), "touch '%s'; exec sleep 30" % started)
    proc = subprocess.Popen([ROLE_SYNC], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        _wait_for(started)
        before = (d / ".rolesync.status").read_bytes()
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 0
    assert (d / ".rolesync.status").read_bytes() == before
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert (d / "role-roster.json").read_bytes() == OLD_ROSTER
    assert err == FIXED_FAILED


def test_sigterm_during_rotation_stage_writes_no_status_and_skips_roster(tmp_path):  # C-5 輪換階段中斷
    d = _var(tmp_path)
    started = tmp_path / "started"
    env = _env(tmp_path, "touch '%s'; exec sleep 30" % started, _cat(tmp_path, "ros.json", _resp(ROSTER)))
    proc = subprocess.Popen([ROLE_SYNC], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        _wait_for(started)
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 1
    assert not (d / ".rolesync.status").exists()
    assert not (d / "role-rotation.json").exists()
    assert not (d / "role-roster.json").exists()
    assert err == ""


def test_timer_timeout_in_roster_stage_keeps_rotation_status(tmp_path):  # C-5 timer 逾時
    d = _var(tmp_path)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), "exec sleep 30")
    timer = RoleSyncTimer(ROLE_SYNC, timeout=4, env=env)
    started = time.monotonic()
    assert not timer.run_once()
    assert time.monotonic() - started >= 4
    s = _status(d)
    assert s["reason"] == "ok" and s["ok"] is True and s["ever_ok"] is True
    assert (d / "role-rotation.json").read_bytes() == RAW


def test_status_write_failure_still_tries_roster_and_exits_1(tmp_path):  # C-5 status 寫失敗
    d = _var(tmp_path)
    (d / ".rolesync.status").mkdir()
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), _cat(tmp_path, "ros.json", _resp(ROSTER)))
    p = _run(env)
    assert p.returncode == 1
    assert (d / "role-roster.json").read_bytes() == ROSTER
    assert (d / "role-rotation.json").read_bytes() == RAW
    assert (d / ".rolesync.sha").read_text() == "testsha\n"
    assert p.stderr == "role-sync: status write failed\n"


def test_identical_roster_is_reinstalled(tmp_path):  # C-4 相同內容仍安裝
    d = _var(tmp_path)
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), _cat(tmp_path, "ros.json", _resp(ROSTER)))
    assert _run(env).returncode == 0
    os.utime(d / "role-roster.json", (1000000, 1000000))
    assert _run(env).returncode == 0
    assert (d / "role-roster.json").read_bytes() == ROSTER
    assert (d / "role-roster.json").stat().st_mtime > 1000000
    assert (d / "role-roster.json").stat().st_mode & 0o777 == 0o644


CANARY = "CANARY-7f3a"


def test_warning_and_stderr_never_contain_gh_output(tmp_path):  # C-16：gh 的 stderr 兩段都不外洩
    d = _var(tmp_path)
    env = _env(tmp_path, "echo %s >&2; exit 1" % CANARY, "echo %s >&2; exit 1" % CANARY)
    p = _run(env)
    assert p.returncode == 1
    assert CANARY not in p.stderr and CANARY not in p.stdout
    assert p.stderr == FIXED_FAILED
    assert not (d / "role-roster.json").exists()


def test_warning_does_not_echo_invalid_roster_content(tmp_path):  # C-16
    _var(tmp_path)
    bad =('{"schema":1,"roles":[{"name":"%s bad"}]}' % CANARY).encode()
    env = _env(tmp_path, _cat(tmp_path, "rot.json", _resp(RAW)), _cat(tmp_path, "ros.json", _resp(bad)))
    p = _run(env)
    assert p.returncode == 0
    assert CANARY not in p.stderr and CANARY not in p.stdout
    assert p.stderr == FIXED_FAILED


def test_timer_inherits_stderr_so_fixed_warning_reaches_journal(tmp_path, capfd):  # C-5 觀測
    script = tmp_path / "warn"
    script.write_text('#!/bin/sh\necho "role-sync: roster not updated; previous roster kept" >&2\necho dropped\n')
    script.chmod(0o755)
    env = dict(os.environ, LLMGW_PREFIX=str(tmp_path))
    assert RoleSyncTimer(str(script), env=env).run_once()
    out, err = capfd.readouterr()
    assert "roster not updated" in err
    assert "dropped" not in out and "dropped" not in err


def test_timeouts_derive_from_one_fetch_constant():  # C-5 常數導出
    from lgwd import rolesync
    assert FETCH_TIMEOUT == 60
    assert rolesync.DEFAULT_TIMEOUT == 2 * FETCH_TIMEOUT + 30
    assert RoleSyncTimer(ROLE_SYNC).timeout == 150
    text = (ROOT / "ops-scripts/role-sync").read_text()
    assert text.count("timeout=FETCH_TIMEOUT") == 2
    assert "timeout=60" not in text
