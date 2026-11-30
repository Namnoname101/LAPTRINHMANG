#!/usr/bin/env python3
# ==============================================================================
# BÀI TẬP THỰC HÀNH NHÓM SỐ 4 - LẬP TRÌNH ỨNG DỤNG UDP
# Nhóm thực hiện : Nhóm 06 (Cổng UDP: 9006)
# Thành viên viết: Phùng Đình Tuấn Kiệt (3120224082)
# Tệp mã nguồn   : udp_chat_client.py
# Lệnh chạy      : python udp_chat_client.py --host 127.0.0.1 --port 9006 --name Tuan_3120224171
# Tìm server LAN : python udp_chat_client.py --find --port 9006 --name Tuan_3120224171
# Nguồn gốc mã   :
#   - Tham khảo từ Slide Chương 4: Khung Client kết nối UDP connect(), luồng daemon nhận tin
#     chạy nền song song với luồng nhập bàn phím, cơ chế gửi heartbeat định kỳ.
#   - Nhóm tự viết thêm: Tự động dò tìm Server bằng broadcast DISCOVER (--find); vòng lặp
#     đăng nhập bắt riêng từng ngoại lệ tiếng Việt và cho nhập lại tên khi nhận ERR;
#     bóc tách cú pháp chat riêng @tên thành MSG|target|body; lệnh /who tra cứu online;
#     bắt ngắt bàn phím (Ctrl+C, Ctrl+D, /quit) gửi QUIT giải phóng tài nguyên phiên.
#   - Sửa ở Bài tập 7 (Nhóm 06): tách đoạn đổi dòng người dùng gõ (@tên, /who, /quit,
#     tin chung) trong main() thành hàm to_command(line) ở mức mô-đun để
#     gui_chat_client.py import lại; bắt ConnectionError thay cho ConnectionRefusedError
#     theo nhận xét Bài tập 4. Logic còn lại giữ nguyên bản Bài tập 4.
# ==============================================================================
"""Interactive UDP client: exactly ONE socket-reader thread after LOGIN."""
import argparse
import itertools
import socket
import sys
import threading
import time

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from protocol import ask, recv_dgram, response_matches, send_dgram


def to_command(line: str) -> str:
    """Đổi dòng người dùng gõ thành lệnh giao thức: /quit -> QUIT, /who -> WHO,
    @tên nội dung -> MSG|tên|nội dung, còn lại -> MSG|all|dòng. Dòng rỗng -> ''.
    Sai cú pháp @tên thì ném ValueError."""
    line = line.strip()
    if not line:
        return ''
    if line == '/quit':
        return 'QUIT'
    if line == '/who':
        return 'WHO'
    if line.startswith('!'):
        body = line[1:].strip()
        if not body:
            raise ValueError('Cú pháp chat đội: !nội dung')
        return f'TMSG|{body}'
    if line.startswith('@'):
        target, sep, body = line[1:].partition(' ')
        if not sep or not target or not body.strip():
            raise ValueError('Cú pháp đúng: @tên nội dung')
        return f'MSG|{target}|{body}'
    return 'MSG|all|' + line


def discover_server_endpoints(port: int, timeout_sec: float = 2.0) -> tuple[str, int, int]:
    """Broadcast DISCOVER to UDP/<port> and return (host, tcp_port, udp_port)."""
    print(f'[TÌM SERVER] phát DISCOVER broadcast UDP/{port} trong {timeout_sec:.1f} giây...', flush=True)
    found = []
    seen = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        probe.settimeout(0.2)
        limit = time.monotonic() + timeout_sec
        next_probe = 0.0
        while time.monotonic() < limit:
            if time.monotonic() >= next_probe:
                send_dgram(probe, 'DISCOVER', ('255.255.255.255', port))
                next_probe = time.monotonic() + 0.6  # Few datagrams; tolerates lost broadcast
            try:
                text, peer = recv_dgram(probe)
            except socket.timeout:
                continue
            except (OSError, ValueError):
                continue
            parts = text.split('|')
            if len(parts) >= 3 and parts[0] == 'HERE' and parts[2].isdigit():
                tcp_p = int(parts[2])
                udp_p = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else tcp_p
                key = (peer[0], tcp_p, udp_p)
                if key not in seen:
                    seen.add(key)
                    found.append((peer[0], tcp_p, udp_p, parts[1]))
                    print(f'[PHÁT HIỆN] {parts[1]} tại {peer[0]}:{tcp_p} (UDP/{udp_p})', flush=True)
                    break
    if not found:
        raise TimeoutError('Không phát hiện được server LAN (mạng có thể chặn broadcast).')
    host, tcp_p, udp_p, _ = found[0]
    return host, tcp_p, udp_p


def discover_server(port: int) -> tuple[str, int]:
    host, tcp_p, _ = discover_server_endpoints(port)
    return host, tcp_p


class ClientRuntime:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.running = threading.Event()
        self.running.set()
        self.counter = itertools.count(1)
        self.pending = {}
        self.lock = threading.Lock()
        self.receiver = threading.Thread(target=self._listen_and_heartbeat, name='udp-receiver', daemon=True)

    def start(self):
        self.receiver.start()

    def ask(self, command: str, timeout: float = 0.5, attempts: int = 4):
        rid = str(next(self.counter))
        message = rid + '|' + command
        ready = threading.Event()
        item = {'command': message, 'event': ready, 'response': None}
        with self.lock:
            self.pending[rid] = item
        try:
            for k in range(1, attempts + 1):
                send_dgram(self.sock, message)
                if ready.wait(timeout * 2 ** (k - 1)):
                    return item['response'], k
            raise TimeoutError(f'Không có phản hồi hợp lệ sau {attempts} lần gửi')
        finally:
            with self.lock:
                self.pending.pop(rid, None)

    def _listen_and_heartbeat(self):
        last_ping = time.monotonic()
        while self.running.is_set():
            if time.monotonic() - last_ping >= 20:
                try:
                    # Heartbeat uses its own request ID, cannot collide with foreground ACK.
                    rid = str(next(self.counter))
                    send_dgram(self.sock, f'{rid}|PING|hb{rid}')
                    last_ping = time.monotonic()
                except (OSError, ValueError):
                    break
            try:
                message, _ = recv_dgram(self.sock)
            except socket.timeout:
                continue
            except ValueError as exc:
                print(f'\n[DATAGRAM BỊ LOẠI] {exc}', flush=True)
                continue
            except OSError:
                break
            if message.startswith(('SYS|', 'FROM|')):
                print(f'\n{message}\n> ', end='', flush=True)
                continue
            rid, sep, _ = message.partition('|')
            with self.lock:
                item = self.pending.get(rid) if sep else None
                if item and response_matches(item['command'], message):
                    item['response'] = message.split('|', 1)[1]
                    item['event'].set()
                    continue
            # PONG from heartbeat, stale replies and broadcasts are intentionally ignored.

    def shutdown(self):
        self.running.clear()
        self.receiver.join(timeout=1.0)


def main():
    p = argparse.ArgumentParser(description='Nhom 06 UDP chat client')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=9006)
    p.add_argument('--find', action='store_true', help='DISCOVER/HERE broadcast LAN (2 seconds)')
    p.add_argument('--name', default=None)
    args = p.parse_args()
    try:
        host, port = discover_server(args.port) if args.find else (args.host, args.port)
    except TimeoutError as exc:
        print(f'[HẾT GIỜ] {exc}')
        return 1
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, port))
        print(f'[KẾT NỐI] {host}:{port}')
        name = args.name
        try:
            while True:
                if name is None:
                    name = input('Nhập tên (1..20 ký tự): ')
                try:
                    reply, count = ask(sock, 'LOGIN|' + name, timeout=0.5, attempts=4)
                except TimeoutError:
                    print('[HẾT GIỜ] Server không phản hồi sau 4 lần gửi.'); return 1
                except ConnectionError:
                    print('[TỪ CHỐI] Server không mở cổng UDP được yêu cầu.'); return 1
                if reply.startswith('OK|'):
                    print(f'[ĐĂNG NHẬP] {reply} (lần gửi {count})')
                    break
                print(f'[LOGIN THẤT BẠI] {reply}')
                name = None
            sock.settimeout(0.25)
            runtime = ClientRuntime(sock)
            runtime.start()
            print('Gõ tin nhắn | @tên nội dung | /who | /quit')
            try:
                while True:
                    try:
                        request = to_command(input('> '))
                    except ValueError:
                        print('[SAI CÚ PHÁP] @tên nội dung'); continue
                    if not request:
                        continue
                    if request == 'QUIT':
                        break
                    try:
                        response, k = runtime.ask(request)
                        print(f'[PHẢN HỒI] {response} (lần gửi {k})')
                    except TimeoutError as exc:
                        print(f'[HẾT GIỜ] {exc}')
                    except ValueError as exc:
                        print(f'[SAI KÍCH THƯỚC] {exc}')
                    except ConnectionError:
                        print('[TỪ CHỐI] Server không hoạt động.')
            except (KeyboardInterrupt, EOFError):
                print('\n[THOÁT] Ctrl+C/Ctrl+D')
            finally:
                try:
                    response, _ = runtime.ask('QUIT')
                    print(f'[THOÁT] {response}')
                except (TimeoutError, OSError):
                    print('[THOÁT] Đã gửi QUIT nhưng không nhận được BYE.')
                runtime.shutdown()
        except (KeyboardInterrupt, EOFError):
            print('\n[THOÁT] Đã ngắt trước khi đăng nhập.')
            return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

