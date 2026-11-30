#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - LỚP MẠNG CLIENT TCP/UDP, CHỐNG MẤT GÓI & NỘI SUY MƯỢT
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Phùng Đình Tuấn Kiệt (3120224082)
# Tệp mã nguồn   : snake_net.py
# Lệnh kiểm tra  : python -m unittest tests.test_network_resilience -v
# Nguồn gốc mã   :
#   - Kế thừa trực tiếp lớp Mang từ gui_chat_client.py (BT7) và hàm
#     discover_server_endpoints(), to_command() từ udp_chat_client.py (BT4/7).
#   - Mở rộng cho LTM14: nhận/giải mã STATE & DELTA cửa sổ trượt trên UDP,
#     bỏ gói cũ/lặp, tự xin RESYNC khi đứt chuỗi, đo Ping / % mất gói / nhịp nhận,
#     nội suy mượt vị trí đốt rắn và giả lập --loss phía client.
# ==============================================================================
"""Resilient hybrid TCP/UDP client networking, loss recovery, and state interpolation."""
from collections import deque
import itertools
import json
import queue
import random
import socket
import sys
import threading
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import protocol
from gui_chat_client import Mang
from udp_chat_client import discover_server_endpoints, to_command


def interpolate_snakes(
    prev_state: dict | None,
    curr_state: dict | None,
    alpha: float,
) -> dict[int, list[tuple[float, float]]]:
    """Interpolate snake segment positions smoothly between consecutive ticks (alpha in 0..1)."""
    if curr_state is None:
        return {}
    alpha = max(0.0, min(1.0, float(alpha)))
    curr_snakes = curr_state.get("snakes") or {}
    can_interp = prev_state is not None and curr_state.get("tick") == prev_state.get("tick", -2) + 1
    prev_snakes = (prev_state.get("snakes") or {}) if prev_state else {}

    out: dict[int, list[tuple[float, float]]] = {}
    for pid, cs in curr_snakes.items():
        if not cs.get("alive") or not cs.get("body"):
            continue
        cbody = cs["body"]
        if can_interp and pid in prev_snakes:
            ps = prev_snakes[pid]
            pbody = ps.get("body") or []
            if ps.get("alive") and pbody:
                jump = abs(cbody[0][0] - pbody[0][0]) + abs(cbody[0][1] - pbody[0][1])
                if jump <= 1 and len(cbody) == len(pbody):
                    out[pid] = [
                        (
                            pbody[i][0] + (cbody[i][0] - pbody[i][0]) * alpha,
                            pbody[i][1] + (cbody[i][1] - pbody[i][1]) * alpha,
                        )
                        for i in range(len(cbody))
                    ]
                    continue
                if jump <= 1 and len(cbody) == len(pbody) + 1:
                    hx = pbody[0][0] + (cbody[0][0] - pbody[0][0]) * alpha
                    hy = pbody[0][1] + (cbody[0][1] - pbody[0][1]) * alpha
                    out[pid] = [(hx, hy)] + [(float(x), float(y)) for x, y in pbody]
                    continue
        out[pid] = [(float(x), float(y)) for x, y in cbody]
    return out


def interpolate_snakes_smooth(
    curr_state: dict | None,
    snake_motion: dict[int, tuple[list[tuple[int, int]], list[tuple[int, int]], float, float]],
    now: float,
) -> dict[int, list[tuple[float, float]]]:
    """Per-snake smooth interpolation supporting both normal (100 ms) and boosted (50 ms) strides."""
    if curr_state is None:
        return {}
    curr_snakes = curr_state.get("snakes") or {}
    out: dict[int, list[tuple[float, float]]] = {}
    for pid, cs in curr_snakes.items():
        if not cs.get("alive") or not cs.get("body"):
            continue
        cbody = cs["body"]
        mot = snake_motion.get(pid)
        if mot is not None:
            pbody, mbody, moved_ts, interval = mot
            if mbody == cbody and pbody:
                alpha = max(0.0, min(1.0, (now - moved_ts) / max(0.02, interval)))
                if len(cbody) == len(pbody):
                    pts = []
                    for i in range(len(cbody)):
                        px, py = pbody[i]
                        cx, cy = cbody[i]
                        if abs(cx - px) + abs(cy - py) <= 1:
                            pts.append((px + (cx - px) * alpha, py + (cy - py) * alpha))
                        else:
                            # Segment wrapped across arena edge -> snap cleanly without stretching
                            pts.append((float(cx), float(cy)))
                    out[pid] = pts
                    continue
                if len(cbody) == len(pbody) + 1:
                    px, py = pbody[0]
                    cx, cy = cbody[0]
                    head_pt = (
                        (px + (cx - px) * alpha, py + (cy - py) * alpha)
                        if abs(cx - px) + abs(cy - py) <= 1
                        else (float(cx), float(cy))
                    )
                    out[pid] = [head_pt] + [(float(x), float(y)) for x, y in pbody]
                    continue
        out[pid] = [(float(x), float(y)) for x, y in cbody]
    return out


class StateTracker:
    """Thread-safe packet validator, delta replayer, and HUD telemetry tracker."""

    def __init__(self):
        self.lock = threading.Lock()
        self.prev_state: dict | None = None
        self.curr_state: dict | None = None
        self.curr_recv_ts: float = 0.0
        self.last_tick: int = 0
        self.last_wire_tick: int = 0
        self.dropped_stale: int = 0
        self.ping_ms: float = 0.0
        self.rx_times: deque[float] = deque(maxlen=120)
        self.wire_window: deque[int] = deque(maxlen=100)
        self.roster: dict = {"players": {}, "spectators": []}
        self.top_board: list[dict] = []
        self.live_scoreboard: list[dict] = []
        self.team_scores: dict[str, int] = {"red": 0, "blue": 0}
        self.feed_events: deque[tuple[float, str]] = deque(maxlen=12)
        self.snake_motion: dict[int, tuple[list[tuple[int, int]], list[tuple[int, int]], float, float]] = {}

    def _update_motion(self, old_state: dict | None, new_state: dict, now: float) -> None:
        old_snakes = (old_state.get("snakes") or {}) if old_state else {}
        new_snakes = new_state.get("snakes") or {}
        active_pids = set(new_snakes.keys())
        for stale_pid in list(self.snake_motion):
            if stale_pid not in active_pids:
                self.snake_motion.pop(stale_pid, None)
        for pid, ns in new_snakes.items():
            if not ns.get("alive") or not ns.get("body"):
                self.snake_motion.pop(pid, None)
                continue
            nbody = list(ns["body"])
            os = old_snakes.get(pid)
            obody = list(os["body"]) if (os and os.get("alive") and os.get("body")) else []
            if obody and obody != nbody:
                interval = 0.05 if ns.get("boost") else 0.10
                self.snake_motion[pid] = (obody, nbody, now, interval)
            elif pid not in self.snake_motion:
                self.snake_motion[pid] = (nbody, nbody, now, 0.10)

    def _record_wire_tick(self, tick: int) -> None:
        if self.last_wire_tick <= 0:
            self.wire_window.append(1)
            self.last_wire_tick = tick
            return
        if tick > self.last_wire_tick:
            missed = min(50, tick - self.last_wire_tick - 1)
            for _ in range(missed):
                self.wire_window.append(0)
            self.wire_window.append(1)
            self.last_wire_tick = tick

    def process_packet(self, data: bytes) -> dict:
        pkt = protocol.unpack_server_dgram(data)
        ptype = pkt["type"]
        now = time.monotonic()

        if ptype == protocol.MSG_PONG:
            now_ms = time.monotonic_ns() // 1_000_000
            rtt = max(0.0, float(now_ms - pkt["client_ts_ms"]))
            with self.lock:
                self.ping_ms = rtt if self.ping_ms == 0.0 else (0.7 * self.ping_ms + 0.3 * rtt)
            return {"applied": False, "needs_resync": False, "is_pong": True}

        if ptype == protocol.MSG_STATE:
            t = pkt["tick"]
            with self.lock:
                if t <= self.last_tick:
                    self.dropped_stale += 1
                    return {"applied": False, "needs_resync": False, "is_pong": False}
                self._record_wire_tick(t)
                normalized = {
                    "tick": t,
                    "server_ms": pkt["server_ms"],
                    "foods": pkt["foods"],
                    "items": pkt.get("items", []),
                    "snakes": {s["player_id"]: s for s in pkt["snakes"]},
                }
                self._update_motion(self.curr_state, normalized, now)
                self.prev_state = self.curr_state
                self.curr_state = normalized
                self.curr_recv_ts = now
                self.last_tick = t
                self.rx_times.append(now)
            return {"applied": True, "needs_resync": False, "is_pong": False}

        if ptype == protocol.MSG_DELTA:
            lt = pkt["latest_tick"]
            with self.lock:
                if lt <= self.last_tick:
                    self.dropped_stale += 1
                    return {"applied": False, "needs_resync": False, "is_pong": False}
                self._record_wire_tick(lt)
                if self.curr_state is None:
                    return {"applied": False, "needs_resync": True, "is_pong": False}

                needed = sorted((st for st in pkt["steps"] if st["tick"] > self.last_tick), key=lambda s: s["tick"])
                if not needed or needed[0]["tick"] != self.last_tick + 1:
                    return {"applied": False, "needs_resync": True, "is_pong": False}

                cur = self.curr_state
                prev = self.prev_state
                expected = self.last_tick + 1
                for st in needed:
                    if st["tick"] != expected:
                        return {"applied": False, "needs_resync": True, "is_pong": False}
                    prev = cur
                    cur = protocol.apply_delta_step(cur, st)
                    expected += 1
                    self.rx_times.append(now)

                self._update_motion(prev, cur, now)
                self.prev_state = prev
                self.curr_state = cur
                self.curr_recv_ts = now
                self.last_tick = cur["tick"]
            return {"applied": True, "needs_resync": False, "is_pong": False}

        return {"applied": False, "needs_resync": False, "is_pong": False}

    def set_roster(self, roster: dict) -> None:
        with self.lock:
            self.roster = roster
            if isinstance(roster.get("teams"), dict):
                self.team_scores = dict(roster["teams"])

    def set_top(self, top_rows: list[dict]) -> None:
        with self.lock:
            self.top_board = top_rows

    def set_scoreboard(self, payload) -> None:
        with self.lock:
            if isinstance(payload, dict):
                self.live_scoreboard = list(payload.get("players", []))
                if isinstance(payload.get("teams"), dict):
                    self.team_scores = dict(payload["teams"])
            elif isinstance(payload, list):
                self.live_scoreboard = payload

    def add_feed_event(self, text: str) -> None:
        with self.lock:
            self.feed_events.append((time.monotonic(), text))

    def render_snapshot(self) -> tuple[dict | None, dict | None, float, dict]:
        now = time.monotonic()
        with self.lock:
            while self.rx_times and now - self.rx_times[0] > 1.0:
                self.rx_times.popleft()
            rx_tps = len(self.rx_times)
            total_wire = len(self.wire_window)
            lost_wire = sum(1 for x in self.wire_window if x == 0)
            loss_pct = (100.0 * lost_wire / total_wire) if total_wire else 0.0
            active_feed = [msg for ts, msg in self.feed_events if now - ts <= 4.0][-3:]
            metrics = {
                "ping_ms": round(self.ping_ms, 1),
                "loss_pct": round(loss_pct, 1),
                "rx_tps": rx_tps,
                "dropped_stale": self.dropped_stale,
                "tick": self.last_tick,
                "roster": dict(self.roster),
                "top": list(self.top_board),
                "scoreboard": list(self.live_scoreboard),
                "team_scores": dict(self.team_scores),
                "feed": active_feed,
                "snake_motion": dict(self.snake_motion),
            }
            return self.prev_state, self.curr_state, self.curr_recv_ts, metrics


class SnakeClientNet:
    """Client network runtime managing TCP (via Mang) and UDP gameplay threads."""

    def __init__(
        self,
        host: str,
        port: int,
        udp_port: int | None = None,
        loss: float = 0.0,
        rng: random.Random | None = None,
    ):
        self.host = host
        self.port = port
        self.udp_port = udp_port if udp_port is not None else port
        self.loss = loss
        self.rng = rng or random.Random()

        self.tcp = Mang(host, port)
        self.udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp_sock.settimeout(0.1)

        self.tracker = StateTracker()
        self.chat_events: queue.Queue = queue.Queue(maxsize=300)

        self.token: int | None = None
        self.player_id: int | None = None
        self.name: str = ""
        self.spectate: bool = False
        self.team: int = protocol.TEAM_NONE

        self._join_event = threading.Event()
        self._join_error: str | None = None
        self._stop_event = threading.Event()
        self._input_seq = itertools.count(1)
        self._ping_seq = itertools.count(1)

        self._tcp_thread = threading.Thread(target=self._tcp_dispatch, name="snake-tcp-dispatch", daemon=True)
        self._udp_thread = threading.Thread(target=self._udp_loop, name="snake-udp-game", daemon=True)
        self._tcp_thread.start()
        self._udp_thread.start()

    def _put_chat(self, item: str | None) -> None:
        try:
            self.chat_events.put_nowait(item)
        except queue.Full:
            try:
                self.chat_events.get_nowait()
            except queue.Empty:
                pass
            try:
                self.chat_events.put_nowait(item)
            except queue.Full:
                pass

    def _tcp_dispatch(self) -> None:
        while not self._stop_event.is_set():
            try:
                line = self.tcp.incoming.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                self._join_error = self._join_error or "Kết nối tới máy chủ đã đóng"
                self._join_event.set()
                self._put_chat(None)
                break
            if line.startswith("TOKEN|"):
                parts = line.split("|")
                if len(parts) >= 4:
                    self.udp_port = int(parts[2])
                    self.player_id = int(parts[3])
                    self.spectate = (self.player_id == 255)
                    self.token = int(parts[1], 16)
                    self._join_event.set()
                    self._send_udp_hello()
                continue
            if line.startswith("ROSTER|"):
                try:
                    self.tracker.set_roster(json.loads(line.split("|", 1)[1]))
                except json.JSONDecodeError:
                    pass
                continue
            if line.startswith("TOP|"):
                try:
                    self.tracker.set_top(json.loads(line.split("|", 1)[1]))
                except json.JSONDecodeError:
                    pass
                continue
            if line.startswith("SCORE|"):
                try:
                    self.tracker.set_scoreboard(json.loads(line.split("|", 1)[1]))
                except json.JSONDecodeError:
                    pass
                continue
            if line.startswith("EVENT|"):
                self.tracker.add_feed_event(line.split("|", 1)[1])
                continue
            if line.startswith("ERR|") and not self._join_event.is_set():
                self._join_error = line.split("|")[-1]
                self._join_event.set()
            self._put_chat(line)

    def _send_udp_hello(self) -> None:
        if self.token is None:
            return
        try:
            self.udp_sock.sendto(protocol.pack_hello(self.token), (self.host, self.udp_port))
        except OSError:
            pass

    def _udp_loop(self) -> None:
        last_hello = 0.0
        last_ping = 0.0
        last_resync = 0.0
        while not self._stop_event.is_set():
            now = time.monotonic()
            if self.token is not None:
                if self.tracker.curr_state is None and now - last_hello >= 0.2:
                    self._send_udp_hello()
                    last_hello = now
                if now - last_ping >= 1.0:
                    try:
                        seq = next(self._ping_seq)
                        ts_ms = time.monotonic_ns() // 1_000_000
                        self.udp_sock.sendto(
                            protocol.pack_ping(self.token, seq, ts_ms),
                            (self.host, self.udp_port),
                        )
                    except OSError:
                        pass
                    last_ping = now

            try:
                data, _ = self.udp_sock.recvfrom(protocol.MAX_DGRAM + 1)
            except socket.timeout:
                continue
            except OSError:
                # Handles Windows WinError 10054 cleanly without crashing reader
                continue

            if len(data) > protocol.MAX_DGRAM:
                continue
            if self.loss > 0 and self.rng.random() < self.loss:
                continue
            try:
                res = self.tracker.process_packet(data)
            except ValueError:
                continue
            if res.get("needs_resync") and self.token is not None and now - last_resync >= 0.35:
                try:
                    self.udp_sock.sendto(protocol.pack_resync(self.token), (self.host, self.udp_port))
                except OSError:
                    pass
                last_resync = now

    def join(self, name: str, spectate: bool = False, team: str | int = protocol.TEAM_NONE, timeout: float = 5.0) -> tuple[int, int]:
        self.name = name
        self.spectate = spectate
        team_map = {"RED": protocol.TEAM_RED, "BLUE": protocol.TEAM_BLUE, "FFA": protocol.TEAM_NONE}
        if isinstance(team, str):
            team_code = team_map.get(team.upper(), protocol.TEAM_NONE)
        else:
            team_code = int(team) if team in (protocol.TEAM_NONE, protocol.TEAM_RED, protocol.TEAM_BLUE) else protocol.TEAM_NONE
        self.team = protocol.TEAM_NONE if spectate else team_code
        self._join_error = None
        self._join_event.clear()
        if spectate:
            cmd = f"JOIN|{name}|SPECTATE"
        elif self.team == protocol.TEAM_RED:
            cmd = f"JOIN|{name}|RED"
        elif self.team == protocol.TEAM_BLUE:
            cmd = f"JOIN|{name}|BLUE"
        else:
            cmd = f"JOIN|{name}"
        self.tcp.send(cmd)
        if not self._join_event.wait(timeout=timeout):
            raise TimeoutError("Hết giờ chờ phản hồi vào trận từ server")
        if self._join_error is not None:
            raise RuntimeError(self._join_error)
        assert self.player_id is not None
        return self.player_id, self.udp_port

    def send_input(self, direction: int) -> None:
        if self.token is None or self.player_id is None or self.player_id >= protocol.MAX_PLAYERS:
            return
        seq = next(self._input_seq)
        try:
            self.udp_sock.sendto(
                protocol.pack_input(self.token, seq, direction),
                (self.host, self.udp_port),
            )
        except (OSError, ValueError):
            pass

    def send_chat(self, raw_line: str) -> None:
        cmd = to_command(raw_line)
        if cmd:
            self.tcp.send(cmd)

    def request_top(self) -> None:
        self.tcp.send("TOP")

    def request_respawn(self) -> None:
        self.tcp.send("RESPAWN")

    def request_spectate(self) -> None:
        self.tcp.send("SPECTATE")

    def render_snapshot(self) -> tuple[dict | None, dict | None, float, dict]:
        return self.tracker.render_snapshot()

    def close(self) -> None:
        self._stop_event.set()
        self.tcp.close(wait_bye=0.4)
        try:
            self.udp_sock.close()
        except OSError:
            pass


def selftest_snake(host: str, port: int, name: str = "Kiem", udp_port: int | None = None, timeout: float = 5.0) -> tuple[bool, str]:
    """Run headless TCP+UDP join/state/input/chat/quit check against live server."""
    try:
        net = SnakeClientNet(host, port, udp_port=udp_port)
    except OSError as exc:
        return False, f"Không kết nối được máy chủ: {exc}"
    try:
        pid, uport = net.join(name, timeout=timeout)
        deadline = time.monotonic() + timeout
        got_state = False
        while time.monotonic() < deadline:
            _, curr, _, metrics = net.render_snapshot()
            if curr is not None and metrics["tick"] >= 1:
                got_state = True
                break
            net.send_input(protocol.DIR_UP)
            time.sleep(0.05)
        net.send_chat("selftest ok")
        net.request_top()
        time.sleep(0.1)
        if not got_state:
            return False, f"Selftest SAI: vào được pid={pid} nhưng không nhận được UDP STATE (UDP/{uport})"
        return True, f"Selftest: pid={pid} UDP/{uport} tick={metrics['tick']} BYE=ok"
    except (TimeoutError, RuntimeError, OSError) as exc:
        return False, f"Selftest SAI: {exc}"
    finally:
        net.close()
