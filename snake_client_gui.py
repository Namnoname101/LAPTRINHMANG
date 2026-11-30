#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - CLIENT GIAO DIỆN TKINTER RẮN SĂN MỒI 30 FPS + ĐỘI + VẬT PHẨM
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Văn Khôi (3120224079)
# Tệp mã nguồn   : snake_client_gui.py
# Lệnh chạy      : python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Khoi
# Chơi theo đội  : python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Khoi --team RED
# Tìm server LAN : python snake_client_gui.py --find --port 9006 --ten Khoi
# Kiểm tra nhanh : python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Kiem --selftest
# Nguồn gốc mã   :
#   - Kế thừa trực tiếp kiến trúc tách luồng mạng – giao diện (root.after) và
#     hàm hien_thi_tieng_viet() từ gui_chat_client.py (BT7).
#   - Mở rộng cho LTM14: màn hình vào trận (Tự do / Đội Đỏ / Đội Xanh / Xem),
#     sân Canvas 60x40 30 fps với thân rắn bo tròn nội suy mượt, mắt hướng đi,
#     3 vật phẩm hỗ trợ (⚡ Tăng tốc, 🛡️ Khiên, ⭐ Mồi Vàng X2), hiệu ứng hạt nổ,
#     Kill Feed, tỉ số đội, BXH trực tiếp/chung và chat chung/riêng/đội.
# ==============================================================================
"""Cross-platform Tkinter arcade GUI client for LTM14 UDP Snake."""
import argparse
from collections import deque
import math
import queue
import random
import sys
import threading
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import protocol
from gui_chat_client import hien_thi_tieng_viet
from snake_engine import PLAYER_COLORS
from snake_net import SnakeClientNet, interpolate_snakes_smooth, selftest_snake
from udp_chat_client import discover_server_endpoints, to_command

CELL_PX = 14
ARENA_W = protocol.GRID_W * CELL_PX
ARENA_H = protocol.GRID_H * CELL_PX

BG_ROOT = "#070B14"
BG_PANEL = "#0F172A"
BG_CARD = "#1E293B"
BG_ARENA = "#080D1A"
FG_TEXT = "#F8FAFC"
FG_MUTED = "#94A3B8"
ACCENT = "#38BDF8"
RED_ACCENT = "#EF4444"
BLUE_ACCENT = "#38BDF8"

EYE_OFFSETS = {
    protocol.DIR_UP: ((-2.6, -2.5), (2.6, -2.5)),
    protocol.DIR_DOWN: ((-2.6, 2.5), (2.6, 2.5)),
    protocol.DIR_LEFT: ((-2.5, -2.6), (-2.5, 2.6)),
    protocol.DIR_RIGHT: ((2.5, -2.6), (2.5, 2.6)),
}

ITEM_STYLES = {
    protocol.ITEM_SPEED: ("#FACC15", "#713F12", "⚡"),
    protocol.ITEM_SHIELD: ("#38BDF8", "#0C4A6E", "S"),
    protocol.ITEM_GOLD: ("#F59E0B", "#78350F", "★"),
}


def _team_label(team: int, spectate: bool = False) -> tuple[str, str]:
    if spectate:
        return "Người xem", FG_MUTED
    if team == protocol.TEAM_RED:
        return "Đội Đỏ", RED_ACCENT
    if team == protocol.TEAM_BLUE:
        return "Đội Xanh", BLUE_ACCENT
    return "Tự do", "#4ADE80"


def format_own_chat(cmd: str) -> str | None:
    """Format an outgoing chat protocol command for real-chat local echo ('Bạn: ...')."""
    if not cmd:
        return None
    if cmd.startswith("TMSG|"):
        body = cmd[5:]
        return f"[Đội] Bạn: {body}"
    if cmd.startswith("MSG|"):
        parts = cmd.split("|", 2)
        if len(parts) == 3:
            target, body = parts[1], parts[2]
            if target.lower() == "all":
                return f"Bạn: {body}"
            return f"Bạn → {target} (riêng): {body}"
    return None


def _connect_dialog(tk, ttk, messagebox, args):
    """Show modern Vietnamese lobby/connect window and return connected SnakeClientNet or None."""
    result: dict = {"net": None}
    win = tk.Tk()
    win.title("LTM14 — Rắn săn mồi UDP (Nhóm 06)")
    win.configure(bg=BG_ROOT)
    win.resizable(False, False)

    outer = tk.Frame(win, bg=BG_ROOT, padx=22, pady=22)
    outer.pack()

    # Accent bar
    tk.Frame(outer, bg=ACCENT, height=3).pack(fill="x")

    frame = tk.Frame(outer, bg=BG_PANEL, padx=24, pady=20, highlightthickness=1, highlightbackground="#1E293B")
    frame.pack()

    tk.Label(frame, text="RẮN SĂN MỒI ARENA (UDP 20 Hz)", bg=BG_PANEL, fg=FG_TEXT,
             font=("Segoe UI", 14, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    tk.Label(frame, text="Nhiều người chơi thời gian thực · Đấu đội & Vật phẩm hỗ trợ", bg=BG_PANEL, fg=FG_MUTED,
             font=("Segoe UI", 9)).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 14))

    host_var = tk.StringVar(value=args.host)
    port_var = tk.StringVar(value=str(args.port))
    name_var = tk.StringVar(value=args.ten or "")
    default_mode = "SPECTATE" if args.spectate else (args.team or "FFA").upper()
    mode_var = tk.StringVar(value=default_mode)
    status_var = tk.StringVar(value="")

    tk.Label(frame, text="Máy chủ (IP):", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=2, column=0, sticky="w", pady=5)
    tk.Entry(frame, textvariable=host_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT,
             relief="flat", font=("Consolas", 10)).grid(row=2, column=1, sticky="ew", padx=(8, 6), pady=5, ipady=4)

    def on_discover():
        status_var.set("Đang tìm server trong mạng LAN...")
        btn_find.configure(state="disabled")
        try:
            p = int(port_var.get().strip() or args.port)
        except ValueError:
            status_var.set("")
            btn_find.configure(state="normal")
            messagebox.showerror("Sai cổng", "Cổng phải là số nguyên từ 1 đến 65535.", parent=win)
            return

        def worker():
            try:
                h, tcp_p, _ = discover_server_endpoints(p, timeout_sec=2.0)
                win.after(0, lambda: _apply_found(h, tcp_p))
            except (TimeoutError, OSError) as exc:
                err_msg = str(exc)
                win.after(0, lambda m=err_msg: _discover_err(m))

        def _apply_found(h: str, tcp_p: int):
            host_var.set(h)
            port_var.set(str(tcp_p))
            status_var.set(f"Tìm thấy server tại {h}:{tcp_p}")
            btn_find.configure(state="normal")

        def _discover_err(msg: str):
            status_var.set("")
            btn_find.configure(state="normal")
            messagebox.showwarning("Không tìm thấy server", msg + "\nHãy nhập IP bằng tay.", parent=win)

        threading.Thread(target=worker, daemon=True).start()

    btn_find = tk.Button(frame, text="Tìm LAN", command=on_discover, bg="#1D4ED8", fg=FG_TEXT,
                         activebackground="#2563EB", activeforeground=FG_TEXT, relief="flat",
                         font=("Segoe UI", 9, "bold"), padx=12, pady=4, cursor="hand2")
    btn_find.grid(row=2, column=2, pady=5)

    tk.Label(frame, text="Cổng (TCP/UDP):", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=3, column=0, sticky="w", pady=5)
    tk.Entry(frame, textvariable=port_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT,
             relief="flat", font=("Consolas", 10)).grid(row=3, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=5, ipady=4)

    tk.Label(frame, text="Tên hiển thị:", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=4, column=0, sticky="w", pady=5)
    name_entry = tk.Entry(frame, textvariable=name_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT,
                          relief="flat", font=("Segoe UI", 10))
    name_entry.grid(row=4, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=5, ipady=4)

    tk.Label(frame, text="Chế độ / Đội:", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=5, column=0, sticky="nw", pady=(10, 4))
    mode_grid = tk.Frame(frame, bg=BG_PANEL)
    mode_grid.grid(row=5, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(8, 4))

    modes = [
        ("Tự do (FFA)", "FFA", "#4ADE80"),
        ("Đội Đỏ", "RED", RED_ACCENT),
        ("Đội Xanh", "BLUE", BLUE_ACCENT),
        ("Người xem", "SPECTATE", FG_MUTED),
    ]
    for idx, (lbl, val, fg_c) in enumerate(modes):
        r, c = divmod(idx, 2)
        tk.Radiobutton(
            mode_grid, text=lbl, variable=mode_var, value=val,
            bg=BG_PANEL, fg=fg_c, selectcolor=BG_CARD,
            activebackground=BG_PANEL, activeforeground=fg_c,
            font=("Segoe UI", 9, "bold"),
        ).grid(row=r, column=c, sticky="w", padx=(0, 14), pady=2)

    # Power-up legend card
    legend = tk.Frame(frame, bg="#131D31", padx=10, pady=8, highlightthickness=1, highlightbackground="#1E293B")
    legend.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(10, 6))
    tk.Label(legend, text="Vật phẩm trên sân:", bg="#131D31", fg=FG_MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
    tk.Label(
        legend,
        text="⚡ Tăng tốc 2x (5s)   ·   [S] Khiên giáp (6s)   ·   ★ Mồi Vàng +30 & X2 (8s)",
        bg="#131D31", fg="#E2E8F0", font=("Segoe UI", 8),
    ).pack(anchor="w", pady=(2, 0))

    tk.Label(frame, textvariable=status_var, bg=BG_PANEL, fg=ACCENT, font=("Segoe UI", 9)).grid(row=7, column=0, columnspan=3, sticky="w", pady=(2, 6))

    def on_connect(event=None):
        h = host_var.get().strip()
        n = name_var.get().strip()
        try:
            p = int(port_var.get().strip())
            if not (0 < p < 65536):
                raise ValueError
        except ValueError:
            messagebox.showerror("Sai cổng", "Cổng phải nằm trong khoảng 1..65535.", parent=win)
            return
        if not h:
            messagebox.showerror("Thiếu địa chỉ", "Vui lòng nhập IP hoặc tên máy chủ.", parent=win)
            return
        if not protocol.valid_name(n):
            messagebox.showerror("Tên không hợp lệ", "Tên dài 1–20 ký tự, không chứa '|' và ký tự điều khiển.", parent=win)
            return

        chosen = mode_var.get()
        is_spec = (chosen == "SPECTATE")
        team_arg = "FFA" if is_spec else chosen

        btn_join.configure(state="disabled")
        status_var.set("Đang kết nối tới server...")
        win.update_idletasks()
        net = None
        try:
            net = SnakeClientNet(h, p, udp_port=args.udp_port, loss=args.loss)
            net.join(n, spectate=is_spec, team=team_arg, timeout=5.0)
            result["net"] = net
            win.destroy()
        except (OSError, TimeoutError, RuntimeError, ConnectionError) as exc:
            btn_join.configure(state="normal")
            status_var.set("")
            if net is not None:
                try:
                    net.close()
                except Exception:
                    pass
            messagebox.showerror("Không thể vào trận", f"Không kết nối hoặc vào trận được:\n{exc}", parent=win)

    btn_join = tk.Button(frame, text="VÀO TRẬN NGAY", command=on_connect, bg="#16A34A", fg=FG_TEXT,
                         activebackground="#15803D", activeforeground=FG_TEXT,
                         font=("Segoe UI", 10, "bold"), relief="flat", padx=16, pady=8, cursor="hand2")
    btn_join.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(4, 0))
    win.bind("<Return>", on_connect)
    name_entry.focus_set()

    if args.find:
        win.after(100, on_discover)
    win.mainloop()
    return result["net"]


def run_arena_gui(tk, ttk, messagebox, net: SnakeClientNet) -> None:
    """Launch main 30 fps Tkinter arcade arena + team HUD + power-ups + particles + chat."""
    root = tk.Tk()
    role_text, role_color = _team_label(net.team, net.spectate)
    root.title(f"Rắn săn mồi Arena UDP — {net.name} ({role_text})")
    root.configure(bg=BG_ROOT)

    # Top HUD Strip
    hud = tk.Frame(root, bg=BG_PANEL, padx=14, pady=9, highlightthickness=1, highlightbackground="#1E293B")
    hud.pack(fill="x", padx=12, pady=(10, 6))

    hud_left = tk.Frame(hud, bg=BG_PANEL)
    hud_left.pack(side="left")

    tk.Label(hud_left, text=f"{net.name}", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 11, "bold")).pack(side="left")
    role_badge = tk.Label(hud_left, text=f" {role_text} ", bg=BG_CARD, fg=role_color, font=("Segoe UI", 9, "bold"), padx=6, pady=2)
    role_badge.pack(side="left", padx=(8, 10))

    def on_rejoin_click():
        net.request_respawn()
        canvas.focus_set()

    btn_rejoin = tk.Button(
        hud_left, text="Vào chơi lại", command=on_rejoin_click,
        bg="#16A34A", fg=FG_TEXT, activebackground="#15803D", activeforeground=FG_TEXT,
        font=("Segoe UI", 9, "bold"), relief="flat", padx=10, pady=2, cursor="hand2",
    )
    if net.spectate:
        btn_rejoin.pack(side="left", padx=(0, 10))

    status_lbl = tk.Label(hud_left, text="Đang kết nối luồng UDP...", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 10))
    status_lbl.pack(side="left")

    # Center Team Scoreboard Pill
    team_bar = tk.Frame(hud, bg="#131D31", padx=10, pady=3, highlightthickness=1, highlightbackground="#1E293B")
    team_bar.pack(side="left", padx=(20, 0))
    red_lbl = tk.Label(team_bar, text="ĐỎ 0", bg="#131D31", fg=RED_ACCENT, font=("Segoe UI", 10, "bold"))
    red_lbl.pack(side="left")
    tk.Label(team_bar, text="  vs  ", bg="#131D31", fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
    blue_lbl = tk.Label(team_bar, text="0 XANH", bg="#131D31", fg=BLUE_ACCENT, font=("Segoe UI", 10, "bold"))
    blue_lbl.pack(side="left")

    # Right Network Metrics
    metrics_lbl = tk.Label(hud, text="Ping: -- ms  |  Mất gói: --%  |  Nhịp: --/s  |  #0",
                           bg=BG_PANEL, fg=ACCENT, font=("Consolas", 9, "bold"))
    metrics_lbl.pack(side="right")

    # Main Split Body
    body = tk.Frame(root, bg=BG_ROOT)
    body.pack(fill="both", expand=True, padx=12, pady=(0, 12))

    arena_wrap = tk.Frame(body, bg="#1E3A5F", padx=2, pady=2)
    arena_wrap.pack(side="left", fill="none", expand=False)
    canvas = tk.Canvas(arena_wrap, width=ARENA_W, height=ARENA_H, bg=BG_ARENA, highlightthickness=0)
    canvas.pack()

    # Non-blocking Death Confirmation Overlay Card (centered on arena_wrap)
    death_card = tk.Frame(arena_wrap, bg="#0F172A", padx=24, pady=18, highlightthickness=2, highlightbackground="#F59E0B")
    tk.Label(death_card, text="BẠN ĐÃ BỊ HẠ!", bg="#0F172A", fg="#FBBF24", font=("Segoe UI", 14, "bold")).pack()
    death_score_lbl = tk.Label(death_card, text="Bạn có muốn chơi lại ngay không?", bg="#0F172A", fg="#E2E8F0", font=("Segoe UI", 10))
    death_score_lbl.pack(pady=(4, 14))
    death_btns = tk.Frame(death_card, bg="#0F172A")
    death_btns.pack()

    death_card_visible = False
    rejoin_btn_visible = bool(net.spectate)

    def _hide_death_card():
        nonlocal death_card_visible
        if death_card_visible:
            death_card.place_forget()
            death_card_visible = False

    def _show_death_card(score_val: int):
        nonlocal death_card_visible
        death_score_lbl.configure(text=f"Điểm của bạn: {score_val} · Bạn có muốn chơi lại ngay không?")
        if not death_card_visible:
            death_card.place(relx=0.5, rely=0.5, anchor="center")
            death_card_visible = True

    def on_choose_replay():
        net.request_respawn()
        _hide_death_card()
        canvas.focus_set()

    def on_choose_spectate():
        net.request_spectate()
        _hide_death_card()
        canvas.focus_set()

    tk.Button(
        death_btns, text="Chơi lại (Space)", command=on_choose_replay,
        bg="#16A34A", fg=FG_TEXT, activebackground="#15803D", activeforeground=FG_TEXT,
        font=("Segoe UI", 10, "bold"), relief="flat", padx=16, pady=7, cursor="hand2",
    ).pack(side="left", padx=(0, 10))
    tk.Button(
        death_btns, text="Xem trận", command=on_choose_spectate,
        bg="#334155", fg=FG_TEXT, activebackground="#475569", activeforeground=FG_TEXT,
        font=("Segoe UI", 10, "bold"), relief="flat", padx=16, pady=7, cursor="hand2",
    ).pack(side="left")

    # Subtle modern dot-grid + portal dashed border drawn once on static tag
    for gx in range(CELL_PX * 2, ARENA_W, CELL_PX * 2):
        for gy in range(CELL_PX * 2, ARENA_H, CELL_PX * 2):
            canvas.create_oval(gx - 1, gy - 1, gx + 1, gy + 1, fill="#1B2840", outline="", tags="grid")
    canvas.create_rectangle(2, 2, ARENA_W - 2, ARENA_H - 2, outline="#0EA5E9", width=2, dash=(8, 6), tags="grid")

    # Right Sidebar
    sidebar = tk.Frame(body, bg=BG_ROOT, width=330)
    sidebar.pack(side="left", fill="both", expand=True, padx=(12, 0))
    sidebar.pack_propagate(False)

    # Power-Up Legend Pill in Sidebar
    buff_bar = tk.Frame(sidebar, bg=BG_PANEL, padx=10, pady=6, highlightthickness=1, highlightbackground="#1E293B")
    buff_bar.pack(fill="x", pady=(0, 8))
    buff_lbl = tk.Label(buff_bar, text="Hiệu ứng: Không có · Ăn ⚡ / [S] / ★ trên sân!",
                        bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 9))
    buff_lbl.pack(anchor="w")

    # Notebook: Live Scoreboard + All-Time Leaderboard
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=BG_ROOT, borderwidth=0)
    style.configure("TNotebook.Tab", background=BG_CARD, foreground=FG_TEXT, padding=[12, 5], font=("Segoe UI", 9, "bold"))
    style.map("TNotebook.Tab", background=[("selected", "#1D4ED8")])

    tabs = ttk.Notebook(sidebar)
    tabs.pack(fill="x", pady=(0, 8))

    tab_live = tk.Frame(tabs, bg=BG_PANEL)
    tab_top = tk.Frame(tabs, bg=BG_PANEL)
    tabs.add(tab_live, text="Trận hiện tại")
    tabs.add(tab_top, text="BXH chung")

    live_text = tk.Text(tab_live, height=11, bg=BG_PANEL, fg=FG_TEXT, font=("Consolas", 9),
                        state="disabled", relief="flat", padx=8, pady=6)
    live_text.pack(fill="both", expand=True)

    top_ctrl = tk.Frame(tab_top, bg=BG_PANEL)
    top_ctrl.pack(fill="x", padx=8, pady=(6, 0))
    tk.Button(top_ctrl, text="Làm mới BXH", command=net.request_top, bg="#334155", fg=FG_TEXT,
              relief="flat", font=("Segoe UI", 8, "bold"), padx=10, pady=2, cursor="hand2").pack(side="right")
    top_text = tk.Text(tab_top, height=9, bg=BG_PANEL, fg=FG_TEXT, font=("Consolas", 9),
                       state="disabled", relief="flat", padx=8, pady=4)
    top_text.pack(fill="both", expand=True)

    # Chat Panel
    chat_box = tk.Frame(sidebar, bg=BG_PANEL, padx=10, pady=8, highlightthickness=1, highlightbackground="#1E293B")
    chat_box.pack(fill="both", expand=True)
    tk.Label(chat_box, text="Chat: chung | !đội | @tên riêng | Esc về điều khiển",
             bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))

    chat_view = tk.Text(chat_box, state="disabled", bg="#080D1A", fg=FG_TEXT, wrap="word",
                        font=("Segoe UI", 9), relief="flat", padx=8, pady=6)
    chat_view.pack(fill="both", expand=True)
    chat_view.tag_configure("self", foreground="#4ADE80")
    chat_view.tag_configure("other", foreground="#F8FAFC")
    chat_view.tag_configure("team", foreground="#38BDF8")
    chat_view.tag_configure("priv", foreground="#FBBF24")
    chat_view.tag_configure("sys", foreground="#94A3B8")
    chat_view.tag_configure("err", foreground="#F87171")

    chat_row = tk.Frame(chat_box, bg=BG_PANEL)
    chat_row.pack(fill="x", pady=(6, 0))
    chat_entry = tk.Entry(chat_row, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat", font=("Segoe UI", 9))
    chat_entry.pack(side="left", fill="x", expand=True, ipady=5)

    pending_own_chats: deque[tuple[str, str]] = deque()

    def append_chat(msg: str, tag: str = "other"):
        if not msg:
            return
        chat_view.configure(state="normal")
        chat_view.insert("end", msg + "\n", tag)
        chat_view.see("end")
        chat_view.configure(state="disabled")

    def on_send_chat(event=None):
        raw = chat_entry.get()
        try:
            cmd = to_command(raw)
        except ValueError as err:
            append_chat(f"[Lỗi cú pháp] {err}", tag="err")
            return
        if cmd:
            own_preview = format_own_chat(cmd)
            if own_preview is not None:
                own_tag = "team" if cmd.startswith("TMSG|") else ("priv" if not cmd.startswith("MSG|all|") else "self")
                pending_own_chats.append((own_preview, own_tag))
            net.tcp.send(cmd)
        chat_entry.delete(0, "end")
        canvas.focus_set()

    tk.Button(chat_row, text="Gửi", command=on_send_chat, bg="#1D4ED8", fg=FG_TEXT,
              activebackground="#2563EB", activeforeground=FG_TEXT,
              relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=4, cursor="hand2").pack(side="left", padx=(6, 0))
    chat_entry.bind("<Return>", on_send_chat)
    chat_entry.bind("<Escape>", lambda e: canvas.focus_set())

    # Keyboard Controls
    key_map = {
        "Up": protocol.DIR_UP, "w": protocol.DIR_UP, "W": protocol.DIR_UP,
        "Right": protocol.DIR_RIGHT, "d": protocol.DIR_RIGHT, "D": protocol.DIR_RIGHT,
        "Down": protocol.DIR_DOWN, "s": protocol.DIR_DOWN, "S": protocol.DIR_DOWN,
        "Left": protocol.DIR_LEFT, "a": protocol.DIR_LEFT, "A": protocol.DIR_LEFT,
    }

    def on_key(event):
        if root.focus_get() is chat_entry:
            return
        sym = event.keysym
        if sym in key_map:
            net.send_input(key_map[sym])
        elif sym in ("space", "r", "R"):
            net.request_respawn()

    root.bind("<KeyPress>", on_key)
    canvas.bind("<Button-1>", lambda e: canvas.focus_set())
    canvas.focus_set()

    # Client-side visual effects state (particles, shockwaves, floating text, screen shake)
    particles: list[list] = []      # [px, py, vx, vy, color, ttl, max_ttl, radius]
    shockwaves: list[list] = []     # [cx, cy, r, max_r, color, ttl, max_ttl]
    floating_texts: list[list] = [] # [px, py, text, color, ttl, max_ttl]
    prng = random.Random()
    prev_food_set: set[tuple[int, int]] = set()
    prev_item_map: dict[tuple[int, int], int] = {}
    prev_alive_bodies: dict[int, tuple[list[tuple[int, int]], str]] = {}
    prev_scores: dict[int, int] = {}
    shake_frames = 0
    shake_amp = 0.0
    death_flash_frames = 0

    connection_closed = False
    last_score_sig = None
    last_top_sig = None
    frame_idx = 0

    def spawn_burst(gx: float, gy: float, color: str, count: int, speed: float = 2.4, radius: float = 2.8):
        cx = gx * CELL_PX + CELL_PX / 2
        cy = gy * CELL_PX + CELL_PX / 2
        for _ in range(count):
            if len(particles) >= 95:
                particles.pop(0)
            ang = prng.uniform(0.0, math.tau)
            spd = prng.uniform(speed * 0.4, speed)
            ttl = prng.uniform(8.0, 16.0)
            particles.append([cx, cy, math.cos(ang) * spd, math.sin(ang) * spd, color, ttl, ttl, radius])

    def spawn_shockwave(gx: float, gy: float, color: str, max_r: float = 42.0, ttl: float = 12.0):
        cx = gx * CELL_PX + CELL_PX / 2
        cy = gy * CELL_PX + CELL_PX / 2
        if len(shockwaves) >= 16:
            shockwaves.pop(0)
        shockwaves.append([cx, cy, 6.0, max_r, color, ttl, ttl])

    def spawn_float_text(gx: float, gy: float, text: str, color: str, ttl: float = 24.0):
        cx = gx * CELL_PX + CELL_PX / 2
        cy = max(16.0, gy * CELL_PX)
        if len(floating_texts) >= 24:
            floating_texts.pop(0)
        floating_texts.append([cx, cy, text, color, ttl, ttl])

    def _set_readonly_text(widget, content: str):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def render_loop():
        nonlocal connection_closed, last_score_sig, last_top_sig, frame_idx
        nonlocal prev_food_set, prev_item_map, prev_alive_bodies, prev_scores
        nonlocal rejoin_btn_visible, shake_frames, shake_amp, death_flash_frames
        frame_idx += 1

        while True:
            try:
                item = net.chat_events.get_nowait()
            except queue.Empty:
                break
            if item is None:
                if not connection_closed:
                    connection_closed = True
                    append_chat("[Kết nối tới máy chủ đã đóng]", tag="err")
                    chat_entry.configure(state="disabled")
                    status_lbl.configure(text="Mất kết nối máy chủ", fg="#F87171")
                break
            if item.startswith("OK|") and "Đã gửi" in item:
                if pending_own_chats:
                    own_msg, own_tag = pending_own_chats.popleft()
                    append_chat(own_msg, tag=own_tag)
                continue
            if item.startswith("ERR|"):
                if pending_own_chats and not item.endswith("Bạn đang còn sống"):
                    pending_own_chats.popleft()
                append_chat(hien_thi_tieng_viet(item), tag="err")
                continue
            if item.startswith("SYS|"):
                append_chat(hien_thi_tieng_viet(item), tag="sys")
                continue
            if item.startswith("FROM|"):
                parts = item.split("|", 3)
                ch = parts[2] if len(parts) >= 3 else "all"
                t = "team" if ch == "team" else ("priv" if ch == "private" else "other")
                append_chat(hien_thi_tieng_viet(item), tag=t)
                continue
            append_chat(hien_thi_tieng_viet(item), tag="sys")

        _, curr_s, _, metrics = net.render_snapshot()
        loss_pct = metrics["loss_pct"]
        ping_ms = metrics["ping_ms"]
        loss_color = "#4ADE80" if loss_pct < 2.0 else ("#FBBF24" if loss_pct < 12.0 else "#F87171")
        metrics_lbl.configure(
            text=f"Ping: {ping_ms:.0f} ms  |  Mất gói: {loss_pct:.1f}%  |  Nhịp: {metrics['rx_tps']}/s  |  #{metrics['tick']}",
            fg=loss_color,
        )

        t_scores = metrics.get("team_scores") or {"red": 0, "blue": 0}
        red_lbl.configure(text=f"ĐỎ {t_scores.get('red', 0)}")
        blue_lbl.configure(text=f"{t_scores.get('blue', 0)} XANH")

        if curr_s is not None:
            now = time.monotonic()
            pulse = 0.5 + 0.5 * math.sin(frame_idx * 0.22)
            interp_bodies = interpolate_snakes_smooth(curr_s, metrics.get("snake_motion") or {}, now)

            players_meta = (metrics["roster"] or {}).get("players", {})
            curr_snakes = curr_s.get("snakes", {})

            # Detect eaten food / items / deaths for client-side particle bursts
            curr_foods = set(curr_s.get("foods", []))
            if prev_food_set:
                for fx, fy in (prev_food_set - curr_foods):
                    spawn_burst(fx, fy, "#FB7185", count=6, speed=2.1, radius=2.5)
            prev_food_set = curr_foods

            curr_items = {(ix, iy): itype for ix, iy, itype in curr_s.get("items", [])}
            item_labels = {
                protocol.ITEM_SPEED: "⚡ TĂNG TỐC!",
                protocol.ITEM_SHIELD: "🛡️ KHIÊN GIÁP!",
                protocol.ITEM_GOLD: "★ X2 ĐIỂM!",
            }
            if prev_item_map:
                for (ix, iy), itype in prev_item_map.items():
                    if (ix, iy) not in curr_items:
                        icolor = ITEM_STYLES.get(itype, ("#FACC15", "#000", "?"))[0]
                        spawn_burst(ix, iy, icolor, count=14, speed=3.2, radius=3.3)
                        spawn_shockwave(ix, iy, icolor, max_r=34.0, ttl=11.0)
                        spawn_float_text(ix, iy, item_labels.get(itype, "★"), icolor, ttl=26.0)
            prev_item_map = curr_items

            new_alive: dict[int, tuple[list[tuple[int, int]], str]] = {}
            new_scores: dict[int, int] = {}
            for pid, s_info in curr_snakes.items():
                meta = players_meta.get(str(pid), {})
                color = meta.get("color") or PLAYER_COLORS[pid % len(PLAYER_COLORS)]
                sc = int(s_info.get("score", 0))
                new_scores[pid] = sc
                if s_info.get("alive") and s_info.get("body"):
                    new_alive[pid] = (s_info["body"], color)
                    if pid in prev_scores and sc > prev_scores[pid]:
                        diff = sc - prev_scores[pid]
                        hx_c, hy_c = s_info["body"][0]
                        txt_col = "#FACC15" if diff >= 25 else ("#E879F9" if s_info.get("double_score") else "#4ADE80")
                        spawn_float_text(hx_c, hy_c, f"+{diff}{'!' if diff >= 25 else ''}", txt_col, ttl=22.0)
                        if diff >= 25 and pid == net.player_id:
                            shake_frames = max(shake_frames, 5)
                            shake_amp = max(shake_amp, 3.0)
            for pid, (old_body, old_color) in prev_alive_bodies.items():
                if pid not in new_alive and old_body:
                    hx_d, hy_d = old_body[0]
                    spawn_shockwave(hx_d, hy_d, "#F87171" if pid == net.player_id else old_color, max_r=48.0, ttl=14.0)
                    spawn_float_text(hx_d, hy_d, "BỊ HẠ!" if pid == net.player_id else "BOOM!", "#F87171" if pid == net.player_id else "#FBBF24", ttl=26.0)
                    for seg_x, seg_y in old_body[:8]:
                        spawn_burst(seg_x, seg_y, old_color, count=5, speed=3.6, radius=3.2)
                    if pid == net.player_id:
                        shake_frames = 10
                        shake_amp = 6.5
                        death_flash_frames = 12
                    else:
                        shake_frames = max(shake_frames, 4)
                        shake_amp = max(shake_amp, 2.5)
            prev_alive_bodies = new_alive
            prev_scores = new_scores

            # Find current #1 leader for crown marker
            leader_pid = None
            best_sc = 0
            for pid, s_info in curr_snakes.items():
                if s_info.get("score", 0) > best_sc:
                    best_sc = s_info["score"]
                    leader_pid = pid

            canvas.delete("dyn")

            # 1. Draw Food Pellets (pulsing coral orb with glint)
            food_r = 3.6 + 1.0 * pulse
            for fx, fy in curr_s.get("foods", []):
                cx = fx * CELL_PX + CELL_PX / 2
                cy = fy * CELL_PX + CELL_PX / 2
                canvas.create_oval(cx - food_r - 2, cy - food_r - 2, cx + food_r + 2, cy + food_r + 2,
                                   fill="#3B1528", outline="", tags="dyn")
                canvas.create_oval(cx - food_r, cy - food_r, cx + food_r, cy + food_r,
                                   fill="#F43F5E", outline="#FDA4AF", width=1, tags="dyn")
                canvas.create_oval(cx - 2.0, cy - 2.2, cx - 0.4, cy - 0.6, fill="#FFF1F2", outline="", tags="dyn")

            # 2. Draw Power-Up Items (halo + geometric shape + crisp symbol)
            item_r = 6.0 + 1.4 * pulse
            for ix, iy, itype in curr_s.get("items", []):
                cx = ix * CELL_PX + CELL_PX / 2
                cy = iy * CELL_PX + CELL_PX / 2
                fg_i, bg_i, sym = ITEM_STYLES.get(itype, ("#FACC15", "#713F12", "?"))
                canvas.create_oval(cx - item_r - 3, cy - item_r - 3, cx + item_r + 3, cy + item_r + 3,
                                   fill="", outline=fg_i, width=1, tags="dyn")
                if itype == protocol.ITEM_SPEED:
                    pts = [cx, cy - item_r, cx + item_r, cy, cx, cy + item_r, cx - item_r, cy]
                    canvas.create_polygon(pts, fill=bg_i, outline=fg_i, width=2, tags="dyn")
                else:
                    canvas.create_oval(cx - item_r, cy - item_r, cx + item_r, cy + item_r,
                                       fill=bg_i, outline=fg_i, width=2, tags="dyn")
                canvas.create_text(cx, cy, text=sym, fill=fg_i, font=("Segoe UI", 8, "bold"), tags="dyn")

            # 3. Draw Snakes (tapered smooth circles + power-up auras + directional eyes)
            for pid, coords in interp_bodies.items():
                meta = players_meta.get(str(pid), {})
                color = meta.get("color") or PLAYER_COLORS[pid % len(PLAYER_COLORS)]
                pname = meta.get("name") or f"P{pid}"
                s_info = curr_snakes.get(pid, {})
                is_me = (pid == net.player_id)
                shield = s_info.get("shield", False)
                boost = s_info.get("boost", False)
                dbl = s_info.get("double_score", False)
                team = s_info.get("team", meta.get("team", protocol.TEAM_NONE))
                heading = s_info.get("heading", protocol.DIR_RIGHT)
                n_seg = len(coords)

                if boost and frame_idx % 2 == 0 and coords:
                    tx, ty = coords[-1]
                    spawn_burst(tx, ty, "#FACC15", count=1, speed=1.0, radius=2.0)

                # Tapered segments from tail -> neck
                for idx in range(n_seg - 1, 0, -1):
                    cx = coords[idx][0] * CELL_PX + CELL_PX / 2
                    cy = coords[idx][1] * CELL_PX + CELL_PX / 2
                    t_ratio = 1.0 - (idx / max(1, n_seg))
                    rad = CELL_PX * (0.34 + 0.16 * t_ratio)
                    seg_outline = "#FACC15" if boost else ("#E2E8F0" if is_me else "#080D1A")
                    canvas.create_oval(cx - rad, cy - rad, cx + rad, cy + rad,
                                       fill=color, outline=seg_outline, width=1, tags="dyn")

                # Head with aura, directional eyes & label
                hx = coords[0][0] * CELL_PX + CELL_PX / 2
                hy = coords[0][1] * CELL_PX + CELL_PX / 2
                hrad = CELL_PX * 0.54
                if shield:
                    sr = hrad + 3.5 + pulse * 1.5
                    canvas.create_oval(hx - sr, hy - sr, hx + sr, hy + sr,
                                       fill="", outline="#38BDF8", width=2, tags="dyn")
                elif dbl:
                    dr = hrad + 3.0 + pulse * 1.2
                    canvas.create_oval(hx - dr, hy - dr, hx + dr, hy + dr,
                                       fill="", outline="#E879F9", width=2, tags="dyn")
                elif boost:
                    br = hrad + 2.5 + pulse * 1.2
                    canvas.create_oval(hx - br, hy - br, hx + br, hy + br,
                                       fill="", outline="#FACC15", width=2, tags="dyn")

                head_outline = "#FFFFFF" if is_me else ("#FACC15" if pid == leader_pid else "#080D1A")
                canvas.create_oval(hx - hrad, hy - hrad, hx + hrad, hy + hrad,
                                   fill=color, outline=head_outline, width=2 if is_me else 1, tags="dyn")

                # Eyes oriented by heading
                for ex_off, ey_off in EYE_OFFSETS.get(heading, EYE_OFFSETS[protocol.DIR_RIGHT]):
                    ex, ey = hx + ex_off, hy + ey_off
                    canvas.create_oval(ex - 2.1, ey - 2.1, ex + 2.1, ey + 2.1, fill="#FFFFFF", outline="", tags="dyn")
                    canvas.create_oval(ex - 1.0, ey - 1.0, ex + 1.0, ey + 1.0, fill="#090E1A", outline="", tags="dyn")

                tag_prefix = "★ " if pid == leader_pid else ""
                team_tag = "[Đ] " if team == protocol.TEAM_RED else ("[X] " if team == protocol.TEAM_BLUE else "")
                label_color = "#FFFFFF" if is_me else (RED_ACCENT if team == protocol.TEAM_RED else (BLUE_ACCENT if team == protocol.TEAM_BLUE else "#CBD5E1"))
                canvas.create_text(
                    hx, max(10, hy - hrad - 8),
                    text=f"{tag_prefix}{team_tag}{pname}",
                    fill=label_color,
                    font=("Segoe UI", 8, "bold" if is_me else "normal"),
                    tags="dyn",
                )

            # 4. Update & Draw Shockwaves, Particles, and Floating Combat Text
            alive_waves = []
            for w in shockwaves:
                w[5] -= 1.0
                if w[5] > 0:
                    alive_waves.append(w)
                    progress = 1.0 - (w[5] / w[6])
                    cur_r = w[2] + (w[3] - w[2]) * progress
                    lw = max(1, int(3 * (1.0 - progress) + 0.5))
                    canvas.create_oval(w[0] - cur_r, w[1] - cur_r, w[0] + cur_r, w[1] + cur_r,
                                       fill="", outline=w[4], width=lw, tags="dyn")
            shockwaves[:] = alive_waves

            alive_particles = []
            for p in particles:
                p[0] += p[2]
                p[1] += p[3]
                p[2] *= 0.90
                p[3] *= 0.90
                p[5] -= 1.0
                if p[5] > 0:
                    alive_particles.append(p)
                    r = p[7] * (p[5] / p[6])
                    canvas.create_oval(p[0] - r, p[1] - r, p[0] + r, p[1] + r, fill=p[4], outline="", tags="dyn")
            particles[:] = alive_particles

            alive_floats = []
            for ft in floating_texts:
                ft[1] -= 1.35
                ft[4] -= 1.0
                if ft[4] > 0:
                    alive_floats.append(ft)
                    canvas.create_text(ft[0], ft[1], text=ft[2], fill=ft[3],
                                       font=("Segoe UI", 9, "bold"), tags="dyn")
            floating_texts[:] = alive_floats

            # Apply Screen Shake & Red Death Border Flash
            if shake_frames > 0:
                decay = shake_frames / 10.0
                sx = prng.uniform(-shake_amp, shake_amp) * decay
                sy = prng.uniform(-shake_amp, shake_amp) * decay
                canvas.move("dyn", sx, sy)
                shake_frames -= 1
                if shake_frames == 0:
                    shake_amp = 0.0

            if death_flash_frames > 0:
                arena_wrap.configure(bg="#EF4444" if (death_flash_frames % 2 == 0) else "#7F1D1D")
                death_flash_frames -= 1
                if death_flash_frames == 0:
                    arena_wrap.configure(bg="#1E3A5F")

            # 5. Floating Kill Feed (top-left of canvas)
            feed_list = metrics.get("feed") or []
            for f_idx, f_msg in enumerate(feed_list):
                fy = 12 + f_idx * 24
                w_est = min(380, max(150, len(f_msg) * 7 + 20))
                canvas.create_rectangle(10, fy, 10 + w_est, fy + 20, fill="#0F172A", outline="#334155", width=1, tags="dyn")
                canvas.create_text(18, fy + 10, text=f_msg, anchor="w", fill="#F8FAFC", font=("Segoe UI", 8, "bold"), tags="dyn")

            # 6. HUD Status, Role Sync, Active Power-Up Indicator & Death Confirmation Card
            if not connection_closed:
                r_txt, r_col = _team_label(net.team, net.spectate)
                role_badge.configure(text=f" {r_txt} ", fg=r_col)
                if net.spectate and not rejoin_btn_visible:
                    btn_rejoin.pack(side="left", padx=(0, 10), before=status_lbl)
                    rejoin_btn_visible = True
                elif not net.spectate and rejoin_btn_visible:
                    btn_rejoin.pack_forget()
                    rejoin_btn_visible = False

                if net.spectate:
                    _hide_death_card()
                    status_lbl.configure(text=f"Đang xem ({len(curr_snakes)} rắn trên sân)", fg=FG_MUTED)
                    buff_lbl.configure(text="Đang xem trận · Bấm 'Vào chơi lại' hoặc phím R để vào sân!", fg=ACCENT)
                elif net.player_id in curr_snakes:
                    me = curr_snakes[net.player_id]
                    if me.get("alive"):
                        _hide_death_card()
                        active_buffs = []
                        if me.get("boost"):
                            active_buffs.append("⚡ TĂNG TỐC 2x")
                        if me.get("shield"):
                            active_buffs.append("🛡️ KHIÊN GIÁP")
                        if me.get("double_score"):
                            active_buffs.append("★ X2 ĐIỂM")
                        if active_buffs:
                            buff_lbl.configure(text="Đang bật: " + "  ·  ".join(active_buffs), fg="#FACC15")
                        else:
                            buff_lbl.configure(text="Hiệu ứng: Không có · Ăn ⚡ / [S] / ★ trên sân!", fg=FG_MUTED)
                        status_lbl.configure(text=f"Điểm: {me.get('score', 0)} · Dài: {len(me.get('body', []))}", fg="#4ADE80")
                    else:
                        status_lbl.configure(text="Đã bị hạ — Chọn Chơi lại hoặc Xem trận", fg="#FBBF24")
                        buff_lbl.configure(text="Bấm 'Chơi lại' (Space/R) hoặc chọn 'Xem trận'", fg="#FBBF24")
                        _show_death_card(me.get("score", 0))

            # 7. Live Scoreboard Table
            sb_rows = []
            for pid, s in curr_snakes.items():
                meta = players_meta.get(str(pid), {})
                pname = meta.get("name") or f"P{pid}"
                tm = s.get("team", meta.get("team", protocol.TEAM_NONE))
                t_tag = "Đỏ" if tm == protocol.TEAM_RED else ("Xn" if tm == protocol.TEAM_BLUE else "TD")
                sb_rows.append((s.get("score", 0), len(s.get("body", [])), s.get("alive", False), pid == net.player_id, t_tag, pname))
            sb_rows.sort(key=lambda r: (-r[0], -r[1], r[5]))
            if sb_rows != last_score_sig:
                last_score_sig = list(sb_rows)
                lines = [f"{'#':<2} {'Đội':<3} {'Tên':<11} {'Điểm':>5} {'Dài':>3} {'TT'}"]
                lines.append("-" * 34)
                for idx, (sc, ln, alv, is_me, t_tag, pname) in enumerate(sb_rows[:16], 1):
                    mark = "*" if is_me else " "
                    st = "Sống" if alv else "Chờ "
                    lines.append(f"{idx:<2}{mark}{t_tag:<3} {pname[:10]:<10} {sc:>5} {ln:>3} {st}")
                _set_readonly_text(live_text, "\n".join(lines))

        top_rows = metrics["top"]
        if top_rows != last_top_sig:
            last_top_sig = list(top_rows)
            t_lines = [f"{'#':<2} {'Tên':<13} {'Cao':>5} {'Hạ':>3} {'Ván':>3}"]
            t_lines.append("-" * 32)
            for idx, r in enumerate(top_rows[:10], 1):
                t_lines.append(f"{idx:<2} {r['name'][:13]:<13} {r['best_score']:>5} {r['total_kills']:>3} {r['games_played']:>3}")
            _set_readonly_text(top_text, "\n".join(t_lines))

        root.after(33, render_loop)

    def on_close():
        net.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(33, render_loop)
    root.mainloop()


def main() -> int:
    ap = argparse.ArgumentParser(description="Nhom 06 LTM14 Tkinter Snake Client")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9006)
    ap.add_argument("--udp-port", type=int, default=None)
    ap.add_argument("--ten", default=None)
    ap.add_argument("--team", choices=["FFA", "RED", "BLUE"], default="FFA")
    ap.add_argument("--find", action="store_true")
    ap.add_argument("--spectate", action="store_true")
    ap.add_argument("--loss", type=float, default=0.0)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if not (0.0 <= args.loss <= 1.0):
        ap.error("loss must be in 0..1")

    if args.selftest:
        dat, chi_tiet = selftest_snake(args.host, args.port, name=args.ten or "Kiem", udp_port=args.udp_port)
        print(("Đạt | " if dat else "SAI | ") + chi_tiet)
        return 0 if dat else 1

    try:
        import tkinter as tk
        from tkinter import messagebox, ttk
    except ImportError:
        print("Máy này chưa cài tkinter. Hãy chạy với --selftest hoặc cài python3-tk.")
        return 1

    if args.ten:
        host, tcp_p, udp_p = args.host, args.port, args.udp_port
        if args.find:
            try:
                host, tcp_p, udp_p = discover_server_endpoints(args.port, timeout_sec=2.0)
            except (TimeoutError, OSError) as exc:
                root_err = tk.Tk()
                root_err.withdraw()
                messagebox.showerror("Không tìm thấy server", f"{exc}\nMở màn hình nhập tay.", parent=root_err)
                root_err.destroy()
                args.find = False
                net = _connect_dialog(tk, ttk, messagebox, args)
                if net is None:
                    return 0
                run_arena_gui(tk, ttk, messagebox, net)
                return 0
        try:
            net = SnakeClientNet(host, tcp_p, udp_port=udp_p, loss=args.loss)
            net.join(args.ten, spectate=args.spectate, team=args.team, timeout=5.0)
        except (OSError, TimeoutError, RuntimeError, ConnectionError) as exc:
            root_err = tk.Tk()
            root_err.withdraw()
            messagebox.showerror("Lỗi kết nối", f"Không kết nối được máy chủ {host}:{tcp_p}.\n{exc}", parent=root_err)
            root_err.destroy()
            net = _connect_dialog(tk, ttk, messagebox, args)
            if net is None:
                return 0
    else:
        net = _connect_dialog(tk, ttk, messagebox, args)
        if net is None:
            return 0

    run_arena_gui(tk, ttk, messagebox, net)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
