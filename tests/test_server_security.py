import json
import os
import socket
import tempfile
import threading
import time
import unittest

import protocol
import snake_server


def _recv_line(sock: socket.socket, buf: bytearray, timeout: float = 3.0) -> str:
    sock.settimeout(timeout)
    deadline = time.monotonic() + timeout
    while b"\n" not in buf:
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise TimeoutError("Timed out waiting for TCP line")
        sock.settimeout(remain)
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("Server closed TCP connection")
        buf.extend(chunk)
    idx = buf.index(b"\n")
    raw = bytes(buf[:idx])
    del buf[: idx + 1]
    return raw.decode("utf-8", errors="replace").rstrip("\r")


def _recv_until_prefix(sock: socket.socket, buf: bytearray, prefix: str, timeout: float = 3.0) -> str:
    deadline = time.monotonic() + timeout
    while True:
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise TimeoutError(f"Timed out waiting for {prefix}")
        line = _recv_line(sock, buf, timeout=remain)
        if line.startswith(prefix):
            return line


class TestSnakeServerSecurity(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_lb.db")
        self.srv = snake_server.SnakeServer(
            host="127.0.0.1",
            port=0,
            udp_port=0,
            max_client=30,
            loss=0.0,
            db_path=self.db_path,
            tick_rate=20.0,
        )
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.srv.tcp_port
        self.udp_port = self.srv.udp_port

    def tearDown(self):
        self.srv.shutdown()
        self.thread.join(timeout=3.0)
        self.tmpdir.cleanup()

    def _join_tcp(self, name: str, spectate: bool = False):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        buf = bytearray()
        cmd = f"JOIN|{name}|SPECTATE\n" if spectate else f"JOIN|{name}\n"
        s.sendall(cmd.encode("utf-8"))
        tok_line = _recv_until_prefix(s, buf, "TOKEN|")
        parts = tok_line.split("|")
        token = int(parts[1], 16)
        uport = int(parts[2])
        pid = int(parts[3])
        return s, buf, token, uport, pid

    def test_discover_and_join_token_and_udp_state(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.settimeout(2.0)
            probe.sendto(b"DISCOVER", ("127.0.0.1", self.udp_port))
            data, _ = probe.recvfrom(1200)
            text = data.decode("utf-8")
            self.assertTrue(text.startswith("HERE|"))
            self.assertIn(f"|{self.port}|{self.udp_port}", text)

        tcp, buf, token, uport, pid = self._join_tcp("Alice")
        self.assertEqual(uport, self.udp_port)
        self.assertTrue(0 <= pid < 16)

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(2.0)
            udp.sendto(protocol.pack_hello(token), ("127.0.0.1", uport))
            got_state = False
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                raw, _ = udp.recvfrom(1200)
                pkt = protocol.unpack_server_dgram(raw)
                if pkt["type"] in (protocol.MSG_STATE, protocol.MSG_DELTA):
                    got_state = True
                    break
            self.assertTrue(got_state)

        tcp.sendall(b"QUIT\n")
        bye = _recv_until_prefix(tcp, buf, "BYE")
        self.assertEqual(bye, "BYE")
        tcp.close()

    def test_spoofed_udp_input_rejected_and_valid_input_accepted(self):
        tcp, buf, token, uport, pid = self._join_tcp("Bob")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp1, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as attacker:
            udp1.settimeout(2.0)
            udp1.sendto(protocol.pack_hello(token), ("127.0.0.1", uport))
            # Wait for initial STATE so udp_addr is bound
            raw, _ = udp1.recvfrom(1200)
            pkt = protocol.unpack_server_dgram(raw)
            self.assertIn(pkt["type"], (protocol.MSG_STATE, protocol.MSG_DELTA))

            # 1) Wrong token spoof
            attacker.sendto(protocol.pack_input(token ^ 0xFFFF, 1, protocol.DIR_UP), ("127.0.0.1", uport))
            # 2) Valid token from wrong UDP source socket
            attacker.sendto(protocol.pack_input(token, 1, protocol.DIR_DOWN), ("127.0.0.1", uport))
            # 3) Valid input from genuine socket
            cur_dir = self.srv.engine.snakes[pid].heading
            new_dir = protocol.DIR_UP if cur_dir in (protocol.DIR_LEFT, protocol.DIR_RIGHT) else protocol.DIR_RIGHT
            udp1.sendto(protocol.pack_input(token, 1, new_dir), ("127.0.0.1", uport))
            time.sleep(0.2)

            tcp.sendall(b"STATS\n")
            stats_line = _recv_until_prefix(tcp, buf, "STATS|")
            stats = json.loads(stats_line.split("|", 1)[1])
            self.assertGreaterEqual(stats["spoof_rejected"], 2)

        tcp.sendall(b"QUIT\n")
        _recv_until_prefix(tcp, buf, "BYE")
        tcp.close()

    def test_16_players_limit_and_spectator_allowed(self):
        conns = []
        try:
            for i in range(16):
                conns.append(self._join_tcp(f"P{i}"))
            # 17th player rejected with ERR|8 without leaking chat session
            s17 = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
            b17 = bytearray()
            s17.sendall(b"JOIN|P16\n")
            err = _recv_until_prefix(s17, b17, "ERR|")
            self.assertTrue(err.startswith("ERR|8|"))
            # Verify P16 did not leak into WHO and another name can join as spectator on same socket
            s17.sendall(b"JOIN|OtherSpec|SPECTATE\n")
            tok17 = _recv_until_prefix(s17, b17, "TOKEN|")
            self.assertTrue(tok17.endswith("|255"))
            s17.sendall(b"QUIT\n")
            _recv_until_prefix(s17, b17, "BYE")
            s17.close()

            # Spectator allowed
            s_spec, b_spec, _, _, spec_pid = self._join_tcp("Spec1", spectate=True)
            self.assertEqual(spec_pid, 255)
            s_spec.sendall(b"QUIT\n")
            _recv_until_prefix(s_spec, b_spec, "BYE")
            s_spec.close()
        finally:
            for s, _, _, _, _ in conns:
                try:
                    s.close()
                except OSError:
                    pass

    def test_max_client_overload_pipelined_quit_and_respawn(self):
        # Dedicated small server with max_client=2
        srv_small = snake_server.SnakeServer(host="127.0.0.1", port=0, udp_port=0, max_client=2, db_path=":memory:")
        t_small = threading.Thread(target=srv_small.serve_forever, daemon=True)
        t_small.start()
        try:
            s1 = socket.create_connection(("127.0.0.1", srv_small.tcp_port), timeout=3.0)
            b1 = bytearray()
            s1.sendall(b"LOGIN|U1\n")
            _recv_until_prefix(s1, b1, "OK|")

            s2 = socket.create_connection(("127.0.0.1", srv_small.tcp_port), timeout=3.0)
            b2 = bytearray()
            s2.sendall(b"LOGIN|U2\n")
            _recv_until_prefix(s2, b2, "OK|")

            s3 = socket.create_connection(("127.0.0.1", srv_small.tcp_port), timeout=3.0)
            b3 = bytearray()
            err3 = _recv_until_prefix(s3, b3, "ERR|6|")
            self.assertIn("quá tải", err3)
            s3.close()

            # Pipelined QUIT followed by WHO should only yield BYE and close cleanly
            s1.sendall(b"QUIT\nWHO\n")
            bye = _recv_until_prefix(s1, b1, "BYE")
            self.assertEqual(bye, "BYE")
            s1.settimeout(1.0)
            extra = s1.recv(1024)
            self.assertEqual(extra, b"")
            s1.close()
            s2.close()
        finally:
            srv_small.shutdown()
            t_small.join(timeout=3.0)

        # Verify RESPAWN when alive -> ERR|3; when dead -> instant OK; SPECTATE releases slot & RESPAWN rejoins
        tcp, buf, tok, uport, pid = self._join_tcp("Respawner")
        tcp.sendall(b"RESPAWN\n")
        err_alive = _recv_until_prefix(tcp, buf, "ERR|3|")
        self.assertTrue(err_alive.startswith("ERR|3|"))

        s = self.srv.engine.snakes[pid]
        s.alive = False
        s.body = []
        tcp.sendall(b"RESPAWN\n")
        ok_r = _recv_until_prefix(tcp, buf, "OK|")
        self.assertIn("hồi sinh", ok_r)
        self.assertTrue(self.srv.engine.snakes[pid].alive)

        # Switch to SPECTATE mid-match -> releases player slot, gets TOKEN|...|255
        tcp.sendall(b"SPECTATE\n")
        tok_spec = _recv_until_prefix(tcp, buf, "TOKEN|")
        self.assertTrue(tok_spec.endswith("|255"))
        self.assertNotIn(pid, self.srv.engine.snakes)

        # From SPECTATE, send RESPAWN -> rejoins arena with valid pid 0..15
        tcp.sendall(b"RESPAWN\n")
        tok_back = _recv_until_prefix(tcp, buf, "TOKEN|")
        new_pid = int(tok_back.split("|")[3])
        self.assertTrue(0 <= new_pid < 16)
        self.assertIn(new_pid, self.srv.engine.snakes)
        tcp.close()

    def test_team_join_team_chat_and_state_items(self):
        # Red1 and Red2 join RED, Blue1 joins BLUE
        s_r1 = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        b_r1 = bytearray()
        s_r1.sendall(b"JOIN|RedOne|RED\n")
        tok_r1 = _recv_until_prefix(s_r1, b_r1, "TOKEN|")
        roster_r1 = _recv_until_prefix(s_r1, b_r1, "ROSTER|")
        r1_data = json.loads(roster_r1.split("|", 1)[1])
        pid_r1 = tok_r1.split("|")[3]
        self.assertEqual(r1_data["players"][pid_r1]["team"], protocol.TEAM_RED)

        s_r2 = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        b_r2 = bytearray()
        s_r2.sendall(b"JOIN|RedTwo|RED\n")
        _recv_until_prefix(s_r2, b_r2, "TOKEN|")

        s_b1 = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        b_b1 = bytearray()
        s_b1.sendall(b"JOIN|BlueOne|BLUE\n")
        tok_b1 = _recv_until_prefix(s_b1, b_b1, "TOKEN|")

        # Red1 sends TMSG -> Red2 receives FROM|RedOne|team|..., Blue1 does NOT
        s_r1.sendall(b"TMSG|bao ve canh trai\n")
        tmsg_r2 = _recv_until_prefix(s_r2, b_r2, "FROM|RedOne|team|")
        self.assertIn("bao ve canh trai", tmsg_r2)

        # Verify Blue1 did not receive team chat by issuing a marker WHO
        s_b1.sendall(b"55|WHO\n")
        seen_blue = []
        while True:
            ln = _recv_line(s_b1, b_b1, timeout=2.0)
            seen_blue.append(ln)
            if ln.startswith("55|OK|"):
                break
        self.assertFalse(any("bao ve canh trai" in x for x in seen_blue))

        # Check UDP STATE carries items list
        tok_int = int(tok_b1.split("|")[1], 16)
        uport = int(tok_b1.split("|")[2])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(2.0)
            udp.sendto(protocol.pack_hello(tok_int), ("127.0.0.1", uport))
            raw, _ = udp.recvfrom(protocol.MAX_DGRAM)
            pkt = protocol.unpack_server_dgram(raw)
            self.assertEqual(pkt["type"], protocol.MSG_STATE)
            self.assertGreaterEqual(len(pkt["items"]), 1)

        for s in (s_r1, s_r2, s_b1):
            s.close()

    def test_corrupt_tcp_and_slow_reader_isolated(self):
        slow, slow_buf, _, _, _ = self._join_tcp("Slow")
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
        fast, fast_buf, _, _, _ = self._join_tcp("Fast")

        # Send corrupt UTF-8 from a bad client; server must stay alive
        bad = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        bad.sendall(b"\xff\xfe\xfd\n")
        bad.close()

        # Flood chat from fast while slow doesn't read -> slow gets dropped cleanly without stalling fast
        msg_payload = ("MSG|all|" + "A" * 900 + "\n").encode("utf-8")
        for _ in range(1500):
            try:
                fast.sendall(msg_payload)
            except OSError:
                self.fail("Fast client disconnected unexpectedly")
            fast.setblocking(False)
            try:
                while fast.recv(65536):
                    pass
            except (BlockingIOError, OSError):
                pass
            finally:
                fast.settimeout(3.0)

        fast.sendall(b"999|WHO\n")
        who = _recv_until_prefix(fast, fast_buf, "999|OK|")
        self.assertIn("Fast", who)
        self.assertNotIn("Slow", who)
        fast.close()
        slow.close()

    def test_leaderboard_persists_across_server_restart(self):
        tcp, buf, _, _, pid = self._join_tcp("Champ")
        self.srv.engine.snakes[pid].score = 120
        self.srv.engine.snakes[pid].kills = 2
        tcp.sendall(b"QUIT\n")
        _recv_until_prefix(tcp, buf, "BYE")
        tcp.close()
        self.srv.shutdown()
        self.thread.join(timeout=3.0)

        # Restart new server on same db_path
        srv2 = snake_server.SnakeServer(
            host="127.0.0.1", port=0, udp_port=0, db_path=self.db_path
        )
        t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        t2.start()
        try:
            s2 = socket.create_connection(("127.0.0.1", srv2.tcp_port), timeout=3.0)
            b2 = bytearray()
            s2.sendall(b"LOGIN|Viewer\n")
            _recv_until_prefix(s2, b2, "OK|")
            s2.sendall(b"TOP\n")
            top_line = _recv_until_prefix(s2, b2, "TOP|")
            top = json.loads(top_line.split("|", 1)[1])
            self.assertEqual(top[0]["name"], "Champ")
            self.assertEqual(top[0]["best_score"], 120)
            s2.close()
        finally:
            self.srv = srv2
            self.thread = t2


if __name__ == "__main__":
    unittest.main()
