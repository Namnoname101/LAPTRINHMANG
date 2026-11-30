import os
import random
import tempfile
import unittest

import protocol
import snake_engine
import leaderboard_store


class TestSnakeEngine(unittest.TestCase):
    def test_add_and_remove_16_players_capacity(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(42))
        pids = [eng.add_player(f"P{i}") for i in range(16)]
        self.assertEqual(len(set(pids)), 16)
        with self.assertRaises(ValueError):
            eng.add_player("P16")
        self.assertTrue(eng.remove_player(pids[3]))
        self.assertFalse(eng.remove_player(pids[3]))
        reused = eng.add_player("P_new")
        self.assertEqual(reused, pids[3])

    def test_safe_spawn_no_overlap(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(7))
        for i in range(16):
            eng.add_player(f"Bot{i}")
        snap = eng.snapshot_dict()
        seen = set()
        for s in snap["snakes"]:
            self.assertTrue(s["alive"])
            self.assertEqual(len(s["body"]), 3)
            for cx, cy in s["body"]:
                self.assertTrue(0 <= cx < snake_engine.GRID_W)
                self.assertTrue(0 <= cy < snake_engine.GRID_H)
                self.assertNotIn((cx, cy), seen)
                seen.add((cx, cy))
        for fx, fy in snap["foods"]:
            self.assertNotIn((fx, fy), seen)

    def test_180_reversal_and_rapid_turn_buffer(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(1), move_stride=1)
        pid = eng.add_player("Alice")
        s = eng.snakes[pid]
        s.body = [(20, 20), (19, 20), (18, 20)]
        s.heading = protocol.DIR_RIGHT
        s.turn_queue.clear()

        # Direct 180 reversal ignored
        self.assertFalse(eng.queue_input(pid, protocol.DIR_LEFT))
        eng.step()
        self.assertEqual(s.body[0], (21, 20))
        self.assertEqual(s.heading, protocol.DIR_RIGHT)

        # Rapid Right -> Up -> Left within 1 tick executes Up on tick+1 and Left on tick+2 safely
        self.assertTrue(eng.queue_input(pid, protocol.DIR_UP))
        self.assertTrue(eng.queue_input(pid, protocol.DIR_LEFT))
        eng.step()
        self.assertTrue(s.alive)
        self.assertEqual(s.body[0], (21, 19))
        eng.step()
        self.assertTrue(s.alive)
        self.assertEqual(s.body[0], (20, 19))

    def test_food_growth_and_replenish(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(3))
        pid = eng.add_player("Hungry")
        s = eng.snakes[pid]
        s.body = [(10, 10), (9, 10), (8, 10)]
        s.heading = protocol.DIR_RIGHT
        s.turn_queue.clear()
        eng.foods = [(11, 10), (30, 30), (31, 30), (32, 30), (33, 30)]

        res = eng.step()
        self.assertTrue(res["food_changed"])
        self.assertEqual(len(s.body), 4)
        self.assertEqual(s.score, 10)
        self.assertGreaterEqual(len(eng.foods), 5)

    def test_wall_collision_death_and_auto_respawn(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(5), wrap_walls=False, auto_respawn=True)
        pid = eng.add_player("Wall")
        s = eng.snakes[pid]
        s.body = [(59, 10), (58, 10), (57, 10)]
        s.heading = protocol.DIR_RIGHT
        s.turn_queue.clear()
        s.shield_ticks = 0

        res = eng.step()
        self.assertFalse(s.alive)
        self.assertEqual(s.body, [])
        self.assertTrue(any(ev["op"] == protocol.EV_DEAD and ev["player_id"] == pid for ev in res["events"]))

        # Wait until respawn completes
        spawned = False
        for _ in range(snake_engine.RESPAWN_TICKS + 2):
            r = eng.step()
            if any(ev["op"] == protocol.EV_SPAWN and ev["player_id"] == pid for ev in r["events"]):
                spawned = True
                break
        self.assertTrue(spawned)
        self.assertTrue(s.alive)
        self.assertGreater(s.shield_ticks, 0)

    def test_body_collision_kill_bonus_and_head_on(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(11))
        p0 = eng.add_player("Victim")
        p1 = eng.add_player("Killer")
        s0, s1 = eng.snakes[p0], eng.snakes[p1]
        s0.shield_ticks = 0
        s1.shield_ticks = 0
        s0.body = [(10, 10), (9, 10), (8, 10)]
        s0.heading = protocol.DIR_RIGHT
        s1.body = [(11, 9), (11, 10), (11, 11), (11, 12)]
        s1.heading = protocol.DIR_UP
        eng.foods = [(50, 35), (51, 35), (52, 35), (53, 35), (54, 35)]

        res = eng.step()
        self.assertFalse(s0.alive)
        self.assertTrue(s1.alive)
        self.assertEqual(s1.score, 25)
        self.assertEqual(s1.kills, 1)
        self.assertTrue(any(ev["op"] == protocol.EV_SCORE and ev["player_id"] == p1 and ev["score"] == 25 for ev in res["events"]))

        # Head-on collision kills both
        eng2 = snake_engine.SnakeEngine(rng=random.Random(12))
        a = eng2.add_player("A")
        b = eng2.add_player("B")
        eng2.snakes[a].shield_ticks = 0
        eng2.snakes[b].shield_ticks = 0
        eng2.snakes[a].body = [(10, 10), (9, 10), (8, 10)]
        eng2.snakes[a].heading = protocol.DIR_RIGHT
        eng2.snakes[b].body = [(12, 10), (13, 10), (14, 10)]
        eng2.snakes[b].heading = protocol.DIR_LEFT
        eng2.foods = [(50, 35), (51, 35), (52, 35), (53, 35), (54, 35)]
        eng2.step()
        self.assertFalse(eng2.snakes[a].alive)
        self.assertFalse(eng2.snakes[b].alive)

        # Adjacent 0-gap head-on swap kills both WITHOUT awarding kill bonus
        eng3 = snake_engine.SnakeEngine(rng=random.Random(13))
        x = eng3.add_player("X")
        y = eng3.add_player("Y")
        eng3.snakes[x].shield_ticks = 0
        eng3.snakes[y].shield_ticks = 0
        eng3.snakes[x].body = [(10, 10), (9, 10), (8, 10)]
        eng3.snakes[x].heading = protocol.DIR_RIGHT
        eng3.snakes[y].body = [(11, 10), (12, 10), (13, 10)]
        eng3.snakes[y].heading = protocol.DIR_LEFT
        eng3.foods = [(50, 35), (51, 35), (52, 35), (53, 35), (54, 35)]
        res3 = eng3.step()
        self.assertFalse(eng3.snakes[x].alive)
        self.assertFalse(eng3.snakes[y].alive)
        self.assertEqual(eng3.snakes[x].score, 0)
        self.assertEqual(eng3.snakes[y].score, 0)
        self.assertEqual(eng3.snakes[x].kills, 0)
        self.assertEqual(eng3.snakes[y].kills, 0)
        self.assertFalse(any(ev["op"] == protocol.EV_SCORE for ev in res3["events"]))

    def test_shielded_two_snakes_same_food_no_delta_desync(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(17))
        p0 = eng.add_player("Shielded")
        p1 = eng.add_player("Normal")
        s0, s1 = eng.snakes[p0], eng.snakes[p1]
        s0.shield_ticks = 10
        s1.shield_ticks = 0
        s0.body = [(9, 10), (8, 10), (7, 10)]
        s0.heading = protocol.DIR_RIGHT
        s1.body = [(11, 10), (12, 10), (13, 10)]
        s1.heading = protocol.DIR_LEFT
        eng.foods = [(10, 10), (40, 30), (41, 30), (42, 30), (43, 30)]

        cur = eng.snapshot_dict()
        cur = {"tick": cur["tick"], "server_ms": 0, "foods": cur["foods"], "snakes": {s["player_id"]: s for s in cur["snakes"]}}
        step_res = eng.step()
        pkt = protocol.pack_delta(step_res["tick"], [{"tick": step_res["tick"], "foods": step_res["foods"] if step_res["food_changed"] else None, "events": step_res["events"]}])
        dec = protocol.unpack_server_dgram(pkt)
        cur = protocol.apply_delta_step(cur, dec["steps"][0])

        snap = eng.snapshot_dict()
        exp = {s["player_id"]: s for s in snap["snakes"]}
        self.assertEqual(s0.score + s1.score, 10)
        self.assertEqual(cur["snakes"][p0]["score"], exp[p0]["score"])
        self.assertEqual(cur["snakes"][p1]["score"], exp[p1]["score"])
        self.assertEqual(cur["snakes"][p0]["body"], exp[p0]["body"])
        self.assertEqual(cur["snakes"][p1]["body"], exp[p1]["body"])

    def test_team_no_friendly_fire_and_team_scores(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(31), move_stride=1)
        r1 = eng.add_player("Red1", team=protocol.TEAM_RED)
        r2 = eng.add_player("Red2", team=protocol.TEAM_RED)
        b1 = eng.add_player("Blue1", team=protocol.TEAM_BLUE)
        for pid in (r1, r2, b1):
            eng.snakes[pid].shield_ticks = 0

        # Red1 crosses directly through teammate Red2 -> both survive!
        eng.snakes[r1].body = [(10, 10), (9, 10), (8, 10)]
        eng.snakes[r1].heading = protocol.DIR_RIGHT
        eng.snakes[r2].body = [(11, 9), (11, 10), (11, 11), (11, 12)]
        eng.snakes[r2].heading = protocol.DIR_UP
        # Blue1 crashes into Red2 -> Blue1 dies, Red2 & RED team get +25
        eng.snakes[b1].body = [(12, 11), (13, 11), (14, 11)]
        eng.snakes[b1].heading = protocol.DIR_LEFT
        eng.foods = [(50, 35), (51, 35), (52, 35), (53, 35), (54, 35)]
        eng.items = []

        eng.step()
        self.assertTrue(eng.snakes[r1].alive)
        self.assertTrue(eng.snakes[r2].alive)
        self.assertFalse(eng.snakes[b1].alive)
        self.assertEqual(eng.snakes[r2].score, 25)
        self.assertEqual(eng.team_scores[protocol.TEAM_RED], 25)
        self.assertEqual(eng.team_scores[protocol.TEAM_BLUE], 0)

    def test_powerups_speed_shield_gold_and_death_loot_drop(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(41), move_stride=2)
        p_fast = eng.add_player("Turbo")
        p_norm = eng.add_player("Normal")
        sf, sn = eng.snakes[p_fast], eng.snakes[p_norm]
        sf.shield_ticks = 0
        sn.shield_ticks = 0
        sf.body = [(10, 10), (9, 10), (8, 10)]
        sf.heading = protocol.DIR_RIGHT
        sn.body = [(10, 20), (9, 20), (8, 20)]
        sn.heading = protocol.DIR_RIGHT
        eng.foods = [(50, 35), (51, 35), (52, 35), (53, 35), (54, 35)]
        eng.items = [(11, 10, protocol.ITEM_SPEED), (13, 10, protocol.ITEM_GOLD)]

        # Tick 1 (odd): both move -> Turbo picks up SPEED at (11,10)
        eng.step()
        self.assertEqual(sf.body[0], (11, 10))
        self.assertEqual(sn.body[0], (11, 20))
        self.assertGreater(sf.speed_ticks, 0)

        # Tick 2 (even): ONLY Turbo moves (2x speed!), Normal stays at (11,20)
        eng.step()
        self.assertEqual(sf.body[0], (12, 10))
        self.assertEqual(sn.body[0], (11, 20))

        # Tick 3 (odd): Turbo reaches GOLD at (13,10) -> +30 pts, grows +1, double_ticks > 0
        eng.step()
        self.assertEqual(sf.body[0], (13, 10))
        self.assertEqual(sf.score, 30)
        self.assertEqual(len(sf.body), 4)
        self.assertGreater(sf.double_ticks, 0)

        # Death via enemy collision drops loot foods onto arena
        before_foods = len(eng.foods)
        sn.body = [(30, 20), (29, 20), (28, 20), (27, 20), (26, 20), (25, 20)]
        sn.heading = protocol.DIR_RIGHT
        sf.shield_ticks = 0
        sf.speed_ticks = 0
        sf.body = [(31, 19), (31, 20), (31, 21), (31, 22)]
        sf.heading = protocol.DIR_UP
        # Step until odd move tick (tick 4 even, tick 5 odd)
        eng.step()
        res_death = eng.step()
        self.assertFalse(sn.alive)
        self.assertTrue(res_death["food_changed"])
        self.assertGreater(len(eng.foods), before_foods)

    def test_wrap_walls_and_self_overlap_survive_only_enemy_kills(self):
        eng = snake_engine.SnakeEngine(rng=random.Random(61), move_stride=1)
        p0 = eng.add_player("Wrapper")
        p1 = eng.add_player("Enemy")
        s0, s1 = eng.snakes[p0], eng.snakes[p1]
        s0.shield_ticks = 0
        s1.shield_ticks = 0
        eng.foods = [(40, 30), (41, 30), (42, 30), (43, 30), (44, 30)]
        eng.items = []

        # 1. Cross right wall (59, 10) -> wraps to (0, 10), stays alive!
        s0.body = [(59, 10), (58, 10), (57, 10)]
        s0.heading = protocol.DIR_RIGHT
        s1.body = [(20, 20), (19, 20), (18, 20)]
        s1.heading = protocol.DIR_RIGHT
        eng.step()
        self.assertTrue(s0.alive)
        self.assertEqual(s0.body[0], (0, 10))

        # 2. Overlap own body -> stays alive!
        s0.body = [(10, 10), (11, 10), (11, 11), (10, 11), (9, 11), (9, 10)]
        s0.heading = protocol.DIR_DOWN  # moves onto (10, 11) which is own body
        eng.step()
        self.assertTrue(s0.alive)
        self.assertEqual(s0.body[0], (10, 11))

        # 3. Crash into enemy body -> dies!
        s0.body = [(20, 25), (19, 25), (18, 25)]
        s0.heading = protocol.DIR_RIGHT
        s1.body = [(21, 24), (21, 25), (21, 26), (21, 27)]
        s1.heading = protocol.DIR_UP
        eng.step()
        self.assertFalse(s0.alive)
        self.assertTrue(s1.alive)

    def test_delta_replay_matches_snapshot_for_200_ticks(self):
        rng = random.Random(99)
        eng = snake_engine.SnakeEngine(rng=rng)
        pids = [eng.add_player(f"S{i}") for i in range(8)]
        cur = eng.snapshot_dict()
        cur = {
            "tick": cur["tick"],
            "server_ms": 0,
            "foods": cur["foods"],
            "items": cur["items"],
            "snakes": {s["player_id"]: s for s in cur["snakes"]},
        }
        for _ in range(200):
            inputs = {pid: rng.randint(0, 3) for pid in pids if rng.random() < 0.35}
            step_res = eng.step(inputs)
            pkt = protocol.pack_delta(step_res["tick"], [{"tick": step_res["tick"], "foods": step_res["foods"] if step_res["food_changed"] else None, "events": step_res["events"]}])
            dec = protocol.unpack_server_dgram(pkt)
            cur = protocol.apply_delta_step(cur, dec["steps"][0])

        expected = eng.snapshot_dict()
        self.assertEqual(cur["tick"], expected["tick"])
        self.assertEqual(cur["foods"], expected["foods"])
        self.assertEqual(cur["items"], expected["items"])
        exp_map = {s["player_id"]: s for s in expected["snakes"]}
        self.assertEqual(set(cur["snakes"].keys()), set(exp_map.keys()))
        for pid, es in exp_map.items():
            cs = cur["snakes"][pid]
            self.assertEqual(cs["alive"], es["alive"])
            self.assertEqual(cs["score"], es["score"])
            self.assertEqual(cs["shield"], es["shield"])
            self.assertEqual(cs["boost"], es["boost"])
            self.assertEqual(cs["double_score"], es["double_score"])
            self.assertEqual(cs["body"], es["body"])

    def test_leaderboard_store_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "lb.db")
            store = leaderboard_store.LeaderboardStore(db)
            store.record_result("Alice", score=40, kills=1, foods=2)
            store.record_result("Bob", score=75, kills=3, foods=0)
            store.record_result("Alice", score=25, kills=0, foods=2)
            store.close()

            store2 = leaderboard_store.LeaderboardStore(db)
            top = store2.top(5)
            store2.close()
            self.assertEqual(len(top), 2)
            self.assertEqual(top[0]["name"], "Bob")
            self.assertEqual(top[0]["best_score"], 75)
            self.assertEqual(top[1]["name"], "Alice")
            self.assertEqual(top[1]["best_score"], 40)
            self.assertEqual(top[1]["total_kills"], 1)
            self.assertEqual(top[1]["total_foods"], 4)


if __name__ == "__main__":
    unittest.main()
