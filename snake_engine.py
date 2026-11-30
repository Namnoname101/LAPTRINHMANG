#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - LÕI MÔ PHỎNG RẮN SĂN MỒI 20 NHỊP/GIÂY (LOGIC THUẦN TÚY)
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Trương Công Quảng Đại (M06)
# Tệp mã nguồn   : snake_engine.py
# Lệnh kiểm tra  : python -m unittest tests.test_engine -v
# Nguồn gốc mã   :
#   - Tuân thủ kiến trúc "logic thuần – vỏ vào ra" của Chương 6, 7: toàn bộ
#     mô phỏng chạy thuần túy trên cấu trúc dữ liệu bộ nhớ, không chạm socket.
# ==============================================================================
"""Authoritative 60x40 multiplayer snake simulation (20 Hz fixed-tick)."""
from collections import deque
from dataclasses import dataclass, field
import math
import random

import protocol

GRID_W = protocol.GRID_W
GRID_H = protocol.GRID_H
MAX_PLAYERS = protocol.MAX_PLAYERS
SHIELD_TICKS = 20
RESPAWN_TICKS = 30
RESPAWN_MIN_LOCK = 10

OPPOSITE_DIR = {
    protocol.DIR_UP: protocol.DIR_DOWN,
    protocol.DIR_DOWN: protocol.DIR_UP,
    protocol.DIR_LEFT: protocol.DIR_RIGHT,
    protocol.DIR_RIGHT: protocol.DIR_LEFT,
}

PLAYER_COLORS = [
    "#22C55E", "#38BDF8", "#F97316", "#E879F9",
    "#FACC15", "#FB7185", "#2DD4BF", "#A78BFA",
    "#4ADE80", "#60A5FA", "#FB923C", "#F472B6",
    "#A3E635", "#34D399", "#FBBF24", "#C084FC",
]


@dataclass
class SnakePlayer:
    player_id: int
    name: str
    color: str
    alive: bool = True
    heading: int = protocol.DIR_RIGHT
    body: list[tuple[int, int]] = field(default_factory=list)
    score: int = 0
    kills: int = 0
    foods_eaten: int = 0
    shield_ticks: int = SHIELD_TICKS
    respawn_ticks: int = 0
    turn_queue: deque = field(default_factory=lambda: deque(maxlen=2))

    def to_dict(self) -> dict:
        resp_sec = max(1, math.ceil(self.respawn_ticks / 20)) if not self.alive and self.respawn_ticks > 0 else 0
        return {
            "player_id": self.player_id,
            "alive": self.alive,
            "heading": self.heading,
            "shield": self.shield_ticks > 0,
            "respawn_sec": min(15, resp_sec),
            "score": self.score,
            "body": list(self.body) if self.alive else [],
        }


class SnakeEngine:
    """Pure 60x40 multiplayer snake state machine with zero network I/O."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.tick: int = 0
        self.snakes: dict[int, SnakePlayer] = {}
        self.foods: list[tuple[int, int]] = []
        self._pending_events: list[dict] = []
        self._foods_dirty: bool = False
        self._replenish_foods()

    def _occupied_cells(self, exclude_pid: int | None = None) -> set[tuple[int, int]]:
        occ: set[tuple[int, int]] = set(self.foods)
        for pid, s in self.snakes.items():
            if pid != exclude_pid and s.alive:
                occ.update(s.body)
        return occ

    def _target_food_count(self) -> int:
        return max(5, min(16, len(self.snakes) + 3))

    def _replenish_foods(self) -> bool:
        target = self._target_food_count()
        if len(self.foods) >= target:
            return False
        occ = self._occupied_cells()
        changed = False
        attempts = 0
        while len(self.foods) < target and attempts < 400:
            attempts += 1
            fx = self.rng.randrange(GRID_W)
            fy = self.rng.randrange(GRID_H)
            if (fx, fy) not in occ:
                self.foods.append((fx, fy))
                occ.add((fx, fy))
                changed = True
        if len(self.foods) < target:
            free = [
                (x, y)
                for y in range(GRID_H)
                for x in range(GRID_W)
                if (x, y) not in occ
            ]
            self.rng.shuffle(free)
            for cell in free[: target - len(self.foods)]:
                self.foods.append(cell)
                changed = True
        return changed

    def _find_safe_spawn(self, pid: int) -> tuple[list[tuple[int, int]], int]:
        occ = self._occupied_cells(exclude_pid=pid)
        other_heads = [s.body[0] for opid, s in self.snakes.items() if opid != pid and s.alive and s.body]

        def valid_candidate(hx: int, hy: int, d: int, min_head_dist: int) -> list[tuple[int, int]] | None:
            dx, dy = protocol.DIR_VECTORS[d]
            cells = [(hx - i * dx, hy - i * dy) for i in range(3)]
            for cx, cy in cells:
                if not (0 <= cx < GRID_W and 0 <= cy < GRID_H) or (cx, cy) in occ:
                    return None
            # Prefer room in front so new spawn does not immediately hit a wall
            fx, fy = hx + dx * 2, hy + dy * 2
            if min_head_dist > 0 and not (0 <= fx < GRID_W and 0 <= fy < GRID_H):
                return None
            for ox, oy in other_heads:
                if abs(hx - ox) + abs(hy - oy) < min_head_dist:
                    return None
            return cells

        for min_dist in (6, 3, 0):
            margin = 4 if min_dist > 0 else 2
            for _ in range(200):
                hx = self.rng.randrange(margin, GRID_W - margin)
                hy = self.rng.randrange(margin, GRID_H - margin)
                d = self.rng.randrange(4)
                cells = valid_candidate(hx, hy, d, min_dist)
                if cells is not None:
                    return cells, d

        for hy in range(GRID_H):
            for hx in range(GRID_W):
                for d in range(4):
                    cells = valid_candidate(hx, hy, d, 0)
                    if cells is not None:
                        return cells, d
        raise RuntimeError("No space left on grid to spawn snake")

    def _spawn_snake(self, s: SnakePlayer) -> None:
        body, heading = self._find_safe_spawn(s.player_id)
        s.body = body
        s.heading = heading
        s.alive = True
        s.shield_ticks = SHIELD_TICKS
        s.respawn_ticks = 0
        s.turn_queue.clear()

    def add_player(self, name: str) -> int:
        used = set(self.snakes.keys())
        free_ids = [pid for pid in range(MAX_PLAYERS) if pid not in used]
        if not free_ids:
            raise ValueError("Arena already has 16 players")
        pid = free_ids[0]
        s = SnakePlayer(player_id=pid, name=name, color=PLAYER_COLORS[pid % len(PLAYER_COLORS)])
        self._spawn_snake(s)
        self.snakes[pid] = s
        if self._replenish_foods():
            self._foods_dirty = True
        self._pending_events.append({"op": protocol.EV_SPAWN, "player_id": pid, "snake": s.to_dict()})
        return pid

    def remove_player(self, player_id: int) -> bool:
        if player_id not in self.snakes:
            return False
        self.snakes.pop(player_id)
        self._pending_events = [ev for ev in self._pending_events if ev.get("player_id") != player_id]
        self._pending_events.append({"op": protocol.EV_LEAVE, "player_id": player_id})
        return True

    def queue_input(self, player_id: int, direction: int) -> bool:
        if direction not in protocol.DIR_VECTORS:
            return False
        s = self.snakes.get(player_id)
        if s is None or not s.alive:
            return False
        base_dir = s.turn_queue[-1] if s.turn_queue else s.heading
        if direction == base_dir or direction == OPPOSITE_DIR[base_dir]:
            return False
        if len(s.turn_queue) < s.turn_queue.maxlen:
            s.turn_queue.append(direction)
            return True
        return False

    def request_respawn(self, player_id: int) -> bool:
        s = self.snakes.get(player_id)
        if s is None or s.alive:
            return False
        if s.respawn_ticks > RESPAWN_TICKS - RESPAWN_MIN_LOCK:
            return False
        self._spawn_snake(s)
        self._pending_events.append({"op": protocol.EV_SPAWN, "player_id": player_id, "snake": s.to_dict()})
        return True

    def step(self, inputs: dict[int, int] | None = None) -> dict:
        self.tick += 1
        if inputs:
            for pid, d in inputs.items():
                self.queue_input(pid, d)

        events: list[dict] = []
        for ev in self._pending_events:
            if ev["op"] == protocol.EV_SPAWN and ev["player_id"] in self.snakes:
                ev = {"op": protocol.EV_SPAWN, "player_id": ev["player_id"], "snake": self.snakes[ev["player_id"]].to_dict()}
            events.append(ev)
        self._pending_events.clear()
        food_changed = self._foods_dirty
        self._foods_dirty = False
        kills: list[tuple[int, int]] = []

        # Snakes waiting to respawn tick down; auto-respawned snakes enter at end of this tick's respawn check
        newly_active: set[int] = set()
        for pid, s in self.snakes.items():
            if not s.alive:
                if s.respawn_ticks > 0:
                    s.respawn_ticks -= 1
                if s.respawn_ticks == 0:
                    self._spawn_snake(s)
                    newly_active.add(pid)
                    events.append({"op": protocol.EV_SPAWN, "player_id": pid, "snake": s.to_dict()})

        food_set = set(self.foods)
        claimed_foods: set[tuple[int, int]] = set()
        old_heads: dict[int, tuple[int, int]] = {}
        proposals: dict[int, tuple[int, tuple[int, int], bool, list[tuple[int, int]], bool]] = {}

        for pid, s in self.snakes.items():
            if not s.alive or pid in newly_active:
                continue
            old_heads[pid] = s.body[0]
            was_shielded = s.shield_ticks > 0
            if s.shield_ticks > 0:
                s.shield_ticks -= 1
            next_dir = s.turn_queue.popleft() if s.turn_queue else s.heading
            s.heading = next_dir
            dx, dy = protocol.DIR_VECTORS[next_dir]
            nhx, nhy = s.body[0][0] + dx, s.body[0][1] + dy
            in_bounds = 0 <= nhx < GRID_W and 0 <= nhy < GRID_H
            ate = in_bounds and (nhx, nhy) in food_set and (nhx, nhy) not in claimed_foods
            if ate:
                claimed_foods.add((nhx, nhy))
            new_body = [(nhx, nhy)] + (list(s.body) if ate else list(s.body[:-1]))
            proposals[pid] = (next_dir, (nhx, nhy), ate, new_body, was_shielded)

        dead_pids: set[int] = set()
        kill_credits: dict[int, int] = {}

        for pid, (_, new_head, _, new_body, was_shielded) in proposals.items():
            nhx, nhy = new_head
            if not (0 <= nhx < GRID_W and 0 <= nhy < GRID_H):
                dead_pids.add(pid)
                continue
            if new_head in new_body[1:]:
                dead_pids.add(pid)
                continue
            if was_shielded:
                continue
            # Check collision against other active snakes (non-shielded)
            for opid, (_, other_head, _, other_body, other_shielded) in proposals.items():
                if opid == pid or other_shielded:
                    continue
                if new_head == other_head:
                    dead_pids.add(pid)
                    break
                if new_head == old_heads[opid] and other_head == old_heads[pid]:
                    # 0-gap direct head-on swap: mutual crash, no kill bonus
                    dead_pids.add(pid)
                    break
                if new_head in other_body[1:]:
                    dead_pids.add(pid)
                    kill_credits[opid] = kill_credits.get(opid, 0) + 1
                    kills.append((opid, pid))
                    break
            if pid not in dead_pids:
                # Also check against newly spawned snakes on the board if unshielded (newly_active always shielded)
                for opid in newly_active:
                    os = self.snakes[opid]
                    if os.alive and os.shield_ticks == 0 and new_head in os.body:
                        dead_pids.add(pid)
                        break

        for pid, (direction, new_head, ate, new_body, _) in proposals.items():
            s = self.snakes[pid]
            if pid in dead_pids:
                s.alive = False
                s.body = []
                s.shield_ticks = 0
                s.respawn_ticks = RESPAWN_TICKS
                s.turn_queue.clear()
                events.append({
                    "op": protocol.EV_DEAD,
                    "player_id": pid,
                    "respawn_sec": max(1, math.ceil(RESPAWN_TICKS / 20)),
                })
                continue

            s.body = new_body
            if ate and new_head in food_set:
                food_set.remove(new_head)
                s.score = min(65535, s.score + 10)
                s.foods_eaten += 1
                food_changed = True
            events.append({
                "op": protocol.EV_MOVE,
                "player_id": pid,
                "direction": direction,
                "grew": ate,
                "shield": s.shield_ticks > 0,
            })

        score_changes: list[tuple[int, int]] = []
        for kpid, count in kill_credits.items():
            ks = self.snakes.get(kpid)
            if ks is None:
                continue
            ks.kills += count
            ks.score = min(65535, ks.score + 25 * count)
            score_changes.append((kpid, ks.score))
            events.append({"op": protocol.EV_SCORE, "player_id": kpid, "score": ks.score})

        if food_changed:
            self.foods = list(food_set)
        if self._replenish_foods():
            food_changed = True

        return {
            "tick": self.tick,
            "foods": list(self.foods),
            "food_changed": food_changed,
            "events": events,
            "score_changes": score_changes,
            "kills": kills,
        }

    def snapshot_dict(self) -> dict:
        return {
            "tick": self.tick,
            "foods": list(self.foods),
            "snakes": [self.snakes[pid].to_dict() for pid in sorted(self.snakes)],
        }

    def scoreboard_list(self) -> list[dict]:
        rows = [
            {
                "player_id": s.player_id,
                "name": s.name,
                "color": s.color,
                "score": s.score,
                "kills": s.kills,
                "alive": s.alive,
                "length": len(s.body) if s.alive else 0,
            }
            for s in self.snakes.values()
        ]
        rows.sort(key=lambda r: (-r["score"], -r["kills"], r["name"]))
        return rows


def buoc(trang_thai: SnakeEngine, cac_huong: dict[int, int] | None = None) -> dict:
    """Hàm bước mô phỏng thuần túy theo đặc tả LTM14."""
    return trang_thai.step(cac_huong)
