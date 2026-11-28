"""#352：V-0 負載客戶端的排乾判定與時間精度（純函式，不起 lgwd、不開網路）。

- 成功數下限：停止前成功數 < 3000（50/s × 60 秒）不能判通過；零成功也不行。
- 簽章類錯誤 > 0 不能判通過（停損）。
- 時間精度：輸出是整數奈秒，不取整；邊界「等於停止時刻算停止後」，停止前／後各差 1 ns 都要對。
"""

from __future__ import annotations

import unittest

from tests import v0_load_client as client

STOP = 1_700_000_000_123_456_789  # 任意一個帶奈秒尾數的停止時刻


def _result(**over) -> dict:
    base = {
        "statuses": {"200": 5000},
        "errors": {},
        "error_window": {},
        "connection_refused": 0,
        "refused_first_ns": None,
        "signature_errors": 0,
        "stop_ns": STOP,
        "success_before_stop": client.MIN_SUCCESS_BEFORE_STOP,
    }
    base.update(over)
    return base


class FloorTest(unittest.TestCase):
    def test_floor_is_design_rate_times_sixty_seconds(self):
        self.assertEqual(client.MIN_SUCCESS_BEFORE_STOP, 50 * 60)
        self.assertEqual(client.MIN_SUCCESS_BEFORE_STOP, 3000)

    def test_one_below_the_floor_fails_and_the_floor_itself_passes(self):
        below = _result(success_before_stop=client.MIN_SUCCESS_BEFORE_STOP - 1)
        self.assertTrue(client.judge(below), "2999 筆不能判通過")
        self.assertEqual(client.judge(_result()), [])

    def test_zero_successes_never_pass_even_with_no_errors(self):
        problems = client.judge(_result(success_before_stop=0, statuses={}))
        self.assertTrue(problems)
        self.assertIn("success_before_stop 0", problems[0])

    def test_no_stop_marker_is_a_failure_not_a_pass(self):
        self.assertTrue(client.judge(_result(stop_ns=None, success_before_stop=None)))


class SignatureTest(unittest.TestCase):
    def test_any_signature_error_blocks_pass_even_with_enough_successes(self):
        problems = client.judge(_result(signature_errors=1, errors={"sign:ValueError": 1}))
        self.assertTrue(any("signature_errors" in p for p in problems), problems)

    def test_signature_error_after_stop_still_blocks(self):
        # 簽章錯誤與停止時刻無關：只要有就不能判通過。
        window = {"first_ns": STOP + 10**9, "last_ns": STOP + 10**9}
        problems = client.judge(_result(signature_errors=2,
                                        errors={"sign:ValueError": 2},
                                        error_window={"sign:ValueError": window}))
        self.assertTrue(any("signature_errors" in p for p in problems), problems)


class BoundaryTest(unittest.TestCase):
    def test_success_exactly_at_stop_counts_as_after_stop(self):
        ok = [STOP - 1, STOP, STOP + 1]
        self.assertEqual(client.count_before_stop(ok, STOP), 1)

    def test_success_one_ns_either_side_of_stop(self):
        self.assertEqual(client.count_before_stop([STOP - 1], STOP), 1)
        self.assertEqual(client.count_before_stop([STOP + 1], STOP), 0)

    def test_error_first_exactly_at_stop_is_after_stop_and_passes(self):
        window = {"first_ns": STOP, "last_ns": STOP + 5}
        self.assertEqual(client.judge(_result(error_window={"ConnectionResetError": window})), [])

    def test_error_first_one_ns_before_stop_fails(self):
        window = {"first_ns": STOP - 1, "last_ns": STOP + 5}
        problems = client.judge(_result(error_window={"ConnectionResetError": window}))
        self.assertTrue(any("ConnectionResetError first before stop" in p for p in problems), problems)

    def test_error_first_one_ns_after_stop_passes(self):
        window = {"first_ns": STOP + 1, "last_ns": STOP + 5}
        self.assertEqual(client.judge(_result(error_window={"bad_status_line": window})), [])

    def test_refused_before_stop_fails_and_after_stop_passes(self):
        self.assertTrue(client.judge(_result(refused_first_ns=STOP - 1, connection_refused=3)))
        self.assertEqual(client.judge(_result(refused_first_ns=STOP, connection_refused=3)), [])

    def test_503_fails(self):
        problems = client.judge(_result(statuses={"200": 5000, "503": 1}))
        self.assertTrue(any("503" in p for p in problems), problems)


class PrecisionTest(unittest.TestCase):
    def test_parse_epoch_ns_keeps_all_nine_digits(self):
        self.assertEqual(client.parse_epoch_ns("1700000000.123456789\n"), 1_700_000_000_123_456_789)
        self.assertEqual(client.parse_epoch_ns("1700000000.5"), 1_700_000_000_500_000_000)
        self.assertEqual(client.parse_epoch_ns("1700000000"), 1_700_000_000_000_000_000)

    def test_parse_epoch_ns_rejects_garbage(self):
        for bad in ("", "1.2.3", "abc", "1700000000.1234567890", "-1.0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                client.parse_epoch_ns(bad)

    def test_error_windows_are_exact_integers_not_rounded(self):
        # 不取整：奈秒尾數 789 必須原樣保留；first 是同一個值除以 1e9，沒有另外四捨五入。
        ns = 1_700_000_000_123_456_789
        out = client.error_windows_out({"ConnectionResetError": (ns, ns + 1)})["ConnectionResetError"]
        self.assertEqual(out["first_ns"], ns)
        self.assertEqual(out["last_ns"], ns + 1)
        self.assertEqual(out["first"], ns / 1e9)
        self.assertEqual(out["last"], (ns + 1) / 1e9)


if __name__ == "__main__":
    unittest.main()
