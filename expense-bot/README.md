# VPBank Expense Telegram Bot (`expense-bot`)

Bot Telegram theo dõi & báo cáo chi tiêu thẻ tín dụng **VPBank** tự động từ **Gmail** (IMAP read-only + IDLE push), sử dụng kiến trúc **Hybrid Parser** (Tier 1 Regex chính xác 100% cho email VPBank + Tier 2 **Gemini API** cho merchant mới/email lạ có che PII trước khi gửi).

## Tính năng chính

- **Báo tức thì (3–10 giây)** qua Gmail **IMAP IDLE** (tự làm mới mỗi 15 phút + fallback polling mỗi 5 phút).
- **Không đụng vào trạng thái đã đọc**: luôn mở nhãn ở chế độ `readonly=True` và dùng `BODY.PEEK[]`.
- **Chống spam khi bật/tắt máy local**: giao dịch cũ hơn `REALTIME_ALERT_MAX_AGE_MINUTES` (mặc định 30 phút) hoặc đợt đồng bộ đầu tiên sẽ gộp thành **1 tin nhắn tổng hợp duy nhất**.
- **Tổng kết cuối ngày** (mặc định `21:30`, múi giờ `Asia/Ho_Chi_Minh`) + theo dõi **Kỳ sao kê thẻ tín dụng** (`/cycle`, mặc định chốt ngày `26` theo chu kỳ `27 → 26` của VPBank Z JCB).
- **Ước tính hoàn tiền VPBank Z JCB (10/2026)**: tự động tính hoàn tiền **15%** cho 3 danh mục (**Ăn uống**, **Di chuyển & Đặt đồ ăn**, **Giải trí & Fitness** — trần **500.000đ/danh mục**, tổng trần **1.000.000đ/kỳ sao kê**), đặt sẵn **hạn mức chi tiêu mặc định `3.333.334đ`/danh mục** (đủ nhận tối đa 500k hoàn tiền) kèm cảnh báo **80% / chạm trần / vượt hạn mức**, loại trừ tiền mặt/ví điện tử/phí/trả góp, và theo dõi ngưỡng quy đổi **500.000đ** trên VPBank NEO.
- **Dùng chung thẻ 2 người (`🐚 Ốc`, `🐸 Ếch`, `💑 Dùng chung`)**: mỗi thông báo giao dịch mới có hàng nút bấm 1 chạm chọn người chi (mặc định `Dùng chung`). Báo cáo tự tách riêng từng người kèm dòng **chia 50/50 phần chung**, hỗ trợ gửi DM cho từng người hoặc vào chung 1 group Telegram.
- **Tương tác & Tự học**: mỗi tin nhắn báo tức thì có nút `✏️ Đổi danh mục`, `🚫 Bỏ qua / Trả nợ`, `📝 Ghi chú`. Đổi danh mục 1 lần → bot tự lưu quy tắc (`source='user'`) và không bị LLM ghi đè.
- **Bảo vệ quyền riêng tư**: tự động che tên chủ thẻ, hạn mức còn lại, mã giao dịch, số thẻ đầy đủ, email và số điện thoại trước khi gọi Gemini fallback.
- **Lưu trữ nhẹ**: 1 file SQLite duy nhất (`data/expenses.db`, WAL mode) — dễ sao lưu và mang sang **Raspberry Pi 4** sau này.

---

## Hướng dẫn thiết lập nhanh (5 bước)

### Bước 1: Tạo Gmail Filter & Label riêng
1. Mở Gmail → biểu tượng tìm kiếm nâng cao → ô **From** nhập:
   ```text
   vpb.com.vn OR vpbank.com.vn
   ```
2. Nhấn **Create filter** → chọn **Apply the label** → tạo nhãn mới tên **`VPBank-Expense`**.
3. (Tùy chọn) Tích thêm **Also apply filter to matching conversations** để gom các email cũ.

### Bước 2: Tạo Gmail App Password
1. Bật **Xác minh 2 bước (2-Step Verification)** trong Google Account → Bảo mật.
2. Tìm mục **Mật khẩu ứng dụng (App passwords)** → tạo mật khẩu mới (vd: `ExpenseBot`) → copy chuỗi 16 ký tự (bot tự bỏ khoảng trắng nếu bạn dán nguyên chuỗi).
3. Trong Gmail → **Settings → Forwarding and POP/IMAP** → đảm bảo **IMAP** đang bật.

### Bước 3: Tạo Telegram Bot & lấy User ID
1. Nhắn tin với **`@BotFather`** → `/newbot` → lấy `TELEGRAM_BOT_TOKEN`.
2. Nhắn tin với **`@userinfobot`** → lấy số `Id` làm `TELEGRAM_ALLOWED_USER_ID` (Ốc).
3. *(Khi thêm bạn gái Ếch)*: bảo bạn ấy nhắn `/start` cho `@userinfobot` lấy ID điền vào `TELEGRAM_PARTNER_USER_ID`, và **bấm Start trên bot** (hoặc tạo 1 group chung thêm cả 2 + bot vào rồi điền ID group vào `TELEGRAM_REPORT_CHAT_ID`).

### Bước 4: Lấy Gemini API Key (Tier 2 Hybrid)
1. Truy cập Google AI Studio → tạo API Key → điền vào `GEMINI_API_KEY`.
2. (Nếu để trống `GEMINI_API_KEY` hoặc đặt `LLM_ENABLED=false`, bot vẫn chạy ổn định ở chế độ Regex thuần.)

### Bước 5: Cài đặt & chạy local

Yêu cầu **Python 3.12+** và [`uv`](https://docs.astral.sh/uv/) (hoặc `pip`).

```bash
cd expense-bot
uv sync --dev
cp .env.example .env
# Điền token, email, App Password, Gemini key vào .env
```

Kiểm tra nhanh với 1 file `.eml` tải từ Gmail (không ghi DB):

```bash
uv run expense-bot parse-eml duong_dan_toi_file.eml
# Hoặc thử kèm Gemini cho merchant chưa có trong danh mục mặc định:
uv run expense-bot parse-eml duong_dan_toi_file.eml --use-llm
```

Đồng bộ thử 1 lần vào SQLite:

```bash
uv run expense-bot sync-once
```

Chạy bot chính thức:

```bash
uv run expense-bot
```

---

## Các lệnh Telegram

| Lệnh | Chức năng |
| :--- | :--- |
| `/today [oc\|ech\|chung]` | Báo cáo chi tiêu hôm nay (lọc được theo người chi) |
| `/cycle [oc\|ech\|chung]` | Báo cáo kỳ sao kê (tách theo người chi + chia 50/50 phần chung + hoàn tiền) |
| `/cashback` | Chi tiết tiến độ hoàn tiền VPBank Z JCB theo 3 nhóm 15% & ngưỡng quy đổi 500k |
| `/month [oc\|ech\|chung]` | Báo cáo tháng dương lịch hiện tại |
| `/tag <id> <oc\|ech\|chung>` | Đổi người chi cho giao dịch cũ (xem `#id` trong `/today`, `/cycle`) |
| `/add <số tiền> <mô tả>` | Nhập tay tiền mặt (vd: `/add 45k ca phe sang`, `/add 1.5tr sua xe`) |
| `/budget [số tiền \| nhóm số_tiền \| reset]` | Xem hạn mức tổng & 3 nhóm hoàn 15% (mặc định `3.333.334đ`/nhóm), đổi hạn mức tổng (`/budget 15tr`), đổi riêng 1 nhóm (`/budget an_uong 2.5tr`), hoặc reset (`/budget reset`, `/budget an_uong reset`) |
| `/setcycle [1-28]` | Xem hoặc đặt ngày chốt sao kê hằng tháng (VPBank Z JCB: `/setcycle 26`) |
| `/sync` | Quét Gmail ngay lập tức |
| `/failed` | Xem danh sách email lỗi chưa parse được |
| `/export` | Xuất file CSV (UTF-8 BOM, mở thẳng bằng Excel) của kỳ sao kê hiện tại |
| `/status` | Xem trạng thái kết nối IMAP IDLE, user được phép & thống kê DB |
| `/cancel` | Hủy thao tác đang nhập ghi chú |

---

## Kiểm thử & Lint

```bash
uv run pytest -v
uv run ruff check src tests
```

---

## Xử lý lỗi thường gặp

### 1. `select failed: [NONEXISTENT] Unknown Mailbox: VPBank-Expense`
- Gmail đã đăng nhập thành công, nhưng nhãn trong `IMAP_FOLDER` chưa tồn tại hoặc khác chữ hoa/thường (hoặc chưa bật **Hiển thị trong IMAP / Show in IMAP**).
- Liệt kê toàn bộ nhãn Gmail thực tế mà bot nhìn thấy:
  ```bash
  uv run expense-bot list-folders
  ```
- Sửa `IMAP_FOLDER` trong `.env` khớp đúng tên nhãn (hoặc tạm đặt `IMAP_FOLDER=INBOX` để test).

### 2. `telegram.error.TimedOut` / `httpcore.ConnectTimeout` tại Việt Nam
Một số nhà mạng chặn kết nối TLS trực tiếp tới `api.telegram.org`. Bạn có thể chọn 1 trong 3 cách:

- **Cách A — Bật Cloudflare WARP / VPN** trên máy chạy bot (không cần sửa `.env`).
- **Cách B — Đi qua HTTP / SOCKS5 proxy**:
  ```env
  TELEGRAM_PROXY_URL=http://127.0.0.1:7890
  # hoặc SOCKS5:
  # TELEGRAM_PROXY_URL=socks5://127.0.0.1:1080
  ```
- **Cách C — Dùng Cloudflare Worker miễn phí làm reverse proxy** (không cần bật VPN trên máy/Pi 4):
  1. Tạo 1 Worker mới tại Cloudflare Dashboard với đoạn code sau rồi Deploy:
     ```js
     export default {
       async fetch(request) {
         const url = new URL(request.url);
         url.hostname = "api.telegram.org";
         return fetch(new Request(url, request));
       },
     };
     ```
  2. Điền vào `.env`:
     ```env
     TELEGRAM_API_BASE_URL=https://<ten-worker>.workers.dev/bot
     ```

---

## Chuyển sang Raspberry Pi 4 sau này

Chỉ cần clone repo lên Pi 4, cài Python 3.12 / `uv`, sau đó copy 2 thứ:
1. File `.env`
2. File `data/expenses.db` (tùy chọn, để giữ toàn bộ lịch sử và quy tắc đã học)

Rồi chạy `uv run expense-bot` (hoặc đóng gói Docker / `systemd` khi bạn sẵn sàng).
