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
#   - Mở rộng LTM14: chế độ chơi theo đội (Đỏ/Xanh, không tự cắn đồng đội),
#     3 vật phẩm hỗ trợ (Tăng tốc 2x, Khiên giáp, Mồi Vàng X2 điểm) và rơi mồi khi chết.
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
SHIELD_ITEM_TICKS = 120   # 6.0s at 20 Hz
SPEED_ITEM_TICKS = 100    # 5.0s at 20 Hz
DOUBLE_ITEM_TICKS = 160   # 8.0s at 20 Hz
RESPAWN_TICKS = 30
RESPAWN_MIN_LOCK = 10
MAX_ITEMS = 4
ITEM_TTL_TICKS = 300      # 15.0s before an untouched item rotates
MAX_LOOT_FOODS = 24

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

RED_TEAM_COLORS = [
    "#EF4444", "#F87171", "#FB7185", "#F43F5E",
    "#DC2626", "#FF6B6B", "#E11D48", "#FCA5A5",
]

BLUE_TEAM_COLORS = [
    "#38BDF8", "#60A5FA", "#3B82F6", "#22D3EE",
    "#0EA5E9", "#818CF8", "#06B6D4", "#93C5FD",
]


@dataclass
class SnakePlayer:
    player_id: int
    name: str
    color: str
    team: int = protocol.TEAM_NONE
    alive: bool = True
    heading: int = protocol.DIR_RIGHT
    body: list[tuple[int, int]] = field(default_factory=list)
    score: int = 0
    kills: int = 0
    foods_eaten: int = 0
    shield_ticks: int = SHIELD_TICKS
    speed_ticks: int = 0
    double_ticks: int = 0
    respawn_ticks: int = 0
    turn_queue: deque = field(default_factory=lambda: deque(maxlen=2))

    def to_dict(self) -> dict:
        resp_sec = max(1, math.ceil(self.respawn_ticks / 20)) if not self.alive and self.respawn_ticks > 0 else 0
        return {
            "player_id": self.player_id,
            "alive": self.alive,
            "heading": self.heading,
            "shield": self.shield_ticks > 0,
            "boost": self.speed_ticks > 0,
            "double_score": self.double_ticks > 0,
            "team": self.team,
            "respawn_sec": min(15, resp_sec),
            "score": self.score,
            "body": list(self.body) if self.alive else [],
        }


class SnakeEngine:
    """Pure 60x40 multiplayer snake state machine with zero network I/O."""

    def __init__(
        self,
        rng: random.Random | None = None,
        move_stride: int = 2,
        wrap_walls: bool = True,
        self_collision: bool | None = None,
        auto_respawn: bool = False,
    ):
        self.rng = rng or random.Random()
        self.move_stride = max(1, int(move_stride))
        self.wrap_walls = bool(wrap_walls)
        self.self_collision = (not self.wrap_walls) if self_collision is None else bool(self_collision)
        self.auto_respawn = bool(auto_respawn)
        self.tick: int = 0
        self.snakes: dict[int, SnakePlayer] = {}
        self.foods: list[tuple[int, int]] = []
        self.items: list[tuple[int, int, int]] = []
        self._item_ttls: dict[tuple[int, int], int] = {}
        self.team_scores: dict[int, int] = {protocol.TEAM_RED: 0, protocol.TEAM_BLUE: 0}
        self._pending_events: list[dict] = []
        self._foods_dirty: bool = False
        self._items_dirty: bool = False
        self._replenish_foods()
        self._spawn_item()
        self._spawn_item()

    def _occupied_cells(self, exclude_pid: int | None = None) -> set[tuple[int, int]]:
        occ: set[tuple[int, int]] = set(self.foods)
        for ix, iy, _ in self.items:
            occ.add((ix, iy))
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

    def _spawn_item(self) -> bool:
        if len(self.items) >= MAX_ITEMS:
            return False
        occ = self._occupied_cells()
        for _ in range(150):
            ix = self.rng.randrange(2, GRID_W - 2)
            iy = self.rng.randrange(2, GRID_H - 2)
            if (ix, iy) not in occ:
                itype = self.rng.choice(protocol.VALID_ITEMS)
                self.items.append((ix, iy, itype))
                self._item_ttls[(ix, iy)] = ITEM_TTL_TICKS
                return True
        return False

    def _find_safe_spawn(self, pid: int) -> tuple[list[tuple[int, int]], int]:
        occ = self._occupied_cells(exclude_pid=pid)
        other_heads = [s.body[0] for opid, s in self.snakes.items() if opid != pid and s.alive and s.body]

        def valid_candidate(hx: int, hy: int, d: int, min_head_dist: int) -> list[tuple[int, int]] | None:
            dx, dy = protocol.DIR_VECTORS[d]
            cells = [(hx - i * dx, hy - i * dy) for i in range(3)]
            for cx, cy in cells:
                if not (0 <= cx < GRID_W and 0 <= cy < GRID_H) or (cx, cy) in occ:
                    return None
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
        s.speed_ticks = 0
        s.double_ticks = 0
        s.respawn_ticks = 0
        s.turn_queue.clear()

    def _pick_color(self, pid: int, team: int) -> str:
        if team == protocol.TEAM_RED:
            return RED_TEAM_COLORS[pid % len(RED_TEAM_COLORS)]
        if team == protocol.TEAM_BLUE:
            return BLUE_TEAM_COLORS[pid % len(BLUE_TEAM_COLORS)]
        return PLAYER_COLORS[pid % len(PLAYER_COLORS)]

    def _add_score(self, s: SnakePlayer, points: int) -> None:
        s.score = min(65535, s.score + points)
        if s.team in self.team_scores:
            self.team_scores[s.team] += points

    def add_player(self, name: str, team: int = protocol.TEAM_NONE) -> int:
        if team not in (protocol.TEAM_NONE, protocol.TEAM_RED, protocol.TEAM_BLUE):
            team = protocol.TEAM_NONE
        used = set(self.snakes.keys())
        free_ids = [pid for pid in range(MAX_PLAYERS) if pid not in used]
        if not free_ids:
            raise ValueError("Arena already has 16 players")
        pid = free_ids[0]
        s = SnakePlayer(player_id=pid, name=name, color=self._pick_color(pid, team), team=team)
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
        if self.auto_respawn and s.respawn_ticks > RESPAWN_TICKS - RESPAWN_MIN_LOCK:
            return False
        self._spawn_snake(s)
        self._pending_events.append({"op": protocol.EV_SPAWN, "player_id": player_id, "snake": s.to_dict()})
        return True

    @staticmethod
    def _are_teammates(a: SnakePlayer, b: SnakePlayer) -> bool:
        return a.team != protocol.TEAM_NONE and a.team == b.team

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
        items_changed = self._items_dirty
        self._items_dirty = False
        kills: list[tuple[int, int]] = []
        feed_events: list[str] = []

        newly_active: set[int] = set()
        if self.auto_respawn:
            for pid, s in self.snakes.items():
                if not s.alive:
                    if s.respawn_ticks > 0:
                        s.respawn_ticks -= 1
                    if s.respawn_ticks == 0:
                        self._spawn_snake(s)
                        newly_active.add(pid)
                        events.append({"op": protocol.EV_SPAWN, "player_id": pid, "snake": s.to_dict()})

        food_set = set(self.foods)
        item_map: dict[tuple[int, int], int] = {(ix, iy): itype for ix, iy, itype in self.items}
        claimed_foods: set[tuple[int, int]] = set()
        claimed_items: set[tuple[int, int]] = set()
        old_heads: dict[int, tuple[int, int]] = {}
        old_bodies: dict[int, list[tuple[int, int]]] = {}
        stationary_pids: set[int] = set()
        proposals: dict[int, tuple[int, tuple[int, int], bool, int | None, list[tuple[int, int]], bool]] = {}

        normal_move_tick = (self.move_stride <= 1) or (self.tick % self.move_stride == 1)

        for pid, s in self.snakes.items():
            if not s.alive or pid in newly_active:
                continue
            was_boosted = s.speed_ticks > 0
            if not was_boosted and not normal_move_tick:
                stationary_pids.add(pid)
                continue

            old_heads[pid] = s.body[0]
            old_bodies[pid] = list(s.body)
            was_shielded = s.shield_ticks > 0
            dec = 1 if (was_boosted or self.move_stride <= 1) else self.move_stride
            if s.shield_ticks > 0:
                s.shield_ticks = max(0, s.shield_ticks - dec)
            if s.double_ticks > 0:
                s.double_ticks = max(0, s.double_ticks - dec)
            if s.speed_ticks > 0:
                s.speed_ticks = max(0, s.speed_ticks - 1)

            next_dir = s.turn_queue.popleft() if s.turn_queue else s.heading
            s.heading = next_dir
            dx, dy = protocol.DIR_VECTORS[next_dir]
            if self.wrap_walls:
                nhx = (s.body[0][0] + dx) % GRID_W
                nhy = (s.body[0][1] + dy) % GRID_H
                in_bounds = True
            else:
                nhx = s.body[0][0] + dx
                nhy = s.body[0][1] + dy
                in_bounds = 0 <= nhx < GRID_W and 0 <= nhy < GRID_H

            ate_food = in_bounds and (nhx, nhy) in food_set and (nhx, nhy) not in claimed_foods
            if ate_food:
                claimed_foods.add((nhx, nhy))

            picked_item: int | None = None
            if in_bounds and (nhx, nhy) in item_map and (nhx, nhy) not in claimed_items:
                picked_item = item_map[(nhx, nhy)]
                claimed_items.add((nhx, nhy))

            grew = ate_food or (picked_item == protocol.ITEM_GOLD)
            new_body = [(nhx, nhy)] + (list(s.body) if grew else list(s.body[:-1]))
            proposals[pid] = (next_dir, (nhx, nhy), ate_food, picked_item, new_body, was_shielded)

        dead_pids: set[int] = set()
        kill_credits: dict[int, int] = {}

        for pid, (_, new_head, _, _, new_body, was_shielded) in proposals.items():
            s = self.snakes[pid]
            nhx, nhy = new_head
            if not self.wrap_walls and not (0 <= nhx < GRID_W and 0 <= nhy < GRID_H):
                dead_pids.add(pid)
                continue
            if self.self_collision and new_head in new_body[1:]:
                dead_pids.add(pid)
                continue
            if was_shielded:
                continue

            # Collisions against other moving snakes
            for opid, (_, other_head, _, _, other_body, other_shielded) in proposals.items():
                if opid == pid or other_shielded:
                    continue
                other_s = self.snakes[opid]
                if self._are_teammates(s, other_s):
                    continue
                if new_head == other_head:
                    dead_pids.add(pid)
                    break
                if new_head == old_heads[opid] and other_head == old_heads[pid]:
                    dead_pids.add(pid)
                    break
                if new_head in other_body[1:]:
                    dead_pids.add(pid)
                    kill_credits[opid] = kill_credits.get(opid, 0) + 1
                    kills.append((opid, pid))
                    break

            # Collisions against stationary snakes (normal snakes on even ticks)
            if pid not in dead_pids:
                for opid in stationary_pids:
                    other_s = self.snakes[opid]
                    if other_s.shield_ticks > 0 or self._are_teammates(s, other_s):
                        continue
                    if new_head in other_s.body:
                        dead_pids.add(pid)
                        kill_credits[opid] = kill_credits.get(opid, 0) + 1
                        kills.append((opid, pid))
                        break

        explicit_score_pids: set[int] = set()

        for pid, (direction, new_head, ate_food, picked_item, new_body, _) in proposals.items():
            s = self.snakes[pid]
            if pid in dead_pids:
                dead_body = old_bodies.get(pid, [])
                s.alive = False
                s.body = []
                s.shield_ticks = 0
                s.speed_ticks = 0
                s.double_ticks = 0
                s.respawn_ticks = RESPAWN_TICKS
                s.turn_queue.clear()
                events.append({
                    "op": protocol.EV_DEAD,
                    "player_id": pid,
                    "respawn_sec": max(1, math.ceil(RESPAWN_TICKS / 20)),
                })
                # Loot drop: scatter 2..5 food pellets along dead snake body
                if dead_body and len(food_set) < MAX_LOOT_FOODS:
                    drop_count = min(5, max(2, len(dead_body) // 3))
                    step_idx = max(1, len(dead_body) // drop_count)
                    live_occ = set(item_map.keys())
                    for opid, os in self.snakes.items():
                        if opid != pid and os.alive:
                            live_occ.update(os.body)
                    for cell in dead_body[::step_idx][:drop_count]:
                        if len(food_set) >= MAX_LOOT_FOODS:
                            break
                        if cell not in food_set and cell not in live_occ:
                            food_set.add(cell)
                            food_changed = True
                continue

            s.body = new_body
            grew = ate_food or (picked_item == protocol.ITEM_GOLD)
            gained_pts = 0

            if ate_food and new_head in food_set:
                food_set.remove(new_head)
                pts = 20 if s.double_ticks > 0 else 10
                self._add_score(s, pts)
                gained_pts += pts
                s.foods_eaten += 1
                food_changed = True

            if picked_item is not None and new_head in item_map:
                item_map.pop(new_head, None)
                self._item_ttls.pop(new_head, None)
                items_changed = True
                if picked_item == protocol.ITEM_SPEED:
                    s.speed_ticks = SPEED_ITEM_TICKS
                    feed_events.append(f"{s.name} nhặt ⚡ Tăng tốc (5s)")
                elif picked_item == protocol.ITEM_SHIELD:
                    s.shield_ticks = max(s.shield_ticks, SHIELD_ITEM_TICKS)
                    feed_events.append(f"{s.name} nhặt 🛡️ Khiên giáp (6s)")
                elif picked_item == protocol.ITEM_GOLD:
                    pts = 60 if s.double_ticks > 0 else 30
                    self._add_score(s, pts)
                    gained_pts += pts
                    s.double_ticks = DOUBLE_ITEM_TICKS
                    feed_events.append(f"{s.name} nhặt ⭐ Mồi Vàng (+{pts}, X2 8s)")

            events.append({
                "op": protocol.EV_MOVE,
                "player_id": pid,
                "direction": direction,
                "grew": grew,
                "shield": s.shield_ticks > 0,
                "boost": s.speed_ticks > 0,
                "double_score": s.double_ticks > 0,
            })

            # Sync exact score whenever points gained differed from default +10 on grew
            expected_delta_pts = 10 if grew else 0
            if gained_pts != expected_delta_pts:
                explicit_score_pids.add(pid)

        score_changes: list[tuple[int, int]] = []
        for kpid, count in kill_credits.items():
            ks = self.snakes.get(kpid)
            if ks is None:
                continue
            per_kill = 50 if ks.double_ticks > 0 else 25
            ks.kills += count
            self._add_score(ks, per_kill * count)
            explicit_score_pids.add(kpid)
            score_changes.append((kpid, ks.score))

        for kpid, vpid in kills:
            ks = self.snakes.get(kpid)
            vs = self.snakes.get(vpid)
            if ks and vs:
                per_kill = 50 if ks.double_ticks > 0 else 25
                feed_events.append(f"{ks.name} hạ gục {vs.name} (+{per_kill})")

        for spid in sorted(explicit_score_pids):
            sp = self.snakes.get(spid)
            if sp is not None:
                events.append({"op": protocol.EV_SCORE, "player_id": spid, "score": sp.score})
                if not any(p == spid for p, _ in score_changes):
                    score_changes.append((spid, sp.score))

        if food_changed:
            self.foods = list(food_set)
        if self._replenish_foods():
            food_changed = True

        # Rebuild items, expire stale items, and periodically spawn fresh power-ups
        if items_changed:
            self.items = [(ix, iy, itype) for (ix, iy), itype in item_map.items()]
        expired_coords = []
        for coord in list(self._item_ttls):
            if coord not in item_map:
                self._item_ttls.pop(coord, None)
                continue
            self._item_ttls[coord] -= 1
            if self._item_ttls[coord] <= 0:
                expired_coords.append(coord)
        if expired_coords:
            for coord in expired_coords:
                self._item_ttls.pop(coord, None)
                item_map.pop(coord, None)
            self.items = [(ix, iy, itype) for (ix, iy), itype in item_map.items()]
            items_changed = True

        if self.tick % 45 == 0 and len(self.items) < 3:
            if self._spawn_item():
                items_changed = True

        if items_changed:
            events.append({"op": protocol.EV_ITEMS, "player_id": 0, "items": list(self.items)})

        return {
            "tick": self.tick,
            "foods": list(self.foods),
            "food_changed": food_changed,
            "items": list(self.items),
            "items_changed": items_changed,
            "events": events,
            "score_changes": score_changes,
            "kills": kills,
            "feed_events": feed_events,
            "team_scores": {
                "red": self.team_scores[protocol.TEAM_RED],
                "blue": self.team_scores[protocol.TEAM_BLUE],
            },
        }

    def snapshot_dict(self) -> dict:
        return {
            "tick": self.tick,
            "foods": list(self.foods),
            "items": list(self.items),
            "snakes": [self.snakes[pid].to_dict() for pid in sorted(self.snakes)],
        }

    def scoreboard_list(self) -> list[dict]:
        rows = [
            {
                "player_id": s.player_id,
                "name": s.name,
                "color": s.color,
                "team": s.team,
                "score": s.score,
                "kills": s.kills,
                "alive": s.alive,
                "length": len(s.body) if s.alive else 0,
            }
            for s in self.snakes.values()
        ]
        rows.sort(key=lambda r: (-r["score"], -r["kills"], r["name"]))
        return rows

    def scoreboard_payload(self) -> dict:
        return {
            "players": self.scoreboard_list(),
            "teams": {
                "red": self.team_scores[protocol.TEAM_RED],
                "blue": self.team_scores[protocol.TEAM_BLUE],
            },
        }


def buoc(trang_thai: SnakeEngine, cac_huong: dict[int, int] | None = None) -> dict:
    """Hàm bước mô phỏng thuần túy theo đặc tả LTM14."""
    return trang_thai.step(cac_huong)
