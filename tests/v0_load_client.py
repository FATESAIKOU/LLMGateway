"""#320 V-0.5：外部埠負載客戶端（只當客戶端；不起 lgwd、不碰服務）。

沿用 C-612（`tests/test_main_auth_rate_263.py`）的做法：producer 用 `Signer.headers` 簽好
HTTP/1.0 原始請求放進佇列，consumer 每筆開一條新連線送出並讀完回應。差別只有：

- 連線被拒（`ConnectionRefusedError`，例如 V-0.5 期間服務被 stop）**單獨計**，不算狀態碼
  （新連線被拒不是 503）；
- 錯誤只記型別名與次數，不記例外內容、不記標頭（金鑰不會進輸出）；
- 收到 SIGTERM／SIGINT 時乾淨結束，並仍然印出結果 JSON；
- 時間一律以整數奈秒（`time.time_ns()`）記，輸出不四捨五入；停止時刻由 `--stop-file` 給
  （內容是 `date +%s.%N` 的字串，解析成整數奈秒）。邊界規則：時間戳**等於**停止時刻算停止後。

用法：``python3 -m tests.v0_load_client --dir <準備目錄> --port <埠> --duration <秒> --concurrency N [--stop-file <檔>]``
（`--dir` 與 `--port` 也可由 `LGW_V0_DIR`、`LGW_V0_PORT` 給。）結束時印一行 JSON 到 stdout。
判定：``python3 -m tests.v0_load_client --judge <load.json>``，不通過的項目印到 stdout、exit 1。
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import queue
import re
import signal
import socket
import sys
import threading
import time

from tests.v0_prepare import ENV_DIR, ENV_PORT, V0_KEY_ID, load_signer

PRODUCERS = 4
DEFAULT_TARGET = "/v1/subscriptions"
# 排乾驗收的成功數下限（docs/deploy.md 8.18.1 斷言 1）：設計持續率 50/s（tests/test_auth_replay.py）
# × 停止前至少 60 秒（步驟 5 的時程）＝3000。不打折：低於設計率就不是 V-0.5 要量的負載。
DESIGN_RATE_PER_SECOND = 50
STOP_AFTER_SECONDS = 60
MIN_SUCCESS_BEFORE_STOP = DESIGN_RATE_PER_SECOND * STOP_AFTER_SECONDS

_EPOCH_RE = re.compile(r"(\d+)(?:\.(\d{1,9}))?")


def parse_epoch_ns(text: str) -> int:
    """`date +%s.%N` 的字串轉成整數奈秒（不經過 float，精度不丟）。"""
    m = _EPOCH_RE.fullmatch(text.strip())
    if m is None:
        raise ValueError("bad epoch string")
    return int(m.group(1)) * 10**9 + int((m.group(2) or "").ljust(9, "0"))


def count_before_stop(ok_ns: list, stop_ns: int) -> int:
    """成功請求數：完成時間**嚴格早於**停止時刻才算停止前（等於算停止後）。"""
    return sum(1 for t in ok_ns if t < stop_ns)


def error_windows_out(windows: dict) -> dict:
    """每種錯誤的首次／末次時間；`*_ns` 是精確整數，`first`／`last` 是同一值除以 1e9（不取整）。"""
    return {kind: {"first": a / 1e9, "last": b / 1e9, "first_ns": a, "last_ns": b}
            for kind, (a, b) in sorted(windows.items())}


def judge(result: dict, min_success: int = MIN_SUCCESS_BEFORE_STOP) -> list:
    """排乾判定（docs/deploy.md 8.18.1 斷言 1）：回傳不通過的項目；空清單＝通過。

    - 沒有停止時刻（沒給 `--stop-file`）→ 不通過（無法判斷「停止前」）。
    - 停止前成功數 < `min_success` → 不通過（零成功也不能當通過）。
    - 任何簽章類錯誤（`sign:*`）> 0 → 不通過（停損條件）。
    - 任何 503 → 不通過。
    - 任何錯誤種類的首次時間、或連線被拒的首次時間，**早於**停止時刻 → 不通過。
      邊界：首次時間等於停止時刻算停止後，可以通過。
    """
    stop_ns = result.get("stop_ns")
    if stop_ns is None:
        return ["no stop marker (--stop-file missing or empty)"]
    problems = []
    before = result.get("success_before_stop") or 0
    if before < min_success:
        problems.append(f"success_before_stop {before} < {min_success}")
    if result.get("signature_errors", 0) > 0:
        problems.append(f"signature_errors {result['signature_errors']} > 0")
    if "503" in result.get("statuses", {}):
        problems.append("503 present in statuses")
    for kind, window in result.get("error_window", {}).items():
        if window["first_ns"] < stop_ns:
            problems.append(f"{kind} first before stop")
    refused_first = result.get("refused_first_ns")
    if refused_first is not None and refused_first < stop_ns:
        problems.append("connection_refused before stop")
    return problems


def run(directory: str, port: int, duration: float, concurrency: int, target: str,
        host: str = "127.0.0.1", stop_file: str | None = None) -> dict:
    signer = load_signer(directory)
    stop = threading.Event()
    lock = threading.Lock()
    statuses: collections.Counter = collections.Counter()
    errors: collections.Counter = collections.Counter()
    # 每種錯誤第一次與最後一次出現的時刻（epoch 奈秒，time.time_ns()）；呼叫端拿它跟停止時刻比。
    windows: dict = {}
    ok_ns: list = []  # 每筆 200 的完成時刻（奈秒）；停止時刻要到結束時才讀，所以全部留著
    refused = 0
    refused_first_ns = None
    q: queue.Queue = queue.Queue(maxsize=256)

    def fail(kind: str) -> None:
        now = time.time_ns()
        with lock:
            errors[kind] += 1
            first, _ = windows.get(kind, (now, now))
            windows[kind] = (first, now)

    def producer() -> None:
        while not stop.is_set():
            try:
                headers = signer.headers(key_id=V0_KEY_ID, method="GET", target=target)
            except Exception as exc:  # 只記型別，不記內容（可能含路徑或金鑰片段）
                fail("sign:" + type(exc).__name__)
                return
            raw = ("GET " + target + " HTTP/1.0\r\n"
                   + "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n").encode("ascii")
            while not stop.is_set():
                try:
                    q.put(raw, timeout=0.1)
                    break
                except queue.Full:
                    pass

    def consumer() -> None:
        nonlocal refused, refused_first_ns
        while True:
            try:
                raw = q.get(timeout=0.1)
            except queue.Empty:
                if stop.is_set():
                    return
                continue
            # 停止後不再送佇列裡剩下的請求（否則每筆都要等 10 秒逾時，SIGTERM 之後會拖很久）。
            if stop.is_set():
                return
            try:
                with socket.create_connection((host, port), timeout=10) as sock:
                    sock.sendall(raw)
                    data = b""
                    while True:
                        part = sock.recv(65536)
                        if not part:
                            break
                        data += part
                now = time.time_ns()
                try:
                    code = int(data.split(b" ", 2)[1])
                except (IndexError, ValueError):
                    fail("bad_status_line")
                    continue
                with lock:
                    statuses[code] += 1
                    if code == 200:
                        ok_ns.append(now)
            except ConnectionRefusedError:
                now = time.time_ns()
                with lock:
                    refused += 1
                    if refused_first_ns is None:
                        refused_first_ns = now
            except OSError as exc:
                fail(type(exc).__name__)

    def request_stop(*_: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    # 讓呼叫端知道 SIGTERM 處理器已裝好（測試等這一行再送訊號）。
    print("v0_load_client: ready", file=sys.stderr, flush=True)
    threads = [threading.Thread(target=producer, daemon=True) for _ in range(PRODUCERS)]
    threads += [threading.Thread(target=consumer, daemon=True) for _ in range(concurrency)]
    start = time.monotonic()
    for t in threads:
        t.start()
    stop.wait(duration)
    stop.set()
    for t in threads:
        t.join(timeout=30)
    elapsed = time.monotonic() - start
    if any(t.is_alive() for t in threads):
        fail("thread_stuck")

    stop_ns = None
    if stop_file is not None:
        try:
            with open(stop_file, encoding="ascii") as f:
                stop_ns = parse_epoch_ns(f.read())
        except FileNotFoundError:
            stop_ns = None

    total_ok = statuses[200]
    return {
        "elapsed_s": round(elapsed, 3),
        "requests": sum(statuses.values()) + refused + sum(errors.values()),
        "statuses": {str(code): n for code, n in sorted(statuses.items())},
        "errors": dict(sorted(errors.items())),
        # 連線被切斷類（伺服器 RST）與回應格式錯誤各自單列；它們同時也在 errors 裡，不重複計入別處。
        "connection_reset": errors.get("ConnectionResetError", 0),
        "bad_status_line": errors.get("bad_status_line", 0),
        "error_window": error_windows_out(windows),
        "connection_refused": refused,
        "refused_first_ns": refused_first_ns,
        "signature_errors": sum(n for kind, n in errors.items() if kind.startswith("sign:")),
        "stop_ns": stop_ns,
        "success_before_stop": None if stop_ns is None else count_before_stop(ok_ns, stop_ns),
        "rate": round(total_ok / elapsed, 2) if elapsed > 0 else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="v0_load_client")
    parser.add_argument("--dir", default=os.environ.get(ENV_DIR))
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--concurrency", type=int, default=32)
    parser.add_argument("--target", default=DEFAULT_TARGET)
    parser.add_argument("--stop-file", default=None)
    parser.add_argument("--judge", default=None, help="讀 load.json 做排乾判定（不跑負載）")
    parser.add_argument("--min-success", type=int, default=MIN_SUCCESS_BEFORE_STOP)
    args = parser.parse_args(argv)
    if args.judge is not None:
        try:
            with open(args.judge, encoding="utf-8") as f:
                problems = judge(json.load(f), args.min_success)
        except (OSError, ValueError) as exc:
            print(f"v0_load_client: {type(exc).__name__}", file=sys.stderr)
            return 2
        for problem in problems:
            print("FAIL: " + problem)
        if not problems:
            print("PASS")
        return 1 if problems else 0
    port = args.port if args.port is not None else os.environ.get(ENV_PORT)
    if not args.dir or port is None:
        print(f"v0_load_client: need --dir/--port (or {ENV_DIR}/{ENV_PORT})", file=sys.stderr)
        return 2
    if args.concurrency < 1 or args.duration <= 0 or not args.target.startswith("/"):
        print("v0_load_client: bad --concurrency, --duration or --target", file=sys.stderr)
        return 2
    try:
        result = run(args.dir, int(port), args.duration, args.concurrency, args.target,
                     stop_file=args.stop_file)
    except (OSError, ValueError) as exc:
        print(f"v0_load_client: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
