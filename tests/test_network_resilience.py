import os
import random
import subprocess
import sys
import threading
import time
import unittest

import protocol
import snake_engine
import snake_net
import snake_server


class TestNetworkResilience(unittest.TestCase):
    def test_interpolate_snakes_midpoint_and_gap_fallback(self):
        prev_s = {
            "tick": 10,
            "foods": [],
            "snakes": {
                0: {"player_id": 0, "alive": True, "heading": 1, "shield": False, "score": 0, "body": [(10, 5), (9, 5), (8, 5)]}
            },
        }
        curr_s = {
            "tick": 11,
            "foods": [],
            "snakes": {
                0: {"player_id": 0, "alive": True, "heading": 1, "shield": False, "score": 0, "body": [(11, 5), (10, 5), (9, 5)]}
            },
        }
        mid = snake_net.interpolate_snakes(prev_s, curr_s, 0.5)
        self.assertEqual(mid[0], [(10.5, 5.0), (9.5, 5.0), (8.5, 5.0)])

        # Gap > 1 tick falls back cleanly to exact curr_s without bad interpolation
        curr_gap = {**curr_s, "tick": 13}
        exact = snake_net.interpolate_snakes(prev_s, curr_gap, 0.5)
        self.assertEqual(exact[0], [(11.0, 5.0), (10.0, 5.0), (9.0, 5.0)])

        # Per-snake smooth interpolation across wrap boundary must NOT stretch across canvas
        prev_wrap = [(59, 10), (58, 10), (57, 10)]
        curr_wrap = [(0, 10), (59, 10), (58, 10)]
        curr_wrap_state = {
            "tick": 20, "foods": [], "items": [],
            "snakes": {0: {"player_id": 0, "alive": True, "heading": 1, "shield": False, "score": 0, "body": curr_wrap}},
        }
        now = 100.0
        motion = {0: (prev_wrap, curr_wrap, now - 0.05, 0.10)}
        res = snake_net.interpolate_snakes_smooth(curr_wrap_state, motion, now)
        # Head wrapped 59->0 so it snaps to 0.0 (not 29.5!), trailing segments glide smoothly!
        self.assertEqual(res[0][0], (0.0, 10.0))
        self.assertAlmostEqual(res[0][1][0], 58.5, places=6)
        self.assertAlmostEqual(res[0][1][1], 10.0, places=6)
        self.assertAlmostEqual(res[0][2][0], 57.5, places=6)
        self.assertAlmostEqual(res[0][2][1], 10.0, places=6)

    def test_state_tracker_drops_stale_recovers_missing_deltas_and_triggers_resync(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(21))
        p0 = eng.add_player("A")
        p1 = eng.add_player("B")
        tracker = snake_net.StateTracker()

        # Tick 1: initial STATE
        r1 = eng.step()
        s1_pkt = protocol.pack_state(eng.tick, 100, eng.foods, eng.snapshot_dict()["snakes"])
        res1 = tracker.process_packet(s1_pkt)
        self.assertTrue(res1["applied"])
        self.assertEqual(tracker.last_tick, 1)

        # Stale tick 1 packet again -> ignored and counted
        res_dup = tracker.process_packet(s1_pkt)
        self.assertFalse(res_dup["applied"])
        self.assertEqual(tracker.dropped_stale, 1)

        # Generate ticks 2, 3, 4; simulate ticks 2 and 3 lost, tick 4 DELTA arrives with 3-step window
        hist = []
        for _ in range(3):
            sr = eng.step()
            hist.append({"tick": sr["tick"], "foods": sr["foods"] if sr["food_changed"] else None, "events": sr["events"]})
        delta4_pkt = protocol.pack_delta(eng.tick, hist[-3:])
        res4 = tracker.process_packet(delta4_pkt)
        self.assertTrue(res4["applied"])
        self.assertEqual(tracker.last_tick, 4)

        # Check exact match with engine snapshot at tick 4
        snap4 = eng.snapshot_dict()
        _, curr, _, _ = tracker.render_snapshot()
        self.assertEqual(curr["tick"], 4)
        self.assertEqual(curr["snakes"][p0]["body"], snap4["snakes"][0]["body"])
        self.assertEqual(curr["snakes"][p1]["body"], snap4["snakes"][1]["body"])

        # Now skip 5 ticks (> 3-step window) -> tracker must NOT apply broken delta and must request resync
        hist2 = []
        for _ in range(5):
            sr = eng.step()
            hist2.append({"tick": sr["tick"], "foods": sr["foods"] if sr["food_changed"] else None, "events": sr["events"]})
        delta9_pkt = protocol.pack_delta(eng.tick, hist2[-3:])
        res9 = tracker.process_packet(delta9_pkt)
        self.assertFalse(res9["applied"])
        self.assertTrue(res9["needs_resync"])
        self.assertEqual(tracker.last_tick, 4)

        # Full STATE at tick 9 recovers immediately
        s9_pkt = protocol.pack_state(eng.tick, 500, eng.foods, eng.snapshot_dict()["snakes"])
        res9_ok = tracker.process_packet(s9_pkt)
        self.assertTrue(res9_ok["applied"])
        self.assertEqual(tracker.last_tick, 9)

    def test_live_client_plays_through_10_percent_loss_and_selftest(self):
        srv = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, db_path=":memory:", loss=0.0)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            ok, detail = snake_net.selftest_snake("127.0.0.1", srv.tcp_port, name="SelftestBot")
            self.assertTrue(ok, detail)

            client = snake_net.SnakeClientNet("127.0.0.1", srv.tcp_port, udp_port=srv.udp_port, loss=0.1, rng=random.Random(7))
            try:
                client.join("LossPlayer")
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    _, curr, _, metrics = client.render_snapshot()
                    if curr is not None and metrics["tick"] >= 15:
                        break
                    client.send_input(protocol.DIR_UP)
                    time.sleep(0.05)
                _, curr, _, metrics = client.render_snapshot()
                self.assertIsNotNone(curr)
                self.assertGreaterEqual(metrics["tick"], 10)
            finally:
                client.close()
        finally:
            srv.shutdown()
            t.join(timeout=3.0)

    def test_gui_selftest_cli(self):
        srv = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, db_path=":memory:")
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            proc = subprocess.run(
                [sys.executable, "snake_client_gui.py", "--host", "127.0.0.1", "--port", str(srv.tcp_port), "--ten", "GuiCli", "--selftest"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Đạt", proc.stdout)
        finally:
            srv.shutdown()
            t.join(timeout=3.0)

    def test_udp_chat_client_has_utf8_reconfigure_and_gui_lambda_safe(self):
        import pathlib
        ucc = pathlib.Path("udp_chat_client.py").read_text(encoding="utf-8")
        self.assertIn("sys.stdout.reconfigure", ucc)
        gui_src = pathlib.Path("snake_client_gui.py").read_text(encoding="utf-8")
        self.assertNotIn("lambda: _discover_err(str(exc))", gui_src)

    def test_format_own_chat_display(self):
        import snake_client_gui
        self.assertEqual(snake_client_gui.format_own_chat("MSG|all|xin chao"), "Bạn: xin chao")
        self.assertEqual(snake_client_gui.format_own_chat("MSG|Khoi|chao rieng"), "Bạn → Khoi (riêng): chao rieng")
        self.assertEqual(snake_client_gui.format_own_chat("TMSG|di giua"), "[Đội] Bạn: di giua")
        self.assertIsNone(snake_client_gui.format_own_chat("WHO"))

    def test_team_chat_command_items_and_smooth_motion_tracking(self):
        from udp_chat_client import to_command
        from gui_chat_client import hien_thi_tieng_viet

        self.assertEqual(to_command("!tap trung giua"), "TMSG|tap trung giua")
        self.assertEqual(hien_thi_tieng_viet("FROM|Dai|team|tap trung"), "[Đội] Dai: tap trung")

        srv = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, db_path=":memory:")
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            c1 = snake_net.SnakeClientNet("127.0.0.1", srv.tcp_port, udp_port=srv.udp_port)
            try:
                pid, _ = c1.join("RedRunner", team="RED")
                self.assertEqual(c1.team, protocol.TEAM_RED)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    _, curr, _, metrics = c1.render_snapshot()
                    if curr is not None and len(curr.get("items", [])) >= 1 and metrics["tick"] >= 3:
                        break
                    time.sleep(0.05)
                _, curr, _, metrics = c1.render_snapshot()
                self.assertIsNotNone(curr)
                self.assertGreaterEqual(len(curr.get("items", [])), 1)
                self.assertIn("team_scores", metrics)
                self.assertIn("feed", metrics)
            finally:
                c1.close()
        finally:
            srv.shutdown()
            t.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
