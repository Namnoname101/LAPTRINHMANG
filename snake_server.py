#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - SERVER LAI TCP + UDP 20 NHỊP/GIÂY (SELECTORS ĐƠN LUỒNG)
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Văn Linh (3120224085)
# Tệp mã nguồn   : snake_server.py
# Lệnh chạy      : python snake_server.py --host 0.0.0.0 --port 9006 [--udp-port 9006] [--max-client 200] [--loss 0]
# Nguồn gốc mã   :
#   - Kế thừa trực tiếp hàm logic thuần handle_datagram(), do_quit() từ
#     udp_chat_server.py (BT4/6/7) và split_lines(), encode_line() từ protocol.py.
#   - Áp dụng mô hình event loop đơn luồng selectors kết hợp đồng hồ nhịp cố định
#     20 Hz (time.monotonic()), cắt client đọc chậm không chặn phòng, từ chối
#     quá tải ngoài khóa (khắc phục lỗi TH7) và xác thực UDP bằng mã phiên TCP.
# ==============================================================================
"""Single-threaded selectors server: TCP (auth/chat/roster/leaderboard) + UDP (20 Hz game)."""
import argparse
from collections import deque
from dataclasses import dataclass, field
import json
import logging
import random
import secrets
import selectors
import signal
import socket
import sys
import threading
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import protocol
import udp_chat_server
from leaderboard_store import LeaderboardStore
from snake_engine import SnakeEngine

LOG = logging.getLogger("snake-server")
MAX_OUT_BYTES = 256 * 1024  # 256 KB non-blocking per-TCP-client send buffer cap


@dataclass
class TcpClient:
    sock: socket.socket
    addr: tuple[str, int]
    in_buf: bytearray = field(default_factory=bytearray)
    out_buf: bytearray = field(default_factory=bytearray)
    closing_after_flush: bool = False
    cleaned: bool = False
    last_seen: float = field(default_factory=time.monotonic)


@dataclass
class GameSession:
    addr: tuple[str, int]
    name: str
    token: int
    player_id: int  # 0..15 for players, 255 for spectators
    team: int = protocol.TEAM_NONE
    udp_addr: tuple[str, int] | None = None
    last_input_seq: int = 0
    needs_full_state: bool = True
    score_recorded: bool = False


class SnakeServer:
    """Authoritative hybrid TCP + UDP multiplayer snake server."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9006,
        udp_port: int | None = None,
        max_client: int = 200,
        loss: float = 0.0,
        db_path: str = "leaderboard.db",
        tick_rate: float = 20.0,
        idle_timeout: float = 300.0,
        wrap_walls: bool = True,
        rng: random.Random | None = None,
    ):
        self.host = host
        self.max_client = max_client
        self.loss = loss
        self.tick_rate = tick_rate
        self.tick_interval = 1.0 / tick_rate
        self.idle_timeout = idle_timeout
        self.wrap_walls = wrap_walls
        self.rng = rng or random.Random()

        udp_chat_server.sessions.clear()
        udp_chat_server.cache.clear()

        self.sel = selectors.DefaultSelector()
        self.tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp_sock.bind((host, port))
        self.tcp_sock.listen(256)
        self.tcp_sock.setblocking(False)
        self.tcp_port: int = self.tcp_sock.getsockname()[1]

        target_udp_port = self.tcp_port if udp_port is None else udp_port
        self.udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            self.udp_sock.bind((host, target_udp_port))
        except OSError:
            if target_udp_port == 0 or udp_port is None:
                self.udp_sock.bind((host, 0))
            else:
                raise
        self.udp_sock.setblocking(False)
        self.udp_port: int = self.udp_sock.getsockname()[1]

        udp_chat_server.GLOBAL_PORT = self.tcp_port

        self.sel.register(self.tcp_sock, selectors.EVENT_READ, data=("accept", None))
        self.sel.register(self.udp_sock, selectors.EVENT_READ, data=("udp", None))

        self.engine = SnakeEngine(rng=self.rng, wrap_walls=self.wrap_walls)
        self.leaderboard = LeaderboardStore(db_path)

        self.clients: dict[tuple[str, int], TcpClient] = {}
        self.addr_to_game: dict[tuple[str, int], GameSession] = {}
        self.tokens: dict[int, GameSession] = {}
        self.delta_history: deque[dict] = deque(maxlen=3)

        self.stop_event = threading.Event()
        self.start_time = time.monotonic()
        self.full_packets = 0
        self.full_bytes_total = 0
        self.delta_packets = 0
        self.delta_bytes_total = 0
        self.spoof_rejected = 0

    def shutdown(self) -> None:
        self.stop_event.set()

    def _update_interest(self, c: TcpClient) -> None:
        if c.cleaned:
            return
        events = selectors.EVENT_READ | (selectors.EVENT_WRITE if c.out_buf else 0)
        try:
            self.sel.modify(c.sock, events, data=("tcp", c))
        except (KeyError, ValueError, OSError):
            pass

    def _enqueue_tcp(self, addr: tuple[str, int], line: str) -> None:
        c = self.clients.get(addr)
        if c is None or c.cleaned:
            return
        raw = protocol.encode_line(line)
        if len(c.out_buf) + len(raw) > MAX_OUT_BYTES:
            LOG.warning("Cat client TCP doc cham %s (> %d bytes)", addr, MAX_OUT_BYTES)
            self._disconnect_tcp(c, reason="slow reader")
            return
        c.out_buf.extend(raw)
        self._update_interest(c)

    def _deliver_chat_outputs(self, outputs: list[tuple[str, tuple[str, int]]]) -> None:
        for line, target_addr in outputs:
            self._enqueue_tcp(target_addr, line)

    def _roster_payload(self) -> str:
        players = {}
        for pid, s in sorted(self.engine.snakes.items()):
            players[str(pid)] = {"name": s.name, "color": s.color, "team": s.team}
        spectators = [gs.name for gs in self.addr_to_game.values() if gs.player_id == 255]
        teams = {
            "red": self.engine.team_scores[protocol.TEAM_RED],
            "blue": self.engine.team_scores[protocol.TEAM_BLUE],
        }
        return "ROSTER|" + json.dumps({"players": players, "spectators": spectators, "teams": teams}, ensure_ascii=False)

    def _broadcast_tcp(self, line: str, exclude: tuple[str, int] | None = None) -> None:
        for addr in list(self.clients):
            if addr != exclude and addr in udp_chat_server.sessions:
                self._enqueue_tcp(addr, line)

    def _record_player_score(self, gs: GameSession) -> None:
        if gs.score_recorded or gs.player_id >= protocol.MAX_PLAYERS:
            return
        s = self.engine.snakes.get(gs.player_id)
        if s is not None:
            self.leaderboard.record_result(gs.name, s.score, s.kills, s.foods_eaten)
            gs.score_recorded = True

    def _disconnect_tcp(self, c: TcpClient, reason: str = "disconnect") -> None:
        if c.cleaned:
            return
        c.cleaned = True
        self.clients.pop(c.addr, None)
        try:
            self.sel.unregister(c.sock)
        except (KeyError, ValueError, OSError):
            pass
        try:
            c.sock.close()
        except OSError:
            pass

        gs = self.addr_to_game.pop(c.addr, None)
        if gs is not None:
            self.tokens.pop(gs.token, None)
            self._record_player_score(gs)
            if gs.player_id < protocol.MAX_PLAYERS:
                self.engine.remove_player(gs.player_id)

        notices = udp_chat_server.do_quit(c.addr)
        self._deliver_chat_outputs(notices)
        if gs is not None:
            self._broadcast_tcp(self._roster_payload())
        LOG.info("Ngat client %s (%s)", c.addr, reason)

    def _accept_tcp(self) -> None:
        while True:
            try:
                conn, addr = self.tcp_sock.accept()
            except BlockingIOError:
                break
            except OSError:
                break
            if len(self.clients) >= self.max_client:
                # Non-blocking rejection without stalling event loop or holding locks
                try:
                    conn.setblocking(False)
                    conn.sendall(protocol.encode_line("ERR|6|Server đang quá tải"))
                except OSError:
                    pass
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass
                LOG.info("Qua tai (--max-client=%d), tu choi %s", self.max_client, addr)
                continue
            conn.setblocking(False)
            c = TcpClient(sock=conn, addr=addr)
            self.clients[addr] = c
            self.sel.register(conn, selectors.EVENT_READ, data=("tcp", c))
            LOG.info("Ket noi moi %s", addr)

    def _stats_dict(self) -> dict:
        elapsed = max(0.001, time.monotonic() - self.start_time)
        avg_state = round(self.full_bytes_total / self.full_packets, 2) if self.full_packets else 0.0
        avg_delta = round(self.delta_bytes_total / self.delta_packets, 2) if self.delta_packets else 0.0
        spectators = sum(1 for gs in self.addr_to_game.values() if gs.player_id == 255)
        return {
            "tick": self.engine.tick,
            "elapsed_sec": round(elapsed, 3),
            "actual_tps": round(self.engine.tick / elapsed, 3),
            "full_packets": self.full_packets,
            "full_bytes_total": self.full_bytes_total,
            "avg_state_bytes": avg_state,
            "delta_packets": self.delta_packets,
            "delta_bytes_total": self.delta_bytes_total,
            "avg_delta_bytes": avg_delta,
            "spoof_rejected": self.spoof_rejected,
            "active_players": len(self.engine.snakes),
            "spectators": spectators,
        }

    def _handle_join(self, c: TcpClient, rid: str | None, payload: str) -> None:
        def reply(msg: str) -> str:
            return ((rid + "|") if rid is not None else "") + msg

        role_tokens = {
            "SPECTATE": (True, protocol.TEAM_NONE),
            "FFA": (False, protocol.TEAM_NONE),
            "RED": (False, protocol.TEAM_RED),
            "BLUE": (False, protocol.TEAM_BLUE),
        }

        parts = payload.split("|") if payload else []
        spectate = False
        team = protocol.TEAM_NONE
        name: str | None = None

        if not parts:
            if c.addr not in udp_chat_server.sessions:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            name = udp_chat_server.sessions[c.addr]["name"]
        elif len(parts) == 1:
            up = parts[0].upper()
            if up in role_tokens and c.addr in udp_chat_server.sessions:
                name = udp_chat_server.sessions[c.addr]["name"]
                spectate, team = role_tokens[up]
            elif up == "SPECTATE":
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            else:
                name = parts[0]
        elif len(parts) == 2 and parts[1].upper() in role_tokens:
            name = parts[0]
            spectate, team = role_tokens[parts[1].upper()]
        else:
            self._enqueue_tcp(c.addr, reply("ERR|6|Sai lệnh hoặc cú pháp"))
            return

        assert name is not None
        if not spectate and c.addr not in self.addr_to_game and len(self.engine.snakes) >= protocol.MAX_PLAYERS:
            self._enqueue_tcp(c.addr, reply("ERR|8|Phòng đã đủ 16 người chơi"))
            return

        if c.addr not in udp_chat_server.sessions:
            out = udp_chat_server.handle_datagram(f"LOGIN|{name}", c.addr)
            first_msg = out[0][0] if out else ""
            if first_msg.startswith("ERR|"):
                self._enqueue_tcp(c.addr, reply(first_msg))
                return
            self._deliver_chat_outputs(out[1:])
        elif udp_chat_server.sessions[c.addr]["name"] != name:
            self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
            return

        existing = self.addr_to_game.get(c.addr)
        if existing is not None:
            self._enqueue_tcp(c.addr, reply(f"TOKEN|{existing.token:016x}|{self.udp_port}|{existing.player_id}"))
            self._enqueue_tcp(c.addr, self._roster_payload())
            self._enqueue_tcp(c.addr, "TOP|" + json.dumps(self.leaderboard.top(10), ensure_ascii=False))
            return

        if spectate:
            pid = 255
        else:
            try:
                pid = self.engine.add_player(name, team=team)
            except ValueError:
                self._enqueue_tcp(c.addr, reply("ERR|8|Phòng đã đủ 16 người chơi"))
                return

        token = secrets.randbits(64) or 1
        gs = GameSession(addr=c.addr, name=name, token=token, player_id=pid, team=team)
        self.addr_to_game[c.addr] = gs
        self.tokens[token] = gs

        self._enqueue_tcp(c.addr, reply(f"TOKEN|{token:016x}|{self.udp_port}|{pid}"))
        self._enqueue_tcp(c.addr, self._roster_payload())
        self._enqueue_tcp(c.addr, "TOP|" + json.dumps(self.leaderboard.top(10), ensure_ascii=False))
        if spectate:
            role_txt = "vào xem trận"
        elif team == protocol.TEAM_RED:
            role_txt = "tham gia Đội Đỏ"
        elif team == protocol.TEAM_BLUE:
            role_txt = "tham gia Đội Xanh"
        else:
            role_txt = "tham gia trận"
        self._broadcast_tcp(f"SYS|{name} {role_txt}", exclude=c.addr)
        self._broadcast_tcp(self._roster_payload(), exclude=c.addr)

    def _handle_tcp_line(self, c: TcpClient, line: str) -> None:
        c.last_seen = time.monotonic()
        try:
            rid, cmd, payload = protocol.request_parts(line)
        except ValueError:
            self._enqueue_tcp(c.addr, "ERR|7|Mã yêu cầu không hợp lệ")
            return

        def reply(msg: str) -> str:
            return ((rid + "|") if rid is not None else "") + msg

        if cmd == "STATS":
            if payload:
                self._enqueue_tcp(c.addr, reply("ERR|6|Sai lệnh hoặc cú pháp"))
                return
            self._enqueue_tcp(c.addr, reply("STATS|" + json.dumps(self._stats_dict(), ensure_ascii=False)))
            return

        if cmd == "JOIN":
            self._handle_join(c, rid, payload)
            return

        if cmd == "TOP":
            if c.addr not in udp_chat_server.sessions:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            self._enqueue_tcp(c.addr, reply("TOP|" + json.dumps(self.leaderboard.top(10), ensure_ascii=False)))
            return

        if cmd == "TMSG":
            if c.addr not in udp_chat_server.sessions:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            gs = self.addr_to_game.get(c.addr)
            if gs is None or gs.team not in (protocol.TEAM_RED, protocol.TEAM_BLUE):
                self._enqueue_tcp(c.addr, reply("ERR|3|Bạn không ở trong đội nào"))
                return
            body = payload.strip()
            if not body:
                self._enqueue_tcp(c.addr, reply("ERR|6|Sai lệnh hoặc cú pháp"))
                return
            if len(body.encode("utf-8")) > protocol.MAX_CONTENT:
                self._enqueue_tcp(c.addr, reply("ERR|4|Nội dung quá 1000 byte"))
                return
            msg_line = f"FROM|{gs.name}|team|{body}"
            self._enqueue_tcp(c.addr, reply("OK|Đã gửi"))
            for other_addr, other_gs in list(self.addr_to_game.items()):
                if other_addr != c.addr and other_gs.team == gs.team:
                    self._enqueue_tcp(other_addr, msg_line)
            return

        if cmd == "SPECTATE":
            if c.addr not in udp_chat_server.sessions:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            gs = self.addr_to_game.get(c.addr)
            if gs is None:
                self._enqueue_tcp(c.addr, reply("ERR|3|Bạn chưa vào trận"))
                return
            if gs.player_id < protocol.MAX_PLAYERS:
                self._record_player_score(gs)
                self.engine.remove_player(gs.player_id)
                gs.player_id = 255
                gs.needs_full_state = True
                self._enqueue_tcp(c.addr, reply(f"TOKEN|{gs.token:016x}|{self.udp_port}|255"))
                self._enqueue_tcp(c.addr, self._roster_payload())
                self._enqueue_tcp(c.addr, reply("OK|Đã chuyển sang chế độ xem"))
                self._broadcast_tcp(f"SYS|{gs.name} chuyển sang xem trận", exclude=c.addr)
                self._broadcast_tcp(self._roster_payload(), exclude=c.addr)
            else:
                self._enqueue_tcp(c.addr, reply(f"TOKEN|{gs.token:016x}|{self.udp_port}|255"))
                self._enqueue_tcp(c.addr, reply("OK|Đang ở chế độ xem"))
            return

        if cmd == "RESPAWN":
            if c.addr not in udp_chat_server.sessions:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa đăng nhập hoặc sai trạng thái"))
                return
            gs = self.addr_to_game.get(c.addr)
            if gs is None:
                self._enqueue_tcp(c.addr, reply("ERR|3|Chưa vào trận"))
                return
            if gs.player_id == 255:
                try:
                    new_pid = self.engine.add_player(gs.name, team=gs.team)
                except ValueError:
                    self._enqueue_tcp(c.addr, reply("ERR|8|Phòng đã đủ 16 người chơi"))
                    return
                gs.player_id = new_pid
                gs.score_recorded = False
                gs.needs_full_state = True
                self._enqueue_tcp(c.addr, reply(f"TOKEN|{gs.token:016x}|{self.udp_port}|{new_pid}"))
                self._enqueue_tcp(c.addr, self._roster_payload())
                self._enqueue_tcp(c.addr, reply("OK|Sẵn sàng hồi sinh"))
                self._broadcast_tcp(f"SYS|{gs.name} quay lại sân chơi", exclude=c.addr)
                self._broadcast_tcp(self._roster_payload(), exclude=c.addr)
                return
            if self.engine.request_respawn(gs.player_id):
                self._enqueue_tcp(c.addr, reply("OK|Sẵn sàng hồi sinh"))
            else:
                self._enqueue_tcp(c.addr, reply("ERR|3|Bạn đang còn sống"))
            return

        if cmd == "QUIT" and not payload:
            gs = self.addr_to_game.pop(c.addr, None)
            if gs is not None:
                self.tokens.pop(gs.token, None)
                self._record_player_score(gs)
                if gs.player_id < protocol.MAX_PLAYERS:
                    self.engine.remove_player(gs.player_id)
            out = udp_chat_server.handle_datagram(line, c.addr)
            self._deliver_chat_outputs(out)
            if gs is not None:
                self._broadcast_tcp(self._roster_payload(), exclude=c.addr)
            if out and out[0][0].endswith("BYE"):
                c.closing_after_flush = True
            return

        # Delegate LOGIN, WHO, MSG, PING, invalid commands directly to BT4/6/7 chat logic
        out = udp_chat_server.handle_datagram(line, c.addr)
        self._deliver_chat_outputs(out)

    def _on_tcp_read(self, c: TcpClient) -> None:
        try:
            data = c.sock.recv(4096)
        except BlockingIOError:
            return
        except OSError:
            self._disconnect_tcp(c, reason="recv error")
            return

        if not data:
            self._disconnect_tcp(c, reason="eof")
            return

        c.in_buf.extend(data)
        lines, rest = protocol.split_lines(bytes(c.in_buf))
        if len(rest) > protocol.MAX_LINE:
            LOG.warning("Dong TCP vuot %d bytes tu %s -> ngat", protocol.MAX_LINE, c.addr)
            self._disconnect_tcp(c, reason="oversized line")
            return
        c.in_buf = bytearray(rest)

        for raw in lines:
            if len(raw) > protocol.MAX_LINE:
                LOG.warning("Dong TCP vuot %d bytes tu %s -> ngat", protocol.MAX_LINE, c.addr)
                self._disconnect_tcp(c, reason="oversized line")
                return
            try:
                line = raw.decode("utf-8").rstrip("\r")
            except UnicodeDecodeError:
                LOG.warning("UTF-8 hong tu %s -> ngat", c.addr)
                self._disconnect_tcp(c, reason="bad utf-8")
                return
            self._handle_tcp_line(c, line)
            if c.cleaned or c.closing_after_flush:
                return

    def _on_tcp_write(self, c: TcpClient) -> None:
        if not c.out_buf:
            if c.closing_after_flush:
                self._disconnect_tcp(c, reason="quit flushed")
            else:
                self._update_interest(c)
            return
        try:
            sent = c.sock.send(c.out_buf)
        except BlockingIOError:
            return
        except OSError:
            self._disconnect_tcp(c, reason="send error")
            return
        if sent > 0:
            del c.out_buf[:sent]
        if not c.out_buf and c.closing_after_flush:
            self._disconnect_tcp(c, reason="quit flushed")
        else:
            self._update_interest(c)

    def _drain_udp(self) -> None:
        while True:
            try:
                data, addr = self.udp_sock.recvfrom(protocol.MAX_DGRAM + 1)
            except BlockingIOError:
                break
            except ConnectionResetError:
                # Windows WinError 10054 when peer UDP socket closed; keep draining other datagrams
                continue
            except OSError:
                break

            if len(data) > protocol.MAX_DGRAM:
                LOG.warning("Bo qua datagram UDP qua kich thuoc (%d B) tu %s", len(data), addr)
                continue

            if data.strip() == b"DISCOVER":
                here = f"HERE|Nhom06_Snake_Server|{self.tcp_port}|{self.udp_port}".encode("utf-8")
                try:
                    self.udp_sock.sendto(here, addr)
                except OSError:
                    pass
                continue

            try:
                pkt = protocol.unpack_client_dgram(data)
            except ValueError:
                continue

            gs = self.tokens.get(pkt["token"])
            if gs is None:
                self.spoof_rejected += 1
                continue

            if gs.udp_addr is None:
                gs.udp_addr = addr
                gs.needs_full_state = True
            elif gs.udp_addr != addr:
                self.spoof_rejected += 1
                continue

            tcp_client = self.clients.get(gs.addr)
            if tcp_client is not None:
                tcp_client.last_seen = time.monotonic()

            ptype = pkt["type"]
            if ptype == protocol.MSG_HELLO or ptype == protocol.MSG_RESYNC:
                gs.needs_full_state = True
            elif ptype == protocol.MSG_PING:
                pong = protocol.pack_pong(pkt["seq"], pkt["client_ts_ms"])
                try:
                    self.udp_sock.sendto(pong, addr)
                except OSError:
                    pass
            elif ptype == protocol.MSG_INPUT:
                if gs.player_id >= protocol.MAX_PLAYERS:
                    continue
                seq = pkt["seq"]
                if seq <= gs.last_input_seq:
                    continue
                gs.last_input_seq = seq
                if self.loss > 0 and self.rng.random() < self.loss:
                    continue
                self.engine.queue_input(gs.player_id, pkt["direction"])

    def _build_delta_packet(self) -> bytes | None:
        hist = list(self.delta_history)
        for start in range(len(hist)):
            try:
                return protocol.pack_delta(self.engine.tick, hist[start:])
            except ValueError:
                continue
        return None

    def _step_and_broadcast(self) -> None:
        step_res = self.engine.step()
        self.delta_history.append({
            "tick": step_res["tick"],
            "foods": step_res["foods"] if step_res["food_changed"] else None,
            "events": step_res["events"],
        })

        # Send live TCP scoreboard update only when scores changed or food eaten
        if step_res["score_changes"] or any(ev["op"] == protocol.EV_MOVE and ev["grew"] for ev in step_res["events"]):
            score_line = "SCORE|" + json.dumps(self.engine.scoreboard_payload(), ensure_ascii=False)
            for addr in list(self.addr_to_game):
                self._enqueue_tcp(addr, score_line)

        for f_msg in step_res.get("feed_events") or []:
            ev_line = f"EVENT|{f_msg}"
            for addr in list(self.addr_to_game):
                self._enqueue_tcp(addr, ev_line)

        if not any(gs.udp_addr is not None for gs in self.addr_to_game.values()):
            return

        server_ms = int((time.monotonic() - self.start_time) * 1000) & 0xFFFFFFFF
        snake_dicts = [self.engine.snakes[pid].to_dict() for pid in sorted(self.engine.snakes)]
        full_pkt = protocol.pack_state(
            self.engine.tick, server_ms, self.engine.foods, snake_dicts, items=self.engine.items
        )
        is_keyframe = (self.engine.tick % 20 == 0)
        delta_pkt = None if is_keyframe else self._build_delta_packet()

        for gs in list(self.addr_to_game.values()):
            if gs.udp_addr is None:
                continue
            send_full = is_keyframe or gs.needs_full_state or delta_pkt is None
            pkt = full_pkt if send_full else delta_pkt
            if send_full:
                gs.needs_full_state = False
                self.full_packets += 1
                self.full_bytes_total += len(pkt)
            else:
                self.delta_packets += 1
                self.delta_bytes_total += len(pkt)

            if self.loss > 0 and self.rng.random() < self.loss:
                continue
            try:
                self.udp_sock.sendto(pkt, gs.udp_addr)
            except OSError:
                pass

    def _reap_idle_clients(self, now: float) -> None:
        for c in list(self.clients.values()):
            if now - c.last_seen > self.idle_timeout:
                self._enqueue_tcp(c.addr, "SYS|Hết thời gian chờ do im lặng")
                self._disconnect_tcp(c, reason="idle timeout")

    def serve_forever(self) -> None:
        LOG.info(
            "LTM14 SnakeServer running TCP=%s:%d UDP=%s:%d max-client=%d loss=%.2f",
            self.host, self.tcp_port, self.host, self.udp_port, self.max_client, self.loss,
        )
        next_tick = time.monotonic() + self.tick_interval
        last_reap = time.monotonic()
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                timeout = max(0.0, next_tick - now)
                try:
                    ready = self.sel.select(timeout=timeout)
                except OSError:
                    break
                for key, mask in ready:
                    kind, obj = key.data
                    if kind == "accept":
                        self._accept_tcp()
                    elif kind == "udp":
                        self._drain_udp()
                    elif kind == "tcp":
                        if not obj.cleaned and (mask & selectors.EVENT_READ):
                            self._on_tcp_read(obj)
                        if not obj.cleaned and (mask & selectors.EVENT_WRITE):
                            self._on_tcp_write(obj)

                now = time.monotonic()
                if now >= next_tick:
                    self._drain_udp()
                    self._step_and_broadcast()
                    next_tick += self.tick_interval
                    if now - next_tick > 0.25:
                        next_tick = now + self.tick_interval

                if now - last_reap >= 5.0:
                    self._reap_idle_clients(now)
                    last_reap = now
        except KeyboardInterrupt:
            LOG.info("Ctrl+C received, shutting down server")
        finally:
            self._close_all()

    def _close_all(self) -> None:
        for gs in list(self.addr_to_game.values()):
            self._record_player_score(gs)
        for c in list(self.clients.values()):
            try:
                c.sock.setblocking(True)
                c.sock.settimeout(0.2)
                c.sock.sendall(protocol.encode_line("SYS|Server tạm dừng"))
            except OSError:
                pass
            try:
                self.sel.unregister(c.sock)
            except (KeyError, ValueError, OSError):
                pass
            try:
                c.sock.close()
            except OSError:
                pass
        self.clients.clear()
        self.addr_to_game.clear()
        self.tokens.clear()
        udp_chat_server.sessions.clear()
        udp_chat_server.cache.clear()
        for sock in (self.tcp_sock, self.udp_sock):
            try:
                self.sel.unregister(sock)
            except (KeyError, ValueError, OSError):
                pass
            try:
                sock.close()
            except OSError:
                pass
        try:
            self.sel.close()
        except OSError:
            pass
        try:
            self.leaderboard.close()
        except OSError:
            pass


def main() -> None:
    p = argparse.ArgumentParser(description="Nhom 06 LTM14 hybrid TCP+UDP 20 Hz Snake Server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=9006)
    p.add_argument("--udp-port", type=int, default=None)
    p.add_argument("--max-client", type=int, default=200)
    p.add_argument("--loss", type=float, default=0.0)
    p.add_argument("--walls", choices=["wrap", "solid"], default="wrap")
    p.add_argument("--db", default="leaderboard.db")
    a = p.parse_args()
    if not (0 < a.port < 65536) or (a.udp_port is not None and not (0 < a.udp_port < 65536)):
        p.error("port must be in 1..65535")
    if not (0.0 <= a.loss <= 1.0) or a.max_client < 1:
        p.error("loss must be in 0..1 and max-client >= 1")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(threadName)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    srv = SnakeServer(
        host=a.host,
        port=a.port,
        udp_port=a.udp_port,
        max_client=a.max_client,
        loss=a.loss,
        db_path=a.db,
        wrap_walls=(a.walls == "wrap"),
    )
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, lambda sig, frame: srv.shutdown())
    srv.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
