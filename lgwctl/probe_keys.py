"""Root-only deterministic extraction of the probe credentials."""
from __future__ import annotations

import grp
import os
import re
import stat
import sys
import tempfile

from lgwd.keys import KeyFileError, _parse
from .layout import Layout

API_KEYS = (("OLLAMA_API_KEY", "OLLAMA_API_KEY"),
            ("OPENCODE_ZEN_API_KEY", "OPENCODE_ZEN_API_KEY"))
CLI_KEYS = (("CLAUDE_PERSONAL_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"),)
SAFE = re.compile(r"[A-Za-z0-9._~+/=:-]+\Z", re.ASCII)


def _owner_ok(info):
    return info.st_uid == 0


def _write(path, content, gid, managed):
    """Replace atomically; do not touch an already identical secure file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        old = None
    else:
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OSError("not regular")
            old = f.read()
        # Existing non-managed lines will be replaced; warn without disclosing them.
        if any(line and not any(line.startswith((name + "=").encode()) for name in managed)
               for line in old.splitlines()):
            print("PROBE_KEYS_EXTRA_LINES", file=sys.stderr)
        if old == content and _owner_ok(info) and info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o640:
            return False
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".probe-keys-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchown(f.fileno(), 0, gid)
            os.fchmod(f.fileno(), 0o640)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def run(*, env=None):
    if os.geteuid() != 0:
        print("PROBE_KEYS_ROOT_REQUIRED", file=sys.stderr)
        return 2
    layout = Layout.from_env(env)
    try:
        with open(layout.keys_env, encoding="utf-8") as f:
            values = _parse(f.read())
    except (OSError, UnicodeError, KeyFileError):
        print("PROBE_KEYS_SOURCE_ERROR", file=sys.stderr)
        return 1
    environment = os.environ if env is None else env
    group = environment.get("LLMGW_PROBE_CLI_GROUP")
    try:
        api_gid = grp.getgrnam("llmgw-checker").gr_gid
        cli_gid = grp.getgrnam(group).gr_gid if group else None
    except KeyError:
        print("PROBE_KEYS_GROUP_ERROR", file=sys.stderr)
        return 1
    if not group:
        print("PROBE_KEYS_CLI_GROUP_MISSING", file=sys.stderr)
    for filename, pairs, gid in (("checker-keys.env", API_KEYS, api_gid),
                                 ("probe-cli-keys.env", CLI_KEYS, cli_gid)):
        if gid is None:
            continue
        lines, states = [], {}
        for source, target in pairs:
            value = values.get(source, "")
            if not value:
                states[source] = "缺"
            elif not SAFE.fullmatch(value):
                states[source] = "拒絕"
            else:
                lines.append(f"{target}={value}\n")
        try:
            changed = _write(os.path.join(layout.etc_dir, filename), "".join(lines).encode(),
                             gid, [target for _, target in pairs])
        except (OSError, ValueError):
            print("PROBE_KEYS_WRITE_ERROR", file=sys.stderr)
            return 1
        for source, _ in pairs:
            print(f"{source} {states.get(source, '已更新' if changed else '未變')}")
    return 0
