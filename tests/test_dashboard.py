# -*- coding: utf-8 -*-
"""合成事件测试：不读取真实玩家日志，不发任何游戏输入。"""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.request import urlopen

from autoplayer.dashboard import STALE_SECONDS, collect_status, make_server


def ev(kind, data=None, epoch=None):
    return {"kind": kind, "data": data or {}, "epoch": time.time() if epoch is None else epoch,
            "ts_local": "2000-01-01 12:00:00"}


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runs = self.root / "runs"
        self.run = self.runs / "run_demo_1200"
        self.run.mkdir(parents=True)
        self.stop = self.root / "STOP"

    def write(self, events, raw=""):
        (self.run / "events.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + raw + "\n", encoding="utf-8")

    def test_running_phase_round_and_bid(self):
        now = time.time()
        self.write([
            ev("init", {"partner": "游云", "venue": "奇珍之夜", "build": "TEST", "params": {}}, now),
            ev("state", {"screen": "bidding", "round": 1, "timer": 40, "funds": 1000000}, now),
            ev("choose_info", {"round": 1, "option_title": "分类询价"}, now),
            ev("place_bid", {"round": 1, "amount": 123000, "estimate": 160000, "cap": 140000,
                             "reason": "档位=普通"}, now),
        ])
        s = collect_status(self.runs, [self.stop], now)
        self.assertEqual((s["mode"], s["phase"]), ("running", "place_bid"))
        self.assertEqual((s["partner"], s["venue"], s["round"], s["funds"]), ("游云", "奇珍之夜", 1, 1000000))
        self.assertEqual((s["estimate"], s["cap"]), (160000, 140000))
        self.assertEqual(s["rounds"][0]["choice"], "分类询价")
        self.assertFalse(s["stop"]["active"])

    def test_attempt_and_confirmation_are_separate(self):
        now = time.time()
        self.write([
            ev("init", {"partner": "游云"}, now),
            ev("place_bid", {"round": 1, "amount": 100000, "estimate": 110000, "cap": 105000,
                             "reason": "档位=中栏确证"}, now),
            ev("bid_attempted", {"round": 1, "amount": 100000}, now),
            ev("bid_confirmed", {"round": 1, "amount": 100000, "latency_s": 1.2}, now),
        ])
        s = collect_status(self.runs, [self.stop], now)
        self.assertEqual(s["phase"], "bid_confirmed")
        self.assertEqual(s["rounds"][0]["tier"], "中栏确证")
        self.assertEqual(s["rounds"][0]["confirmed"], 100000)
        self.assertEqual((s["last_attempt"], s["last_confirmed"]), (100000, 100000))

    def test_stop_wins_over_running_log(self):
        now = time.time()
        self.stop.write_text("合成暂停原因", encoding="utf-8")
        self.write([ev("init", {}), ev("state", {"screen": "bidding", "round": 2, "timer": 20, "funds": 500000}, now)])
        s = collect_status(self.runs, [self.stop], now)
        self.assertEqual((s["mode"], s["phase"]), ("paused", "paused"))
        self.assertTrue(s["stop"]["active"])
        self.assertEqual(s["stop"]["reason"], "合成暂停原因")

    def test_stale_not_shown_as_running(self):
        old = time.time() - STALE_SECONDS - 5
        self.write([ev("init", {}), ev("state", {"screen": "bidding", "round": 2, "timer": 20, "funds": 1}, old)])
        s = collect_status(self.runs, [self.stop], time.time())
        self.assertEqual(s["mode"], "stale")
        self.assertTrue(s["stale"])
        self.assertIn("未更新", s["description"])

    def test_completed_and_error_finish(self):
        now = time.time()
        self.write([ev("init", {}), ev("finish", {"status": "completed", "last_attempt": 5000,
                                                    "last_confirmed": 5000, "result": {"price": 5000}}, now)])
        s = collect_status(self.runs, [self.stop], now)
        self.assertEqual((s["mode"], s["finish_status"]), ("completed", "completed"))
        self.assertEqual((s["last_attempt"], s["last_confirmed"]), (5000, 5000))
        self.assertEqual(s["result"]["price"], 5000)
        self.write([ev("finish", {"status": "stopped_unconfirmed_bid", "last_attempt": 9000,
                                    "last_confirmed": 5000}, now)])
        s = collect_status(self.runs, [self.stop], now)
        self.assertEqual(s["mode"], "error")
        self.assertIn("unconfirmed", s["description"])

    def test_no_runs_idle_and_corrupt_lines_ignored(self):
        self.assertEqual(collect_status(self.runs, [self.stop])["mode"], "idle")
        (self.run / "events.jsonl").write_text("{bad json}\n"+json.dumps(ev("init", {}))+"\n", encoding="utf-8")
        self.assertEqual(collect_status(self.runs, [self.stop])["phase"], "init")

    def test_http_is_read_only_and_self_contained(self):
        now = time.time()
        self.write([ev("init", {"partner": "游云", "venue": "奇珍之夜"}), ev("state", {
            "screen": "bidding", "round": 1, "timer": 30, "funds": 1000000}, now)])
        server = make_server("127.0.0.1", 0, self.runs, [self.stop], stale_seconds=1000)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        self.assertEqual(data["partner"], "游云")
        self.assertEqual(data["mode"], "running")
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            html = r.read().decode("utf-8")
        self.assertIn("竞拍自动助手", html)
        self.assertIn("/api/status", html)
        self.assertNotIn("https://", html)

    def test_old_init_only_smoke_run_does_not_mask_real_game(self):
        now = time.time()
        self.write([ev("init", {"partner": "游云"}), ev("state", {"screen": "hall", "funds": 100}, now)])
        smoke = self.runs / "run_demo_1300"
        smoke.mkdir()
        (smoke / "events.jsonl").write_text(json.dumps(ev("init", {"venue": "安禾信拍"}, now - 60))+"\n", encoding="utf-8")
        s = collect_status(self.runs, [], now)
        self.assertEqual(s["run"], self.run.name)
        self.assertEqual(s["partner"], "游云")


if __name__ == "__main__":
    unittest.main()
