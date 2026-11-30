#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - RẮN SĂN MỒI NHIỀU NGƯỜI CHƠI QUA UDP (KẾ THỪA BT4, 6 & 7)
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Anh Tuấn (3120224171)
# Tệp mã nguồn   : protocol.py
# Lệnh kiểm tra  : python protocol.py
# Nguồn gốc mã   :
#   - Kế thừa từ Bài tập 4, 6 & 7 của nhóm: hằng số đóng khung (MAX_DGRAM,
#     MAX_LINE), valid_name, request_parts, response_matches, ask, split_lines,
#     encode_line.
#   - Mở rộng cho LTM14: bộ mã hóa/giải mã gói UDP nhị phân (HELLO, INPUT,
#     PING/PONG, RESYNC, STATE nén 2 bit/đốt, DELTA cửa sổ trượt) và apply_delta_step.
# ==============================================================================
"""Unified TCP line + UDP binary wire protocol. Standard library only."""
import math
import socket
import struct
import time
import unicodedata
from typing import Callable

MAX_DGRAM = 1200
MAX_CONTENT = 1000
MAX_NAME = 20
RETRY_LIMIT = 4
MAX_LINE = 64 * 1024

GRID_W = 60
GRID_H = 40
MAX_PLAYERS = 16

DIR_UP = 0
DIR_RIGHT = 1
DIR_DOWN = 2
DIR_LEFT = 3

DIR_VECTORS: dict[int, tuple[int, int]] = {
    DIR_UP: (0, -1),
    DIR_RIGHT: (1, 0),
    DIR_DOWN: (0, 1),
    DIR_LEFT: (-1, 0),
}
VECTOR_TO_DIR: dict[tuple[int, int], int] = {v: k for k, v in DIR_VECTORS.items()}

MSG_HELLO = 0x01
MSG_INPUT = 0x02
MSG_PING = 0x03
MSG_PONG = 0x04
MSG_RESYNC = 0x05
MSG_STATE = 0x10
MSG_DELTA = 0x11

EV_MOVE = 0
EV_DEAD = 1
EV_SPAWN = 2
EV_LEAVE = 3
EV_SCORE = 4
EV_ITEMS = 5

TEAM_NONE = 0
TEAM_RED = 1
TEAM_BLUE = 2

ITEM_SPEED = 1
ITEM_SHIELD = 2
ITEM_GOLD = 3
VALID_ITEMS = (ITEM_SPEED, ITEM_SHIELD, ITEM_GOLD)

_HELLO_STRUCT = struct.Struct('!BQ')
_INPUT_STRUCT = struct.Struct('!BQIB')
_PING_STRUCT = struct.Struct('!BQIQ')
_PONG_STRUCT = struct.Struct('!BIQ')
_STATE_HDR_STRUCT = struct.Struct('!BIIBB')
_SNAKE_HDR_STRUCT = struct.Struct('!BBHBBH')
_SNAKE_BODY_NO_ID_STRUCT = struct.Struct('!BHBBH')
_DELTA_HDR_STRUCT = struct.Struct('!BIB')
_DELTA_STEP_STRUCT = struct.Struct('!IBB')
_COORD_STRUCT = struct.Struct('!BB')
_ITEM_STRUCT = struct.Struct('!BBB')

def valid_name(name: str) -> bool:
    return bool(name and name == name.strip() and len(name) <= MAX_NAME
                and '|' not in name and all(not unicodedata.category(c).startswith('C') for c in name))


def send_dgram(sock: socket.socket, text: str, addr: tuple[str, int] | None = None) -> int:
    raw = text.encode('utf-8')
    if len(raw) > MAX_DGRAM:
        raise ValueError(f'Datagram too large: {len(raw)} > {MAX_DGRAM} bytes')
    return sock.send(raw) if addr is None else sock.sendto(raw, addr)


def recv_dgram(sock: socket.socket) -> tuple[str, tuple[str, int]]:
    data, addr = sock.recvfrom(MAX_DGRAM + 1)
    if len(data) > MAX_DGRAM:
        raise ValueError(f'UDP datagram larger than {MAX_DGRAM} bytes')
    try:
        return data.decode('utf-8'), addr
    except UnicodeDecodeError as exc:
        raise ValueError('Invalid UTF-8 datagram') from exc


def request_parts(request: str) -> tuple[str | None, str, str]:
    """Return (request_id, upper_case_command, payload) or raise on malformed ID."""
    prefix, sep, tail = request.partition('|')
    if sep and prefix.isascii() and prefix.isdigit():
        if len(prefix) > 16:
            raise ValueError('Request ID too long')
        command, _, payload = tail.partition('|')
        return prefix, command.upper(), payload
    command, _, payload = request.partition('|')
    return None, command.upper(), payload


def response_matches(request: str, response: str) -> bool:
    """Only accept a protocol response matching THIS request; ignore FROM/SYS/stale ACK."""
    req_id, command, payload = request_parts(request)
    if req_id is not None:
        prefix = req_id + '|'
        if not response.startswith(prefix):
            return False
        response = response[len(prefix):]
    elif response.startswith(('FROM|', 'SYS|')) or (
            len(response.split('|', 1)) > 1 and response.split('|', 1)[0].isdigit()):
        return False
    if response.startswith('ERR|'):
        return True
    if command == 'PING':
        return response == 'PONG|' + payload
    if command == 'LOGIN':
        return response.startswith('OK|Chào ')
    if command == 'WHO': return response.startswith(('OK|', 'USERS|'))
    if command == 'MSG':
        return response.startswith('OK|')
    if command == 'QUIT':
        return response == 'BYE'
    if command == 'DISCOVER':
        return response.startswith('HERE|')
    return response.startswith('ERR|')


def ask(sock: socket.socket, request: str, timeout: float = 0.5,
        attempts: int = RETRY_LIMIT, match: Callable[[str], bool] | None = None) -> tuple[str, int]:
    """Synchronous stop-and-wait for sockets with NO background reader.

    attempts=4 total transmissions. Backoff: .5,1,2,4 s by default.
    Raises TimeoutError. For post-login interactive client, use its sole receiver thread.
    """
    if timeout <= 0 or attempts < 1:
        raise ValueError('timeout must be positive; attempts must be >= 1')
    old_timeout = sock.gettimeout()
    try:
        for k in range(1, attempts + 1):
            send_dgram(sock, request)
            deadline = time.monotonic() + timeout * (2 ** (k - 1))
            while (remaining := deadline - time.monotonic()) > 0:
                sock.settimeout(remaining)
                try:
                    response, _ = recv_dgram(sock)
                except socket.timeout:
                    break
                except ValueError:
                    continue
                if (match(response) if match is not None else response_matches(request, response)):
                    return response, k
        raise TimeoutError(f'Không nhận được phản hồi hợp lệ sau {attempts} lần gửi: {request[:48]}')
    finally:
        sock.settimeout(old_timeout)


def split_lines(data: bytes) -> tuple[list[bytes], bytes]:
    """Cắt dữ liệu bytes nhận được thành các dòng hoàn chỉnh (chia bởi \n) và phần dư."""
    lines = data.split(b'\n')
    return lines[:-1], lines[-1]

def encode_line(text: str) -> bytes:
    """Mã hóa chuỗi thành UTF-8 và thêm \n để gửi qua TCP."""
    return text.encode('utf-8') + b'\n'


def _validate_coord(x: int, y: int) -> None:
    if not (0 <= x < GRID_W and 0 <= y < GRID_H):
        raise ValueError(f'Out-of-bounds grid coordinate: ({x}, {y})')


def _validate_dir(direction: int) -> None:
    if direction not in DIR_VECTORS:
        raise ValueError(f'Invalid direction: {direction}')


def pack_hello(token: int) -> bytes:
    """Pack UDP HELLO datagram (9 bytes)."""
    return _HELLO_STRUCT.pack(MSG_HELLO, token & 0xFFFFFFFFFFFFFFFF)


def pack_resync(token: int) -> bytes:
    """Pack UDP RESYNC datagram (9 bytes)."""
    return _HELLO_STRUCT.pack(MSG_RESYNC, token & 0xFFFFFFFFFFFFFFFF)


def pack_input(token: int, seq: int, direction: int) -> bytes:
    """Pack UDP INPUT datagram (14 bytes)."""
    _validate_dir(direction)
    return _INPUT_STRUCT.pack(MSG_INPUT, token & 0xFFFFFFFFFFFFFFFF, seq & 0xFFFFFFFF, direction)


def pack_ping(token: int, seq: int, client_ts_ms: int) -> bytes:
    """Pack UDP PING datagram (21 bytes)."""
    return _PING_STRUCT.pack(MSG_PING, token & 0xFFFFFFFFFFFFFFFF, seq & 0xFFFFFFFF, client_ts_ms & 0xFFFFFFFFFFFFFFFF)


def pack_pong(seq: int, client_ts_ms: int) -> bytes:
    """Pack UDP PONG datagram (13 bytes)."""
    return _PONG_STRUCT.pack(MSG_PONG, seq & 0xFFFFFFFF, client_ts_ms & 0xFFFFFFFFFFFFFFFF)


def unpack_client_dgram(data: bytes) -> dict:
    """Decode client->server binary UDP datagram; raise ValueError if malformed or > MAX_DGRAM."""
    if not data or len(data) > MAX_DGRAM:
        raise ValueError(f'Invalid client datagram length: {len(data)}')
    msg_type = data[0]
    if msg_type == MSG_HELLO:
        if len(data) != _HELLO_STRUCT.size:
            raise ValueError('Malformed HELLO')
        _, token = _HELLO_STRUCT.unpack(data)
        return {'type': MSG_HELLO, 'token': token}
    if msg_type == MSG_RESYNC:
        if len(data) != _HELLO_STRUCT.size:
            raise ValueError('Malformed RESYNC')
        _, token = _HELLO_STRUCT.unpack(data)
        return {'type': MSG_RESYNC, 'token': token}
    if msg_type == MSG_INPUT:
        if len(data) != _INPUT_STRUCT.size:
            raise ValueError('Malformed INPUT')
        _, token, seq, direction = _INPUT_STRUCT.unpack(data)
        _validate_dir(direction)
        return {'type': MSG_INPUT, 'token': token, 'seq': seq, 'direction': direction}
    if msg_type == MSG_PING:
        if len(data) != _PING_STRUCT.size:
            raise ValueError('Malformed PING')
        _, token, seq, client_ts_ms = _PING_STRUCT.unpack(data)
        return {'type': MSG_PING, 'token': token, 'seq': seq, 'client_ts_ms': client_ts_ms}
    raise ValueError(f'Unknown client datagram type: {msg_type:#x}')


def _pack_snake_body(snake: dict, include_pid: bool) -> bytes:
    pid = int(snake['player_id'])
    if not (0 <= pid < MAX_PLAYERS):
        raise ValueError(f'Invalid player_id: {pid}')
    alive = 1 if snake.get('alive', False) else 0
    heading = int(snake.get('heading', DIR_RIGHT)) & 0x03
    shield = 1 if snake.get('shield', False) else 0
    if alive:
        boost = 1 if snake.get('boost', False) else 0
        dbl = 1 if snake.get('double_score', False) else 0
        team = int(snake.get('team', TEAM_NONE)) & 0x03
        meta = alive | (heading << 1) | (shield << 3) | (boost << 4) | (dbl << 5) | (team << 6)
    else:
        respawn_sec = max(0, min(15, int(snake.get('respawn_sec', 0))))
        meta = alive | (heading << 1) | (respawn_sec << 4)
    score = max(0, min(65535, int(snake.get('score', 0))))
    body = snake.get('body') or []
    if not alive or not body:
        if include_pid:
            return _SNAKE_HDR_STRUCT.pack(pid, meta, score, 0, 0, 0)
        return _SNAKE_BODY_NO_ID_STRUCT.pack(meta, score, 0, 0, 0)

    hx, hy = body[0]
    _validate_coord(hx, hy)
    length = len(body)
    n_steps = max(0, length - 1)
    packed = bytearray(math.ceil(n_steps / 4))
    for i in range(n_steps):
        x1, y1 = body[i]
        x2, y2 = body[i + 1]
        mdx = (x2 - x1) % GRID_W
        mdy = (y2 - y1) % GRID_H
        if mdx == 1 and mdy == 0:
            code = DIR_RIGHT
        elif mdx == GRID_W - 1 and mdy == 0:
            code = DIR_LEFT
        elif mdx == 0 and mdy == 1:
            code = DIR_DOWN
        elif mdx == 0 and mdy == GRID_H - 1:
            code = DIR_UP
        else:
            raise ValueError(f'Non-adjacent snake segments at index {i}: {(x1, y1)} -> {(x2, y2)}')
        packed[i >> 2] |= (code & 0x03) << (6 - 2 * (i & 0x03))
    if include_pid:
        hdr = _SNAKE_HDR_STRUCT.pack(pid, meta, score, hx, hy, length)
    else:
        hdr = _SNAKE_BODY_NO_ID_STRUCT.pack(meta, score, hx, hy, length)
    return hdr + bytes(packed)


def _unpack_snake_body(data: bytes, offset: int, include_pid: bool, pid_override: int = 0) -> tuple[dict, int]:
    if include_pid:
        if offset + _SNAKE_HDR_STRUCT.size > len(data):
            raise ValueError('Truncated snake header')
        pid, meta, score, hx, hy, length = _SNAKE_HDR_STRUCT.unpack_from(data, offset)
        offset += _SNAKE_HDR_STRUCT.size
    else:
        if offset + _SNAKE_BODY_NO_ID_STRUCT.size > len(data):
            raise ValueError('Truncated snake body')
        pid = pid_override
        meta, score, hx, hy, length = _SNAKE_BODY_NO_ID_STRUCT.unpack_from(data, offset)
        offset += _SNAKE_BODY_NO_ID_STRUCT.size

    if not (0 <= pid < MAX_PLAYERS):
        raise ValueError(f'Invalid player_id in packet: {pid}')
    alive = bool(meta & 0x01)
    heading = (meta >> 1) & 0x03
    shield = bool(meta & 0x08)
    if not alive or length == 0:
        respawn_sec = (meta >> 4) & 0x0F
        return {
            'player_id': pid,
            'alive': False,
            'heading': heading,
            'shield': False,
            'boost': False,
            'double_score': False,
            'team': TEAM_NONE,
            'respawn_sec': respawn_sec,
            'score': score,
            'body': [],
        }, offset

    boost = bool(meta & 0x10)
    double_score = bool(meta & 0x20)
    team = (meta >> 6) & 0x03
    respawn_sec = 0

    _validate_coord(hx, hy)
    if length > GRID_W * GRID_H:
        raise ValueError(f'Snake length exceeds grid capacity: {length}')
    n_steps = length - 1
    packed_len = math.ceil(n_steps / 4)
    if offset + packed_len > len(data):
        raise ValueError('Truncated snake packed segments')
    packed = data[offset:offset + packed_len]
    offset += packed_len

    body = [(hx, hy)]
    cx, cy = hx, hy
    for i in range(n_steps):
        code = (packed[i >> 2] >> (6 - 2 * (i & 0x03))) & 0x03
        dx, dy = DIR_VECTORS[code]
        cx = (cx + dx) % GRID_W
        cy = (cy + dy) % GRID_H
        body.append((cx, cy))

    return {
        'player_id': pid,
        'alive': True,
        'heading': heading,
        'shield': shield,
        'boost': boost,
        'double_score': double_score,
        'team': team,
        'respawn_sec': respawn_sec,
        'score': score,
        'body': body,
    }, offset


def pack_state(
    tick: int,
    server_ms: int,
    foods: list[tuple[int, int]],
    snakes: list[dict] | dict[int, dict],
    items: list[tuple[int, int, int]] | None = None,
) -> bytes:
    """Pack full authoritative arena snapshot (foods, power-up items, snakes) into <= MAX_DGRAM bytes."""
    snake_list = list(snakes.values()) if isinstance(snakes, dict) else list(snakes)
    item_list = list(items) if items else []
    if len(foods) > 254:
        raise ValueError('Too many food items')
    if len(item_list) > 32:
        raise ValueError('Too many power-up items')
    if len(snake_list) > MAX_PLAYERS:
        raise ValueError('Too many snakes')
    out = bytearray(_STATE_HDR_STRUCT.pack(
        MSG_STATE, tick & 0xFFFFFFFF, server_ms & 0xFFFFFFFF, len(foods), len(snake_list)
    ))
    for fx, fy in foods:
        _validate_coord(fx, fy)
        out.extend(_COORD_STRUCT.pack(fx, fy))
    out.append(len(item_list))
    for ix, iy, itype in item_list:
        _validate_coord(ix, iy)
        if itype not in VALID_ITEMS:
            raise ValueError(f'Invalid item type: {itype}')
        out.extend(_ITEM_STRUCT.pack(ix, iy, itype))
    for snake in snake_list:
        out.extend(_pack_snake_body(snake, include_pid=True))
    if len(out) > MAX_DGRAM:
        raise ValueError(f'STATE datagram too large: {len(out)} > {MAX_DGRAM} bytes')
    return bytes(out)


def pack_delta(latest_tick: int, steps: list[dict]) -> bytes:
    """Pack sliding window of tick deltas (1..255 steps) into <= MAX_DGRAM bytes."""
    if not steps or len(steps) > 255:
        raise ValueError('DELTA steps must contain 1..255 items')
    out = bytearray(_DELTA_HDR_STRUCT.pack(MSG_DELTA, latest_tick & 0xFFFFFFFF, len(steps)))
    for step in steps:
        foods = step.get('foods')
        events = step.get('events') or []
        if foods is None:
            food_flag = 0xFF
        else:
            if len(foods) >= 0xFF:
                raise ValueError('Too many food items in delta')
            food_flag = len(foods)
        out.extend(_DELTA_STEP_STRUCT.pack(int(step['tick']) & 0xFFFFFFFF, food_flag, len(events)))
        if foods is not None:
            for fx, fy in foods:
                _validate_coord(fx, fy)
                out.extend(_COORD_STRUCT.pack(fx, fy))
        for ev in events:
            op = int(ev['op']) & 0x0F
            pid = int(ev.get('player_id', 0)) & 0x0F
            out.append((op << 4) | pid)
            if op == EV_MOVE:
                d = int(ev['direction']) & 0x03
                grew = 0x04 if ev.get('grew') else 0x00
                shield = 0x08 if ev.get('shield') else 0x00
                boost = 0x10 if ev.get('boost') else 0x00
                dbl = 0x20 if ev.get('double_score') else 0x00
                out.append(d | grew | shield | boost | dbl)
            elif op == EV_DEAD:
                out.append(max(0, min(15, int(ev.get('respawn_sec', 2)))))
            elif op == EV_SPAWN:
                out.extend(_pack_snake_body(ev['snake'], include_pid=False))
            elif op == EV_LEAVE:
                pass
            elif op == EV_SCORE:
                out.extend(struct.pack('!H', max(0, min(65535, int(ev['score'])))))
            elif op == EV_ITEMS:
                ev_items = ev.get('items') or []
                if len(ev_items) > 32:
                    raise ValueError('Too many items in EV_ITEMS')
                out.append(len(ev_items))
                for ix, iy, itype in ev_items:
                    _validate_coord(ix, iy)
                    if itype not in VALID_ITEMS:
                        raise ValueError(f'Invalid item type: {itype}')
                    out.extend(_ITEM_STRUCT.pack(ix, iy, itype))
            else:
                raise ValueError(f'Unknown delta event op: {op}')
    if len(out) > MAX_DGRAM:
        raise ValueError(f'DELTA datagram too large: {len(out)} > {MAX_DGRAM} bytes')
    return bytes(out)


def unpack_server_dgram(data: bytes) -> dict:
    """Decode server->client binary UDP datagram; raise ValueError on malformed/oversized data."""
    if not data or len(data) > MAX_DGRAM:
        raise ValueError(f'Invalid server datagram length: {len(data)}')
    msg_type = data[0]
    if msg_type == MSG_PONG:
        if len(data) != _PONG_STRUCT.size:
            raise ValueError('Malformed PONG')
        _, seq, client_ts_ms = _PONG_STRUCT.unpack(data)
        return {'type': MSG_PONG, 'seq': seq, 'client_ts_ms': client_ts_ms}

    if msg_type == MSG_STATE:
        if len(data) < _STATE_HDR_STRUCT.size:
            raise ValueError('Truncated STATE header')
        _, tick, server_ms, num_food, num_snakes = _STATE_HDR_STRUCT.unpack_from(data, 0)
        offset = _STATE_HDR_STRUCT.size
        if offset + num_food * _COORD_STRUCT.size > len(data):
            raise ValueError('Truncated STATE foods')
        foods = []
        for _ in range(num_food):
            fx, fy = _COORD_STRUCT.unpack_from(data, offset)
            _validate_coord(fx, fy)
            foods.append((fx, fy))
            offset += _COORD_STRUCT.size
        if offset >= len(data):
            raise ValueError('Truncated STATE item count')
        num_items = data[offset]
        offset += 1
        if offset + num_items * _ITEM_STRUCT.size > len(data):
            raise ValueError('Truncated STATE items')
        items = []
        for _ in range(num_items):
            ix, iy, itype = _ITEM_STRUCT.unpack_from(data, offset)
            _validate_coord(ix, iy)
            if itype not in VALID_ITEMS:
                raise ValueError(f'Invalid item type in STATE: {itype}')
            items.append((ix, iy, itype))
            offset += _ITEM_STRUCT.size
        snakes = []
        for _ in range(num_snakes):
            snake, offset = _unpack_snake_body(data, offset, include_pid=True)
            snakes.append(snake)
        if offset != len(data):
            raise ValueError('Trailing bytes in STATE datagram')
        return {'type': MSG_STATE, 'tick': tick, 'server_ms': server_ms, 'foods': foods, 'items': items, 'snakes': snakes}

    if msg_type == MSG_DELTA:
        if len(data) < _DELTA_HDR_STRUCT.size:
            raise ValueError('Truncated DELTA header')
        _, latest_tick, num_steps = _DELTA_HDR_STRUCT.unpack_from(data, 0)
        offset = _DELTA_HDR_STRUCT.size
        steps = []
        for _ in range(num_steps):
            if offset + _DELTA_STEP_STRUCT.size > len(data):
                raise ValueError('Truncated DELTA step header')
            tick_t, food_flag, num_events = _DELTA_STEP_STRUCT.unpack_from(data, offset)
            offset += _DELTA_STEP_STRUCT.size
            foods = None
            if food_flag != 0xFF:
                if offset + food_flag * _COORD_STRUCT.size > len(data):
                    raise ValueError('Truncated DELTA foods')
                foods = []
                for _ in range(food_flag):
                    fx, fy = _COORD_STRUCT.unpack_from(data, offset)
                    _validate_coord(fx, fy)
                    foods.append((fx, fy))
                    offset += _COORD_STRUCT.size
            events = []
            for _ in range(num_events):
                if offset >= len(data):
                    raise ValueError('Truncated DELTA event header')
                ev_hdr = data[offset]
                offset += 1
                op = (ev_hdr >> 4) & 0x0F
                pid = ev_hdr & 0x0F
                if op == EV_MOVE:
                    if offset >= len(data):
                        raise ValueError('Truncated EV_MOVE')
                    flags = data[offset]
                    offset += 1
                    events.append({
                        'op': EV_MOVE,
                        'player_id': pid,
                        'direction': flags & 0x03,
                        'grew': bool(flags & 0x04),
                        'shield': bool(flags & 0x08),
                        'boost': bool(flags & 0x10),
                        'double_score': bool(flags & 0x20),
                    })
                elif op == EV_DEAD:
                    if offset >= len(data):
                        raise ValueError('Truncated EV_DEAD')
                    respawn_sec = data[offset]
                    offset += 1
                    events.append({'op': EV_DEAD, 'player_id': pid, 'respawn_sec': respawn_sec})
                elif op == EV_SPAWN:
                    snake, offset = _unpack_snake_body(data, offset, include_pid=False, pid_override=pid)
                    events.append({'op': EV_SPAWN, 'player_id': pid, 'snake': snake})
                elif op == EV_LEAVE:
                    events.append({'op': EV_LEAVE, 'player_id': pid})
                elif op == EV_SCORE:
                    if offset + 2 > len(data):
                        raise ValueError('Truncated EV_SCORE')
                    (score,) = struct.unpack_from('!H', data, offset)
                    offset += 2
                    events.append({'op': EV_SCORE, 'player_id': pid, 'score': score})
                elif op == EV_ITEMS:
                    if offset >= len(data):
                        raise ValueError('Truncated EV_ITEMS count')
                    n_it = data[offset]
                    offset += 1
                    if offset + n_it * _ITEM_STRUCT.size > len(data):
                        raise ValueError('Truncated EV_ITEMS body')
                    ev_items = []
                    for _ in range(n_it):
                        ix, iy, itype = _ITEM_STRUCT.unpack_from(data, offset)
                        _validate_coord(ix, iy)
                        if itype not in VALID_ITEMS:
                            raise ValueError(f'Invalid item type in EV_ITEMS: {itype}')
                        ev_items.append((ix, iy, itype))
                        offset += _ITEM_STRUCT.size
                    events.append({'op': EV_ITEMS, 'player_id': pid, 'items': ev_items})
                else:
                    raise ValueError(f'Unknown delta op in datagram: {op}')
            steps.append({'tick': tick_t, 'foods': foods, 'events': events})
        if offset != len(data):
            raise ValueError('Trailing bytes in DELTA datagram')
        return {'type': MSG_DELTA, 'latest_tick': latest_tick, 'steps': steps}

    raise ValueError(f'Unknown server datagram type: {msg_type:#x}')


def apply_delta_step(state: dict, step: dict) -> dict:
    """Apply one decoded delta step to a normalized state dict and return the new state."""
    raw_snakes = state.get('snakes', {})
    was_list = isinstance(raw_snakes, list)
    snakes_map: dict[int, dict] = {}
    if was_list:
        for s in raw_snakes:
            snakes_map[s['player_id']] = {**s, 'body': list(s.get('body', []))}
    else:
        for pid, s in raw_snakes.items():
            snakes_map[pid] = {**s, 'body': list(s.get('body', []))}

    foods = list(step['foods']) if step.get('foods') is not None else list(state.get('foods', []))
    items = list(state.get('items', []))

    for ev in step.get('events') or []:
        op = ev['op']
        pid = ev.get('player_id', 0)
        if op == EV_ITEMS:
            items = list(ev.get('items', []))
        elif op == EV_LEAVE:
            snakes_map.pop(pid, None)
        elif op == EV_SPAWN:
            s = ev['snake']
            snakes_map[pid] = {**s, 'body': list(s.get('body', []))}
        elif op == EV_DEAD:
            s = snakes_map.get(pid)
            if s is not None:
                s['alive'] = False
                s['shield'] = False
                s['boost'] = False
                s['double_score'] = False
                s['respawn_sec'] = ev.get('respawn_sec', 2)
                s['body'] = []
        elif op == EV_MOVE:
            s = snakes_map.get(pid)
            if s is None or not s.get('alive') or not s.get('body'):
                continue
            d = ev['direction']
            dx, dy = DIR_VECTORS[d]
            hx, hy = s['body'][0]
            nhx = (hx + dx) % GRID_W
            nhy = (hy + dy) % GRID_H
            if ev.get('grew'):
                s['body'] = [(nhx, nhy)] + s['body']
                s['score'] = min(65535, int(s.get('score', 0)) + 10)
            else:
                s['body'] = [(nhx, nhy)] + s['body'][:-1]
            s['heading'] = d
            s['shield'] = bool(ev.get('shield', False))
            s['boost'] = bool(ev.get('boost', False))
            s['double_score'] = bool(ev.get('double_score', False))
        elif op == EV_SCORE:
            s = snakes_map.get(pid)
            if s is not None:
                s['score'] = int(ev['score'])

    return {
        'tick': int(step['tick']),
        'server_ms': state.get('server_ms', 0),
        'foods': foods,
        'items': items,
        'snakes': list(snakes_map.values()) if was_list else snakes_map,
    }


if __name__ == '__main__':
    print(f'MAX_DGRAM={MAX_DGRAM}, MAX_CONTENT={MAX_CONTENT}, RETRY_LIMIT={RETRY_LIMIT}')