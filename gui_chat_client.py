#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# BÀI TẬP THỰC HÀNH NHÓM SỐ 7 - PHẦN B: CLIENT CHAT CÓ GIAO DIỆN TKINTER
# Nhóm thực hiện : Nhóm 06 (Cổng TCP: 9006)
# Người viết     : Nguyễn Văn Khôi (3120224079)
# Tệp mã nguồn   : gui_chat_client.py
# Lệnh chạy      : python gui_chat_client.py --host 127.0.0.1 --port 9006 --ten Khoi
# Kiểm tra nhanh : python gui_chat_client.py --port 9006 --ten Kiem --selftest
# Nguồn gốc mã   :
#   - Khung mã từ Slide Chương 7, mục 7.4 (slide 33-37): tách hai luồng mạng
#     (đọc/ghi) khỏi vòng lặp giao diện, trao đổi qua hai hàng đợi, dùng
#     root.after(50, poll) ở luồng chính để cập nhật widget.
#   - Import lại to_command() từ udp_chat_client.py (BT4) và split_lines(),
#     encode_line() từ protocol.py (BT4 & BT6).
#   - Nhóm tự viết: lớp Mang với hàng đợi có giới hạn maxsize, hàm
#     hien_thi_tieng_viet() chuyển thông điệp giao thức sang câu tiếng Việt,
#     giao diện Tkinter (Text chỉ đọc tự cuộn, Entry, nút Gửi, phím Enter,
#     đóng nút X gửi QUIT trước khi thoát) và chế độ --selftest tự kiểm chứng.
# ==============================================================================
"""Client chat Tkinter; luồng mạng tách khỏi luồng giao diện."""
import argparse
import queue
import socket
import sys
import threading
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from protocol import split_lines, encode_line
from udp_chat_client import to_command

MAX_QUEUE = 200


class Mang:
    """Phần mạng: hai luồng đọc/ghi, giao diện chỉ chạm hai hàng đợi."""

    def __init__(self, host: str, port: int):
        self.incoming: queue.Queue = queue.Queue(maxsize=MAX_QUEUE)
        self.outgoing: queue.Queue = queue.Queue(maxsize=MAX_QUEUE)
        self.bye_event = threading.Event()
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(None)
        threading.Thread(target=self._reader, name="client-doc", daemon=True).start()
        threading.Thread(target=self._writer, name="client-ghi", daemon=True).start()

    def _put_in(self, item):
        try:
            self.incoming.put(item, timeout=2.0)
        except queue.Full:
            try:
                self.incoming.get_nowait()
            except queue.Empty:
                pass
            try:
                self.incoming.put_nowait(item)
            except queue.Full:
                pass

    def _reader(self):
        buf = b""
        try:
            while True:
                data = self.sock.recv(4096)
                if not data:
                    break
                lines, buf = split_lines(buf + data)
                for line in lines:
                    text = line.decode("utf-8", errors="ignore").rstrip("\r")
                    self._put_in(text)
                    if text == "BYE":
                        self.bye_event.set()
                        return
        except OSError as e:
            self._put_in(f"ERR|0|Mất kết nối: {e}")
        finally:
            self.bye_event.set()
            self._put_in(None)

    def _writer(self):
        try:
            while True:
                line = self.outgoing.get()
                if line is None:
                    break
                self.sock.sendall(encode_line(line))
        except OSError:
            self._put_in(None)

    def send(self, line: str):
        try:
            self.outgoing.put_nowait(line)
        except queue.Full:
            pass

    def close(self, wait_bye: float = 0.4):
        self.send("QUIT")
        try:
            self.outgoing.put_nowait(None)
        except queue.Full:
            pass
        if wait_bye > 0:
            self.bye_event.wait(timeout=wait_bye)
        try:
            self.sock.close()
        except OSError:
            pass


def hien_thi_tieng_viet(line: str) -> str:
    """Đổi dòng giao thức thô thành câu tiếng Việt hiện trên cửa sổ."""
    if not line:
        return ""
    p = line.split("|")
    cmd = p[0]
    if cmd == "FROM":
        if len(p) >= 4 and p[2] in ("all", "private", "team"):
            if p[2] == "private":
                return f"{p[1]} (riêng): {'|'.join(p[3:])}"
            if p[2] == "team":
                return f"[Đội] {p[1]}: {'|'.join(p[3:])}"
            return f"{p[1]}: {'|'.join(p[3:])}"
        if len(p) >= 3:
            return f"{p[1]}: {'|'.join(p[2:])}"
        return line
    if cmd == "SYS":
        return f"[Hệ thống] {'|'.join(p[1:])}"
    if cmd in ("WHO", "USERS"):
        return f"[Thành viên] {'|'.join(p[1:])}"
    if cmd == "OK":
        rest = "|".join(p[1:])
        if rest.startswith("Chào"):
            return f"[Đã đăng nhập] {rest}"
        if "Đã gửi" in rest:
            return "[Đã gửi]"
        return f"[Thành viên] {rest}"
    if cmd == "ERR":
        return "[Lỗi] " + (p[-1] if len(p) > 1 else line)
    if cmd == "BYE":
        return "[Đã thoát]"
    return line


def readable(line: str) -> str:
    return hien_thi_tieng_viet(line)


def selftest_run(host: str, port: int, ten: str = "Kiem", timeout: float = 5.0):
    """Chạy phần mạng thật, tự kiểm tra phản hồi. Trả (đạt, chi_tiết)."""
    try:
        net = Mang(host, port)
    except OSError as e:
        return False, f"Không kết nối được máy chủ: {e}"
    net.send(f"LOGIN|{ten}")
    deadline = time.monotonic() + timeout
    got_ok = None
    got_who = None
    got_err = None
    try:
        while time.monotonic() < deadline and (got_ok is None or got_who is None):
            remain = deadline - time.monotonic()
            try:
                item = net.incoming.get(timeout=max(0.1, remain))
            except queue.Empty:
                break
            if item is None:
                break
            if item.startswith("ERR|"):
                got_err = item
                break
            if item.startswith("OK|Chào") and got_ok is None:
                got_ok = item
                net.send("WHO")
            elif got_ok is not None and got_who is None:
                if item.startswith(("OK|", "WHO|", "USERS|")) and not item.startswith("OK|Chào"):
                    got_who = item
        net.close()
        deadline2 = time.monotonic() + 3.0
        got_bye = False
        while time.monotonic() < deadline2:
            remain = deadline2 - time.monotonic()
            try:
                item = net.incoming.get(timeout=max(0.1, remain))
            except queue.Empty:
                break
            if item is None or item == "BYE":
                got_bye = True
                break
        try:
            net.sock.close()
        except OSError:
            pass
        if got_ok and got_who:
            return True, f"Selftest: OK=1 WHO=1 BYE={'1' if got_bye else '0'}"
        if got_err:
            return False, f"Selftest SAI: server trả lỗi {got_err!r}"
        return False, f"Selftest SAI: OK={got_ok!r} WHO={got_who!r} BYE={got_bye}"
    except Exception as e:
        return False, f"Selftest SAI: {e}"


def main():
    ap = argparse.ArgumentParser(description="Nhom 06 Tkinter GUI chat client")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9006)
    ap.add_argument("--ten", default="Khach")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        dat, chi_tiet = selftest_run(a.host, a.port, a.ten)
        print(("Đạt | " if dat else "SAI | ") + chi_tiet)
        return

    try:
        import tkinter as tk
    except ImportError:
        print("Máy này chưa có tkinter. Chạy --selftest hoặc cài python3-tk.")
        return

    try:
        net = Mang(a.host, a.port)
    except OSError as e:
        print(f"Không kết nối được máy chủ. Vui lòng kiểm tra lại. Lỗi: {e}")
        return
    net.send(f"LOGIN|{a.ten}")

    root = tk.Tk()
    root.title(f"Chat - {a.ten}")
    view = tk.Text(root, state="disabled", width=65, height=22, wrap="word")
    view.pack(padx=10, pady=10, fill="both", expand=True)
    bottom = tk.Frame(root)
    bottom.pack(fill="x", padx=10, pady=(0, 10))
    entry = tk.Entry(bottom)
    entry.pack(side="left", fill="x", expand=True)

    def append(msg: str):
        view.configure(state="normal")
        view.insert("end", msg + "\n")
        view.see("end")
        view.configure(state="disabled")

    def send():
        raw = entry.get()
        try:
            cmd = to_command(raw)
        except ValueError as err:
            append(f"[Lỗi cú pháp] {err}")
            return
        if cmd:
            net.send(cmd)
            entry.delete(0, "end")

    tk.Button(bottom, text="Gửi", command=send).pack(side="left", padx=(6, 0))
    entry.bind("<Return>", lambda event: send())

    def poll():
        try:
            while True:
                item = net.incoming.get_nowait()
                if item is None:
                    append("[Kết nối đã đóng]")
                    entry.configure(state="disabled")
                    return
                append(hien_thi_tieng_viet(item))
        except queue.Empty:
            pass
        root.after(50, poll)

    def on_close():
        net.close()
        root.after(100, root.destroy)

    root.protocol("WM_DELETE_WINDOW", on_close)
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()
