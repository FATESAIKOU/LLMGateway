"""lgwctl 的路徑與外部指令（#35 共同規格的「版面」固定值）。

固定值（共同規格，改一邊要三方一起改）：

- 程式：``<prefix>/opt/llmgateway/<tag>``，``current``（用中的版本）與
  ``previous``（上一版）兩個 symlink；
- 設定：``<prefix>/etc/llmgateway/llmgateway.env``（``LGW_API_PORT``）、
  ``tunnel.env``、``keys.pass``（root:llmgw 0640，單行 ``LLMGW_KEYS_PASSWORD=…``）；
- 狀態：``<prefix>/var/lib/llmgateway/``（``keys.env`` 0600、``llm.db``、
  ``.keysync.sha``、``.keysync.status``）；
- unit：``<prefix>/etc/systemd/system/``（system 層）。

``LLMGW_PREFIX``（預設空字串）是所有絕對路徑的前綴：正式機器留空，測試指到
暫存目錄（chown／chmod 也只在那裡發生）。外部指令都能換成假指令
（``LLMGW_SYSTEMCTL``、``LLMGW_GIT``、``LLMGW_CURL``、``LLMGW_GH``、
``LLMGW_SUDO``…），測試不呼叫真的 systemctl。

隧道金鑰與 known_hosts 維持在 ``~llmgw/.ssh``（本人決定 3），不在 prefix 底下；
``LLMGW_SERVICE_HOME`` 可以指定服務帳號的 HOME（測試用）。
"""

from __future__ import annotations

import os
import base64
import binascii
import hashlib
import ipaddress
import struct
import json
import stat
from datetime import datetime, timezone
import pwd
import re

# 版面固定值（#35 spec）。
OPT_DIR = "/opt/llmgateway"
ETC_DIR = "/etc/llmgateway"
STATE_DIR = "/var/lib/llmgateway"
UNIT_DIR = "/etc/systemd/system"
BIN_DIR = "/usr/local/bin"

SERVICE_NAME = "llmgateway.service"
TUNNEL_SERVICE_NAME = "llmgateway-tunnel.service"
# #289：定期檢查（timer 啟動 oneshot 的 check；由 install 安裝並 enable）。
CHECK_SERVICE_NAME = "llmgateway-check.service"
CHECK_TIMER_NAME = "llmgateway-check.timer"
#: #296：check 失敗時的通知（由 check.service 的 OnFailure= 觸發；沒有 [Install]）。
CHECK_NOTIFY_NAME = "llmgateway-check-notify.service"
#: #289：與版本一起進出的 check unit（移除時 timer 先停，避免它在 service 停掉後
#: 才觸發；不包含隧道，隧道不因為回滾而移除）。#296：check 失敗時的通知 unit 也
#: 跟著版本進出（它沒有 [Install]，安裝只需要放檔＋daemon-reload；移除時
#: ``disable --now`` 對它是 no-op）。
CHECK_UNIT_NAMES = (CHECK_TIMER_NAME, CHECK_SERVICE_NAME, CHECK_NOTIFY_NAME)
AVAILABILITY_SERVICE_NAME = "llmgateway-availability.service"
AVAILABILITY_TIMER_NAME = "llmgateway-availability.timer"
AVAILABILITY_UNIT_NAMES = (AVAILABILITY_TIMER_NAME, AVAILABILITY_SERVICE_NAME)
CORE_UNIT_NAMES = (SERVICE_NAME,)
OPTIONAL_UNIT_NAMES = (TUNNEL_SERVICE_NAME, CHECK_SERVICE_NAME, CHECK_TIMER_NAME,
                       CHECK_NOTIFY_NAME, AVAILABILITY_SERVICE_NAME,
                       AVAILABILITY_TIMER_NAME)
UNIT_NAMES = CORE_UNIT_NAMES + OPTIONAL_UNIT_NAMES

ENV_FILE_NAME = "llmgateway.env"
TUNNEL_ENV_NAME = "tunnel.env"
KEYS_PASS_NAME = "keys.pass"
KEYS_ENV_NAME = "keys.env"
DB_NAME = "llm.db"
KEYSYNC_STATUS_NAME = ".keysync.status"
KEYSYNC_SHA_NAME = ".keysync.sha"

# #296：check 失敗通知的設定檔（不進 repo；機器上放，root:root 0644）與狀態檔。
# 三個必要的鍵與 ops-scripts/llmgateway-check-notify 讀的是同一組名字。
CHECK_NOTIFY_ENV_NAME = "check-notify.env"
CHECK_NOTIFY_ENV_KEYS = ("LGW_NOTIFY_CHANNEL", "LGW_NOTIFY_TO", "LGW_NOTIFY_LABEL")
#: 本機代號的格式（#296 架構師低-2）：與腳本的 ``LABEL_PATTERN`` 是同一個字串。
CHECK_NOTIFY_LABEL_PATTERN = r"[A-Za-z0-9._-]{1,32}"
#: #304：範本（``deploy/check-notify.env.example``）的佔位值都以此開頭。複製範本後
#: 忘了換掉的值（去頭尾空白、大小寫不分）一律**視為未設定**：``check`` 的
#: ``check-notify`` 回 todo 並寫出鍵名，通知腳本走「not configured」不送訊息。
#: 與腳本的 ``PLACEHOLDER_PREFIX`` 是同一個字串（測試會比對兩處一致）。
CHECK_NOTIFY_PLACEHOLDER_PREFIX = "place-holder-"
CHECK_NOTIFY_STATE_NAME = "check-notify.state"
CHECK_NOTIFY_LOCK_NAME = "check-notify.lock"
CHECK_NOTIFY_AICOMM = "aicomm"
#: 通知腳本把狀態與鎖檔換到別的目錄（正式機器不需要設）。
ENV_CHECK_NOTIFY_STATE_DIR = "LGW_NOTIFY_STATE_DIR"

# 舊（v0.1.4；user 層）unit 檔的位置：**相對服務帳號的 HOME**。
# install 判斷「機器上還有沒有舊 user 版」（中-10）與遷移搬移舊 unit 都用它，
# 只有這一份定義（layout.py 是版面固定值的地方）。
OLD_USER_UNIT_REL = (".config", "systemd", "user")
# 舊 user 版的四個 unit（中-10：任一 active 就不給 install）。
OLD_USER_UNIT_NAMES = (SERVICE_NAME, TUNNEL_SERVICE_NAME,
                       "key-sync.service", "key-sync.timer")

OPS_DIR_NAME = "ops-scripts"
KEYSYNC_BIN_NAME = "key-sync"
ROLESYNC_BIN_NAME = "role-sync"
ROLE_TABLE_NAME = "role-rotation.json"
# #417（C-4）：獨立角色名冊，與輪換表分開的檔（PR 2 的 role-sync 才寫入）。
ROLE_ROSTER_NAME = "role-roster.json"
ROLESYNC_SHA_NAME = ".rolesync.sha"
ROLESYNC_STATUS_NAME = ".rolesync.status"
TUNNEL_BIN_NAME = "llmgateway-tunnel"

# tag 格式與 deploy/install.sh、deploy/bootstrap.sh 同值；改一邊要改另一邊。
TAG_PATTERN = r"^lgw-v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$"
TAG_RE = re.compile(TAG_PATTERN)

DEFAULT_REPO = "https://github.com/FATESAIKOU/LLMGateway"
# 金鑰正本所在的 private repo（check 只問讀不讀得到，不讀內容）。
KEYS_REPO = "FATESAIKOU/LLMGateway-keys"
DEFAULT_API_PORT = 8480
DEFAULT_SERVICE_USER = "llmgw"
DEFAULT_LIST_WAIT = 30.0

# 環境變數名（測試用假指令、假路徑）。
ENV_PREFIX = "LLMGW_PREFIX"
ENV_SERVICE_USER = "LLMGW_SERVICE_USER"
ENV_SERVICE_HOME = "LLMGW_SERVICE_HOME"
ENV_SYSTEMCTL = "LLMGW_SYSTEMCTL"
ENV_JOURNALCTL = "LLMGW_JOURNALCTL"
ENV_GIT = "LLMGW_GIT"
ENV_CURL = "LLMGW_CURL"
ENV_GH = "LLMGW_GH"
ENV_SUDO = "LLMGW_SUDO"
# #289：check 在 unit 裡跑時，每行加上 syslog 優先級前綴（fail→<3>、todo→<4>、
# ok→<6>）。舊版不認得這個變數就忽略，所以回滾不需要換 unit。
ENV_CHECK_JOURNAL = "LLMGW_CHECK_JOURNAL"
ENV_SH = "LLMGW_SH"
ENV_USERADD = "LLMGW_USERADD"
# 以服務帳號身分下 user manager 的指令（install 確認舊版、遷移停／啟舊 unit 共用）。
ENV_RUNUSER = "LLMGW_RUNUSER"
ENV_PYTHON = "LLMGW_PYTHON"
ENV_REPO = "LLMGW_REPO"
ENV_KEYSYNC_SCRIPT = "LLMGW_KEYSYNC_SCRIPT"
ENV_LIST_WAIT = "LLMGW_LIST_WAIT"
# 解密密碼的變數名：一律不進子行程（child_env 預設移除；只有 sync 的子 shell
# 會明確放行，且它真正用的值是 keys.pass source 出來的，低-4）。
ENV_KEYS_PASSWORD = "LLMGW_KEYS_PASSWORD"

# 隧道守護的設定檔路徑（T3 的 ops-scripts/llmgateway-tunnel 讀這個變數；
# 這裡的探針要讓它讀新位置，而不是舊的 ~/.config/llmgateway/tunnel.env）。
ENV_TUNNEL_ENV = "LGW_TUNNEL_ENV"

# check 的 key 拉取新鮮度：lgwd 每 600 秒跑一次，狀態檔超過 3 個 interval（30 分鐘）
# 沒更新就算 fail（T2/T3 審查的補充）。真的有需要換 interval 的人可以調這個。
ENV_KEYSYNC_STALE = "LLMGW_KEYSYNC_STALE"
DEFAULT_KEYSYNC_STALE = 1800.0

# 本機管理 principal（#222 D4b，C-710）：私鑰路徑與 key ID 的預設值寫死；測試與
# 部署用這兩個變數覆寫（值與 lgwd 的 LGWD_AUTH_* 分開，因為這裡是「操作者端」）。
LOCAL_ADMIN_KEY_NAME = "local-admin-signing-key"
ENV_LOCAL_ADMIN_KEY = "LLMGW_LOCAL_ADMIN_KEY"
ENV_LOCAL_ADMIN_KEY_ID = "LLMGW_LOCAL_ADMIN_KEY_ID"
DEFAULT_LOCAL_ADMIN_KEY_ID = "llmgwctl-local-admin"
#: lgwd 的認證模式（design :262；與 lgwd 同一份來源 llmgateway.env）。
ENV_AUTH_MODE = "LGWD_AUTH_MODE"
AUTH_MODES = ("off", "warn", "enforce")


def parse_env_text(text: str) -> dict:
    """``KEY=VALUE`` 文字的解析（``parse_env_file`` 讀到的內容走同一套規則）。

    中-9：服務帳號控制下的設定檔要「從驗過的 fd 讀進來的文字」直接解析，
    不再用路徑重開（路徑在讀之前可能被換成 symlink）。
    """
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, sep, value = line.partition("=")
        if not sep:
            continue
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def parse_env_file(path: str, *, raise_permission: bool = False) -> dict:
    """讀 KEY=VALUE 的設定檔（llmgateway.env／tunnel.env）；讀不到回空字典。

    與 ops-scripts/llmgateway-tunnel 的 parse_env_file 同一套規則：略過空行與
    ``#`` 註解、去掉 ``export `` 前綴、值兩側的單／雙引號。
    """
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except PermissionError:
        if raise_permission:
            raise
        return {}
    except OSError:
        return {}
    return parse_env_text(text)


def check_notify_placeholder(value) -> bool:
    """這個 check-notify 設定值是不是**範本的佔位值**（#304）。

    去頭尾空白後（不分大小寫）以 ``CHECK_NOTIFY_PLACEHOLDER_PREFIX`` 開頭就是
    佔位值；空值不算（那走既有的「缺鍵」路徑）。通知腳本的 ``unset_value`` 用
    同一個規則把佔位值當成空字串（兩處一致由測試鎖住）。
    """
    return (value or "").strip().lower().startswith(CHECK_NOTIFY_PLACEHOLDER_PREFIX)


_EC_CURVES = {
    # name: (p, b, 座標位元組數)；a = -3
    "nistp256": (2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1,
                 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b, 32),
    "nistp384": (2 ** 384 - 2 ** 128 - 2 ** 96 + 2 ** 32 - 1,
                 int("b3312fa7e23ee7e4988e056be3f82d19181d9c6efe8141120314088f5013875a"
                     "c656398d8a2ed19d2a85c8edd3ec2aef", 16), 48),
    "nistp521": (2 ** 521 - 1,
                 int("0051953eb9618e1c9a1f929a21a0b68540eea2da725b99b315f3b8b489918ef1"
                     "09e156193951ec7e937b1652c0bd3bb1bf073573df883d2c34f1ef451fd46b50"
                     "3f00", 16), 66),
}


def _mpint_value(raw):
    """SSH mpint（正、最短編碼）→ int；不合擲 ValueError。"""
    if not raw or raw[0] & 0x80 or (raw[0] == 0 and (len(raw) == 1 or not raw[1] & 0x80)):
        raise ValueError()
    return int.from_bytes(raw, "big")


def _check_key_material(kind, fields):
    """依金鑰型別驗 wire-format 欄位（OpenSSH 實際接受的條件，且不寬於它）。"""
    if kind == "ssh-ed25519":
        if len(fields) != 2 or len(fields[1]) != 32:
            raise ValueError()
    elif kind == "ssh-rsa":
        if len(fields) != 3:
            raise ValueError()
        e, n = _mpint_value(fields[1]), _mpint_value(fields[2])
        if not 1024 <= n.bit_length() <= 16384 or n % 2 == 0 or e < 3 or e % 2 == 0 or e >= n:
            raise ValueError()
    else:
        curve = kind.removeprefix("ecdsa-sha2-")
        if len(fields) != 3 or fields[1] != curve.encode() or curve not in _EC_CURVES:
            raise ValueError()
        p, b, size = _EC_CURVES[curve]
        point = fields[2]
        if len(point) != 1 + 2 * size or point[0] != 4:
            raise ValueError()
        x = int.from_bytes(point[1:1 + size], "big")
        y = int.from_bytes(point[1 + size:], "big")
        if x >= p or y >= p or (y * y - (x * x * x - 3 * x + b)) % p:
            raise ValueError()


def _follow_fields(data):
    """Validate and normalize the four connection fields used by the watermark."""
    host = data.get("ip")
    user = data.get("tunnel_user")
    key = data.get("host_key")
    port = data.get("ssh_port")
    if not isinstance(host, str) or not host or "%" in host:
        raise ValueError()
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        labels = host.split(".")
        if len(host) > 253 or not labels or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", x) for x in labels) or labels[-1].isdigit():
            raise ValueError()
        host = host.lower()
    if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*[$]?", user):
        raise ValueError()
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError()
    if not isinstance(key, str) or not re.fullmatch(r"(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521) [A-Za-z0-9+/]+={0,2}", key):
        raise ValueError()
    kind, encoded = key.split(" ")
    try:
        blob = base64.b64decode(encoded, validate=True)
        if base64.b64encode(blob).decode() != encoded:
            raise ValueError()
        index = 0
        fields = []
        while index < len(blob):
            if index + 4 > len(blob):
                raise ValueError()
            length = struct.unpack_from(">I", blob, index)[0]
            index += 4
            if length == 0 or index + length > len(blob):
                raise ValueError()
            fields.append(blob[index:index + length])
            index += length
        if not fields or fields[0] != kind.encode():
            raise ValueError()
        _check_key_material(kind, fields)
    except (binascii.Error, struct.error):
        raise ValueError() from None
    return (host, port, user, key)


def follow_fingerprint(data):
    """將正規化的 ip、ssh_port、tunnel_user、host_key 依序組成陣列，
    以 ensure_ascii=True、無空白分隔符的 JSON 編碼為 UTF-8，再取 SHA-256 十六進位。
    """
    fields = _follow_fields(data)
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()

class Layout:
    """一次執行用到的位置與指令；``Layout.from_env()`` 由環境變數組出來。

    ``env`` 同時是子行程的基礎環境（假指令的路徑與開關都在裡面），所以測試
    只要傳一份 env 進來，不必動 os.environ。
    """

    def __init__(
        self,
        *,
        env: dict,
        prefix: str,
        service_user: str,
        service_home: str | None,
        systemctl: str,
        journalctl: str,
        git: str,
        curl: str,
        gh: str,
        sudo: str,
        sh: str,
        useradd: str,
        python3: str,
        repo: str,
        list_wait: float,
        keysync_stale: float,
        euid: int,
    ):
        self.env = dict(env)
        self.prefix = prefix
        self.service_user = service_user
        self._service_home = service_home
        self.systemctl = systemctl
        self.journalctl = journalctl
        self.git = git
        self.curl = curl
        self.gh = gh
        self.sudo = sudo
        self.sh = sh
        self.useradd = useradd
        self.python3 = python3
        self.repo = repo
        self.list_wait = list_wait
        self.keysync_stale = keysync_stale
        self.euid = euid

    @classmethod
    def from_env(cls, env=None) -> "Layout":
        src = dict(os.environ if env is None else env)

        def get(name: str, default: str | None) -> str | None:
            value = src.get(name)
            return default if value in (None, "") else value

        prefix = (get(ENV_PREFIX, "") or "").rstrip("/")
        if prefix == "/":
            prefix = ""
        raw_wait = get(ENV_LIST_WAIT, None)
        try:
            list_wait = float(raw_wait) if raw_wait is not None else DEFAULT_LIST_WAIT
        except ValueError:
            list_wait = DEFAULT_LIST_WAIT
        raw_stale = get(ENV_KEYSYNC_STALE, None)
        try:
            keysync_stale = float(raw_stale) if raw_stale is not None else DEFAULT_KEYSYNC_STALE
        except ValueError:
            keysync_stale = DEFAULT_KEYSYNC_STALE
        return cls(
            env=src,
            prefix=prefix,
            service_user=get(ENV_SERVICE_USER, DEFAULT_SERVICE_USER),
            service_home=get(ENV_SERVICE_HOME, None),
            systemctl=get(ENV_SYSTEMCTL, "systemctl"),
            journalctl=get(ENV_JOURNALCTL, "journalctl"),
            git=get(ENV_GIT, "git"),
            curl=get(ENV_CURL, "curl"),
            gh=get(ENV_GH, "gh"),
            sudo=get(ENV_SUDO, "sudo"),
            sh=get(ENV_SH, "/bin/sh"),
            useradd=get(ENV_USERADD, "useradd"),
            python3=get(ENV_PYTHON, "python3"),
            repo=get(ENV_REPO, DEFAULT_REPO),
            list_wait=list_wait,
            keysync_stale=keysync_stale,
            euid=os.geteuid(),
        )

    # -- 路徑 ---------------------------------------------------------------

    def _path(self, absolute: str) -> str:
        return absolute if not self.prefix else self.prefix + absolute

    @property
    def opt_dir(self) -> str:
        return self._path(OPT_DIR)

    @property
    def current_link(self) -> str:
        return os.path.join(self.opt_dir, "current")

    @property
    def previous_link(self) -> str:
        return os.path.join(self.opt_dir, "previous")

    def tag_dir(self, tag: str) -> str:
        return os.path.join(self.opt_dir, tag)

    @property
    def etc_dir(self) -> str:
        return self._path(ETC_DIR)

    @property
    def env_file(self) -> str:
        return os.path.join(self.etc_dir, ENV_FILE_NAME)

    @property
    def tunnel_env_file(self) -> str:
        return os.path.join(self.etc_dir, TUNNEL_ENV_NAME)

    @property
    def keys_pass_file(self) -> str:
        return os.path.join(self.etc_dir, KEYS_PASS_NAME)

    @property
    def check_notify_env(self) -> str:
        """check 失敗通知的設定檔（#296；不進 repo，機器上放）。"""
        return os.path.join(self.etc_dir, CHECK_NOTIFY_ENV_NAME)

    @property
    def check_notify_state_file(self) -> str:
        """通知的去重狀態檔（腳本的 ``LGW_NOTIFY_STATE_DIR`` 預設就是 state_dir）。"""
        return os.path.join(self.state_dir, CHECK_NOTIFY_STATE_NAME)

    @property
    def check_notify_lock_file(self) -> str:
        return os.path.join(self.state_dir, CHECK_NOTIFY_LOCK_NAME)

    @property
    def state_dir(self) -> str:
        return self._path(STATE_DIR)

    @property
    def keys_env(self) -> str:
        return os.path.join(self.state_dir, KEYS_ENV_NAME)

    @property
    def role_table_file(self):
        return os.path.join(self.state_dir, ROLE_TABLE_NAME)

    @property
    def role_roster_file(self):
        return os.path.join(self.state_dir, ROLE_ROSTER_NAME)

    @property
    def rolesync_status_file(self):
        return os.path.join(self.state_dir, ROLESYNC_STATUS_NAME)

    @property
    def rolesync_sha_file(self):
        return os.path.join(self.state_dir, ROLESYNC_SHA_NAME)

    @property
    def rolesync_script(self):
        return os.path.join(self.current_link, OPS_DIR_NAME, ROLESYNC_BIN_NAME)

    @property
    def db_file(self) -> str:
        return os.path.join(self.state_dir, DB_NAME)

    @property
    def keysync_status_file(self) -> str:
        return os.path.join(self.state_dir, KEYSYNC_STATUS_NAME)

    @property
    def keysync_sha_file(self) -> str:
        return os.path.join(self.state_dir, KEYSYNC_SHA_NAME)

    @property
    def unit_dir(self) -> str:
        return self._path(UNIT_DIR)

    def unit_file(self, name: str) -> str:
        return os.path.join(self.unit_dir, name)

    def old_user_unit_file(self, name: str) -> str:
        """舊（user 層）unit 檔的位置：install 判斷「機器上還有沒有舊版」（中-10）。"""
        return os.path.join(self.service_home, *OLD_USER_UNIT_REL, name)

    @property
    def bin_dir(self) -> str:
        return self._path(BIN_DIR)

    @property
    def keysync_script(self) -> str:
        """手動 key 拉取要跑的腳本（預設當版目錄裡的 ops-scripts/key-sync）。"""
        override = self.env.get(ENV_KEYSYNC_SCRIPT)
        if override:
            return override
        return os.path.join(self.current_link, OPS_DIR_NAME, KEYSYNC_BIN_NAME)

    @property
    def tunnel_bin(self) -> str:
        return os.path.join(self.current_link, OPS_DIR_NAME, TUNNEL_BIN_NAME)

    @property
    def service_home(self) -> str:
        """服務帳號的 HOME（隧道金鑰與 known_hosts 在這裡）。"""
        if self._service_home:
            return self._service_home
        try:
            return pwd.getpwnam(self.service_user).pw_dir
        except KeyError:
            return "/home/" + self.service_user

    # -- 讀狀態 -------------------------------------------------------------

    @staticmethod
    def _link_tag(link: str) -> str | None:
        try:
            target = os.readlink(link)
        except OSError:
            return None
        name = os.path.basename(target.rstrip("/"))
        return name or None

    def current_tag(self) -> str | None:
        return self._link_tag(self.current_link)

    def previous_tag(self) -> str | None:
        return self._link_tag(self.previous_link)

    def installed_tag(self) -> str | None:
        """用中的版本：先看 current 裡的 .lgw-tag，沒有才用 symlink 的名字。"""
        try:
            with open(os.path.join(self.current_link, ".lgw-tag"), encoding="utf-8") as fh:
                text = fh.read().strip()
        except OSError:
            text = ""
        return text or self.current_tag()

    def api_port(self) -> int:
        """llmgateway.env 的 LGW_API_PORT；讀不到或壞掉回預設 8480。"""
        raw = parse_env_file(self.env_file).get("LGW_API_PORT")
        if raw is None:
            return DEFAULT_API_PORT
        try:
            port = int(raw)
        except ValueError:
            return DEFAULT_API_PORT
        return port if 1 <= port <= 65535 else DEFAULT_API_PORT

    def tunnel_values(self) -> dict:
        return parse_env_file(self.tunnel_env_file)

    def auth_mode(self) -> str:
        """lgwd 的認證模式（``llmgateway.env`` 的 ``LGWD_AUTH_MODE``）。

        沒設或空字串回 ``off``（與 lgwd 的 ``env_of``／``AuthConfig`` 預設一致）；值不
        在 off／warn／enforce 時回 ``unknown``；**讀不到檔案回 ``unreadable``**——
        ``llmgateway.env`` 是 ``root:llmgw 0640``，非 root 正常讀不到，把它當成
        「沒設＝off」會讓 `check` 誤報「未啟用認證」的 ok（#271 中-1／L-4）。
        """
        try:
            values = parse_env_file(self.env_file, raise_permission=True)
        except PermissionError:
            return "unreadable"
        raw = values.get(ENV_AUTH_MODE)
        if raw is None or raw.strip() == "":
            return "off"
        value = raw.strip().lower()
        return value if value in AUTH_MODES else "unknown"

    @property
    def local_admin_key_path(self) -> str:
        """本機管理 principal 的私鑰路徑（C-710；預設寫死，``LLMGW_LOCAL_ADMIN_KEY`` 可覆寫）。"""
        override = self.env.get(ENV_LOCAL_ADMIN_KEY)
        if override:
            return override
        return os.path.join(self.etc_dir, LOCAL_ADMIN_KEY_NAME)

    @property
    def local_admin_key_id(self) -> str:
        """名冊裡對應管理私鑰的 key ID（``LLMGW_LOCAL_ADMIN_KEY_ID`` 可覆寫）。"""
        return self.env.get(ENV_LOCAL_ADMIN_KEY_ID) or DEFAULT_LOCAL_ADMIN_KEY_ID

    def tunnel_configured(self) -> bool:
        values = self.tunnel_values()
        return any(values.get(key) for key in (
            "RENDEZVOUS", "IDENTITY", "KNOWN_HOSTS", "TUNNEL_USER", "FOLLOW_FILE",
            "GATEWAY_SOURCE_REPO", "GATEWAY_SOURCE_PATH", "GATEWAY_GITHUB_KEY_FILE"))

    def tunnel_follow_configured(self) -> bool:
        values = self.tunnel_values()
        return any(values.get(key) for key in ("FOLLOW_FILE", "GATEWAY_SOURCE_REPO",
                   "GATEWAY_SOURCE_PATH", "GATEWAY_GITHUB_KEY_FILE"))

    @staticmethod
    def _read_state(path: str) -> tuple[str, str | None]:
        """Read a bounded regular file without following its final symlink."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    return "invalid", None
                with os.fdopen(fd, "rb", closefd=False) as f:
                    data = f.read(65537)
                if len(data) > 65536:
                    return "invalid", None
                return "ok", data.decode("utf-8")
            finally:
                os.close(fd)
        except PermissionError:
            return "unreadable", None
        except FileNotFoundError:
            return "missing", None
        except (OSError, UnicodeError):
            return "invalid", None

    def tunnel_follow_state(self) -> tuple[str, int | None]:
        try:
            parse_env_file(self.tunnel_env_file, raise_permission=True)
        except PermissionError:
            return "unreadable", None
        if not self.tunnel_follow_configured():
            return "unconfigured", None
        path = self.tunnel_values().get("FOLLOW_FILE") or os.path.join(self.state_dir, "gateway.json")
        state, raw = self._read_state(path)
        if state != "ok":
            return state, None
        try:
            data = json.loads(raw)
            generation = data["generation"]
            if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
                raise ValueError()
            fingerprint = follow_fingerprint(data)
        except (ValueError, TypeError, KeyError):
            return "invalid", None
        state, raw = self._read_state(os.path.join(self.state_dir, ".tunnel_generation"))
        if state == "missing":
            return "ok", None
        if state != "ok":
            return state, None
        try:
            verified = json.loads(raw)
            gen = verified["generation"]
            verified_fingerprint = verified["fingerprint"]
            if isinstance(gen, bool) or not isinstance(gen, int) or gen < 0 or not isinstance(verified_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", verified_fingerprint):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            return "invalid", None
        if generation == gen and fingerprint != verified_fingerprint:
            return "invalid", gen
        return ("regressed" if generation < gen else "ok"), gen

    def tunnel_fetch_state(self) -> str:
        state, raw = self._read_state(os.path.join(self.state_dir, ".tunnel_fetch_state"))
        if state == "missing":
            return "none"
        if state != "ok":
            return state
        try:
            value = json.loads(raw)
            if isinstance(value, dict):
                value = value.get("status", value.get("classification", value.get("result", value.get("state"))))
        except ValueError:
            value = raw.strip()
        allowed = {"ok", "regressed", "invalid", "hostkey_missing", "auth_failed",
                   "rate_limited", "unreachable", "config_partial", "credential_unreadable"}
        return value if isinstance(value, str) and value in allowed else "invalid"

    @staticmethod
    def _parse_time(value):
        if not isinstance(value, str):
            return None
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if result.tzinfo is None:
                result = result.replace(tzinfo=timezone.utc)
            return result.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            return None

    def tunnel_token_state(self) -> str:
        values = self.tunnel_values()
        raw = values.get("TOKEN_EXPIRES_AT")
        if raw:
            expiry = self._parse_time(raw)
            if expiry is None:
                return "expiry_invalid"
        else:
            state, raw = self._read_state(os.path.join(self.state_dir, ".tunnel_token_meta"))
            if state == "unreadable":
                return "unreadable"
            if state == "invalid":
                return "expiry_invalid"
            if state == "missing":
                return "expiry_unknown"
            try:
                meta = json.loads(raw)
                expiry = self._parse_time(meta.get("expires_at", meta.get("expiration", meta.get("github_authentication_token_expiration"))))
                fetched = self._parse_time(meta.get("fetched_at"))
                if expiry is None or fetched is None or expiry <= fetched:
                    return "expiry_unknown"
            except (ValueError, TypeError, AttributeError):
                return "expiry_invalid"
        try:
            warn = max(0, int(values.get("TOKEN_EXPIRY_WARN_DAYS", "7")))
        except ValueError:
            warn = 7
        if (expiry - datetime.now(timezone.utc)).total_seconds() <= warn * 86400:
            return "expiry_due"
        return "ok"

    def tunnel_config_state(self) -> tuple[bool, str]:
        """隧道設定是否就緒；回 (就緒, 缺什麼的文字)。

        必填 RENDEZVOUS，IDENTITY／KNOWN_HOSTS 要是存在的檔案（本人決定 3：
        金鑰維持在 ~llmgw/.ssh）。文字不含值，只寫鍵名。
        """
        values = parse_env_file(self.tunnel_env_file)
        if self.tunnel_follow_configured():
            missing = []
            identity = values.get("IDENTITY")
            if not identity or not os.path.isfile(identity):
                missing.append("IDENTITY")
            if not values.get("TUNNEL_USER") and "@" not in values.get("RENDEZVOUS", ""):
                missing.append("TUNNEL_USER")
            source = ("GATEWAY_SOURCE_REPO", "GATEWAY_SOURCE_PATH", "GATEWAY_GITHUB_KEY_FILE")
            static_ready = bool(values.get("RENDEZVOUS") and values.get("KNOWN_HOSTS")
                                and os.path.isfile(values["KNOWN_HOSTS"]))
            if not all(values.get(k) for k in source) and not static_ready and self.tunnel_follow_state()[0] != "ok":
                missing.append("FOLLOW_FILE／GATEWAY_SOURCE")
            return not missing, "、".join(missing)
        missing: list[str] = []
        if not values.get("RENDEZVOUS"):
            missing.append("RENDEZVOUS")
        for name in ("IDENTITY", "KNOWN_HOSTS"):
            value = values.get(name)
            if not value:
                missing.append(name)
            elif not os.path.isfile(value):
                missing.append(f"{name}（檔案不在）")
        if missing:
            return False, "、".join(missing)
        return True, ""

    def child_env(self, **extra) -> dict:
        """子行程的環境：這份 env 加 extra（值為 None 表示移除該變數）。

        **一律先移除 ``LLMGW_KEYS_PASSWORD``**（低-4）：那是解密密碼，只該經
        keys.pass／LoadCredential 給服務；操作者的 shell 若 export 過它，
        不該被 git／curl／gh／systemctl 全部繼承。要放行的呼叫方（sync）在
        extra 裡明確指名。
        """
        env = dict(self.env)
        env.pop(ENV_KEYS_PASSWORD, None)
        for name, value in extra.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = str(value)
        return env
