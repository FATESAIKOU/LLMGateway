"""systemd unit 檔的安裝，與 systemctl 的薄包裝（專案裡唯一碰 systemctl 的地方）。

unit 一律從當版目錄的 ``deploy/units/`` 裝到 ``<prefix>/etc/systemd/system/``，
檔案內容不經過這裡改寫（版本自己的 unit 就是版本的一部分）。install 與
**upgrade 都會裝 unit**（unit 是版本的一部分，中-2）；upgrade 換之前先
``snapshot_units``，任何一步失敗就把 unit 與 current／previous 一起還原。
"""

from __future__ import annotations

import os
import pwd
import re

from . import atomic
from .layout import (AVAILABILITY_UNIT_NAMES, CHECK_UNIT_NAMES, ENV_RUNUSER, SERVICE_NAME,
                     TUNNEL_SERVICE_NAME, UNIT_NAMES)
from .run import RunError, run

UNITS_REL_DIR = os.path.join("deploy", "units")

#: #404：版本目錄 ``deploy/units/`` 探索用的名稱格式（嚴格：只有小寫字母、數字、``-``，
#: 副檔名只能是 service 或 timer；不接受路徑分隔、空白或其他字元）。
UNIT_DISCOVER_PATTERN = r"^llmgateway[a-z0-9-]*\.(service|timer)$"
UNIT_DISCOVER_RE = re.compile(UNIT_DISCOVER_PATTERN)


def is_unit_name(name) -> bool:
    """這個名字是不是可以探索／安裝的 llmgateway unit 檔名（#404）。"""
    return isinstance(name, str) and UNIT_DISCOVER_RE.fullmatch(name) is not None


def version_unit_names(tag_dir: str | None) -> list:
    """版本目錄 ``deploy/units/`` 裡符合 :data:`UNIT_DISCOVER_RE` 的一般檔名（排序）。

    沒有 tag 目錄、沒有 deploy/units 或讀不到就回空。符號連結不算（版本目錄是我們
    自己發佈的，連結只會是意外或攻擊，一律不裝）。
    """
    if not tag_dir:
        return []
    unit_dir = os.path.join(tag_dir, UNITS_REL_DIR)
    try:
        entries = os.listdir(unit_dir)
    except OSError:
        return []
    return sorted(name for name in entries
                  if is_unit_name(name)
                  and os.path.isfile(os.path.join(unit_dir, name))
                  and not os.path.islink(os.path.join(unit_dir, name)))


def _names_for(*tag_dirs) -> tuple:
    """固定的 UNIT_NAMES ＋各目錄探索到的名字（去重；固定名在前）。

    #404：舊版 lgwctl 的 UNIT_NAMES 沒有新增的 unit，所以安裝、備份與回滾都要把
    版本目錄裡探索到的名字一起算進來，不能只靠固定名單。
    """
    names = list(UNIT_NAMES)
    for tag_dir in tag_dirs:
        for name in version_unit_names(tag_dir):
            if name not in names:
                names.append(name)
    return tuple(names)


def _timers_first(names) -> list:
    """timer 排在 service 前面（先停計時器、再動 service，免得計時器指向消失的 unit）。"""
    return sorted(names, key=lambda name: (not name.endswith(".timer"), name))


def copy_file(src: str, dst: str, mode: int = 0o644) -> None:
    """把版本裡的 unit 檔複製到 unit 目錄（原子；內容不經改寫）。"""
    with open(src, "rb") as fh:
        atomic.write_bytes(dst, fh.read(), mode)


def unit_source(tag_dir: str, name: str) -> str:
    return os.path.join(tag_dir, UNITS_REL_DIR, name)


def install_unit_files(layout, tag_dir: str, report) -> bool:
    """安裝必要 unit，以及版本內存在的可選 unit ＋版本目錄探索到的 llmgateway unit（#404）。"""
    for name in (SERVICE_NAME,):
        if not os.path.isfile(unit_source(tag_dir, name)):
            report.fail("units", f"版本裡缺 {UNITS_REL_DIR}/{name}")
            return False
    installed = []
    try:
        for name in _names_for(tag_dir):
            if os.path.isfile(unit_source(tag_dir, name)):
                copy_file(unit_source(tag_dir, name), layout.unit_file(name), 0o644)
                installed.append(name)
    except OSError as exc:
        report.fail("units", f"寫 unit 失敗（{type(exc).__name__}）")
        return False
    report.ok("units", "、".join(installed))
    return True


def snapshot_units(layout, *tag_dirs) -> dict:
    """換 unit 之前的備份（unit 名 → 檔案內容；原本沒有那個檔是 ``None``）。

    ``tag_dirs`` 是這次會裝（或會移除）的版本目錄；它們探索到的名字也備份，回滾才還原得到。
    """
    saved: dict = {}
    for name in _names_for(*tag_dirs):
        try:
            with open(layout.unit_file(name), "rb") as fh:
                saved[name] = fh.read()
        except OSError:
            saved[name] = None
    return saved


def restore_units(layout, saved: dict) -> bool:
    """把備份寫回（原本沒有的就刪掉剛裝的）；回「是否全部成功」。

    升級失敗回復時用：unit 檔要跟 current 一起回到切換前的樣子（中-2）。
    #289：要刪的 unit 先 ``disable --now`` 再刪，免得留下計時器指向已經刪掉的
    unit 檔（C-984）。#404：名單來自 ``saved`` 本身（含探索到的 unit）。
    """
    ok = True
    for name in _timers_first(saved):
        path = layout.unit_file(name)
        try:
            if saved.get(name) is None:
                if os.path.lexists(path):
                    if not disable_now(layout, name):
                        ok = False
                        continue
                    os.unlink(path)
            else:
                atomic.write_bytes(path, saved[name], 0o644)
        except OSError:
            ok = False
    return ok


def remove_missing_optional_units(layout, tag_dir: str, report, *, from_dirs=()) -> bool:
    """移除「這一版沒有」的 check／availability unit：先 ``disable --now``、刪檔（C-985）。

    unit 是版本的一部分：回滾到沒有 timer 的版本時，新版的計時器不該留在系統上。
    只處理 :data:`CHECK_UNIT_NAMES`、:data:`AVAILABILITY_UNIT_NAMES` 與 ``from_dirs``
    （通常是換掉的那一版）探索到的 llmgateway unit（#404）；timer 先於 service。
    **隧道與核心 service 不在這裡**——沒有任何發行版本是「有 service、沒有隧道 unit」，
    而且誤刪會直接斷線。
    """
    candidates = list(CHECK_UNIT_NAMES + AVAILABILITY_UNIT_NAMES)
    for name in _names_for(*from_dirs):
        if name not in candidates:
            candidates.append(name)
    candidates = [name for name in candidates
                  if name not in (SERVICE_NAME, TUNNEL_SERVICE_NAME)]
    removed = []
    for name in _timers_first(candidates):
        if os.path.isfile(unit_source(tag_dir, name)):
            continue
        path = layout.unit_file(name)
        if not os.path.lexists(path):
            continue
        if not disable_now(layout, name):
            report.fail("units", f"{name} disable --now 失敗（沒有刪檔）")
            return False
        try:
            os.unlink(path)
        except OSError as exc:
            report.fail("units", f"刪 {name} 失敗（{type(exc).__name__}）")
            return False
        removed.append(name)
    if removed:
        report.ok("units", "已移除 " + "、".join(removed))
    return True


# -- systemctl（system 層；不需要任何 --user 或環境變數）-----------------------

def _systemctl(layout, *args):
    return run([layout.systemctl, *args], env=layout.child_env())


def unit_state(layout, unit: str) -> str:
    """``active``｜``inactive``｜``missing``｜``unknown``（systemctl 不能用）。

    systemd 的 ``is-active``：0＝active、3＝inactive、**4＝unit 檔不存在**
    （原始碼的 not_found 分支）。4 是「確定沒裝」，不是「無法確認」（中-1）。
    """
    try:
        proc = _systemctl(layout, "is-active", unit)
    except RunError:
        return "unknown"
    if proc.returncode == 0:
        return "active"
    if proc.returncode == 3:
        return "inactive"
    if proc.returncode == 4:
        return "missing"
    return "unknown"


def is_active(layout, unit: str) -> bool:
    return unit_state(layout, unit) == "active"


def raw(layout, *args):
    """systemctl 的原始呼叫（要用結束碼／stderr 才判斷得了的場合）。

    回 ``CompletedProcess``；跑不起來丟 ``RunError``，由呼叫方決定 ok／todo／fail。
    遷移（lgwctl/migrate.py）停 unit、取消 transient timer 時要分「unit 不在」與
    「真的失敗」，所以走這裡而不是上面那些只回 bool 的包裝。
    """
    return _systemctl(layout, *args)


def daemon_reload(layout) -> bool:
    try:
        return _systemctl(layout, "daemon-reload").returncode == 0
    except RunError:
        return False


def enable(layout, unit: str) -> bool:
    try:
        return _systemctl(layout, "enable", unit).returncode == 0
    except RunError:
        return False


#: `systemctl is-enabled` 對「unit 不存在」的幾種寫法（不同版本回 1 或 4）。
_MISSING_TEXT = (
    "no such file or directory",
    "not-found",
    "not found",
    "could not be found",
    "没有那个文件或目录",
)


def _looks_missing(text: str | None) -> bool:
    value = (text or "").lower()
    return any(word in value for word in _MISSING_TEXT)


def enabled_state(layout, unit: str) -> str:
    """``enabled``｜``disabled``｜``missing``｜``unknown``（systemctl 不能用）。

    ``systemctl is-enabled`` 的結束碼：0＝enabled、4＝unit 檔不存在（與
    ``is-active`` 一樣）。**有些版本對不存在的 unit 回 1**，所以回 1 時再看輸出
    文字（not-found 類字樣）才判 missing，而不是一律 disabled。
    """
    try:
        proc = _systemctl(layout, "is-enabled", unit)
    except RunError:
        return "unknown"
    if proc.returncode == 0:
        return "enabled"
    if proc.returncode == 4:
        return "missing"
    if _looks_missing(proc.stdout) or _looks_missing(proc.stderr):
        return "missing"
    if proc.returncode == 1:
        return "disabled"
    return "unknown"


def enable_now(layout, unit: str) -> bool:
    """``systemctl enable --now``（#289：timer 要同時 enable 與啟動）。"""
    try:
        return _systemctl(layout, "enable", "--now", unit).returncode == 0
    except RunError:
        return False


def disable_now(layout, unit: str) -> bool:
    """``systemctl disable --now``（#289：移除或回復時連計時器一起停）。"""
    try:
        return _systemctl(layout, "disable", "--now", unit).returncode == 0
    except RunError:
        return False


def start(layout, unit: str) -> bool:
    try:
        return _systemctl(layout, "start", unit).returncode == 0
    except RunError:
        return False


def stop(layout, unit: str) -> bool:
    try:
        return _systemctl(layout, "stop", unit).returncode == 0
    except RunError:
        return False


def restart(layout, unit: str) -> bool:
    try:
        return _systemctl(layout, "restart", unit).returncode == 0
    except RunError:
        return False


# -- systemctl（user 層：舊版的 unit 由服務帳號的 manager 管）----------------


def user_uid(layout) -> int:
    try:
        return pwd.getpwnam(layout.service_user).pw_uid
    except KeyError:
        return os.geteuid()


def user_systemctl_argv(layout, *args) -> list:
    """以服務帳號身分對它的 user manager 下指令（停／啟動／確認舊 unit）。

    root 代做時用 ``runuser -u llmgw -- env XDG_RUNTIME_DIR=… DBUS…`` 自帶
    user manager 需要的環境（#35 設計 §1 的痛點：不要求操作者自己 export）。
    systemctl 路徑沿用 ``layout.systemctl``，測試換成假指令。
    """
    uid = user_uid(layout)
    tool = layout.env.get(ENV_RUNUSER) or "runuser"
    return [tool, "-u", layout.service_user, "--", "env",
            f"XDG_RUNTIME_DIR=/run/user/{uid}",
            f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
            layout.systemctl, "--user", *args]


def user_run(layout, *args):
    """跑上面那串（回 CompletedProcess）；跑不起來丟 ``RunError``。"""
    return run(user_systemctl_argv(layout, *args), env=layout.child_env())


def user_unit_state(layout, unit: str) -> str:
    """user manager 眼中的 unit 狀態：active｜inactive｜missing｜unknown。

    ``is-active``：0＝active、3＝inactive、4＝unit 檔不存在；bus 連不上是 1，
    一律 unknown——不能當成「沒在跑」（中-2 與中-10 用同一個判準）。
    """
    try:
        proc = user_run(layout, "is-active", unit)
    except RunError:
        return "unknown"
    if proc.returncode == 0:
        return "active"
    if proc.returncode == 3:
        return "inactive"
    if proc.returncode == 4:
        return "missing"
    return "unknown"
