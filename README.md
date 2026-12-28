# 🍻 Hệ Thống Quản Lý Bếp Ở Nhà Hàng Bia Hơi

> **Môn học**: Quản trị dự án Công nghệ Thông tin  
> **Nhóm thực hiện**: Nhóm 13  
> **Đề tài**: Xây dựng hệ thống quản lý bếp ở nhà hàng bia hơi  
> **Phạm vi hoàn thành**: Đầy đủ **3 Sprints** (`PB-01` → `PB-50`, 100% tính năng cốt lõi & kiểm thử)

---

## 📌 1. Giới Thiệu Dự Án

Hệ thống hỗ trợ nhà hàng bia hơi vận hành khu vực bếp theo thời gian thực (Real-time Kitchen Display System):

- **Nhân viên phục vụ (Waiter — `MH-W1`, `MH-W2`)**: tạo order mới, xem trạng thái từng món theo bàn, gửi yêu cầu cập nhật (thêm/huỷ/sửa ghi chú/làm lại), khoá tự động món hết hàng (`R03`) và xác nhận đã bưng món (`ready → completed`).
- **Bếp trưởng (Head Chef — `MH-B1`..`MH-B7`)**: duyệt & tách đơn về trạm (`R02`), xem sơ đồ 4 trạm & điều chuyển món `pending` (`R01`), duyệt diff cập nhật đơn 3 nhóm (`R01`/`R04`), quản lý thực đơn & báo hết/mở bán lại (`R03`), quản lý nguyên liệu kho / nhập kho / điều chỉnh / lịch sử biến động (`R06`, `R08`), khai báo định mức BOM, và kiểm kê đồng bộ tồn cuối ngày.
- **Đầu bếp trạm (Line Cook — `MH-K1`)**: xem hàng đợi FIFO của riêng trạm (`R09`), bấm `Nhận món` (`cooking`) kèm đếm ngược 10 phút & cảnh báo quá giờ (`R07`), bấm `Hoàn thành` (`ready`) tự động trừ kho theo BOM trong cùng giao dịch (`R05`).

> 📖 **Tài liệu đi kèm:**
> - Thiết kế hệ thống: [**docs/Phân tích thiết kế hệ thống bếp bia hơi.md**](./docs/Ph%C3%A2n%20t%C3%ADch%20thi%E1%BA%BFt%20k%E1%BA%BF%20h%E1%BB%87%20th%E1%BB%91ng%20b%E1%BA%BFp%20bia%20h%C6%A1i.md)
> - Kịch bản demo 10 phút & checklist nghiệm thu: [**docs/Kich_Ban_Demo_Va_Checklist.md**](./docs/Kich_Ban_Demo_Va_Checklist.md)

---

## 🛠️ 2. Ngăn Xếp Công Nghệ

| Thành phần | Công nghệ lựa chọn | Mục đích |
| :--- | :--- | :--- |
| **Frontend** | **React 19 + Tailwind CSS + Vite** | Giao diện sáng ấm áp, responsive Mobile/Tablet/Desktop, polling tuần tự mỗi `2.5s`. |
| **Backend** | **Python FastAPI + Uvicorn** | REST API hiệu năng cao, Swagger UI tại `/docs`, tác vụ nền `OverdueScheduler`. |
| **Database** | **SQLite 3 (WAL Mode & Foreign Keys)** | Không cần cài DB rời, hỗ trợ nhiều màn hình đọc/ghi đồng thời không khoá CSDL (`NFR-03`). |
| **Xác thực** | **Token ký HMAC + bcrypt** | Phân quyền chặt theo vai trò (`R10`), mật khẩu băm an toàn. |

---

## 🚀 3. Hướng Dẫn Cài Đặt & Chạy Từ Đầu Trên Máy Mới (`NFR-08`)

### Yêu cầu môi trường
- **Python**: 3.10 trở lên (khuyến nghị 3.11–3.13)
- **Node.js**: 18 trở lên (khuyến nghị 20/22)
- **Git**

### Bước 1: Clone mã nguồn
```bash
git clone https://github.com/hunghust/quan-ly-bep-bia-hoi.git
cd quan-ly-bep-bia-hoi
git checkout main   # Hoặc develop nếu cần bản mới nhất đang phát triển
```

### Bước 2: Cài đặt & chạy Backend (Terminal 1)
```bash
cd backend
python -m venv venv

# Kích hoạt venv:
# Windows PowerShell:
.\venv\Scripts\Activate.ps1
# Windows CMD:
# .\venv\Scripts\activate.bat
# macOS / Linux:
# source venv/bin/activate

pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```
- **API Docs (Swagger UI)**: `http://localhost:8000/docs`
- **Health Check**: `http://localhost:8000/api/health`
- *(Khi demo cảnh báo quá giờ nhanh, có thể đặt biến môi trường trước khi chạy server, ví dụ PowerShell: `$env:OVERDUE_MINUTES="0.5"; $env:OVERDUE_SCAN_INTERVAL_SECONDS="5"; uvicorn main:app --port 8000`)*

### Bước 3: Cài đặt & chạy Frontend (Terminal 2)
```bash
cd frontend
npm install
npm run dev
```
- **Giao diện web**: `http://localhost:5173`

> 💡 **Lưu ý dữ liệu mẫu:** Khi `backend/kitchen.db` chưa tồn tại, `init_db()` sẽ tự động tạo đủ 13 bảng (kèm migration idempotent `migrations.py`) và nạp dữ liệu mẫu (4 trạm, 7 tài khoản, 11 món ăn, 8 nguyên liệu, 9 dòng định mức BOM).

---

## 🧪 4. Chạy Kiểm Thử Tự Động, Lint & Build

```bash
# Backend — toàn bộ unit test, API test, R01–R11, E2E và concurrency SQLite WAL
cd backend
.\venv\Scripts\pytest.exe -v

# Frontend — kiểm tra lint (oxlint) và đóng gói sản xuất (vite build)
cd frontend
npm run lint
npm run build
```

---

## 👥 5. Tài Khoản Đăng Nhập Mẫu (`PB-03`)

> **Mật khẩu mặc định cho toàn bộ tài khoản:** `123456`

| Tên đăng nhập | Vai trò | Trạm phụ trách | Họ và tên | Màn hình chính |
| :--- | :--- | :--- | :--- | :--- |
| **`bep_truong`** | `head_chef` | Toàn hệ thống | Nguyễn Văn Hùng | `MH-B1` → `MH-B7` |
| **`bep_nuong`** | `line_cook` | **ST01** – Trạm Nướng | Trần Đình Trọng | `MH-K1` |
| **`bep_xao`** | `line_cook` | **ST02** – Trạm Xào & Chảo | Lê Văn Nam | `MH-K1` |
| **`bep_bia`** | `line_cook` | **ST03** – Quầy Bia & Món Lạnh | Hoàng Minh Đức | `MH-K1` |
| **`bep_chien`** | `line_cook` | **ST04** – Trạm Chiên & Khai Vị | Vũ Quốc Anh | `MH-K1` |
| **`waiter_01`** | `waiter` | Sảnh tầng 1 | Phạm Minh Tuấn | `MH-W1`, `MH-W2` |
| **`waiter_02`** | `waiter` | Tầng 2 / VIP | Đỗ Thúy Hằng | `MH-W1`, `MH-W2` |

---

## 📂 6. Cấu Trúc Thư Mục Dự Án

```text
quan-ly-bep-bia-hoi/
├── README.md
├── docs/
│   ├── Phân tích thiết kế hệ thống bếp bia hơi.md
│   └── Kich_Ban_Demo_Va_Checklist.md     # Kịch bản demo 10 phút, checklist PB-46 & ma trận R01–R11
├── backend/
│   ├── main.py                           # FastAPI app, lifespan (init_db, OverdueScheduler, BOM listener)
│   ├── database.py                       # Kết nối SQLite WAL, foreign keys, SEED_TABLES
│   ├── init_db.sql                       # DDL + dữ liệu mẫu ban đầu
│   ├── migrations.py                     # Migration idempotent bổ sung bảng Kho/BOM/OrderUpdateRequest
│   ├── auth_controller.py                # Đăng nhập/đăng xuất/xác thực token & RBAC (R10)
│   ├── notification_service.py           # Dịch vụ thông báo polling 8 loại (R11)
│   ├── menu_controller.py                # CRUD thực đơn & báo hết/mở lại món (R03)
│   ├── order_item.py                     # Thực thể & máy trạng thái trung tâm + ItemStatusLog (NFR-05/06)
│   ├── order_controller.py               # Tạo/xem/xác nhận/cập nhật order (R02, R03, A2)
│   ├── station_routing_service.py        # Tách trạm, điều chuyển, tính & áp dụng diff 3 nhóm (R01, R02, R04)
│   ├── kitchen_controller.py             # Màn hình trạm FIFO, nấu/xong/bưng & hook item_ready (R09)
│   ├── inventory_service.py              # Nguyên liệu, BOM, nhập/điều chỉnh/trừ kho, cảnh báo thấp & kiểm kê (R05–R08)
│   ├── overdue_scheduler.py              # Tác vụ nền cảnh báo món nấu quá 10 phút (R07)
│   ├── requirements.txt
│   └── tests/                            # Toàn bộ bộ kiểm thử tự động pytest (R01–R11, E2E, WAL)
└── frontend/
    ├── package.json
    ├── vite.config.js
    └── src/
        ├── App.jsx
        ├── services/api.js
        ├── constants/navigation.js
        ├── utils/time.js
        └── components/
            ├── AppLayout.jsx             # Header + điều hướng vai trò + responsive
            ├── NotificationBell.jsx      # Chuông thông báo polling
            ├── ConfirmModal.jsx
            ├── DishCard.jsx
            ├── LoginScreen.jsx
            ├── WaiterOrderScreen.jsx     # MH-W1: Tạo order & khóa món hết hàng
            ├── WaiterReadyScreen.jsx     # MH-W2: Món cần bưng & sửa/thêm/huỷ order
            ├── HeadChefPendingScreen.jsx # MH-B1: Duyệt & tách đơn
            ├── ChefStationOverviewScreen.jsx # MH-B2: Sơ đồ trạm nhóm theo bàn & điều chuyển món
            ├── HeadChefUpdatesScreen.jsx # MH-B3: Duyệt diff 3 nhóm cập nhật order
            ├── HeadChefMenuScreen.jsx    # MH-B4: Quản lý thực đơn & nút Hết hàng/Mở lại
            ├── HeadChefIngredientsScreen.jsx # MH-B5: Nguyên liệu, nhập/điều chỉnh/lịch sử & sắp hết
            ├── HeadChefBomScreen.jsx     # MH-B6: Khai báo & cập nhật định mức BOM
            ├── HeadChefStocktakeScreen.jsx # MH-B7: Kiểm kê & đồng bộ tồn cuối ngày
            └── LineCookKdsScreen.jsx     # MH-K1: Hàng đợi FIFO trạm bếp & cảnh báo quá giờ
```

---

## 🌳 7. Quy Ước Làm Việc Với Git (Tóm Tắt)

- **`main`**: nhánh ổn định cuối mỗi Sprint / bàn giao. Không commit trực tiếp lên `main`.
- **`develop`**: nhánh tích hợp chung. Mọi tính năng đều tách nhánh `feature/<mã-việc>-<tên-ngắn>` từ `develop`, kiểm thử xanh rồi tạo Pull Request gộp ngược vào `develop`.
