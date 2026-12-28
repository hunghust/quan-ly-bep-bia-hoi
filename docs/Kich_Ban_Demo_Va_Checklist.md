# Kịch Bản Demo (10 Phút), Checklist E2E (`PB-46`) & Ma Trận Quy Tắc (`R01–R11`)

> **Hệ thống Quản lý Bếp ở Nhà hàng Bia Hơi — Nhóm 13**  
> Mật khẩu mặc định toàn bộ tài khoản mẫu: **`123456`**

---

## 1. Chuẩn Bị Trước Khi Demo (~1 phút)

1. Mở Terminal 1 chạy Backend (có thể hạ ngưỡng quá giờ xuống `0.5` phút nếu muốn demo trực tiếp `OverdueScheduler` nhanh):
   ```powershell
   cd backend
   .\venv\Scripts\Activate.ps1
   $env:OVERDUE_MINUTES="10"
   $env:OVERDUE_SCAN_INTERVAL_SECONDS="10"
   uvicorn main:app --port 8000
   ```
2. Mở Terminal 2 chạy Frontend:
   ```powershell
   cd frontend
   npm run dev
   ```
3. Mở **3 cửa sổ / hồ sơ trình duyệt** (hoặc dùng 1 cửa sổ đăng xuất/đăng nhập lần lượt) tại `http://localhost:5173`:
   - `waiter_01` (Phạm Minh Tuấn — Phục vụ)
   - `bep_truong` (Nguyễn Văn Hùng — Bếp trưởng)
   - `bep_nuong` (`ST01`) hoặc `bep_xao` (`ST02`) (Đầu bếp trạm)

---

## 2. Kịch Bản Demo 10 Phút Theo 3 Vai Trò (`PB-49`)

| Thời lượng | Vai trò / Màn hình | Thao tác trình diễn | Điểm nhấn nghiệp vụ |
| :---: | :--- | :--- | :--- |
| **0:00 – 1:30** | `waiter_01` (`MH-W1`) | Đăng nhập, chọn **`Bàn 05`**, thêm *Chân gà nướng muối ớt ×2* (`Ít cay`) và *Bò xào cần tỏi ×1*. Xem lại giỏ và gửi đơn. | Gửi đơn `awaiting_confirm`, phát `order_new` tới Bếp trưởng (`R11`). |
| **1:30 – 3:00** | `bep_truong` (`MH-B1`, `MH-B2`) | Duyệt **`Xác nhận tách trạm`**. Sang **`Sơ đồ trạm` (`MH-B2`)** xem món nhóm theo bàn trên từng trạm `ST01`, `ST02`. Thử chọn chuyển 1 món `pending` sang trạm khác rồi bấm **`Xác nhận điều chỉnh`**. | Lưu `confirmed_snapshot` (`R02`), chỉ cho phép chuyển món `pending` (`R01`). |
| **3:00 – 4:30** | `bep_nuong` (`MH-K1`) | Xem hàng đợi FIFO (`R09`). Bấm **`Nhận món`** (*Chân gà nướng*) → đồng hồ đếm ngược `10:00` bắt đầu chạy. *(Nếu đặt `OVERDUE_MINUTES=0.5`, đợi ~30s sẽ thấy banner đỏ & chuông `Quá giờ nấu` ở cả `MH-K1` và `MH-B2` — `R07`.)* | Cô lập theo trạm, đồng hồ nấu & cảnh báo quá giờ 1 lần (`R07`, `R09`). |
| **4:30 – 6:30** | `waiter_01` (`MH-W2`) → `bep_truong` (`MH-B3`) | Waiter vào **`Đơn của tôi & Cập nhật`**, gửi đồng thời: yêu cầu huỷ món đang nấu (*Chân gà*), sửa ghi chú (*Bò xào*), thêm món mới (*Khoai tây chiên*). Bếp trưởng mở **`MH-B3`**, xem diff 3 nhóm màu rồi bấm **`Xác nhận áp dụng`**. | Từ chối huỷ món đang nấu & báo cả Bếp trưởng lẫn Waiter (`R01`, `R11`); sửa ghi chú đưa về `pending` (`R04`). |
| **6:30 – 7:30** | `bep_truong` (`MH-B4`) → `waiter_01` (`MH-W1`) | Bếp trưởng bấm **`Hết hàng`** trên *Nem chua Thanh Hóa*. Chuyển sang Waiter thấy thẻ món bị làm mờ/khoá `Tạm ngưng phục vụ` trong vòng `< 5s`. Sau đó **`Mở lại món`**. | Chặn chọn/gửi món hết hàng; đơn đã xác nhận không bị ảnh hưởng (`R03`). |
| **7:30 – 9:00** | `bep_xao` (`MH-K1`) → `bep_truong` (`MH-B5`) → `waiter_01` (`MH-W2`) | Bếp trưởng vào **`MH-B5`** chỉnh tồn *Thịt bò bắp tươi* xuống `3.2 Kg` (`min=3`). Đầu bếp xào bấm **`Hoàn thành`** (*Bò xào ×1*, BOM `0.25 Kg`) → tồn tụt về `2.95 Kg`, chuông **`Tồn kho thấp`** bật lên và panel **`Nguyên liệu sắp hết`** hiện nút **`Nhập kho ngay`**. Waiter vào `MH-W2` bấm **`Đã bưng ra bàn`**. | Tự động trừ kho BOM trong 1 transaction (`R05`), cảnh báo không lặp (`R06`), ghi `StockMovement` (`R08`). |
| **9:00 – 10:00** | `bep_truong` (`MH-B6`, `MH-B7`) | Giới thiệu nhanh **`Định mức BOM` (`MH-B6`)** (cảnh báo khi chọn trùng nguyên liệu), sau đó mở **`Kiểm kê kho` (`MH-B7`)**: nhập số đếm thực tế có hao hụt, bấm **`Tính toán chênh lệch`** → **`Lưu phiên kiểm kê`** → **`Đồng bộ tồn kho`** (chỉ chạy 1 lần). | Kiểm soát hao hụt cuối ngày, lưu biến động `stocktake` (`R08`), khoá đồng bộ lặp. |

---

## 3. Checklist Nghiệm Thu Luồng Chính End-to-End (`PB-46`)

Kiểm chứng tự động trong [`backend/tests/test_e2e_main_flow.py`](../backend/tests/test_e2e_main_flow.py) và chạy thực tế trên trình duyệt Chrome:

| # | Bước kiểm tra | Kết quả mong đợi | Trạng thái |
| :-: | :--- | :--- | :---: |
| 1 | Waiter tạo order nhiều món qua `MH-W1` | Tạo `Order` ở `awaiting_confirm`, `OrderItem` ở `awaiting_confirm`, gửi `order_new` tới `head_chef`. | ✅ PASS |
| 2 | Bếp trưởng xác nhận tách trạm qua `MH-B1` | `Order` → `confirmed`, lưu `confirmed_snapshot`, tách đúng trạm `ST01`/`ST02`/`ST03`, gửi `item_new`. | ✅ PASS |
| 3 | Đầu bếp bấm `Nhận món` qua `MH-K1` | Chuyển `pending` → `cooking`, lưu `started_at`, chạy đồng hồ đếm ngược 10:00. | ✅ PASS |
| 4 | Đầu bếp bấm `Hoàn thành` qua `MH-K1` | Chuyển `cooking` → `ready`, lưu `ready_at`, gửi `item_ready` tới đúng Waiter, tự động trừ kho BOM & ghi `StockMovement('consume')`. | ✅ PASS |
| 5 | Waiter bấm `Đã bưng ra bàn` qua `MH-W2` | Chuyển `ready` → `completed`, lưu `completed_at`, món rời khỏi danh sách `ready` và bảng trạm bếp. | ✅ PASS |
| 6 | Đối chiếu `ItemStatusLog` & `StockMovement` | Đủ 5 bước chuyển trạng thái mỗi dòng món (`NFR-05`), đủ giao dịch `consume` (`R08`), tồn kho giảm đúng `BOM × quantity` (`R05`). | ✅ PASS |

---

## 4. Ma Trận Ánh Xạ Kiểm Thử Quy Tắc Nghiệp Vụ `R01–R11` (`PB-47`)

Tất cả quy tắc đều có test tường minh trong [`backend/tests/test_business_rules_r01_r11.py`](../backend/tests/test_business_rules_r01_r11.py):

| Quy tắc | Mô tả ngắn | Hàm kiểm thử chính |
| :---: | :--- | :--- |
| **R01** | Chỉ món `pending` mới được huỷ hoặc chuyển trạm | `test_r01_only_pending_can_be_cancelled_or_reassigned` |
| **R02** | Xác nhận tách trạm đúng 1 lần, lưu snapshot để diff | `test_r02_confirm_and_apply_diff_idempotent_with_snapshot` |
| **R03** | Khóa món hết hàng khi tạo/cập nhật; không ảnh hưởng đơn đã xác nhận | `test_r03_sold_out_blocks_new_order_not_confirmed_order` |
| **R04** | Làm lại đưa về `pending` giữ nguyên dòng; mỗi lần `ready` trừ kho thêm 1 lần | `test_r04_rework_keeps_same_line_and_deducts_bom_each_ready` |
| **R05** | Trừ kho BOM trong 1 transaction; cho phép âm; thiếu BOM không lỗi bếp | `test_r05_bom_deduction_allows_negative_and_handles_missing_bom` |
| **R06** | Cảnh báo `low_stock` chỉ gửi 1 lần tới khi tồn đạt lại ngưỡng | `test_r06_low_stock_alert_deduplicated_until_restocked` |
| **R07** | Cảnh báo quá giờ > 10 phút đúng 1 lần (hằng số cấu hình được) | `test_r07_overdue_scheduler_alerts_once_with_configurable_threshold` |
| **R08** | Mọi thay đổi tồn ghi `StockMovement` (`import`/`consume`/`adjust`/`stocktake`) | `test_r08_all_four_stock_movement_types_recorded` |
| **R09** | Hàng đợi trạm sắp xếp FIFO (`created_at ASC`) | `test_r09_station_queue_sorted_fifo` |
| **R10** | Phân quyền theo vai trò & mật khẩu lưu dạng băm bcrypt | `test_r10_rbac_and_hashed_passwords` |
| **R11** | Thông báo phát ngay để polling `2.5s` (< `5s`) nhận kịp thời | `test_r11_notifications_available_immediately_for_polling` |

