"""Independent background role table synchronizer."""
import logging
import json
import tempfile
import time
import os
import subprocess
import threading

from lgwd.rolesync_limits import FETCH_TIMEOUT

_LOG = logging.getLogger(__name__)
DEFAULT_INTERVAL = 600.0
# 兩次抓取（輪換表、名冊）各 FETCH_TIMEOUT，加啟動、解析、fsync 與終止的餘裕（C-5）。
DEFAULT_TIMEOUT = 2 * FETCH_TIMEOUT + 30

def default_script(env=None):
    e = os.environ if env is None else env
    return (e.get('LLMGW_PREFIX', '').rstrip('/') + '/opt/llmgateway/current/ops-scripts/role-sync')

class RoleSyncTimer:
    def __init__(self, script, interval=DEFAULT_INTERVAL, *, timeout=DEFAULT_TIMEOUT, env=None):
        self.script, self.interval, self.timeout = script, interval, timeout
        self.env = env
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._proc = None
        self._thread = None

    def _paths(self):
        env = os.environ if self.env is None else self.env
        directory = env.get('LLMGW_PREFIX', '').rstrip('/') + '/var/lib/llmgateway'
        return directory, os.path.join(directory, '.rolesync.status')

    def _status_identity(self):
        """status 檔的 (inode, mtime_ns, size)；沒有檔回 None。role-sync 用 rename 寫入，inode 會變。"""
        try:
            st = os.stat(self._paths()[1])
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _failure(self, reason):
        directory, path = self._paths()
        try:
            try:
                with open(path, encoding='utf-8') as f:
                    ever = json.load(f).get('ever_ok') is True
            except (OSError, ValueError, AttributeError):
                ever = False
            fd, tmp = tempfile.mkstemp(prefix='.rolesync-', dir=directory)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump({'ts': time.time(), 'ok': False, 'reason': reason, 'ever_ok': ever}, f)
                    f.flush(); os.fsync(f.fileno())
                os.chmod(tmp, 0o644)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
        except OSError:
            _LOG.warning('rolesync status write failed')

    def run_once(self):
        try:
            with self._lock:
                if self._stop.is_set(): return False
                before = self._status_identity()
                # stdout 丟棄；stderr 繼承進 journal（role-sync 只寫固定 warning，C-5）。
                self._proc = subprocess.Popen([self.script], env=self.env, stdout=subprocess.DEVNULL)
                proc = self._proc
            try:
                proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                # C-5：輪換表已在本輪寫入 status（例如只有名冊階段逾時）就不覆寫成功結果。
                if not self._stop.is_set() and self._status_identity() == before: self._failure("timeout")
                return False
            if proc.returncode == 0: return True
            # L-1：非零退出且 role-sync 沒有更新 status（例如寫 status 前就崩潰）→ 補寫一份失敗狀態。
            # reason 只含退出碼或訊號編號，不含子行程的任何輸出。
            if self._status_identity() == before and not self._stop.is_set():
                rc = proc.returncode
                self._failure('exit_%d' % rc if rc > 0 else 'signal_%d' % -rc)
            return False
        except OSError:
            _LOG.warning('rolesync spawn failed')
            if not self._stop.is_set(): self._failure('spawn_failed')
            return False
        finally:
            with self._lock: self._proc = None

    def _loop(self):
        while not self._stop.is_set():
            self.run_once()
            if self._stop.wait(self.interval): break

    def start(self):
        if self.interval <= 0 or (self._thread and self._thread.is_alive()): return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name='rolesync')
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._lock: proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=2)
            except subprocess.TimeoutExpired: proc.kill()
        if self._thread: self._thread.join(timeout=5)
