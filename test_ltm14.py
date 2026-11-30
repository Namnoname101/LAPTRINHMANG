#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - BỘ KIỂM THỬ TỰ ĐỘNG TỔNG HỢP (>= 18 CA)
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Văn Khôi (3120224079)
# Tệp mã nguồn   : test_ltm14.py
# Lệnh chạy      : python test_ltm14.py --host 127.0.0.1 --port 9006
# Chạy tự khởi server: python test_ltm14.py --spawn-server
# Nguồn gốc mã   :
#   - Kế thừa cấu trúc tự đếm Đạt/SAI, mọi lần đọc đều có timeout (không treo)
#     và chạy bằng subprocess thực từ test_bt7.py (BT7).
# ==============================================================================
"""Automated end-to-end test suite (>= 18 cases) for LTM14 hybrid TCP+UDP Snake."""
import argparse
import json
import os
import random
import socket
import subprocess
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


def _connect_tcp(host: str, port: int, timeout: float = 4.0) -> tuple[socket.socket, bytearray]:
    s = socket.create_connection((host, port), timeout=timeout)
    s.settimeout(timeout)
    return s, bytearray()


def _recv_line(sock: socket.socket, buf: bytearray, timeout: float = 4.0) -> str | None:
    deadline = time.monotonic() + timeout
    while b"\n" not in buf:
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise TimeoutError("Hết thời gian chờ dòng TCP")
        sock.settimeout(remain)
        chunk = sock.recv(4096)
        if not chunk:
            return None
        buf.extend(chunk)
        if len(buf) > 128 * 1024:
            break
    if b"\n" not in buf:
        return None
    idx = buf.index(b"\n")
    raw = bytes(buf[:idx])
    del buf[: idx + 1]
    return raw.decode("utf-8", errors="replace").rstrip("\r")


def _recv_prefix(sock: socket.socket, buf: bytearray, prefix: str, timeout: float = 4.0) -> str:
    deadline = time.monotonic() + timeout
    while True:
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise TimeoutError(f"Không nhận được {prefix}")
        line = _recv_line(sock, buf, timeout=remain)
        if line is None:
            raise ConnectionError("Server đóng kết nối")
        if line.startswith(prefix):
            return line


def _join_raw(host: str, port: int, name: str, spectate: bool = False):
    s, buf = _connect_tcp(host, port)
    cmd = f"JOIN|{name}|SPECTATE\n" if spectate else f"JOIN|{name}\n"
    s.sendall(cmd.encode("utf-8"))
    tok = _recv_prefix(s, buf, "TOKEN|")
    parts = tok.split("|")
    return s, buf, int(parts[1], 16), int(parts[2]), int(parts[3])


def _quit_raw(sock: socket.socket, buf: bytearray) -> None:
    try:
        sock.sendall(b"QUIT\n")
        _recv_prefix(sock, buf, "BYE", timeout=2.0)
    except (OSError, TimeoutError, ConnectionError):
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass


def case_01_discover(host: str, port: int, udp_port: int):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.settimeout(2.0)
        probe.sendto(b"DISCOVER", (host, udp_port))
        data, _ = probe.recvfrom(protocol.MAX_DGRAM)
        txt = data.decode("utf-8", errors="replace")
        ok = txt.startswith("HERE|") and f"|{port}|" in txt
        return ok, f"DISCOVER trả {txt!r}"


def case_02_codec_16_snakes(host: str, port: int, udp_port: int):
    snakes = [
        {
            "player_id": pid,
            "alive": True,
            "heading": protocol.DIR_UP,
            "shield": False,
            "respawn_sec": 0,
            "score": pid * 10,
            "body": [((pid * 3) % 58, y) for y in range(35)],
        }
        for pid in range(16)
    ]
    foods = [(i * 3 + 1, 39) for i in range(12)]
    pkt = protocol.pack_state(100, 1000, foods, snakes)
    dec = protocol.unpack_server_dgram(pkt)
    ok = len(pkt) <= protocol.MAX_DGRAM and len(dec["snakes"]) == 16 and dec["snakes"][5]["body"] == snakes[5]["body"]
    return ok, f"STATE 16 rắn x 35 đốt = {len(pkt)} B (<= {protocol.MAX_DGRAM} B)"


def case_03_out_of_order_before_login(host: str, port: int, udp_port: int):
    s, buf = _connect_tcp(host, port)
    try:
        results = []
        for cmd in ("WHO", "MSG|all|hi", "TOP", "RESPAWN"):
            s.sendall((cmd + "\n").encode("utf-8"))
            ans = _recv_line(s, buf)
            results.append(ans or "")
        ok = all(r.startswith("ERR|3|") for r in results)
        return ok, f"Lệnh trước đăng nhập trả {results}"
    finally:
        s.close()


def case_04_invalid_names(host: str, port: int, udp_port: int):
    s, buf = _connect_tcp(host, port)
    try:
        bad_names = ["", "all", "a|b", "ten_rat_dai_vuot_qua_20_ky_tu"]
        errs = []
        for n in bad_names:
            s.sendall(f"LOGIN|{n}\n".encode("utf-8"))
            ans = _recv_line(s, buf)
            errs.append(ans or "")
        ok = all(e.startswith("ERR|1|") for e in errs)
        return ok, f"Tên không hợp lệ bị từ chối: {len(errs)}/4"
    finally:
        s.close()


def case_05_concurrent_login_race(host: str, port: int, udp_port: int):
    barrier = threading.Barrier(5)
    outcomes = {}

    def worker(idx: int):
        s, buf = _connect_tcp(host, port)
        try:
            barrier.wait(timeout=5)
            s.sendall(b"LOGIN|TrungTenTest\n")
            ans = _recv_line(s, buf)
            outcomes[idx] = (s, buf, ans or "")
        except Exception as exc:  # noqa: BLE001
            outcomes[idx] = (s, buf, f"EXC {exc}")

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(8)
    oks = sum(ans.startswith("OK|") for _, _, ans in outcomes.values())
    errs = sum(ans.startswith("ERR|2|") for _, _, ans in outcomes.values())
    for s, buf, _ in outcomes.values():
        _quit_raw(s, buf)
    return oks == 1 and errs == 4, f"5 luồng LOGIN cùng tên: OK={oks}, ERR|2={errs}"


def case_06_join_and_receive_udp_state(host: str, port: int, udp_port: int):
    s, buf, tok, uport, pid = _join_raw(host, port, "T6_Player")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(2.5)
            udp.sendto(protocol.pack_hello(tok), (host, uport))
            raw, _ = udp.recvfrom(protocol.MAX_DGRAM)
            pkt = protocol.unpack_server_dgram(raw)
            ok = pkt["type"] in (protocol.MSG_STATE, protocol.MSG_DELTA) and 0 <= pid < 16
            return ok, f"JOIN pid={pid} nhận gói UDP type={pkt['type']:#x}"
    finally:
        _quit_raw(s, buf)


def case_07_16_players_full_and_spectator(host: str, port: int, udp_port: int):
    conns = []
    try:
        for i in range(16):
            conns.append(_join_raw(host, port, f"Full_{i}"))
        s17, b17 = _connect_tcp(host, port)
        s17.sendall(b"JOIN|Full_16\n")
        err17 = _recv_prefix(s17, b17, "ERR|")
        s17.close()

        ss, bs, _, _, spid = _join_raw(host, port, "Full_Spec", spectate=True)
        _quit_raw(ss, bs)
        ok = err17.startswith("ERR|8|") and spid == 255
        return ok, f"17th player={err17!r}, spectator pid={spid}"
    finally:
        for s, buf, _, _, _ in conns:
            _quit_raw(s, buf)


def case_08_join_leave_mid_match(host: str, port: int, udp_port: int):
    conns = [_join_raw(host, port, f"Mid_{i}") for i in range(16)]
    try:
        # Leave 1 player mid-match -> another player can immediately take slot
        s0, b0, _, _, _ = conns.pop(0)
        _quit_raw(s0, b0)
        s_new, b_new, _, _, new_pid = _join_raw(host, port, "Mid_New")
        _quit_raw(s_new, b_new)
        return 0 <= new_pid < 16, f"Rời giữa trận và vào thế chỗ pid={new_pid}"
    finally:
        for s, buf, _, _, _ in conns:
            _quit_raw(s, buf)


def case_09_udp_input_and_spectator_ignored(host: str, port: int, udp_port: int):
    net = snake_net.SnakeClientNet(host, port, udp_port=udp_port)
    spec_s, spec_b, spec_tok, uport, spid = _join_raw(host, port, "SpecIn", spectate=True)
    try:
        pid, _ = net.join("SteerBot")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            _, curr, _, _ = net.render_snapshot()
            if curr is not None:
                break
            time.sleep(0.05)
        _, curr0, _, _ = net.render_snapshot()
        assert curr0 is not None
        h0 = curr0["snakes"][pid]["heading"]
        target_dir = protocol.DIR_UP if h0 in (protocol.DIR_LEFT, protocol.DIR_RIGHT) else protocol.DIR_RIGHT
        reverse_dir = snake_engine.OPPOSITE_DIR[target_dir]

        net.send_input(target_dir)
        time.sleep(0.15)
        _, curr1, _, _ = net.render_snapshot()
        assert curr1 is not None
        h1 = curr1["snakes"][pid]["heading"]

        # Attempt immediate 180 reversal -> must stay h1 (or not become reverse_dir directly)
        net.send_input(reverse_dir)
        time.sleep(0.15)
        _, curr2, _, _ = net.render_snapshot()
        assert curr2 is not None
        h2 = curr2["snakes"][pid]["heading"]

        # Spectator sends INPUT -> ignored safely
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as us:
            us.sendto(protocol.pack_hello(spec_tok), (host, uport))
            us.sendto(protocol.pack_input(spec_tok, 1, protocol.DIR_LEFT), (host, uport))

        ok = (h1 == target_dir) and (h2 != reverse_dir) and (spid == 255)
        return ok, f"heading {h0}->{h1}->{h2}, spectator pid={spid}"
    finally:
        net.close()
        _quit_raw(spec_s, spec_b)


def _get_stats(host: str, port: int) -> dict:
    s, buf = _connect_tcp(host, port)
    try:
        s.sendall(b"STATS\n")
        line = _recv_prefix(s, buf, "STATS|")
        return json.loads(line.split("|", 1)[1])
    finally:
        s.close()


def case_10_spoof_bad_token_rejected(host: str, port: int, udp_port: int):
    before = _get_stats(host, port)["spoof_rejected"]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as att:
        for i in range(1, 6):
            att.sendto(protocol.pack_input(0xDEADBEEFCAFEBABE, i, protocol.DIR_UP), (host, udp_port))
    time.sleep(0.15)
    after = _get_stats(host, port)["spoof_rejected"]
    return after >= before + 5, f"spoof_rejected tăng {before} -> {after} (+{after - before})"


def case_11_spoof_wrong_source_addr_rejected(host: str, port: int, udp_port: int):
    s, buf, tok, uport, _ = _join_raw(host, port, "AuthOwner")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as owner, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as spoof:
            owner.settimeout(2.0)
            owner.sendto(protocol.pack_hello(tok), (host, uport))
            owner.recvfrom(protocol.MAX_DGRAM)
            before = _get_stats(host, port)["spoof_rejected"]
            for i in range(1, 4):
                spoof.sendto(protocol.pack_input(tok, i, protocol.DIR_DOWN), (host, uport))
            time.sleep(0.15)
            after = _get_stats(host, port)["spoof_rejected"]
            return after >= before + 3, f"Sai nguồn UDP dù đúng token: +{after - before} gói bị loại"
    finally:
        _quit_raw(s, buf)


def case_12_udp_ping_pong(host: str, port: int, udp_port: int):
    s, buf, tok, uport, _ = _join_raw(host, port, "PingUser")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(2.0)
            ts = 123456789
            udp.sendto(protocol.pack_ping(tok, 77, ts), (host, uport))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                raw, _ = udp.recvfrom(protocol.MAX_DGRAM)
                pkt = protocol.unpack_server_dgram(raw)
                if pkt["type"] == protocol.MSG_PONG:
                    ok = pkt["seq"] == 77 and pkt["client_ts_ms"] == ts
                    return ok, f"PONG seq={pkt['seq']} ts={pkt['client_ts_ms']}"
        return False, "Không nhận được PONG"
    finally:
        _quit_raw(s, buf)


def case_13_client_stale_filter_and_delta_recovery(host: str, port: int, udp_port: int):
    eng = snake_engine.SnakeEngine(rng=random.Random(55))
    eng.add_player("R1")
    eng.add_player("R2")
    tr = snake_net.StateTracker()
    eng.step()
    p1 = protocol.pack_state(eng.tick, 10, eng.foods, eng.snapshot_dict()["snakes"])
    tr.process_packet(p1)
    tr.process_packet(p1)  # duplicate
    steps = []
    for _ in range(3):
        sr = eng.step()
        steps.append({"tick": sr["tick"], "foods": sr["foods"] if sr["food_changed"] else None, "events": sr["events"]})
    d = protocol.pack_delta(eng.tick, steps)
    res = tr.process_packet(d)
    ok = res["applied"] and tr.dropped_stale == 1 and tr.last_tick == 4
    return ok, f"stale_dropped={tr.dropped_stale}, recovered tick={tr.last_tick}"


def case_14_in_match_chat_and_who(host: str, port: int, udp_port: int):
    s1, b1, _, _, _ = _join_raw(host, port, "ChatA")
    s2, b2, _, _, _ = _join_raw(host, port, "ChatB")
    try:
        s1.sendall(b"MSG|all|xin chao ca phong\n")
        s1.sendall(b"MSG|ChatB|tin mat rieng\n")
        pub = _recv_prefix(s2, b2, "FROM|ChatA|all|")
        prv = _recv_prefix(s2, b2, "FROM|ChatA|private|")
        s1.sendall(b"14|WHO\n")
        who = _recv_prefix(s1, b1, "14|OK|")
        ok = ("xin chao" in pub) and ("tin mat" in prv) and ("ChatA" in who) and ("ChatB" in who)
        return ok, f"pub={pub!r}, prv={prv!r}, who={who!r}"
    finally:
        _quit_raw(s1, b1)
        _quit_raw(s2, b2)


def case_15_corrupt_tcp_and_udp_resilience(host: str, port: int, udp_port: int):
    bad1, _ = _connect_tcp(host, port)
    bad1.sendall(b"\xff\xfe\xfd\n")
    bad1.close()

    bad2, _ = _connect_tcp(host, port)
    bad2.sendall(b"X" * (70 * 1024) + b"\n")
    bad2.close()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.sendto(b"\x99\x00\x01\x02", (host, udp_port))
        u.sendto(b"Z" * 1300, (host, udp_port))

    s, buf, _, _, _ = _join_raw(host, port, "Survivor")
    _quit_raw(s, buf)
    return True, "Server vẫn sống sau UTF-8 hỏng, dòng >64KB và UDP rác/quá 1200B"


def case_16_abrupt_tcp_disconnect_cleans_name(host: str, port: int, udp_port: int):
    s1, b1, _, _, _ = _join_raw(host, port, "DropClient")
    s1.close()  # Abrupt close without QUIT
    time.sleep(0.2)
    # Rejoin immediately with the exact same name -> must succeed (not stuck in WHO)
    s2, b2, _, _, pid2 = _join_raw(host, port, "DropClient")
    _quit_raw(s2, b2)
    return 0 <= pid2 < 16, f"Ngắt đột ngột được dọn sạch, vào lại cùng tên pid={pid2}"


def case_17_slow_tcp_reader_cut(host: str, port: int, udp_port: int):
    slow, _ = _connect_tcp(host, port)
    slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
    slow.sendall(b"LOGIN|SlowTcp\n")
    fast, fbuf = _connect_tcp(host, port)
    fast.sendall(b"LOGIN|FastTcp\n")
    _recv_prefix(fast, fbuf, "OK|")
    try:
        payload = ("MSG|all|" + "M" * 900 + "\n").encode("utf-8")
        for _ in range(1200):
            fast.sendall(payload)
            fast.setblocking(False)
            try:
                while fast.recv(65536):
                    pass
            except (BlockingIOError, OSError):
                pass
            finally:
                fast.settimeout(4.0)
        fast.sendall(b"888|WHO\n")
        who = _recv_prefix(fast, fbuf, "888|OK|")
        ok = "FastTcp" in who and "SlowTcp" not in who
        return ok, f"WHO sau flood: {who!r}"
    finally:
        _quit_raw(fast, fbuf)
        try:
            slow.close()
        except OSError:
            pass


def case_18_gui_selftest_subprocess(host: str, port: int, udp_port: int):
    cmd = [sys.executable, "snake_client_gui.py", "--host", host, "--port", str(port), "--ten", "GuiAutoTest", "--selftest"]
    if udp_port != port:
        cmd.extend(["--udp-port", str(udp_port)])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=10)
    ok = proc.returncode == 0 and "Đạt" in proc.stdout
    return ok, proc.stdout.strip() or proc.stderr.strip()


def case_19_team_mode_and_team_chat(host: str, port: int, udp_port: int):
    s_r1, b_r1 = _connect_tcp(host, port)
    s_r2, b_r2 = _connect_tcp(host, port)
    s_b1, b_b1 = _connect_tcp(host, port)
    try:
        s_r1.sendall(b"JOIN|TeamR1|RED\n")
        _recv_prefix(s_r1, b_r1, "TOKEN|")
        s_r2.sendall(b"JOIN|TeamR2|RED\n")
        _recv_prefix(s_r2, b_r2, "TOKEN|")
        s_b1.sendall(b"JOIN|TeamB1|BLUE\n")
        _recv_prefix(s_b1, b_b1, "TOKEN|")

        s_r1.sendall(b"TMSG|chi chien thuat doi do\n")
        got_r2 = _recv_prefix(s_r2, b_r2, "FROM|TeamR1|team|")
        s_b1.sendall(b"19|WHO\n")
        blue_lines = []
        while True:
            ln = _recv_line(s_b1, b_b1, timeout=2.0)
            if ln is None:
                break
            blue_lines.append(ln)
            if ln.startswith("19|OK|"):
                break
        ok = ("chi chien thuat" in got_r2) and not any("chi chien thuat" in x for x in blue_lines)
        return ok, f"Đồng đội nhận {got_r2!r}, đội Xanh không thấy"
    finally:
        _quit_raw(s_r1, b_r1)
        _quit_raw(s_r2, b_r2)
        _quit_raw(s_b1, b_b1)


def case_20_powerup_items_in_udp_state(host: str, port: int, udp_port: int):
    s, buf, tok, uport, _ = _join_raw(host, port, "ItemWatch")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(2.5)
            udp.sendto(protocol.pack_hello(tok), (host, uport))
            raw, _ = udp.recvfrom(protocol.MAX_DGRAM)
            pkt = protocol.unpack_server_dgram(raw)
            items = pkt.get("items", [])
            ok = pkt["type"] == protocol.MSG_STATE and len(items) >= 1 and len(raw) <= protocol.MAX_DGRAM
            return ok, f"STATE có {len(items)} vật phẩm ({len(raw)} B)"
    finally:
        _quit_raw(s, buf)


CASES = [
    ("01. Tìm server UDP DISCOVER/HERE", case_01_discover),
    ("02. Nén trạng thái 16 rắn <= 1200 B", case_02_codec_16_snakes),
    ("03. Sai trình tự trước LOGIN trả ERR|3", case_03_out_of_order_before_login),
    ("04. Kiểm tra tên hợp lệ / cấm | / all", case_04_invalid_names),
    ("05. 5 luồng LOGIN cùng tên -> 1 OK, 4 ERR", case_05_concurrent_login_race),
    ("06. JOIN cấp TOKEN và nhận UDP STATE", case_06_join_and_receive_udp_state),
    ("07. Đầy 16 người chơi + người xem vẫn vào", case_07_16_players_full_and_spectator),
    ("08. Vào ra giữa chừng nhường slot", case_08_join_leave_mid_match),
    ("09. UDP INPUT đổi hướng & chặn quay 180", case_09_udp_input_and_spectator_ignored),
    ("10. Chặn INPUT giả mạo sai token", case_10_spoof_bad_token_rejected),
    ("11. Chặn INPUT đúng token sai địa chỉ UDP", case_11_spoof_wrong_source_addr_rejected),
    ("12. UDP PING/PONG đo RTT", case_12_udp_ping_pong),
    ("13. Client lọc gói cũ & nối DELTA bị mất", case_13_client_stale_filter_and_delta_recovery),
    ("14. Chat chung, chat riêng và WHO", case_14_in_match_chat_and_who),
    ("15. Chịu UTF-8 hỏng, dòng >64KB, UDP rác", case_15_corrupt_tcp_and_udp_resilience),
    ("16. Ngắt kết nối đột ngột dọn phiên đúng 1 lần", case_16_abrupt_tcp_disconnect_cleans_name),
    ("17. Cắt client TCP đọc chậm không nghẽn phòng", case_17_slow_tcp_reader_cut),
    ("18. Chạy snake_client_gui.py --selftest", case_18_gui_selftest_subprocess),
    ("19. Chơi theo đội (Đỏ/Xanh) & chat nội bộ TMSG", case_19_team_mode_and_team_chat),
    ("20. Vật phẩm hỗ trợ đồng bộ trong UDP STATE", case_20_powerup_items_in_udp_state),
]


def main() -> int:
    ap = argparse.ArgumentParser(description="Nhom 06 LTM14 automated test suite")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9006)
    ap.add_argument("--udp-port", type=int, default=None)
    ap.add_argument("--spawn-server", action="store_true", help="Tự bật server tạm để chạy kiểm thử")
    args = ap.parse_args()

    srv = None
    srv_thread = None
    host = args.host
    port = args.port
    udp_port = args.udp_port if args.udp_port is not None else args.port

    if args.spawn_server:
        srv = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, db_path=":memory:")
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        host = "127.0.0.1"
        port = srv.tcp_port
        udp_port = srv.udp_port

    passed = 0
    failed = 0
    try:
        print(f"=== KIỂM THỬ TỰ ĐỘNG LTM14 ({host}:{port}, UDP/{udp_port}) ===")
        for label, fn in CASES:
            try:
                ok, detail = fn(host, port, udp_port)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"Ngoại lệ: {exc}"
            tag = "Đạt" if ok else "SAI"
            if ok:
                passed += 1
            else:
                failed += 1
            print(f"[{tag}] {label} -> {detail}")
        print(f"=== TỔNG KẾT: {passed} Đạt, {failed} SAI (tổng {len(CASES)} ca) ===")
        return 0 if failed == 0 else 1
    finally:
        if srv is not None:
            srv.shutdown()
            if srv_thread is not None:
                srv_thread.join(timeout=3.0)


if __name__ == "__main__":
    raise SystemExit(main())
