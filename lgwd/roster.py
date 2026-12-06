"""角色名冊（``role-roster.json``）的嚴格解析（#417；design C-1～C-3）。

名冊是獨立於輪換表的唯讀資料檔，只描述角色的屬性：

    {"schema": 1,
     "roles": [{"name": "PM", "single": true,
                "default_harness": "atelier:worker-team-pm@v11",
                "harness_required": true}, ...]}

驗證規則（C-1、C-2）：

- 原始 bytes 先以 strict ``decode("utf-8")`` 解碼，拒絕 UTF-8 BOM 與
  UTF-16／32 BOM；上限 1 MiB（有限讀取 1 MiB + 1）。
- 頂層恰為 ``{"schema", "roles"}``，``schema`` 必須是整數 1（布林不算）。
- ``roles`` 為非空陣列；每筆恰含 ``name``、``single``、``default_harness``、
  ``harness_required`` 四鍵，兩個旗標必須是布林。
- 角色名 1–64 個 ASCII 字元，``[A-Za-z][A-Za-z0-9_-]*``（``re.fullmatch``，精確、
  區分大小寫，不 trim／不改大小寫）。
- ``default_harness`` 為 null，或 1–256 個 ASCII 字元的 id
  ``namespace:name``，後面可選接 ``@version``（``namespace:name@version``）：
  namespace、name、version 各以英數字開頭，其餘只允許英數、``.``、``_``、``-``。
  缺 ``@version`` 即不帶版本（解析為最新版）。不驗它是否存在、不推導版本，也不和
  ``harness_required`` 做互斥。
- 拒絕重複 JSON 物件鍵、重複角色名、非有限數、缺鍵與未知鍵。

執行期不要求角色集合等於 ``lgwd.policy.ROLES``（C-3）：名冊可以描述 PMO／PM，也可
新增符合文法的名稱；``ROLES`` 仍只管政策／授權。公開 fixture 與 keys 首版的集合
相等是過渡期的 CI 閘門，不在這裡拒收。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

MAX_BYTES = 1048576

# C-2：角色名與 harness id 的最小文法（不是 Atelier 的完整文法）。
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_HARNESS_RE = re.compile(
    r"{seg}:{seg}(?:@{seg})?\Z".format(seg=_SEGMENT)
)

# UTF-16／32 的 BOM（含別名順序；UTF-8 BOM 另判）。
_UTF16_32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff",
                  b"\xff\xfe", b"\xfe\xff")


class RosterError(ValueError):
    """名冊不合法（原因在 ``__cause__`` 或訊息本身；不含檔案內容）。"""


@dataclass(frozen=True)
class RosterRole:
    """名冊裡的一個角色；欄位名與 API 回應一致。"""

    role: str
    single: bool
    default_harness: str | None
    harness_required: bool

    def as_dict(self) -> dict:
        """API 用的四個白名單欄位（C-8、C-13；不回 ``name``）。"""
        return {
            "role": self.role,
            "single": self.single,
            "default_harness": self.default_harness,
            "harness_required": self.harness_required,
        }


@dataclass(frozen=True)
class Roster:
    """不可變的名冊快照；``roles`` 保持檔案順序。"""

    roles: tuple[RosterRole, ...]

    def find(self, role: str) -> RosterRole | None:
        for item in self.roles:
            if item.role == role:
                return item
        return None


def _object(pairs):
    """``object_pairs_hook``：重複的 JSON 物件鍵一律拒絕。"""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise RosterError("duplicate key")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise RosterError("nonfinite")


def _decode(raw: bytes) -> str:
    if len(raw) > MAX_BYTES:
        raise RosterError("too large")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise RosterError("bom")
    if raw.startswith(_UTF16_32_BOMS):
        raise RosterError("utf16/32")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RosterError("utf-8") from exc


def _check_name(value) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 64
            or _NAME_RE.fullmatch(value) is None):
        raise RosterError("role name")
    return value


def _check_harness(value) -> str | None:
    if value is None:
        return None
    if (not isinstance(value, str) or not 1 <= len(value) <= 256
            or _HARNESS_RE.fullmatch(value) is None):
        raise RosterError("default_harness")
    return value


def parse(raw: bytes) -> Roster:
    """解析並驗證名冊；不合法丟 :class:`RosterError`。"""
    text = _decode(raw)
    try:
        obj = json.loads(text, object_pairs_hook=_object,
                         parse_constant=_reject_constant)
        if (not isinstance(obj, dict) or set(obj) != {"schema", "roles"}
                or type(obj["schema"]) is not int or obj["schema"] != 1):
            raise RosterError("schema")
        entries = obj["roles"]
        if not isinstance(entries, list) or not entries:
            raise RosterError("roles")
        required = {"name", "single", "default_harness", "harness_required"}
        seen: set[str] = set()
        roles = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != required:
                raise RosterError("role keys")
            if type(entry["single"]) is not bool or type(entry["harness_required"]) is not bool:
                raise RosterError("flags")
            name = _check_name(entry["name"])
            if name in seen:
                raise RosterError("duplicate role")
            seen.add(name)
            roles.append(RosterRole(
                role=name,
                single=entry["single"],
                default_harness=_check_harness(entry["default_harness"]),
                harness_required=entry["harness_required"],
            ))
        return Roster(tuple(roles))
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        if isinstance(exc, RosterError):
            raise
        raise RosterError("invalid roster") from exc


def load_valid(path: str) -> Roster | None:
    """讀檔並解析；檔案不存在、讀不到或不合法一律回 ``None``（保留舊快照由呼叫端）。"""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
        return parse(raw)
    except (OSError, RosterError):
        return None
