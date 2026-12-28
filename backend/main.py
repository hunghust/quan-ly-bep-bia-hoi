from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import sqlite3
from typing import List, Dict, Any

from database import SEED_TABLES, init_db, get_db
from notification_service import router as notification_router
from auth_controller import router as auth_router
from menu_controller import router as menu_router
from order_controller import router as order_router
from kitchen_controller import router as kitchen_router
from station_routing_service import (
    order_updates_router,
    router as routing_router,
)
from inventory_service import (
    bom_router,
    ingredients_router,
    register_bom_deduction_listener,
    stocktakes_router,
)
from overdue_scheduler import overdue_scheduler

# PB-42 (R05): Đăng ký listener trừ kho tự động theo BOM ngay khi món sang `ready`
register_bom_deduction_listener()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Khởi động: Kiểm tra & tạo CSDL nếu chưa có, đảm bảo listener BOM và chạy OverdueScheduler (PB-34, PB-42)
    init_db()
    register_bom_deduction_listener()
    overdue_scheduler.start()
    try:
        yield
    finally:
        await overdue_scheduler.stop()


app = FastAPI(
    title="Kitchen Management System API (Bếp Bia Hơi - Nhóm 13)",
    description="Backend API cho Hệ thống Quản lý Bếp ở Nhà hàng Bia hơi (FastAPI + SQLite WAL)",
    version="1.0.0",
    lifespan=lifespan
)

# Cấu hình CORS để Frontend (React/Vite) gọi API không bị chặn
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "*"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def read_root():
    return {
        "project": "Hệ thống Quản lý Bếp Nhà hàng Bia hơi",
        "team": "Nhóm 13 - Quản trị dự án CNTT",
        "status": "online",
        "version": "1.0.0",
        "docs_url": "/docs"
    }


@app.get("/api/health")
def health_check(db: sqlite3.Connection = Depends(get_db)):
    """Kiểm tra sức khỏe hệ thống và kết nối CSDL SQLite."""
    try:
        cur = db.cursor()
        
        # Kiểm tra chế độ WAL
        cur.execute("PRAGMA journal_mode;")
        journal_mode = cur.fetchone()[0]
        
        # Đếm số lượng bảng
        cur.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
        table_count = cur.fetchone()[0]

        # Đếm số users mẫu
        cur.execute("SELECT count(*) FROM \"User\";")
        user_count = cur.fetchone()[0]

        return {
            "status": "healthy",
            "database": "connected",
            "journal_mode": journal_mode,
            "table_count": table_count,
            "seed_users_count": user_count
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database check failed: {str(e)}")


@app.get("/api/stations")
def get_stations(db: sqlite3.Connection = Depends(get_db)):
    """Lấy danh sách các trạm bếp (PB-03)."""
    cur = db.cursor()
    cur.execute("SELECT id, name, description FROM Station ORDER BY id;")
    rows = cur.fetchall()
    return [{"id": r["id"], "name": r["name"], "description": r["description"]} for r in rows]


@app.get("/api/tables")
def get_tables():
    """Lấy danh sách bàn ăn nạp sẵn theo giả định A6 (PB-03)."""
    return SEED_TABLES


@app.get("/api/users")
def get_users(db: sqlite3.Connection = Depends(get_db)):
    """Lấy danh sách người dùng mẫu (không trả về mật khẩu)."""
    cur = db.cursor()
    cur.execute("""
        SELECT u.id, u.username, u.full_name, u.role, u.station_id, s.name as station_name
        FROM "User" u
        LEFT JOIN Station s ON u.station_id = s.id
        WHERE u.active = 1
        ORDER BY u.role, u.id;
    """)
    rows = cur.fetchall()
    return [
        {
            "id": r["id"],
            "username": r["username"],
            "full_name": r["full_name"],
            "role": r["role"],
            "station_id": r["station_id"],
            "station_name": r["station_name"]
        }
        for r in rows
    ]


app.include_router(notification_router)
app.include_router(auth_router)
app.include_router(menu_router)
app.include_router(order_router)
app.include_router(kitchen_router)
app.include_router(routing_router)
app.include_router(order_updates_router)
app.include_router(ingredients_router)
app.include_router(bom_router)
app.include_router(stocktakes_router)

