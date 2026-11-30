#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - CLIENT GIAO DIỆN TKINTER RẮN SĂN MỒI 30 FPS + CHAT + BXH
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Nguyễn Văn Khôi (3120224079)
# Tệp mã nguồn   : snake_client_gui.py
# Lệnh chạy      : python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Khoi
# Tìm server LAN : python snake_client_gui.py --find --port 9006 --ten Khoi
# Kiểm tra nhanh : python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Kiem --selftest
# Nguồn gốc mã   :
#   - Kế thừa trực tiếp kiến trúc tách luồng mạng – giao diện (root.after) và
#     hàm hien_thi_tieng_viet() từ gui_chat_client.py (BT7).
#   - Mở rộng cho LTM14: màn hình vào trận (tìm LAN hoặc nhập IP), sân Canvas
#     60x40 vẽ 30 khung/giây với nội suy mượt, HUD Ping / Mất gói / Nhịp nhận,
#     bảng điểm trực tiếp & BXH mọi thời gian, chế độ người xem và chat trong trận.
# ==============================================================================
"""Cross-platform Tkinter GUI client for LTM14 UDP Snake."""
import argparse
import queue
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
from snake_net import SnakeClientNet, interpolate_snakes, selftest_snake
from udp_chat_client import discover_server_endpoints

CELL_PX = 13
ARENA_W = protocol.GRID_W * CELL_PX
ARENA_H = protocol.GRID_H * CELL_PX

BG_ROOT = "#0B1120"
BG_PANEL = "#111827"
BG_CARD = "#1E293B"
FG_TEXT = "#F8FAFC"
FG_MUTED = "#94A3B8"
ACCENT = "#38BDF8"


def _connect_dialog(tk, ttk, messagebox, args):
    """Show clean Vietnamese lobby/connect window and return connected SnakeClientNet or None."""
    result: dict = {"net": None}
    win = tk.Tk()
    win.title("LTM14 — Rắn săn mồi UDP (Nhóm 06)")
    win.configure(bg=BG_ROOT)
    win.resizable(False, False)

    frame = tk.Frame(win, bg=BG_PANEL, padx=22, pady=20, highlightthickness=1, highlightbackground="#334155")
    frame.pack(padx=20, pady=20)

    tk.Label(frame, text="Rắn săn mồi nhiều người chơi (UDP)", bg=BG_PANEL, fg=FG_TEXT,
             font=("Segoe UI", 14, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    tk.Label(frame, text="Nhập địa chỉ server hoặc bấm Tìm LAN để tự phát hiện", bg=BG_PANEL, fg=FG_MUTED,
             font=("Segoe UI", 9)).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 14))

    host_var = tk.StringVar(value=args.host)
    port_var = tk.StringVar(value=str(args.port))
    name_var = tk.StringVar(value=args.ten or "")
    role_var = tk.StringVar(value="spectate" if args.spectate else "player")
    status_var = tk.StringVar(value="")

    tk.Label(frame, text="Máy chủ (IP):", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=2, column=0, sticky="w", pady=5)
    host_entry = tk.Entry(frame, textvariable=host_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat")
    host_entry.grid(row=2, column=1, sticky="ew", padx=(8, 6), pady=5)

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

    btn_find = tk.Button(frame, text="Tìm LAN", command=on_discover, bg="#1D4ED8", fg=FG_TEXT, relief="flat", padx=10, pady=3)
    btn_find.grid(row=2, column=2, pady=5)

    tk.Label(frame, text="Cổng (TCP/UDP):", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=3, column=0, sticky="w", pady=5)
    tk.Entry(frame, textvariable=port_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat").grid(
        row=3, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=5
    )

    tk.Label(frame, text="Tên hiển thị:", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).grid(row=4, column=0, sticky="w", pady=5)
    name_entry = tk.Entry(frame, textvariable=name_var, width=22, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat")
    name_entry.grid(row=4, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=5)

    role_row = tk.Frame(frame, bg=BG_PANEL)
    role_row.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 4))
    tk.Label(role_row, text="Chế độ:", bg=BG_PANEL, fg=FG_TEXT, font=("Segoe UI", 10)).pack(side="left", padx=(0, 12))
    tk.Radiobutton(role_row, text="Người chơi", variable=role_var, value="player", bg=BG_PANEL, fg=FG_TEXT,
                   selectcolor=BG_CARD, activebackground=BG_PANEL, activeforeground=FG_TEXT).pack(side="left", padx=(0, 12))
    tk.Radiobutton(role_row, text="Người xem", variable=role_var, value="spectate", bg=BG_PANEL, fg=FG_TEXT,
                   selectcolor=BG_CARD, activebackground=BG_PANEL, activeforeground=FG_TEXT).pack(side="left")

    tk.Label(frame, textvariable=status_var, bg=BG_PANEL, fg=ACCENT, font=("Segoe UI", 9)).grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 8))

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

        btn_join.configure(state="disabled")
        status_var.set("Đang kết nối tới server...")
        win.update_idletasks()
        try:
            net = SnakeClientNet(h, p, udp_port=args.udp_port, loss=args.loss)
            net.join(n, spectate=(role_var.get() == "spectate"), timeout=5.0)
            result["net"] = net
            win.destroy()
        except (OSError, TimeoutError, RuntimeError, ConnectionError) as exc:
            btn_join.configure(state="normal")
            status_var.set("")
            try:
                if "net" in locals() and net is not None:
                    net.close()
            except Exception:
                pass
            messagebox.showerror("Không thể vào trận", f"Không kết nối hoặc vào trận được:\n{exc}", parent=win)

    btn_join = tk.Button(frame, text="Vào trận", command=on_connect, bg="#16A34A", fg=FG_TEXT,
                         font=("Segoe UI", 10, "bold"), relief="flat", padx=16, pady=6)
    btn_join.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(4, 0))
    win.bind("<Return>", on_connect)
    name_entry.focus_set()

    if args.find:
        win.after(100, on_discover)
    win.mainloop()
    return result["net"]


def run_arena_gui(tk, ttk, messagebox, net: SnakeClientNet) -> None:
    """Launch main 30 fps Tkinter arena + scoreboard + in-match chat window."""
    root = tk.Tk()
    role_label = "Người xem" if net.spectate else "Người chơi"
    root.title(f"Rắn săn mồi UDP — {net.name} ({role_label})")
    root.configure(bg=BG_ROOT)

    # Top HUD Bar
    hud = tk.Frame(root, bg=BG_PANEL, padx=12, pady=8, highlightthickness=1, highlightbackground="#1E293B")
    hud.pack(fill="x", padx=10, pady=(10, 6))

    my_color = PLAYER_COLORS[net.player_id % len(PLAYER_COLORS)] if (net.player_id is not None and net.player_id < 16) else FG_MUTED
    tk.Label(hud, text=f"{net.name} ({role_label})", bg=BG_PANEL, fg=my_color, font=("Segoe UI", 11, "bold")).pack(side="left")

    status_lbl = tk.Label(hud, text="Đang chờ dữ liệu...", bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 10))
    status_lbl.pack(side="left", padx=(18, 0))

    metrics_lbl = tk.Label(hud, text="Ping: -- ms  |  Mất gói: --%  |  Nhịp nhận: --/s  |  Tick: #0",
                           bg=BG_PANEL, fg=ACCENT, font=("Consolas", 10))
    metrics_lbl.pack(side="right")

    # Main Split Body: Canvas Left, Sidebar Right
    body = tk.Frame(root, bg=BG_ROOT)
    body.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    arena_frame = tk.Frame(body, bg=BG_CARD, padx=2, pady=2)
    arena_frame.pack(side="left", fill="none", expand=False)
    canvas = tk.Canvas(arena_frame, width=ARENA_W, height=ARENA_H, bg="#0F172A", highlightthickness=0)
    canvas.pack()

    # Draw subtle background grid once with static tag
    for gx in range(0, ARENA_W + 1, CELL_PX):
        canvas.create_line(gx, 0, gx, ARENA_H, fill="#162033", tags="grid")
    for gy in range(0, ARENA_H + 1, CELL_PX):
        canvas.create_line(0, gy, ARENA_W, gy, fill="#162033", tags="grid")

    sidebar = tk.Frame(body, bg=BG_ROOT, width=320)
    sidebar.pack(side="left", fill="both", expand=True, padx=(10, 0))
    sidebar.pack_propagate(False)

    # Notebook: Live Scoreboard + All-Time Leaderboard
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=BG_ROOT, borderwidth=0)
    style.configure("TNotebook.Tab", background=BG_CARD, foreground=FG_TEXT, padding=[10, 4])
    style.map("TNotebook.Tab", background=[("selected", "#1D4ED8")])

    tabs = ttk.Notebook(sidebar)
    tabs.pack(fill="x", pady=(0, 8))

    tab_live = tk.Frame(tabs, bg=BG_PANEL)
    tab_top = tk.Frame(tabs, bg=BG_PANEL)
    tabs.add(tab_live, text="Trận hiện tại")
    tabs.add(tab_top, text="BXH chung")

    live_text = tk.Text(tab_live, height=11, bg=BG_PANEL, fg=FG_TEXT, font=("Consolas", 9),
                        state="disabled", relief="flat", padx=6, pady=6)
    live_text.pack(fill="both", expand=True)

    top_ctrl = tk.Frame(tab_top, bg=BG_PANEL)
    top_ctrl.pack(fill="x", padx=6, pady=(4, 0))
    tk.Button(top_ctrl, text="Làm mới BXH", command=net.request_top, bg="#334155", fg=FG_TEXT,
              relief="flat", font=("Segoe UI", 8), padx=8, pady=2).pack(side="right")
    top_text = tk.Text(tab_top, height=9, bg=BG_PANEL, fg=FG_TEXT, font=("Consolas", 9),
                       state="disabled", relief="flat", padx=6, pady=4)
    top_text.pack(fill="both", expand=True)

    # Chat Panel
    chat_box = tk.Frame(sidebar, bg=BG_PANEL, padx=8, pady=8, highlightthickness=1, highlightbackground="#1E293B")
    chat_box.pack(fill="both", expand=True)
    tk.Label(chat_box, text="Chat trong trận (@tên nội dung | Esc điều khiển rắn)",
             bg=BG_PANEL, fg=FG_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))

    chat_view = tk.Text(chat_box, state="disabled", bg="#0F172A", fg=FG_TEXT, wrap="word",
                        font=("Segoe UI", 9), relief="flat", padx=6, pady=6)
    chat_view.pack(fill="both", expand=True)

    chat_row = tk.Frame(chat_box, bg=BG_PANEL)
    chat_row.pack(fill="x", pady=(6, 0))
    chat_entry = tk.Entry(chat_row, bg=BG_CARD, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat")
    chat_entry.pack(side="left", fill="x", expand=True, ipady=4)

    def append_chat(msg: str):
        if not msg:
            return
        chat_view.configure(state="normal")
        chat_view.insert("end", msg + "\n")
        chat_view.see("end")
        chat_view.configure(state="disabled")

    def on_send_chat(event=None):
        raw = chat_entry.get()
        try:
            net.send_chat(raw)
        except ValueError as err:
            append_chat(f"[Lỗi cú pháp] {err}")
            return
        chat_entry.delete(0, "end")
        canvas.focus_set()

    tk.Button(chat_row, text="Gửi", command=on_send_chat, bg="#1D4ED8", fg=FG_TEXT, relief="flat", padx=10, pady=3).pack(side="left", padx=(6, 0))
    chat_entry.bind("<Return>", on_send_chat)
    chat_entry.bind("<Escape>", lambda e: canvas.focus_set())

    # Keyboard Steering on Canvas / Window (when not typing in chat_entry)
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

    connection_closed = False
    last_score_sig = None
    last_top_sig = None

    def _set_readonly_text(widget, content: str):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def render_loop():
        nonlocal connection_closed, last_score_sig, last_top_sig
        # Drain TCP chat/system events
        while True:
            try:
                item = net.chat_events.get_nowait()
            except queue.Empty:
                break
            if item is None:
                if not connection_closed:
                    connection_closed = True
                    append_chat("[Kết nối tới máy chủ đã đóng]")
                    chat_entry.configure(state="disabled")
                    status_lbl.configure(text="Mất kết nối máy chủ", fg="#F87171")
                break
            append_chat(hien_thi_tieng_viet(item))

        # Render Arena & Metrics at 30 fps
        prev_s, curr_s, recv_ts, metrics = net.render_snapshot()
        loss_pct = metrics["loss_pct"]
        ping_ms = metrics["ping_ms"]
        loss_color = "#4ADE80" if loss_pct < 2.0 else ("#FBBF24" if loss_pct < 12.0 else "#F87171")
        metrics_lbl.configure(
            text=f"Ping: {ping_ms:.0f} ms  |  Mất gói: {loss_pct:.1f}%  |  Nhịp nhận: {metrics['rx_tps']}/s  |  Tick: #{metrics['tick']}",
            fg=loss_color,
        )

        if curr_s is not None:
            alpha = min(1.0, max(0.0, (time.monotonic() - recv_ts) / 0.05))
            interp_bodies = interpolate_snakes(prev_s, curr_s, alpha)

            canvas.delete("dyn")
            for fx, fy in curr_s.get("foods", []):
                x0 = fx * CELL_PX + 2
                y0 = fy * CELL_PX + 2
                canvas.create_oval(x0, y0, x0 + CELL_PX - 4, y0 + CELL_PX - 4,
                                   fill="#F43F5E", outline="#FDA4AF", width=1, tags="dyn")

            players_meta = (metrics["roster"] or {}).get("players", {})
            curr_snakes = curr_s.get("snakes", {})
            for pid, coords in interp_bodies.items():
                meta = players_meta.get(str(pid), {})
                color = meta.get("color") or PLAYER_COLORS[pid % len(PLAYER_COLORS)]
                pname = meta.get("name") or f"P{pid}"
                s_info = curr_snakes.get(pid, {})
                is_me = (pid == net.player_id)
                shield = s_info.get("shield", False)

                # Draw body tail -> head
                for idx in range(len(coords) - 1, 0, -1):
                    cx, cy = coords[idx]
                    px0 = cx * CELL_PX + 1.5
                    py0 = cy * CELL_PX + 1.5
                    canvas.create_rectangle(
                        px0, py0, px0 + CELL_PX - 3, py0 + CELL_PX - 3,
                        fill=color, outline="#FFFFFF" if is_me else "#0F172A", width=1, tags="dyn"
                    )

                hx, hy = coords[0]
                hx0 = hx * CELL_PX + 0.5
                hy0 = hy * CELL_PX + 0.5
                outline = "#38BDF8" if shield else ("#FFFFFF" if is_me else "#0F172A")
                canvas.create_rectangle(
                    hx0, hy0, hx0 + CELL_PX - 1, hy0 + CELL_PX - 1,
                    fill=color, outline=outline, width=2 if (is_me or shield) else 1, tags="dyn"
                )
                canvas.create_text(
                    hx * CELL_PX + CELL_PX / 2, max(8, hy * CELL_PX - 7),
                    text=pname, fill="#FFFFFF" if is_me else "#CBD5E1",
                    font=("Segoe UI", 8, "bold" if is_me else "normal"), tags="dyn"
                )

            if not connection_closed:
                if net.spectate:
                    status_lbl.configure(text=f"Đang xem ({len(curr_snakes)} người chơi)", fg=FG_MUTED)
                elif net.player_id in curr_snakes:
                    me = curr_snakes[net.player_id]
                    if me.get("alive"):
                        if me.get("shield"):
                            status_lbl.configure(text="Khiên hồi sinh (miễn va chạm rắn)", fg="#38BDF8")
                        else:
                            status_lbl.configure(text=f"Đang chơi — Điểm: {me.get('score', 0)}", fg="#4ADE80")
                    else:
                        rsec = me.get("respawn_sec", 1)
                        status_lbl.configure(text=f"Đã va chạm! Hồi sinh sau ~{rsec}s (Space/R)", fg="#FBBF24")

            # Live Scoreboard text
            sb_rows = []
            for pid, s in curr_snakes.items():
                meta = players_meta.get(str(pid), {})
                pname = meta.get("name") or f"P{pid}"
                sb_rows.append((s.get("score", 0), len(s.get("body", [])), s.get("alive", False), pid == net.player_id, pname))
            sb_rows.sort(key=lambda r: (-r[0], -r[1], r[4]))
            if sb_rows != last_score_sig:
                last_score_sig = list(sb_rows)
                lines = [f"{'#':<2} {'Tên':<13} {'Điểm':>5} {'Dài':>4} {'TT'}"]
                lines.append("-" * 32)
                for idx, (sc, ln, alv, is_me, pname) in enumerate(sb_rows[:16], 1):
                    mark = "*" if is_me else " "
                    st = "Sống" if alv else "Chờ "
                    lines.append(f"{idx:<2}{mark}{pname[:12]:<12} {sc:>5} {ln:>4} {st}")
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
            net.join(args.ten, spectate=args.spectate, timeout=5.0)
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
