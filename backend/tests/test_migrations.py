"""Unit tests kiểm chứng script migration schema kho & BOM không làm mất dữ liệu cũ (PB-31)."""

import sqlite3
import pytest

import database
from migrations import run_migrations


LEGACY_SPRINT1_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE "User" (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('waiter', 'head_chef', 'line_cook')),
    station_id TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE Station (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT
);

CREATE TABLE MenuItem (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    default_station_id TEXT NOT NULL,
    price INTEGER DEFAULT 0,
    is_sold_out INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (default_station_id) REFERENCES Station(id)
);

CREATE TABLE "Order" (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_code TEXT UNIQUE,
    table_no TEXT NOT NULL,
    waiter_id INTEGER,
    status TEXT NOT NULL DEFAULT 'awaiting_confirm',
    confirmed_snapshot TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE OrderItem (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    menu_item_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    station_id TEXT,
    status TEXT NOT NULL DEFAULT 'awaiting_confirm',
    started_at DATETIME,
    ready_at DATETIME,
    completed_at DATETIME,
    overdue_alerted INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO Station (id, name, description) VALUES ('ST01', 'Trạm Nướng', 'Nướng');
INSERT INTO "User" (username, password_hash, full_name, role) VALUES ('waiter_01', 'hash', 'Tuấn', 'waiter');
INSERT INTO MenuItem (name, default_station_id, price) VALUES ('Chân gà nướng', 'ST01', 75000);
INSERT INTO "Order" (order_code, table_no, waiter_id, status) VALUES ('ORD-001', 'Bàn 01', 1, 'confirmed');
INSERT INTO OrderItem (order_id, menu_item_id, quantity, station_id, status) VALUES (1, 1, 2, 'ST01', 'pending');
"""


def test_migration_preserves_legacy_sprint1_data_and_is_idempotent(tmp_path):
    """PB-31: Nâng cấp CSDL cũ thêm bảng Kho/BOM không làm mất dữ liệu cũ và chạy lặp an toàn."""
    db_file = tmp_path / "legacy_sprint1.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    conn.executescript(LEGACY_SPRINT1_SQL)
    conn.commit()

    first = run_migrations(conn)
    assert set(first["created_tables"]) == {
        "BomLine",
        "Ingredient",
        "OrderUpdateRequest",
        "StockMovement",
        "Stocktake",
        "StocktakeLine",
    }

    # Dữ liệu cũ vẫn nguyên vẹn 100%
    old_order = conn.execute('SELECT order_code, table_no, status FROM "Order" WHERE id = 1;').fetchone()
    assert tuple(old_order) == ("ORD-001", "Bàn 01", "confirmed")
    assert conn.execute("SELECT quantity FROM OrderItem WHERE id = 1;").fetchone()[0] == 2

    # Chạy lần 2 phải idempotent
    second = run_migrations(conn)
    assert second["created_tables"] == []
    assert second["applied"] is False

    # Ràng buộc khóa ngoại & UNIQUE trên BomLine và CHECK trên StockMovement.type
    conn.execute("INSERT INTO Ingredient (name, unit, stock_qty, min_threshold) VALUES ('Chân gà', 'Kg', 10, 2);")
    conn.execute("INSERT INTO BomLine (menu_item_id, ingredient_id, qty_per_serving) VALUES (1, 1, 0.5);")

    # Trùng cặp (menu_item_id, ingredient_id) -> lỗi IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO BomLine (menu_item_id, ingredient_id, qty_per_serving) VALUES (1, 1, 0.8);")

    # Sai loại StockMovement.type -> lỗi IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO StockMovement (ingredient_id, type, qty_delta) VALUES (1, 'invalid_type', 1.0);")

    # Sai FK menu_item_id -> lỗi IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO BomLine (menu_item_id, ingredient_id, qty_per_serving) VALUES (999, 1, 1.0);")

    # Cho phép 4 loại chuẩn: import, consume, adjust, stocktake
    for mv_type in ("import", "consume", "adjust", "stocktake"):
        conn.execute(
            "INSERT INTO StockMovement (ingredient_id, type, qty_delta) VALUES (1, ?, 1.0);",
            (mv_type,),
        )
    conn.commit()
    conn.close()


def test_database_init_db_runs_migrations_on_existing_file(tmp_path, monkeypatch):
    """database.init_db() tự chạy migration khi mở lại tệp kitchen.db cũ."""
    legacy_db = tmp_path / "kitchen.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(LEGACY_SPRINT1_SQL)
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", legacy_db)
    database.init_db()

    check = sqlite3.connect(str(legacy_db))
    tables = {
        r[0]
        for r in check.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
    }
    assert {"Ingredient", "BomLine", "StockMovement", "Stocktake", "StocktakeLine", "OrderUpdateRequest"}.issubset(tables)
    assert check.execute('SELECT COUNT(*) FROM "Order";').fetchone()[0] == 1
    check.close()

