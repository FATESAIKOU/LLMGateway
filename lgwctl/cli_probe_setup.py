"""CLI 探測（#419 PR-B）的自動設定（#442）：upgrade 成功之後的一行升級步驟。

``llmgwctl upgrade`` 在既有流程（切 ``current``、restart、探針 200）成功之後呼叫
這裡：偵測 provider 使用者與登入路徑 → 寫 ``llmgateway-probe-cli.service`` 的
drop-in → ``daemon-reload`` ＋ ``systemd-analyze verify`` → 抽 key → 啟用 timer、
跑一輪 probe-cli 與 availability → 印**恰好一行**摘要。

界線（本人 12-07）：

- **只 stat／listdir 偵測，不讀任何登入檔內容**（codex 目錄與 agy token 只看
  擁有者）。摘要只有固定標籤與 ``source``／``available``，不含路徑、uid、token。
- 偵測不到、不唯一、缺 docker 或映像、或要寫進 drop-in 的值含空白／``%``／
  引號／反斜線／控制字元 → **整段跳過**（不回滾），印一行固定原因（不含值）。
- drop-in 已存在、timer 已 enabled → 冪等跳過（不重寫、不重複觸發）。
- 只有 drop-in 寫入、``daemon-reload``、``systemd-analyze verify``、timer
  enable 失敗才回滾整個 upgrade；``systemctl start`` 非零、逾時、
  ``probe-keys sync`` 失敗都不算失敗（摘要行尾標 ``failed``／``timeout``／
  ``probe-keys-failed``，不回滾）。

偵測、檔案操作、子行程與等待都走 :class:`Deps`，測試可整組換掉，不碰真機。
:func:`default_deps` 在正式路徑只用固定值，**不從環境變數讀**測試接縫
（#442 審查中-1）。
"""

from __future__ import annotations

import grp
import os
import pwd
import shutil
import stat
import time
from dataclasses import dataclass
from typing import Callable

from . import atomic, units
from .run import RunError
from . import run as runmod

SERVICE_NAME = "llmgateway-probe-cli.service"
TIMER_NAME = "llmgateway-probe-cli.timer"
DROPIN_DIR_NAME = SERVICE_NAME + ".d"
DROPIN_NAME = "host.conf"
IMAGE_NAME = "mlp-worker-default"
CHECKER_GROUP = "llmgw-checker"

#: probe-cli 是 oneshot：四個容器各 60 秒，加上啟動，5 分鐘足夠。
PROBE_WAIT_SECONDS = 300.0
#: availability 一輪只讀快照，3 分鐘足夠。
AVAILABILITY_WAIT_SECONDS = 180.0

#: 摘要的固定順序與標籤（來源：/v1/availability 的 id）。
SUMMARY_CHANNELS = (
    ("chatgpt-personal", "codex"),
    ("antigravity-gemini", "agy-gemini"),
    ("antigravity-claude-oss", "agy-claude-oss"),
    ("claude-personal", "claude"),
)
SUMMARY_PREFIX = "CLI 探測："
#: ``_start_and_wait`` 的結果；非 ok 的固定標示加在摘要行尾（不回滾）。
START_OK = "ok"
START_FAILED = "failed"
START_TIMEOUT = "timeout"
#: ``probe-keys sync`` 失敗的固定標示（claude 管沒有結果）。
PROBE_KEYS_FAILED_MARKER = "probe-keys-failed"
#: 固定的 drop-in 行（不含主機相依的值）；docs/deploy.md 的範例逐行相同。
DROPIN_KEYS = (
    "[Service]",
    "User=",
    "Group=",
    "SupplementaryGroups=",
    "Environment=LLMGW_PROBE_CLI_GROUP=",
    "Environment=LGW_PROBE_IMAGE=",
    "Environment=LGW_PROBE_USER=",
    "Environment=LGW_PROBE_CODEX_DIR=",
    "Environment=LGW_PROBE_AGY_TOKEN_FILE=",
    "Environment=LGW_PROBE_AGY_ONBOARD_DIR=",
    "Environment=LGW_PROBE_DOCKER=",
)


class Skip(Exception):
    """這場機器不適合自動設定；訊息是固定原因，不含路徑或值。"""


@dataclass
class Detection:
    """偵測結果：provider 使用者、群組、登入路徑與 docker。"""

    user: str
    uid: int
    gid: int
    group: str
    codex_dir: str
    agy_token_file: str
    agy_onboard_dir: str
    docker: str
    image: str = IMAGE_NAME


@dataclass
class Outcome:
    """這一階段有沒有跑、是不是需要回滾整個 upgrade。"""

    applicable: bool
    hard_failure: bool


@dataclass
class Deps:
    """所有外部接觸點（測試整組替換）。"""

    home_root: str = "/home"
    which: Callable = shutil.which
    stat: Callable = os.stat
    lstat: Callable = os.lstat
    realpath: Callable = os.path.realpath
    listdir: Callable = os.listdir
    getpwuid: Callable = pwd.getpwuid
    getgrgid: Callable = grp.getgrgid
    run: Callable = runmod.run
    sleep: Callable = time.sleep
    monotonic: Callable = time.monotonic
    analyze: str = "systemd-analyze"
    probe_wait: float = PROBE_WAIT_SECONDS
    availability_wait: float = AVAILABILITY_WAIT_SECONDS
    #: 讀 /v1/availability 的本機等價結果；回 API 的資料 dict 或 None。
    availability: Callable | None = None
    #: 跑 probe-keys sync；回 True／False。None 表示用預設實作。
    probe_keys: Callable | None = None


def default_deps(layout) -> Deps:
    """正式路徑的 deps：**固定值**（不從環境變數讀，測試只注入 :class:`Deps`）。"""
    return Deps(
        home_root="/home",
        analyze="systemd-analyze",
        probe_wait=PROBE_WAIT_SECONDS,
        availability_wait=AVAILABILITY_WAIT_SECONDS,
        availability=lambda: _read_availability(layout),
    )


#: drop-in 的值含這些字元就不寫：systemd 的 ``Environment=`` 以空白切分、
#: ``%`` 會被當成 specifier 展開、引號與反斜線會改變解析、換行與其他控制字元
#: 會注入額外的設定。
UNSAFE_VALUE_CHARS = frozenset("'\"\\%")


def unsafe_value(value) -> bool:
    """這個值能不能安全寫進 drop-in（單一、沒有空白／控制字元／引號類字元）。"""
    if not isinstance(value, str) or not value:
        return True
    for char in value:
        if char in UNSAFE_VALUE_CHARS or char.isspace():
            return True
        if ord(char) < 0x20 or ord(char) == 0x7F:
            return True
    return False


def check_detection(det: Detection) -> None:
    """要寫進 drop-in 的值（使用者、群組、映像名、各路徑）都要安全；不行就跳過。

    固定原因字串**不含那個值**（摘要與 log 都不留值）。
    """
    for value in (det.user, det.group, det.image, det.docker,
                  det.codex_dir, det.agy_token_file, det.agy_onboard_dir):
        if unsafe_value(value):
            raise Skip("偵測到的使用者、群組、映像名或路徑含不允許的字元")


# -- 偵測 -----------------------------------------------------------------


def _stat(deps: Deps, path: str):
    try:
        return deps.stat(path)
    except OSError:
        return None


def _lstat(deps: Deps, path: str):
    """``lstat`` 且拒絕 symlink（視為不存在）：候選 home 與登入路徑不跟隨連結。"""
    try:
        info = deps.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return None
    return info


def _lstat_below(deps: Deps, base: str, parts):
    """``base`` 之下的路徑逐段 ``lstat``：任一段（含中間目錄）是 symlink 或不存在
    都回 ``None``（R3-2）。

    只查最後一段會漏掉 ``.local``／``state``／``mlp`` 等中間目錄被換成 symlink
    的情形；寫進 drop-in 的是這條路徑，之後 symlink 被換掉，掛進容器的目錄也
    跟著變。
    """
    current = base
    info = None
    for part in parts:
        current = os.path.join(current, part)
        info = _lstat(deps, current)
        if info is None:
            return None
    return info


def _candidate_homes(deps: Deps) -> list:
    try:
        names = deps.listdir(deps.home_root)
    except OSError:
        raise Skip("掃不到 /home") from None
    homes = []
    for name in sorted(names):
        home = os.path.join(deps.home_root, name)
        info = _lstat(deps, home)
        if info is not None and stat.S_ISDIR(info.st_mode):
            homes.append(home)
    return homes


def detect_provider(deps: Deps) -> Detection:
    """找同時擁有 codex 目錄與 agy token 的唯一使用者；只看 stat，不讀內容。"""
    found: dict[int, list] = {}
    for home in _candidate_homes(deps):
        codex = os.path.join(home, ".local", "state", "mlp", "codex")
        token = os.path.join(home, ".local", "state", "mlp", "agy",
                             "antigravity-oauth-token")
        # R3-2：逐段 lstat，中間目錄（.local／state／mlp…）是 symlink 也算不存在。
        codex_info = _lstat_below(deps, home, (".local", "state", "mlp", "codex"))
        token_info = _lstat_below(
            deps, home,
            (".local", "state", "mlp", "agy", "antigravity-oauth-token"))
        if codex_info is None or token_info is None:
            continue
        if not stat.S_ISDIR(codex_info.st_mode) or not stat.S_ISREG(token_info.st_mode):
            continue
        if codex_info.st_uid != token_info.st_uid:
            continue
        found.setdefault(codex_info.st_uid, []).append((home, codex, token))
    if not found:
        raise Skip("找不到同時擁有 codex 與 agy token 的使用者")
    if len(found) != 1:
        raise Skip("候選使用者不唯一")
    uid, entries = next(iter(found.items()))
    # R2-5：同一 uid 有多個候選 home（例如兩筆目錄／綁定）也不算唯一。
    if len(entries) != 1:
        raise Skip("候選使用者不唯一")
    home, codex, token = entries[0]
    try:
        account = deps.getpwuid(uid)
        group = deps.getgrgid(account.pw_gid)
    except KeyError:
        raise Skip("使用者或群組查不到") from None

    # R2-6／R3-3：which 的結果解析 symlink 後，**執行與寫入都用 realpath**；realpath
    # 必須是 root 擁有、非 group／other 可寫，父目錄也要 root 擁有且不可被
    # group／other 寫入（檢查與執行才指同一個物件）。
    docker = deps.which("docker") or "/usr/bin/docker"
    try:
        docker_real = deps.realpath(docker)
    except OSError:
        docker_real = docker
    docker_info = _stat(deps, docker_real)
    if docker_info is None or not stat.S_ISREG(docker_info.st_mode) \
            or not (docker_info.st_mode & 0o111):
        raise Skip("找不到 docker")
    if docker_info.st_uid != 0 or docker_info.st_mode & 0o022:
        raise Skip("docker 路徑不是 root 擁有或可被改寫")
    docker_parent = _stat(deps, os.path.dirname(docker_real))
    if docker_parent is None or not stat.S_ISDIR(docker_parent.st_mode):
        raise Skip("找不到 docker")
    # 只看 mode 不夠：非 root 擁有的目錄，擁有者仍可 chmod 成可寫再換掉 docker。
    if docker_parent.st_uid != 0:
        raise Skip("docker 所在目錄不是 root 擁有")
    if docker_parent.st_mode & 0o022:
        raise Skip("docker 所在目錄可被 group／other 改寫")
    try:
        inspect = deps.run([docker_real, "image", "inspect", IMAGE_NAME],
                           env=None, timeout=30)
    except RunError as exc:
        raise Skip("查不到 docker 映像" if exc.kind != "missing" else "找不到 docker") from None
    except OSError:
        raise Skip("查不到 docker 映像") from None
    if inspect.returncode != 0:
        raise Skip(f"找不到映像 {IMAGE_NAME}")

    return Detection(
        user=account.pw_name,
        uid=uid,
        gid=account.pw_gid,
        group=group.gr_name,
        codex_dir=codex,
        agy_token_file=token,
        agy_onboard_dir=os.path.join(home, ".local", "state", "mlp", "agy-onboard"),
        docker=docker_real,
    )


# -- drop-in ---------------------------------------------------------------


def dropin_path(layout) -> str:
    return os.path.join(layout.unit_dir, DROPIN_DIR_NAME, DROPIN_NAME)


def dropin_text(det: Detection) -> str:
    """產生 drop-in；行的順序與 docs/deploy.md 的範例一致。"""
    return (
        "[Service]\n"
        f"User={det.user}\n"
        f"Group={CHECKER_GROUP}\n"
        f"SupplementaryGroups=docker {det.group}\n"
        f"Environment=LLMGW_PROBE_CLI_GROUP={det.group}\n"
        f"Environment=LGW_PROBE_IMAGE={det.image}\n"
        f"Environment=LGW_PROBE_USER={det.uid}:{det.gid}\n"
        f"Environment=LGW_PROBE_CODEX_DIR={det.codex_dir}\n"
        f"Environment=LGW_PROBE_AGY_TOKEN_FILE={det.agy_token_file}\n"
        f"Environment=LGW_PROBE_AGY_ONBOARD_DIR={det.agy_onboard_dir}\n"
        f"Environment=LGW_PROBE_DOCKER={det.docker}\n"
    )


def write_dropin(layout, det: Detection, *, created_dir: bool = False) -> None:
    """原子寫 drop-in（root:root 0644）；呼叫方負責「已存在不動」。

    R2-7：只有本次新建的 ``.d`` 目錄才 chmod；先前就存在的目錄不改變權限。
    """
    path = dropin_path(layout)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    if created_dir:
        try:
            os.chmod(directory, 0o755)
        except OSError:
            pass
    owner = (0, 0) if (layout.euid == 0 and not layout.prefix) else None
    atomic.write_text(path, dropin_text(det), 0o644, owner=owner)


# -- 摘要 -----------------------------------------------------------------


def summary_line(items) -> str:
    """``CLI 探測：codex=<source>/<available> …``；沒結果的管印 ``-``。"""
    by_id = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                by_id[item["id"]] = item
    parts = []
    for sub, label in SUMMARY_CHANNELS:
        item = by_id.get(sub)
        text = "-"
        if item is not None:
            source = item.get("source")
            available = item.get("available")
            if source in ("probe", "cooldown", "manual") and isinstance(available, bool):
                text = f"{source}/{'true' if available else 'false'}"
        parts.append(f"{label}={text}")
    return SUMMARY_PREFIX + " ".join(parts)


def _availability_items(deps: Deps):
    if deps.availability is None:
        return []
    try:
        data = deps.availability()
    except Exception:  # 讀不到只是摘要沒有結果，不是硬失敗
        return []
    if not isinstance(data, dict):
        return []
    items = data.get("items")
    return items if isinstance(items, list) else []


def _read_availability(layout):
    """用與 ``llmgwctl availability`` 相同的管理 principal 讀本機投影。"""
    from lgw.client import Client
    from . import usage

    signer = usage._signer(layout, lambda _text: None)
    client = Client(f"http://127.0.0.1:{layout.api_port()}", signer=signer)
    result = client.availability()
    return result.data if result.ok else None


# -- 等待與子行程 -----------------------------------------------------------


def _version_has_probe(tag_dir: str) -> bool:
    return (os.path.isfile(units.unit_source(tag_dir, SERVICE_NAME))
            and os.path.isfile(units.unit_source(tag_dir, TIMER_NAME)))


def _verify(layout, deps: Deps) -> bool:
    argv = [deps.analyze, layout.unit_file(SERVICE_NAME)]
    try:
        proc = deps.run(argv, env=layout.child_env(), timeout=60)
    except RunError:
        return False
    except OSError:
        return False
    return proc.returncode == 0


def _run_probe_keys(layout, group: str, deps: Deps) -> bool:
    if deps.probe_keys is not None:
        try:
            return bool(deps.probe_keys(layout, group))
        except Exception:
            return False
    wrapper = os.path.join(layout.bin_dir, "llmgwctl")
    if os.path.isfile(wrapper):
        argv = [wrapper, "probe-keys", "sync"]
    else:
        argv = [layout.python3, "-m", "lgwctl", "probe-keys", "sync"]
    try:
        proc = deps.run(argv, env=layout.child_env(LLMGW_PROBE_CLI_GROUP=group),
                        timeout=60, cwd=layout.current_link)
    except RunError:
        return False
    except OSError:
        return False
    return proc.returncode == 0


def _start_and_wait(layout, unit: str, seconds: float, deps: Deps) -> str:
    """``systemctl start`` 再等 unit 結束；回 :data:`START_OK`／``START_FAILED``／``START_TIMEOUT``。

    oneshot 的 ``systemctl start`` 本身會等到結束；這裡仍自己計時，並在
    ``start`` 回 0 之後輪詢 ``is-active``，避免測試的假 systemctl 立刻返回。
    ``start`` 非零（unit 起不來、ExecStart 失敗）是 ``failed``，不是逾時。
    """
    timeout = max(float(seconds), 0.001)
    deadline = deps.monotonic() + timeout
    try:
        proc = deps.run([layout.systemctl, "start", unit],
                        env=layout.child_env(), timeout=timeout)
    except RunError as exc:
        # R2-2：run 自己的逾時才是 timeout；其他跑不起來仍算 failed。
        if exc.kind == "timeout":
            return START_TIMEOUT
        return START_FAILED
    except OSError:
        return START_FAILED
    if proc.returncode != 0:
        return START_FAILED
    while units.is_active(layout, unit):
        remaining = deadline - deps.monotonic()
        if remaining <= 0:
            return START_TIMEOUT
        deps.sleep(min(1.0, remaining))
    return START_OK


def _cleanup(layout, created_dropin: bool, created_dir: bool = False) -> None:
    """硬失敗時還原：先停 timer，再移除本次新建的 drop-in／空目錄，最後 reload。

    寫 drop-in 之前就失敗時 ``created_dropin=False``，但本次新建的 ``.d``
    目錄仍要清掉（``created_dir=True``）；先前就存在的目錄不動。
    """
    units.disable_now(layout, TIMER_NAME)
    path = dropin_path(layout)
    if created_dropin:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass
    if created_dropin or created_dir:
        try:
            os.rmdir(os.path.dirname(path))
        except OSError:
            pass
    units.daemon_reload(layout)


# -- 入口 -----------------------------------------------------------------


def run(layout, tag_dir: str, report, *, deps: Deps | None = None) -> Outcome:
    """跑一次 CLI 探測自動設定；回 :class:`Outcome`（upgrade 依此決定回滾）。"""
    if not _version_has_probe(tag_dir):
        return Outcome(applicable=False, hard_failure=False)
    deps = deps or default_deps(layout)

    try:
        det = detect_provider(deps)
        check_detection(det)
    except Skip as exc:
        report.todo("cli-probe", f"{SUMMARY_PREFIX}未自動設定（{exc}）")
        return Outcome(applicable=True, hard_failure=False)

    path = dropin_path(layout)
    dropin_exists = os.path.lexists(path)
    timer_enabled = units.enabled_state(layout, TIMER_NAME) == "enabled"
    timer_running = timer_enabled and units.is_active(layout, TIMER_NAME)
    if dropin_exists and timer_running:
        report.ok("cli-probe", f"{SUMMARY_PREFIX}已設定（不重複觸發）")
        return Outcome(applicable=True, hard_failure=False)

    created_dropin = False
    created_dir = False
    if not dropin_exists:
        created_dir = not os.path.isdir(os.path.dirname(path))
        try:
            write_dropin(layout, det, created_dir=created_dir)
        except OSError as exc:
            report.fail("cli-probe",
                        f"{SUMMARY_PREFIX}寫 drop-in 失敗（{type(exc).__name__}）")
            # 中-3：檔案可能沒建成，但本次新建的 .d 空目錄要清掉；timer 若先前
            # 已 enabled 也要停（規格第 5 點），再走既有整段回滾。
            _cleanup(layout, False, created_dir)
            return Outcome(applicable=True, hard_failure=True)
        created_dropin = True

    if not units.daemon_reload(layout):
        report.fail("cli-probe", f"{SUMMARY_PREFIX}daemon-reload 失敗")
        _cleanup(layout, created_dropin, created_dir)
        return Outcome(applicable=True, hard_failure=True)
    if not _verify(layout, deps):
        report.fail("cli-probe", f"{SUMMARY_PREFIX}系統單位驗證失敗")
        _cleanup(layout, created_dropin, created_dir)
        return Outcome(applicable=True, hard_failure=True)

    # 抽 key 只影響 probe-cli 的 claude 管；失敗不算硬失敗，摘要行尾留固定標示。
    probe_keys_ok = _run_probe_keys(layout, det.group, deps)

    if not timer_running:
        if not units.enable_now(layout, TIMER_NAME):
            report.fail("cli-probe", f"{SUMMARY_PREFIX}啟用 timer 失敗")
            _cleanup(layout, created_dropin, created_dir)
            return Outcome(applicable=True, hard_failure=True)

    probe_state = _start_and_wait(layout, SERVICE_NAME, deps.probe_wait, deps)
    availability_state = _start_and_wait(layout, "llmgateway-availability.service",
                                         deps.availability_wait, deps)

    markers = []
    if not probe_keys_ok:
        markers.append(PROBE_KEYS_FAILED_MARKER)
    if START_FAILED in (probe_state, availability_state):
        markers.append(START_FAILED)
    if START_TIMEOUT in (probe_state, availability_state):
        markers.append(START_TIMEOUT)
    line = summary_line(_availability_items(deps))
    if markers:
        line += " " + " ".join(markers)
    report.ok("cli-probe", line)
    return Outcome(applicable=True, hard_failure=False)
