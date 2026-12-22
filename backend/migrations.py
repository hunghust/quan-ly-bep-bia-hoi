"""Script migration nâng cấp CSDL SQLite cho Sprint 2 không làm mất dữ liệu cũ (PB-31).

Đáp ứng:
- Tạo/bảo đảm đầy đủ 5 bảng phân hệ Kho & Định mức BOM theo ERD (Phần VI, mục 4):
  `Ingredient`, `BomLine`, `StockMovement`, `Stocktake`, `StocktakeLine`,
  cùng các `VIEW` chữ thường và chỉ mục tra cứu.
- Tạo bảng `OrderUpdateRequest` phục vụ luồng chỉnh sửa order sau xác nhận (3.2 / 4.3).
- Thiết kế hoàn toàn idempotent (`CREATE ... IF NOT EXISTS`), giữ nguyên 100% dữ liệu đơn hàng,
  tài khoản, thực đơn, thông báo đã có khi chạy trên tệp `kitchen.db` từ Sprint 1.
- Có thể gọi tự động qua `database.init_db()` hoặc chạy độc lập bằng `python migrations.py`.
"""

import sqlite3
from typing import Any, Dict, List, Set


MIGRATION_TABLES_SQL: List[str] = [
    """
    CREATE TABLE IF NOT EXISTS Ingredient (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        unit TEXT NOT NULL,
        stock_qty REAL NOT NULL DEFAULT 0,
        min_threshold REAL NOT NULL DEFAULT 0,
        low_alerted INTEGER NOT NULL DEFAULT 0 CHECK(low_alerted IN (0, 1))
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS BomLine (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        menu_item_id INTEGER NOT NULL,
        ingredient_id INTEGER NOT NULL,
        qty_per_serving REAL NOT NULL CHECK(qty_per_serving > 0),
        updated_at DATETIME,
        UNIQUE(menu_item_id, ingredient_id),
        FOREIGN KEY (menu_item_id) REFERENCES MenuItem(id) ON DELETE CASCADE,
        FOREIGN KEY (ingredient_id) REFERENCES Ingredient(id) ON DELETE CASCADE
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS StockMovement (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ingredient_id INTEGER NOT NULL,
        type TEXT NOT NULL CHECK(type IN ('import', 'consume', 'adjust', 'stocktake')),
        qty_delta REAL NOT NULL,
        order_item_id INTEGER,
        by_user_id INTEGER,
        note TEXT,
        at DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (ingredient_id) REFERENCES Ingredient(id),
        FOREIGN KEY (order_item_id) REFERENCES OrderItem(id),
        FOREIGN KEY (by_user_id) REFERENCES "User"(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS Stocktake (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date DATETIME DEFAULT CURRENT_TIMESTAMP,
        by_user_id INTEGER,
        synced INTEGER NOT NULL DEFAULT 0 CHECK(synced IN (0, 1)),
        FOREIGN KEY (by_user_id) REFERENCES "User"(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS StocktakeLine (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        stocktake_id INTEGER NOT NULL,
        ingredient_id INTEGER NOT NULL,
        system_qty REAL NOT NULL,
        counted_qty REAL NOT NULL,
        UNIQUE(stocktake_id, ingredient_id),
        FOREIGN KEY (stocktake_id) REFERENCES Stocktake(id) ON DELETE CASCADE,
        FOREIGN KEY (ingredient_id) REFERENCES Ingredient(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS OrderUpdateRequest (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        waiter_id INTEGER,
        proposed_items_json TEXT NOT NULL,
        diff_json TEXT,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'applied')),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        applied_at DATETIME,
        FOREIGN KEY (order_id) REFERENCES "Order"(id) ON DELETE CASCADE,
        FOREIGN KEY (waiter_id) REFERENCES "User"(id)
    );
    """,
]

MIGRATION_VIEWS_AND_INDEXES_SQL: List[str] = [
    "CREATE VIEW IF NOT EXISTS ingredients AS SELECT * FROM Ingredient;",
    "CREATE VIEW IF NOT EXISTS bom_lines AS SELECT * FROM BomLine;",
    "CREATE VIEW IF NOT EXISTS stock_movements AS SELECT * FROM StockMovement;",
    "CREATE VIEW IF NOT EXISTS stocktakes AS SELECT * FROM Stocktake;",
    """
    CREATE VIEW IF NOT EXISTS stocktake_lines AS
        SELECT id, stocktake_id, ingredient_id, system_qty, counted_qty,
               (counted_qty - system_qty) AS diff
        FROM StocktakeLine;
    """,
    "CREATE INDEX IF NOT EXISTS idx_bom_menu_item ON BomLine(menu_item_id);",
    "CREATE INDEX IF NOT EXISTS idx_stock_movement_ingredient_at ON StockMovement(ingredient_id, at);",
    "CREATE INDEX IF NOT EXISTS idx_order_update_order_status ON OrderUpdateRequest(order_id, status);",
]


def _list_user_tables(conn: sqlite3.Connection) -> Set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    ).fetchall()
    return {row[0] for row in rows}


def _table_columns(conn: sqlite3.Connection, table_name: str) -> Set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table_name}");').fetchall()
    return {row[1] for row in rows}


def run_migrations(conn: sqlite3.Connection, *, commit: bool = True) -> Dict[str, Any]:
    """Thực thi idempotent toàn bộ schema migration Sprint 2 trên kết nối SQLite hiện có."""
    conn.execute("PRAGMA foreign_keys = ON;")
    before_tables = _list_user_tables(conn)

    for stmt in MIGRATION_TABLES_SQL:
        conn.execute(stmt)

    # PB-33: Bổ sung cột updated_at cho BomLine trên các CSDL đã tạo trước đó
    added_columns: List[str] = []
    if "updated_at" not in _table_columns(conn, "BomLine"):
        conn.execute("ALTER TABLE BomLine ADD COLUMN updated_at DATETIME;")
        conn.execute("DROP VIEW IF EXISTS bom_lines;")
        added_columns.append("BomLine.updated_at")

    for stmt in MIGRATION_VIEWS_AND_INDEXES_SQL:
        conn.execute(stmt)

    if commit:
        conn.commit()

    after_tables = _list_user_tables(conn)
    created_tables = sorted(after_tables - before_tables)
    return {
        "created_tables": created_tables,
        "added_columns": added_columns,
        "existing_tables": sorted(before_tables),
        "total_tables": len(after_tables),
        "applied": bool(created_tables or added_columns),
    }


if __name__ == "__main__":
    from database import get_connection

    connection = get_connection()
    try:
        summary = run_migrations(connection)
        print("[Migration] Done:", summary)
    finally:
        connection.close()

