"""Validate the provider's CLI probe handoff before accepting any result."""
import datetime as dt
import grp
import os
import re
import stat
from .probe import CLI_IDS, Result

PATH = '/run/llmgateway-probe/cli.tsv'
_REASONS = {'ok', 'auth', 'network', 'timeout', 'parse', 'rate_limit', 'upstream_error', 'no_cred', 'bad_ref', 'unknown'}
_TIME = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z')
_USAGE = re.compile(r'(?:0|[1-9]\d*)(?:\.\d+)? ?(?:%|USD|tokens?)\Z')

def timestamp(value):
    if not _TIME.fullmatch(value): raise ValueError('time')
    return dt.datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)

def read_handoff(path=PATH, *, now=None, uid=None, gid=None):
    try:
        gid = grp.getgrnam('llmgw-checker').gr_gid if gid is None else gid
        parent, name = os.path.split(path)
        directory = os.open(parent or '.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            directory_info = os.fstat(directory)
            if uid is None:
                if directory_info.st_gid != gid or stat.S_IMODE(directory_info.st_mode) != 0o750:
                    return []
                uid = directory_info.st_uid
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o640 or info.st_size > 16384:
                return []
            with os.fdopen(fd, 'rb', closefd=False) as f: raw = f.read(16385)
        finally:
            os.close(fd)
        if len(raw) > 16384: return []
        decoded = raw.decode('utf-8')
        if '\r' in decoded or (decoded and not decoded.endswith('\n')): return []
        lines = decoded.splitlines()
        current = now or dt.datetime.now(dt.timezone.utc)
        rows, seen = [], set()
        for line in lines:
            fields = line.split('\t')
            if len(fields) != 6: return []
            sub, avail, usage, reason, cooldown, probed = fields
            if sub not in CLI_IDS or sub in seen or avail not in ('yes', 'no') or reason not in _REASONS or (avail == 'yes') != (reason == 'ok') or (usage != '-' and not _USAGE.fullmatch(usage)):
                return []
            seen.add(sub)
            if cooldown != '-': timestamp(cooldown)
            when = timestamp(probed)
            if -3600 <= (when - current).total_seconds() <= 60:
                rows.append(Result(sub, avail == 'yes', reason, None if cooldown == '-' else cooldown, probed))
        return rows
    except (OSError, KeyError, ValueError, UnicodeError, OverflowError):
        return []
