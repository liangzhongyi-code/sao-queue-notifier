import base64
import json
import os
import socket
import tempfile
import unittest

import bot


class TestSaoQueueNotifier(unittest.TestCase):
    def test_normalize_mention(self):
        self.assertEqual(bot.normalize_mention(""), "")
        self.assertEqual(bot.normalize_mention("123456789012345678"), "<@123456789012345678>")
        self.assertEqual(bot.normalize_mention("  <@123456789012345678>  "), "<@123456789012345678>")
        self.assertEqual(bot.normalize_mention("@here"), "@here")
        self.assertEqual(bot.normalize_mention("@everyone"), "@everyone")

    def test_parse_pos_variants(self):
        self.assertEqual(bot.parse_pos("355", ""), 355)
        self.assertEqual(bot.parse_pos(42, ""), 42)
        self.assertEqual(bot.parse_pos("", "第 1 層 自動 練功排隊 第 340 位 六頭鎖鏈康尼"), 340)
        self.assertEqual(bot.parse_pos("", "系統排隊中 第 12 位"), 12)
        self.assertIsNone(bot.parse_pos("", "傷害排行榜 第 3 位 玩家A"))
        self.assertIsNone(bot.parse_pos(True, ""))

    def test_config_persistence_and_live_update(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            cfg = bot.BotConfig(
                host="127.0.0.1",
                port=18765,
                discord_webhook_url="https://discord.com/api/webhooks/1/abc",
                discord_mention="123456789012345678",
                report_mode="milestone",
            )
            cfg.save_file(cfg_path)
            loaded = bot.BotConfig.load_file(cfg_path)
            self.assertEqual(loaded.discord_mention, "<@123456789012345678>")
            self.assertEqual(loaded.report_mode, "milestone")

            events = []
            tracker = bot.QueueTracker(
                config=loaded,
                status_file=os.path.join(tmpdir, "status.json"),
                notifier=lambda **kw: events.append(kw) or True,
            )
            tracker.record_update({"pos": "220", "raw": "練功排隊 第 220 位"}, now_ts=1_700_000_000.0)
            self.assertEqual(tracker.next_notify_pos, 200)

            tracker.update_config(bot.BotConfig(report_mode="interval", report_interval_sec=30))
            self.assertIsNone(tracker.next_notify_pos)
            self.assertEqual(tracker.config.report_mode, "interval")

    def test_interval_state_transitions_and_notifications(self):
        events = []

        def fake_notifier(**kwargs):
            events.append(kwargs)
            return True

        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, "queue_status.json")
            cfg = bot.BotConfig(report_mode="interval", report_interval_sec=60, alert_threshold=10, stale_timeout_sec=180, finish_confirm_sec=8)
            tracker = bot.QueueTracker(config=cfg, status_file=status_path, notifier=fake_notifier)

            t0 = 1_700_000_000.0
            res = tracker.record_update({"pos": "100", "raw": "練功排隊 第 100 位", "title": "SAO"}, now_ts=t0)
            self.assertEqual(res["mode"], "queuing")
            self.assertEqual(len(events), 1)
            self.assertIn("開始監控", events[-1]["title"])

            tracker.record_update({"pos": "90", "raw": "練功排隊 第 90 位", "title": "SAO"}, now_ts=t0 + 60)
            tracker.check_periodic(now_ts=t0 + 65)
            self.assertEqual(len(events), 2)
            self.assertIn("第 90 位", events[-1]["title"])
            self.assertFalse(events[-1]["mention"])

            tracker.record_update({"pos": "8", "raw": "練功排隊 第 8 位", "title": "SAO"}, now_ts=t0 + 120)
            self.assertEqual(len(events), 3)
            self.assertIn("即將排到", events[-1]["title"])
            self.assertTrue(events[-1]["mention"])

            tracker.check_periodic(now_ts=t0 + 120 + cfg.stale_timeout_sec + 5)
            self.assertEqual(len(events), 4)
            self.assertIn("超過時限未收到", events[-1]["title"])
            self.assertTrue(events[-1]["mention"])

            t_rec = t0 + 120 + cfg.stale_timeout_sec + 20
            tracker.record_update({"pos": "5", "raw": "練功排隊 第 5 位", "title": "SAO"}, now_ts=t_rec)
            self.assertEqual(len(events), 5)
            self.assertIn("已恢復", events[-1]["title"])

            tracker.record_update({"pos": "", "raw": "讀取中...", "title": "SAO"}, now_ts=t_rec + 2)
            self.assertEqual(tracker.mode, "queuing")
            self.assertEqual(len(events), 5)

            tracker.check_periodic(now_ts=t_rec + 2 + cfg.finish_confirm_sec + 1)
            self.assertEqual(tracker.mode, "idle")
            self.assertEqual(len(events), 6)
            self.assertIn("排隊完成", events[-1]["title"])
            self.assertTrue(events[-1]["mention"])

            with open(status_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["mode"], "idle")

    def test_milestone_notifications(self):
        self.assertEqual(bot.calc_next_notify_pos(350), 300)
        self.assertEqual(bot.calc_next_notify_pos(300), 200)
        self.assertEqual(bot.calc_next_notify_pos(224), 200)
        self.assertEqual(bot.calc_next_notify_pos(201), 200)
        self.assertEqual(bot.calc_next_notify_pos(200), 100)
        self.assertEqual(bot.calc_next_notify_pos(150), 100)
        self.assertEqual(bot.calc_next_notify_pos(100), 50)
        self.assertEqual(bot.calc_next_notify_pos(75), 50)
        self.assertEqual(bot.calc_next_notify_pos(50), 40)
        self.assertEqual(bot.calc_next_notify_pos(49), 40)
        self.assertEqual(bot.calc_next_notify_pos(40), 30)
        self.assertEqual(bot.calc_next_notify_pos(30), 20)
        self.assertEqual(bot.calc_next_notify_pos(20), 10)
        self.assertEqual(bot.calc_next_notify_pos(11), 10)
        self.assertIsNone(bot.calc_next_notify_pos(10))
        self.assertIsNone(bot.calc_next_notify_pos(3))

        events = []
        with tempfile.TemporaryDirectory() as tmpdir:
            tracker = bot.QueueTracker(
                config=bot.BotConfig(report_mode="milestone"),
                status_file=os.path.join(tmpdir, "queue_status.json"),
                notifier=lambda **kw: events.append(kw) or True,
            )
            t = 1_700_000_000.0
            tracker.record_update({"pos": "248", "raw": "練功排隊 第 248 位"}, now_ts=t)
            self.assertEqual(len(events), 1)
            self.assertEqual(tracker.next_notify_pos, 200)

            for p in [240, 220, 205, 201]:
                t += 70
                tracker.record_update({"pos": str(p), "raw": f"練功排隊 第 {p} 位"}, now_ts=t)
                tracker.check_periodic(now_ts=t + 5)
            self.assertEqual(len(events), 1)

            t += 30
            tracker.record_update({"pos": "200", "raw": "練功排隊 第 200 位"}, now_ts=t)
            self.assertEqual(len(events), 2)
            self.assertIn("第 200 位", events[-1]["title"])
            self.assertEqual(tracker.next_notify_pos, 100)

            t += 60
            tracker.record_update({"pos": "99", "raw": "練功排隊 第 99 位"}, now_ts=t)
            self.assertEqual(len(events), 3)
            self.assertIn("第 99 位", events[-1]["title"])
            self.assertEqual(tracker.next_notify_pos, 50)

            for p in [80, 60, 51]:
                t += 30
                tracker.record_update({"pos": str(p), "raw": f"練功排隊 第 {p} 位"}, now_ts=t)
            self.assertEqual(len(events), 3)

            for p, expected_next in [(50, 40), (40, 30), (30, 20), (20, 10), (10, None)]:
                t += 30
                tracker.record_update({"pos": str(p), "raw": f"練功排隊 第 {p} 位"}, now_ts=t)
                self.assertEqual(tracker.next_notify_pos, expected_next)
            self.assertEqual(len(events), 8)
            self.assertIn("即將排到", events[-1]["title"])
            self.assertTrue(events[-1]["mention"])

            t += 20
            tracker.record_update({"pos": "5", "raw": "練功排隊 第 5 位"}, now_ts=t)
            self.assertEqual(len(events), 8)

    def test_server_websocket_and_http(self):
        events = []
        with tempfile.TemporaryDirectory() as tmpdir:
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()

            server = bot.QueueBotServer(
                config=bot.BotConfig(host="127.0.0.1", port=port),
                status_file=os.path.join(tmpdir, "status.json"),
                notifier=lambda **kw: events.append(kw) or True,
            )
            server.start()
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=3)
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                s.sendall(
                    (
                        f"GET / HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        f"Upgrade: websocket\r\n"
                        f"Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        f"Sec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("ascii")
                )
                hdr = s.recv(4096).decode("ascii")
                self.assertIn("101 Switching Protocols", hdr)

                payload = json.dumps({"pos": "222", "raw": "練功排隊 第 222 位"}).encode("utf-8")
                mask = os.urandom(4)
                masked = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
                s.sendall(bytes([0x81, 0x80 | len(payload)]) + mask + masked)
                ack_raw = s.recv(4096)
                ack = json.loads(ack_raw[2:].decode("utf-8"))
                self.assertTrue(ack["ok"])
                self.assertEqual(ack["pos"], 222)
                s.close()

                s2 = socket.create_connection(("127.0.0.1", port), timeout=3)
                s2.sendall(f"GET /status HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode("ascii"))
                resp = s2.recv(8192).decode("utf-8")
                s2.close()
                self.assertIn("200 OK", resp)
                body = json.loads(resp.split("\r\n\r\n", 1)[1])
                self.assertEqual(body["latest"]["pos"], 222)
                self.assertEqual(body["next_notify_pos"], 200)
                self.assertEqual(len(events), 1)
            finally:
                server.stop()


if __name__ == "__main__":
    unittest.main()
