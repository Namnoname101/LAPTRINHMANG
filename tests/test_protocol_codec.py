import math
import unittest

import protocol


def _make_straight_snake(pid: int, hx: int, hy: int, dx: int, dy: int, length: int, heading: int, score: int = 0, alive: bool = True, shield: bool = False):
    body = [(hx + i * dx, hy + i * dy) for i in range(length)]
    return {
        "player_id": pid,
        "alive": alive,
        "heading": heading,
        "shield": shield,
        "respawn_sec": 0 if alive else 2,
        "score": score,
        "body": body if alive else [],
    }


class TestProtocolCodec(unittest.TestCase):
    def test_input_and_control_roundtrip(self):
        token = 0x123456789ABCDEF0
        raw_hello = protocol.pack_hello(token)
        self.assertEqual(protocol.unpack_client_dgram(raw_hello), {"type": protocol.MSG_HELLO, "token": token})

        raw_in = protocol.pack_input(token, 42, protocol.DIR_LEFT)
        self.assertLessEqual(len(raw_in), protocol.MAX_DGRAM)
        self.assertEqual(
            protocol.unpack_client_dgram(raw_in),
            {"type": protocol.MSG_INPUT, "token": token, "seq": 42, "direction": protocol.DIR_LEFT},
        )

        raw_ping = protocol.pack_ping(token, 7, 99887766)
        self.assertEqual(
            protocol.unpack_client_dgram(raw_ping),
            {"type": protocol.MSG_PING, "token": token, "seq": 7, "client_ts_ms": 99887766},
        )

        raw_pong = protocol.pack_pong(7, 99887766)
        self.assertEqual(
            protocol.unpack_server_dgram(raw_pong),
            {"type": protocol.MSG_PONG, "seq": 7, "client_ts_ms": 99887766},
        )

        raw_resync = protocol.pack_resync(token)
        self.assertEqual(protocol.unpack_client_dgram(raw_resync), {"type": protocol.MSG_RESYNC, "token": token})

    def test_state_pack_16_long_snakes_fits_under_1200_bytes(self):
        snakes = []
        for pid in range(16):
            # 16 snakes x 40 cells = 640 cells cleanly on 60x40 grid
            hx = (pid * 3) % 58
            snakes.append(_make_straight_snake(pid, hx, 0, 0, 1, 40, protocol.DIR_UP, score=pid * 15, shield=(pid % 2 == 0)))
        foods = [(i * 3 + 1, 39) for i in range(12)]
        pkt = protocol.pack_state(1234, 567890, foods, snakes)
        self.assertLessEqual(len(pkt), protocol.MAX_DGRAM)

        decoded = protocol.unpack_server_dgram(pkt)
        self.assertEqual(decoded["type"], protocol.MSG_STATE)
        self.assertEqual(decoded["tick"], 1234)
        self.assertEqual(decoded["server_ms"], 567890)
        self.assertEqual(decoded["foods"], foods)
        self.assertEqual(len(decoded["snakes"]), 16)
        for orig, dec in zip(snakes, decoded["snakes"]):
            self.assertEqual(dec["player_id"], orig["player_id"])
            self.assertEqual(dec["alive"], orig["alive"])
            self.assertEqual(dec["heading"], orig["heading"])
            self.assertEqual(dec["shield"], orig["shield"])
            self.assertEqual(dec["score"], orig["score"])
            self.assertEqual(dec["body"], orig["body"])

    def test_delta_pack_and_apply_matches_state(self):
        # Initial state at tick 10: snake 0 moving right, snake 1 moving down
        s0 = _make_straight_snake(0, 10, 10, -1, 0, 4, protocol.DIR_RIGHT, score=10, shield=True)
        s1 = _make_straight_snake(1, 20, 20, 0, -1, 3, protocol.DIR_DOWN, score=0, shield=False)
        state = {"tick": 10, "foods": [(11, 10), (30, 30)], "snakes": {0: s0, 1: s1}}

        # Tick 11: snake 0 eats (11,10) moving right -> grows to length 5, score=20; snake 1 moves down -> (20,21)
        step11 = {
            "tick": 11,
            "foods": [(15, 15), (30, 30)],
            "events": [
                {"op": protocol.EV_MOVE, "player_id": 0, "direction": protocol.DIR_RIGHT, "grew": True, "shield": False},
                {"op": protocol.EV_MOVE, "player_id": 1, "direction": protocol.DIR_DOWN, "grew": False, "shield": False},
                {"op": protocol.EV_SCORE, "player_id": 1, "score": 25},
            ],
        }
        # Tick 12: snake 1 dies, snake 2 spawns
        s2_spawn = _make_straight_snake(2, 5, 5, 0, 1, 3, protocol.DIR_UP, score=0, shield=True)
        step12 = {
            "tick": 12,
            "foods": None,  # unchanged
            "events": [
                {"op": protocol.EV_MOVE, "player_id": 0, "direction": protocol.DIR_DOWN, "grew": False, "shield": False},
                {"op": protocol.EV_DEAD, "player_id": 1, "respawn_sec": 2},
                {"op": protocol.EV_SPAWN, "player_id": 2, "snake": s2_spawn},
            ],
        }

        pkt = protocol.pack_delta(12, [step11, step12])
        self.assertLessEqual(len(pkt), protocol.MAX_DGRAM)
        decoded = protocol.unpack_server_dgram(pkt)
        self.assertEqual(decoded["type"], protocol.MSG_DELTA)
        self.assertEqual(decoded["latest_tick"], 12)
        self.assertEqual(len(decoded["steps"]), 2)

        cur = state
        for st in decoded["steps"]:
            cur = protocol.apply_delta_step(cur, st)

        self.assertEqual(cur["tick"], 12)
        self.assertEqual(cur["foods"], [(15, 15), (30, 30)])
        self.assertEqual(cur["snakes"][0]["body"], [(11, 11), (11, 10), (10, 10), (9, 10), (8, 10)])
        self.assertEqual(cur["snakes"][0]["score"], 20)
        self.assertFalse(cur["snakes"][1]["alive"])
        self.assertEqual(cur["snakes"][1]["body"], [])
        self.assertEqual(cur["snakes"][1]["score"], 25)
        self.assertEqual(cur["snakes"][2]["body"], [(5, 5), (5, 6), (5, 7)])
        self.assertTrue(cur["snakes"][2]["shield"])

    def test_corrupt_and_oversized_datagrams_rejected(self):
        with self.assertRaises(ValueError):
            protocol.unpack_client_dgram(b"")
        with self.assertRaises(ValueError):
            protocol.unpack_client_dgram(b"\x02\x00\x01")
        with self.assertRaises(ValueError):
            protocol.unpack_client_dgram(b"\x99" + b"\x00" * 20)
        with self.assertRaises(ValueError):
            protocol.unpack_client_dgram(b"\x02" + b"\x00" * 1300)
        with self.assertRaises(ValueError):
            protocol.unpack_server_dgram(b"\x10\x00\x00")
        with self.assertRaises(ValueError):
            protocol.pack_input(1, 1, 9)


if __name__ == "__main__":
    unittest.main()
