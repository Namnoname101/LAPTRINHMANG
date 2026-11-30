#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - THÍ NGHIỆM 16 BOT CHƠI TRONG 2 PHÚT VỚI MẤT GÓI 0 / 0.1 / 0.3
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Văn Khôi (3120224079)
# Tệp mã nguồn   : exp_ltm14.py
# Lệnh chạy chuẩn: python exp_ltm14.py --spawn-server --duration 120 --losses 0,0.1,0.3
# Chạy thử nhanh : python exp_ltm14.py --spawn-server --duration 5 --losses 0,0.1,0.3
# Nguồn gốc mã   :
#   - Thực hiện đúng kịch bản thí nghiệm bắt buộc của đề tài LTM14:
#     16 bot tự chơi với --loss 0 / 0.1 / 0.3, đo nhịp/giây thực ở server,
#     kích thước datagram trung bình STATE vs DELTA, tỉ lệ gói client bỏ/mất,
#     và kiểm chứng 100% gói INPUT giả mạo (sai token / sai nguồn) bị loại.
# ==============================================================================
"""16-bot automated experiment for LTM14 (0%, 10%, 30% packet loss + anti-spoofing)."""
import argparse
import json
import os
import platform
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
import snake_engine
import snake_net
import snake_server


def _choose_bot_direction(curr_state: dict, pid: int, rng: random.Random) -> int | None:
    snakes = curr_state.get("snakes") or {}
    me = snakes.get(pid)
    if not me or not me.get("alive") or not me.get("body"):
        return None
    hx, hy = me["body"][0]
    heading = me["heading"]
    opp = snake_engine.OPPOSITE_DIR[heading]

    occupied = set()
    for s in snakes.values():
        if s.get("alive"):
            occupied.update(s.get("body") or [])

    foods = curr_state.get("foods") or []
    best_dir = None
    best_score = -10**9

    for d, (dx, dy) in protocol.DIR_VECTORS.items():
        if d == opp:
            continue
        nx = (hx + dx) % protocol.GRID_W
        ny = (hy + dy) % protocol.GRID_H
        if (nx, ny) in occupied:
            continue
        score = 0.0
        nx2 = (nx + dx) % protocol.GRID_W
        ny2 = (ny + dy) % protocol.GRID_H
        if (nx2, ny2) in occupied:
            score -= 50.0
        if foods:
            nearest = min(abs(nx - fx) + abs(ny - fy) for fx, fy in foods)
            score -= nearest * 2.0
        if d == heading:
            score += 0.5
        score += rng.uniform(0.0, 0.3)
        if score > best_score:
            best_score = score
            best_dir = d
    return best_dir


def _query_stats(host: str, port: int) -> dict:
    with socket.create_connection((host, port), timeout=4.0) as s:
        s.sendall(b"STATS\n")
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").rstrip("\r")
        return json.loads(line.split("|", 1)[1])


def run_single_trial(host: str, port: int, udp_port: int | None, bots_count: int, duration: float, loss_rate: float, spawn_server: bool) -> dict:
    srv = None
    srv_thread = None
    if spawn_server:
        srv = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, loss=loss_rate, db_path=":memory:")
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        host = "127.0.0.1"
        port = srv.tcp_port
        udp_port = srv.udp_port
    else:
        udp_port = udp_port if udp_port is not None else port

    clients: list[snake_net.SnakeClientNet] = []
    stop_bots = threading.Event()
    rng = random.Random(2026)

    try:
        stats_before = _query_stats(host, port)
        for i in range(bots_count):
            c_loss = 0.0 if spawn_server else loss_rate
            c = snake_net.SnakeClientNet(host, port, udp_port=udp_port, loss=c_loss, rng=random.Random(1000 + i))
            c.join(f"Bot_{i:02d}")
            clients.append(c)

        def bot_loop(idx: int, client: snake_net.SnakeClientNet):
            local_rng = random.Random(500 + idx)
            last_sent_tick = -1
            last_respawn = 0.0
            while not stop_bots.is_set():
                _, curr, _, metrics = client.render_snapshot()
                if curr is not None and client.player_id is not None:
                    me = (curr.get("snakes") or {}).get(client.player_id)
                    if me is not None and not me.get("alive"):
                        now = time.monotonic()
                        if now - last_respawn >= 0.4:
                            client.request_respawn()
                            last_respawn = now
                    elif metrics["tick"] != last_sent_tick:
                        last_sent_tick = metrics["tick"]
                        d = _choose_bot_direction(curr, client.player_id, local_rng)
                        if d is not None:
                            client.send_input(d)
                stop_bots.wait(0.04)

        bot_threads = [threading.Thread(target=bot_loop, args=(i, c), daemon=True) for i, c in enumerate(clients)]
        t_start = time.monotonic()
        for bt in bot_threads:
            bt.start()

        # Inject 60 spoofed INPUT packets (30 wrong token, 30 wrong source socket)
        spoof_sent = 60
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as att:
            for k in range(30):
                att.sendto(protocol.pack_input(0xBADCAFE000 + k, k + 1, protocol.DIR_UP), (host, udp_port))
            if clients and clients[0].token is not None:
                for k in range(30):
                    att.sendto(protocol.pack_input(clients[0].token, k + 1000, protocol.DIR_DOWN), (host, udp_port))

        time.sleep(duration)
        stop_bots.set()
        for bt in bot_threads:
            bt.join(timeout=2.0)

        stats_after = _query_stats(host, port)
        d_ticks = stats_after["tick"] - stats_before["tick"]
        d_elapsed = max(0.001, stats_after["elapsed_sec"] - stats_before["elapsed_sec"])
        actual_tps = d_ticks / d_elapsed

        d_full_pkts = max(1, stats_after["full_packets"] - stats_before["full_packets"])
        d_full_bytes = stats_after["full_bytes_total"] - stats_before["full_bytes_total"]
        d_delta_pkts = max(1, stats_after["delta_packets"] - stats_before["delta_packets"])
        d_delta_bytes = stats_after["delta_bytes_total"] - stats_before["delta_bytes_total"]

        spoof_blocked = stats_after["spoof_rejected"] - stats_before["spoof_rejected"]

        loss_vals = []
        rx_vals = []
        stale_sum = 0
        for c in clients:
            _, _, _, m = c.render_snapshot()
            loss_vals.append(m["loss_pct"])
            rx_vals.append(m["rx_tps"])
            stale_sum += m["dropped_stale"]

        return {
            "loss_cfg": loss_rate,
            "bots": bots_count,
            "duration_s": round(d_elapsed, 2),
            "server_tps": round(actual_tps, 2),
            "avg_state_bytes": round(d_full_bytes / d_full_pkts, 1),
            "avg_delta_bytes": round(d_delta_bytes / d_delta_pkts, 1),
            "client_loss_pct": round(sum(loss_vals) / max(1, len(loss_vals)), 1),
            "client_rx_tps": round(sum(rx_vals) / max(1, len(rx_vals)), 1),
            "stale_dropped": stale_sum,
            "spoof_sent": spoof_sent,
            "spoof_blocked": spoof_blocked,
        }
    finally:
        stop_bots.set()
        for c in clients:
            c.close()
        if srv is not None:
            srv.shutdown()
            if srv_thread is not None:
                srv_thread.join(timeout=3.0)


def main() -> int:
    ap = argparse.ArgumentParser(description="Nhom 06 LTM14 16-bot packet-loss & bandwidth experiment")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9006)
    ap.add_argument("--udp-port", type=int, default=None)
    ap.add_argument("--bots", type=int, default=16)
    ap.add_argument("--duration", type=float, default=120.0)
    ap.add_argument("--losses", default="0,0.1,0.3")
    ap.add_argument("--spawn-server", action="store_true")
    args = ap.parse_args()

    losses = [float(x.strip()) for x in args.losses.split(",") if x.strip()]
    print("=== MÔI TRƯỜNG ĐO ĐẠC ===")
    print(f"OS      : {platform.platform()}")
    print(f"CPU     : {os.cpu_count()} logical cores")
    print(f"Python  : {sys.version.split()[0]}")
    print(f"Network : {'loopback 127.0.0.1' if args.spawn_server or args.host == '127.0.0.1' else args.host}")
    print(f"Config  : {args.bots} bots x {args.duration:.0f}s | losses={losses}")
    print()

    rows = []
    for lr in losses:
        print(f"-> Đang chạy kịch bản --loss {lr} ({args.bots} bots, {args.duration:.0f}s)...", flush=True)
        row = run_single_trial(args.host, args.port, args.udp_port, args.bots, args.duration, lr, args.spawn_server)
        rows.append(row)

    print()
    print("| Loss cấu hình | Server nhịp/s | STATE TB (B) | DELTA TB (B) | Mất gói đo (%) | Nhịp nhận TB/s | Spoof bị loại |")
    print("|---:|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        print(
            f"| {r['loss_cfg']:.1f} | {r['server_tps']:.2f} | {r['avg_state_bytes']:.1f} | "
            f"{r['avg_delta_bytes']:.1f} | {r['client_loss_pct']:.1f}% | {r['client_rx_tps']:.1f} | "
            f"{r['spoof_blocked']}/{r['spoof_sent']} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
