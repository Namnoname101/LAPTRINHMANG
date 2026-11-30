#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# BÀI TẬP THỰC HÀNH NHÓM SỐ 4, 6 & 7 - SERVER UDP & LOGIC PHÒNG CHAT DÙNG CHUNG
# Nhóm thực hiện : Nhóm 06 (Cổng UDP/TCP: 9006)
# Người viết     : Nguyễn Văn Linh (3120224085), Nguyễn Anh Tuấn (3120224171)
# Tệp mã nguồn   : udp_chat_server.py
# Lệnh chạy UDP  : python udp_chat_server.py --host 0.0.0.0 --port 9006 --idle 60
# Nguồn gốc mã   :
#   - Giữ nguyên từ Bài tập 4 & 6 của nhóm (theo khung Slide Chương 4).
#   - Cung cấp hai hàm logic thuần túy handle_datagram(text, addr) và do_quit(addr)
#     để thread_chat_server.py và ss_thread_chat_server.py (Bài tập 7) import lại
#     nguyên vẹn mà không sao chép hay viết lại logic phòng chat.
# ==============================================================================
"""Single-threaded multi-client UDP chat room, with bounded request replay cache."""
import argparse
from collections import OrderedDict
import logging
import random
import socket
import sys
import time

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from protocol import MAX_DGRAM, MAX_CONTENT, request_parts, valid_name, recv_dgram, send_dgram

LOG = logging.getLogger('udp-chat-server')
ERRORS = {
    '1': 'Tên không hợp lệ',
    '2': 'Tên đã được sử dụng',
    '3': 'Chưa đăng nhập hoặc sai trạng thái',
    '4': 'Nội dung quá 1000 byte',
    '5': 'Không tìm thấy người nhận',
    '6': 'Sai lệnh hoặc cú pháp',
    '7': 'Mã yêu cầu không hợp lệ',
}

# Quản lý phiên toàn cục cho phòng chat (dùng chung cho cả UDP và Asyncio/TCP Server)
sessions: dict[tuple[str, int], dict] = {}
cache: dict[tuple[str, int], OrderedDict[str, tuple[str, str, float]]] = {}
GLOBAL_PORT = 9006


def create_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind((host, port))
    sock.settimeout(1.0)
    return sock


def clear_expired_cache(now: float):
    for addr, entries in list(cache.items()):
        for rid, (_, _, created) in list(entries.items()):
            if now - created > 120:
                del entries[rid]
        if not entries:
            cache.pop(addr, None)


def _reply(rid: str | None, response: str, addr: tuple[str, int]) -> tuple[str, tuple[str, int]]:
    return ((rid + '|') if rid is not None else '') + response, addr


def _cache_reply(addr: tuple[str, int], rid: str | None, request: str, answer: str):
    if rid is None:
        return
    entries = cache.setdefault(addr, OrderedDict())
    entries[rid] = (request, answer, time.monotonic())
    entries.move_to_end(rid)
    while len(entries) > 256:
        entries.popitem(last=False)


def do_quit(addr: tuple[str, int]) -> list[tuple[str, tuple[str, int]]]:
    """
    Hàm xử lý dọn dẹp phiên khi client rời phòng (QUIT, timeout hoặc ngắt kết nối).
    Trả về danh sách thông điệp SYS báo tin cho các client còn lại.
    Được import và gọi từ aio_chat_server.py.
    """
    if addr not in sessions:
        return []
    name = sessions[addr]['name']
    sessions.pop(addr, None)
    cache.pop(addr, None)
    LOG.info('[QUIT/DISCONNECT] %s at %s', name, addr)
    notices = [(f'SYS|{name} đã rời phòng', other) for other in sessions]
    return notices


def handle_datagram(text: str, addr: tuple[str, int]) -> list[tuple[str, tuple[str, int]]]:
    """
    Hàm xử lý logic nghiệp vụ phòng chat (Pure Dispatch):
    - Đưa thông điệp trực tiếp của người gửi lên đầu danh sách (chỉ số 0).
    - Các thông điệp đẩy (FROM, SYS) đặt ở các chỉ số tiếp theo.
    - Không thực hiện I/O trực tiếp (không gọi sendto/write).
    """
    now = time.monotonic()
    text = text.rstrip('\r\n')
    try:
        rid, cmd, payload = request_parts(text)
    except ValueError:
        return [_reply(None, 'ERR|7|' + ERRORS['7'], addr)]

    if addr in sessions:
        sessions[addr]['seen'] = now

    # Kiếm tra Replay Cache chống lặp gói tin UDP
    if rid is not None:
        entry = cache.get(addr, {}).get(rid)
        if entry:
            prev_req, response, _ = entry
            if prev_req != text:
                return [_reply(rid, 'ERR|7|' + ERRORS['7'], addr)]
            LOG.info('[DUP] %s:%s id=%s; reply only', *addr, rid)
            return [(response, addr)]

    def done(response: str, pushed=None):
        answer, _ = _reply(rid, response, addr)
        _cache_reply(addr, rid, text, answer)
        return [(answer, addr)] + (pushed or [])

    if cmd == 'DISCOVER':
        if payload:
            return done('ERR|6|' + ERRORS['6'])
        return done(f'HERE|Nhom06_Chat_Server|{GLOBAL_PORT}')

    if cmd == 'LOGIN':
        if not valid_name(payload) or payload.lower() == 'all':
            return done('ERR|1|' + ERRORS['1'])
        if addr in sessions:
            if sessions[addr]['name'] == payload:
                return done(f'OK|Chào {payload}')
            return done('ERR|3|' + ERRORS['3'])
        if any(s['name'] == payload for s in sessions.values()):
            return done('ERR|2|' + ERRORS['2'])
        sessions[addr] = {'name': payload, 'seen': now}
        notice = [(f'SYS|{payload} vào phòng', other) for other in sessions if other != addr]
        LOG.info('[LOGIN] %s at %s', payload, addr)
        return done(f'OK|Chào {payload}', notice)

    if addr not in sessions:
        return done('ERR|3|' + ERRORS['3'])

    name = sessions[addr]['name']

    if cmd == 'PING':
        if not payload or len(payload) > 50 or any(c in payload for c in '\r\n'):
            return done('ERR|6|' + ERRORS['6'])
        return done('PONG|' + payload)

    if cmd == 'WHO':
        if payload:
            return done('ERR|6|' + ERRORS['6'])
        return done('OK|' + ','.join(s['name'] for s in sessions.values()))

    if cmd == 'MSG':
        dest, sep, body = payload.partition('|')
        if not sep or not dest or not body:
            return done('ERR|6|' + ERRORS['6'])
        if len(body.encode('utf-8')) > MAX_CONTENT:
            return done('ERR|4|' + ERRORS['4'])
        if dest.lower() == 'all':
            recipients = [a for a in sessions if a != addr]
            push = [(f'FROM|{name}|all|{body}', a) for a in recipients]
        else:
            recipients = [a for a, info in sessions.items() if info['name'] == dest]
            if not recipients:
                return done('ERR|5|' + ERRORS['5'])
            push = [(f'FROM|{name}|private|{body}', recipients[0])]
        if any(len(message.encode('utf-8')) > MAX_DGRAM for message, _ in push):
            return done('ERR|4|' + ERRORS['4'])
        LOG.info('[MSG] %s -> %s (%d bytes)', name, dest, len(body.encode('utf-8')))
        return done('OK|Đã gửi', push)

    if cmd == 'QUIT':
        if payload:
            return done('ERR|6|' + ERRORS['6'])
        notices = do_quit(addr)
        return [(_reply(rid, 'BYE', addr)[0], addr)] + notices

    return done('ERR|6|' + ERRORS['6'])


class UDPChatServer:
    def __init__(self, sock: socket.socket, idle: float = 60, loss: float = 0,
                 reply_loss: float = 0, rng=None):
        global GLOBAL_PORT
        self.sock, self.idle, self.loss, self.reply_loss = sock, idle, loss, reply_loss
        self.random = rng or random.Random()
        GLOBAL_PORT = sock.getsockname()[1]

    def handle_datagram(self, text: str, addr: tuple[str, int]) -> list[tuple[str, tuple[str, int]]]:
        return handle_datagram(text, addr)

    def deliver(self, out: list[tuple[str, tuple[str, int]]]):
        if not out:
            return
        if self.reply_loss and self.random.random() < self.reply_loss:
            LOG.info('[MẤT TRẢ LỜI] %s %r', out[0][1], out[0][0][:100])
            out = out[1:]
        for text, addr in out:
            try:
                send_dgram(self.sock, text, addr)
            except (OSError, ValueError) as exc:
                LOG.warning('[GỬI THẤT BẠI] %s %s', addr, exc)

    def reap_idle(self):
        now = time.monotonic()
        for addr, info in list(sessions.items()):
            if now - info['seen'] > self.idle:
                name = info['name']
                notices = do_quit(addr)
                LOG.info('[TIMEOUT] %s at %s idle > %.1fs', name, addr, self.idle)
                self.deliver_push(notices)
        clear_expired_cache(now)

    def deliver_push(self, out):
        for message, addr in out:
            try:
                send_dgram(self.sock, message, addr)
            except (ValueError, OSError) as exc:
                LOG.warning('[PUSH] %s: %s', addr, exc)

    def serve_forever(self):
        LOG.info('Nhom06 UDP server on %s, idle=%.1fs loss=%.2f reply_loss=%.2f',
                 self.sock.getsockname(), self.idle, self.loss, self.reply_loss)
        while True:
            try:
                try:
                    text, addr = recv_dgram(self.sock)
                except socket.timeout:
                    self.reap_idle()
                    continue
                except (ValueError, OSError) as exc:
                    LOG.warning('[DATAGRAM BỎ QUA] %s', exc)
                    self.reap_idle()
                    continue
                if self.loss > 0 and self.random.random() < self.loss:
                    LOG.info('[MẤT] incoming from %s %r', addr, text[:80])
                    self.reap_idle()
                    continue
                LOG.info('[NHẬN] %s %r', addr, text[:100])
                out = self.handle_datagram(text, addr)
                self.deliver(out)
                self.reap_idle()
            except KeyboardInterrupt:
                LOG.info('[DỪNG] Ctrl+C')
                break
            except OSError as exc:
                LOG.warning('[SOCKET ERROR] %s (continue)', exc)
            except Exception:
                LOG.exception('[SERVER INTERNAL ERROR] continuing')


def deliver(server: UDPChatServer, outbound):
    return server.deliver(outbound)


def reap_idle(server: UDPChatServer):
    return server.reap_idle()


def serve_forever(server: UDPChatServer):
    return server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description='Nhom 06 single-threaded UDP chat server')
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=9006)
    parser.add_argument('--idle', type=float, default=60)
    parser.add_argument('--loss', type=float, default=0)
    parser.add_argument('--reply-loss', type=float, default=0)
    args = parser.parse_args()
    if not 0 < args.port < 65536 or args.idle <= 0 or any(not 0 <= p <= 1 for p in (args.loss, args.reply_loss)):
        parser.error('port 1..65535, idle > 0, loss/reply-loss 0..1')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    with create_socket(args.host, args.port) as sock:
        UDPChatServer(sock, args.idle, args.loss, args.reply_loss).serve_forever()


if __name__ == '__main__':
    main()