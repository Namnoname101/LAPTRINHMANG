# Đồ án Lập trình mạng — LTM14: Rắn săn mồi nhiều người chơi thời gian thực qua UDP

- **Nhóm thực hiện:** Nhóm 06 (Cổng mặc định TCP & UDP: `9006`)
- **Công nghệ:** Python ≥ 3.12 (`3.13.2`), chỉ sử dụng thư viện chuẩn (`socket`, `selectors`, `struct`, `json`, `sqlite3`, `threading`, `queue`, `tkinter`, `secrets`, `logging`, `argparse`).
- **Tài liệu đặc tả thiết kế:** [docs/superpowers/specs/2026-11-30-ltm14-snake-udp-design.md](docs/superpowers/specs/2026-11-30-ltm14-snake-udp-design.md)

## Bảng phân công Chức năng – Tệp – Người phụ trách

| Thành viên | Chức năng trọn vẹn | Tệp phụ trách |
|---|---|---|
| **Nguyễn Anh Tuấn** | Đóng khung TCP, codec nhị phân UDP & nén 2 bit/đốt (`≤ 1.200 B`) | `protocol.py`, `tests/test_protocol_codec.py` |
| **Trương Công Quảng Đại** | Lõi mô phỏng thuần 20 Hz (`60×40`, 16 rắn) & BXH bền `sqlite3` | `snake_engine.py`, `leaderboard_store.py`, `tests/test_engine.py` |
| **Nguyễn Văn Linh** | Server lai TCP+UDP `selectors` 20 Hz, token phiên & chống giả mạo | `snake_server.py`, `udp_chat_server.py`, `tests/test_server_security.py` |
| **Phùng Đình Tuấn Kiệt** | Client mạng UDP/TCP, tìm server `DISCOVER/HERE`, bù mất gói & nội suy | `snake_net.py`, `udp_chat_client.py`, `tests/test_network_resilience.py` |
| **Nguyễn Văn Khôi** | Giao diện `tkinter.Canvas` 30 fps, chat, BXH, kiểm thử & thí nghiệm | `snake_client_gui.py`, `gui_chat_client.py`, `test_ltm14.py`, `exp_ltm14.py` |

## Lệnh chạy các chương trình

### 1. Chạy Server trò chơi (TCP & UDP cổng 9006)
```bash
python snake_server.py --host 0.0.0.0 --port 9006 --max-client 200 --loss 0 --walls wrap
```
*(Mặc định `--walls wrap`: rắn xuyên qua 4 cạnh sang bờ đối diện, đè thân mình không chết, chỉ chết khi đâm đối thủ; truyền `--walls solid` nếu muốn bật chế độ tường cứng truyền thống.)*

### 2. Chạy Client giao diện Tkinter
- Kết nối trực tiếp (Tự do hoặc chọn Đội Đỏ / Đội Xanh):
```bash
python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Khoi
python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Dai --team RED
python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Linh --team BLUE
```
- Tự tìm server trong LAN bằng UDP broadcast:
```bash
python snake_client_gui.py --find --port 9006 --ten Linh
```
- Chế độ người xem hoặc mở hộp thoại nhập tay:
```bash
python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Tuan --spectate
python snake_client_gui.py
```
- Tự kiểm tra không cần màn hình (`--selftest`):
```bash
python snake_client_gui.py --host 127.0.0.1 --port 9006 --ten Kiem --selftest
```

### 3. Chạy bộ kiểm thử tự động (18 ca Đạt / SAI + unit tests)
- Chạy unit tests từng mô-đun:
```bash
python -m unittest discover -s tests -v
```
- Chạy kiểm thử tích hợp với server đang mở (`--host`, `--port`):
```bash
python test_ltm14.py --host 127.0.0.1 --port 9006
```
- Hoặc tự khởi động server tạm:
```bash
python test_ltm14.py --spawn-server
```

### 4. Chạy thí nghiệm bắt buộc (16 bot tự chơi 2 phút, `--loss 0 / 0.1 / 0.3`)
```bash
python exp_ltm14.py --spawn-server --duration 120 --losses 0,0.1,0.3
```
*(Chạy kiểm tra nhanh 5 giây mỗi mức mất gói: `python exp_ltm14.py --spawn-server --duration 5 --losses 0,0.1,0.3`)*

## Tài khoản / Tên thử nghiệm mẫu
- Không dùng mật khẩu cố định; vào trực tiếp bằng tên hợp lệ (1–20 ký tự, không chứa `|`, không trùng người đang trực tuyến), ví dụ: `Khoi`, `Linh`, `Tuan`, `Kiem`, `Dai`.
- Điều khiển rắn bằng phím mũi tên hoặc `W/A/S/D`; phím `Space`/`R` để xin hồi sinh nhanh; `Esc` để đưa con trỏ từ khung chat về sân chơi.
- **Tính năng mở rộng đã cài đặt:** Nội suy mượt 30 fps; chơi theo đội (`RED`/`BLUE`, không tự cắn đồng đội, tỉ số tổng đội, chat đội `!nội dung`); 3 vật phẩm hỗ trợ (`⚡ Tăng tốc 2x`, `[S] Khiên giáp`, `★ Mồi Vàng +30 & X2 điểm`); rơi mồi khi rắn chết & Kill Feed trên sân.
