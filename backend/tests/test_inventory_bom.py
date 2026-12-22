"""Unit tests & ASGI HTTP API tests cho Quản lý nguyên liệu & Công thức BOM (PB-32, PB-33).

Bao phủ:
- Migration idempotent bổ sung cột `BomLine.updated_at` trên CSDL cũ không có cột này.
- PB-32: Thêm/sửa/xoá nguyên liệu, trùng tên (409), ghi nhận `StockMovement('import')` khi có tồn đầu > 0,
  chặn xoá nguyên liệu đang dùng trong BOM hoặc đã có lịch sử biến động kho (409 Conflict).
- PB-33: Tổng quan BOM, đọc/lưu công thức BOM, lưu thời gian `updated_at`, chặn trùng nguyên liệu
  (`duplicate_ingredient_ids`), chặn định lượng <= 0 hoặc nguyên liệu không tồn tại.
- R10 & NFR-02: Chỉ Bếp trưởng (`head_chef`) được truy cập và thay đổi (`401`/`403`/`404`).
- NFR-03: Hỗ trợ `commit=False` rollback sạch.
"""

import asyncio
import json
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from inventory_service import InventoryService
from main import app
from migrations import run_migrations


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi test từ init_db.sql + migrations Sprint 2."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_inventory_bom.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    run_migrations(conn)
    yield conn
    conn.close()
    clear_revoked_tokens()


def _login_token(conn: sqlite3.Connection, username: str) -> str:
    return AuthController.login(conn, username, "123456")["access_token"]


def _asgi_request(
    conn: sqlite3.Connection,
    method: str,
    url: str,
    *,
    token: Optional[str] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    split = urlsplit(url)
    body_bytes = (
        json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        if json_body is not None
        else b""
    )
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("ascii")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": split.path,
        "raw_path": split.path.encode("ascii"),
        "query_string": split.query.encode("ascii"),
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    async def _call():
        received = False
        response_status = 500
        response_chunks = []

        async def receive():
            nonlocal received
            if received:
                return {"type": "http.disconnect"}
            received = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}

        async def send(message):
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
            elif message["type"] == "http.response.body":
                response_chunks.append(message.get("body", b""))

        app.dependency_overrides[get_db] = lambda: conn
        try:
            await app(scope, receive, send)
        finally:
            app.dependency_overrides.pop(get_db, None)

        raw_body = b"".join(response_chunks).decode("utf-8")
        return {
            "status_code": response_status,
            "json": json.loads(raw_body) if raw_body else None,
        }

    return asyncio.run(_call())


def test_migration_adds_bomline_updated_at_idempotently(tmp_path):
    """PB-33: Bổ sung cột `updated_at` vào BomLine cũ mà không mất dòng BOM đã lưu."""
    db_file = tmp_path / "old_bom.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE Station (id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, description TEXT);
        CREATE TABLE MenuItem (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, default_station_id TEXT NOT NULL, price INTEGER DEFAULT 0, is_sold_out INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE Ingredient (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, unit TEXT NOT NULL, stock_qty REAL NOT NULL DEFAULT 0, min_threshold REAL NOT NULL DEFAULT 0, low_alerted INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE BomLine (id INTEGER PRIMARY KEY AUTOINCREMENT, menu_item_id INTEGER NOT NULL, ingredient_id INTEGER NOT NULL, qty_per_serving REAL NOT NULL, UNIQUE(menu_item_id, ingredient_id));
        CREATE VIEW bom_lines AS SELECT * FROM BomLine;
        INSERT INTO Station VALUES ('ST01', 'Nướng', '');
        INSERT INTO MenuItem (name, default_station_id) VALUES ('Dải lợn nướng', 'ST01');
        INSERT INTO Ingredient (name, unit, stock_qty, min_threshold) VALUES ('Dải lợn tươi', 'Kg', 5, 1);
        INSERT INTO BomLine (menu_item_id, ingredient_id, qty_per_serving) VALUES (1, 1, 0.3);
        """
    )
    conn.commit()

    first = run_migrations(conn)
    assert "BomLine.updated_at" in first["added_columns"]
    assert first["applied"] is True
    assert conn.execute("SELECT qty_per_serving FROM bom_lines WHERE id = 1;").fetchone()[0] == 0.3

    second = run_migrations(conn)
    assert second["added_columns"] == []
    assert second["applied"] is False
    conn.close()


def test_ingredients_crud_duplicate_initial_stock_and_delete_guards_pb32(db_conn):
    """PB-32: CRUD nguyên liệu, ghi StockMovement tồn đầu và chặn xoá khi gắn BOM / lịch sử kho."""
    chef_token = _login_token(db_conn, "bep_truong")

    # Danh sách mẫu 8 nguyên liệu
    init_list = _asgi_request(db_conn, "GET", "/api/ingredients", token=chef_token)
    assert init_list["status_code"] == 200
    assert len(init_list["json"]) == 8
    beer_keg = next(it for it in init_list["json"] if it["id"] == 1)
    assert beer_keg["bom_dish_count"] == 2
    assert beer_keg["can_delete"] is False

    # Trùng tên không phân biệt hoa thường -> 409
    dup_resp = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients",
        token=chef_token,
        json_body={"name": "  bia hơi hà nội keg 50l ", "unit": "Lít", "min_threshold": 10, "stock_qty": 0},
    )
    assert dup_resp["status_code"] == 409

    # Thêm mới có tồn ban đầu > 0 -> ghi nhận StockMovement loại 'import' (R08)
    create_with_stock = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients",
        token=chef_token,
        json_body={"name": "Dải lợn tươi", "unit": "Kg", "min_threshold": 2.0, "stock_qty": 10.5},
    )
    assert create_with_stock["status_code"] == 201
    ing_with_stock_id = create_with_stock["json"]["id"]
    assert create_with_stock["json"]["movement_count"] == 1
    assert create_with_stock["json"]["can_delete"] is False
    mv = db_conn.execute(
        "SELECT type, qty_delta, note FROM StockMovement WHERE ingredient_id = ?;",
        (ing_with_stock_id,),
    ).fetchone()
    assert tuple(mv) == ("import", 10.5, "Tồn kho ban đầu")

    # Sửa thông tin danh mục & ngưỡng tồn tối thiểu
    upd_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/ingredients/{ing_with_stock_id}",
        token=chef_token,
        json_body={"name": "Dải lợn tươi sạch", "unit": "Kg", "min_threshold": 12.0},
    )
    assert upd_resp["status_code"] == 200
    assert upd_resp["json"]["name"] == "Dải lợn tươi sạch"
    assert upd_resp["json"]["is_low_stock"] is True
    assert upd_resp["json"]["stock_qty"] == 10.5

    # Chặn xoá nguyên liệu đang nằm trong BOM (ID=1) -> 409
    del_bom_resp = _asgi_request(db_conn, "DELETE", "/api/ingredients/1", token=chef_token)
    assert del_bom_resp["status_code"] == 409
    assert "BOM" in del_bom_resp["json"]["detail"]

    # Chặn xoá nguyên liệu đã có lịch sử StockMovement -> 409
    del_mv_resp = _asgi_request(db_conn, "DELETE", f"/api/ingredients/{ing_with_stock_id}", token=chef_token)
    assert del_mv_resp["status_code"] == 409

    # Nguyên liệu tạo với tồn ban đầu = 0 và chưa gắn BOM -> xoá được (200)
    create_empty = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients",
        token=chef_token,
        json_body={"name": "Rau mùi tàu", "unit": "Bó", "min_threshold": 5, "stock_qty": 0},
    )
    assert create_empty["status_code"] == 201
    empty_id = create_empty["json"]["id"]
    assert create_empty["json"]["can_delete"] is True

    del_ok = _asgi_request(db_conn, "DELETE", f"/api/ingredients/{empty_id}", token=chef_token)
    assert del_ok["status_code"] == 200
    assert del_ok["json"]["deleted"] is True


def test_bom_overview_save_duplicate_warning_and_updated_at_pb33(db_conn):
    """PB-33: Tổng quan BOM, lưu/cập nhật công thức, thời gian updated_at và cảnh báo trùng nguyên liệu."""
    chef_token = _login_token(db_conn, "bep_truong")

    overview = _asgi_request(db_conn, "GET", "/api/bom", token=chef_token)
    assert overview["status_code"] == 200
    dish8 = next(d for d in overview["json"] if d["menu_item_id"] == 8)
    assert dish8["has_bom"] is False

    # Thêm trùng nguyên liệu (ingredient_id=4 xuất hiện 2 lần) -> 400 + duplicate_ingredient_ids
    dup_resp = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/8",
        token=chef_token,
        json_body={
            "lines": [
                {"ingredient_id": 4, "qty_per_serving": 0.3},
                {"ingredient_id": 4, "qty_per_serving": 0.2},
            ]
        },
    )
    assert dup_resp["status_code"] == 400
    assert dup_resp["json"]["duplicate_ingredient_ids"] == [4]
    assert "Chân gà tươi sống" in dup_resp["json"]["duplicate_names"]

    # Định lượng <= 0 -> 422 (Pydantic gt=0)
    bad_qty = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/8",
        token=chef_token,
        json_body={"lines": [{"ingredient_id": 4, "qty_per_serving": 0}]},
    )
    assert bad_qty["status_code"] == 422

    # Nguyên liệu không tồn tại -> 400
    missing_ing = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/8",
        token=chef_token,
        json_body={"lines": [{"ingredient_id": 99999, "qty_per_serving": 0.5}]},
    )
    assert missing_ing["status_code"] == 400

    # Lưu BOM hợp lệ -> trả danh sách dòng + updated_at
    save_resp = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/8",
        token=chef_token,
        json_body={
            "lines": [
                {"ingredient_id": 4, "qty_per_serving": 0.4},
                {"ingredient_id": 6, "qty_per_serving": 0.1},
            ]
        },
    )
    assert save_resp["status_code"] == 200
    assert save_resp["json"]["ingredient_count"] == 2
    assert save_resp["json"]["updated_at"] is not None
    assert all(line["updated_at"] is not None for line in save_resp["json"]["lines"])

    # Tổng quan cập nhật ngay
    overview_after = _asgi_request(db_conn, "GET", "/api/bom", token=chef_token)["json"]
    dish8_after = next(d for d in overview_after if d["menu_item_id"] == 8)
    assert dish8_after["has_bom"] is True
    assert dish8_after["ingredient_count"] == 2
    assert dish8_after["updated_at"] is not None

    # Kiểm tra GET /api/bom/8 khớp
    detail = _asgi_request(db_conn, "GET", "/api/bom/8", token=chef_token)
    assert detail["status_code"] == 200
    assert {ln["ingredient_id"] for ln in detail["json"]["lines"]} == {4, 6}


def test_inventory_bom_rbac_and_commit_false_rollback(db_conn):
    """R10/NFR-02/NFR-03: Chỉ Bếp trưởng được truy cập & commit=False rollback sạch."""
    waiter_token = _login_token(db_conn, "waiter_01")
    cook_token = _login_token(db_conn, "bep_nuong")
    chef_token = _login_token(db_conn, "bep_truong")

    for url in ("/api/ingredients", "/api/bom", "/api/bom/1"):
        assert _asgi_request(db_conn, "GET", url)["status_code"] == 401
        assert _asgi_request(db_conn, "GET", url, token=waiter_token)["status_code"] == 403
        assert _asgi_request(db_conn, "GET", url, token=cook_token)["status_code"] == 403

    assert _asgi_request(db_conn, "GET", "/api/ingredients/9999", token=chef_token)["status_code"] == 404
    assert _asgi_request(db_conn, "GET", "/api/bom/9999", token=chef_token)["status_code"] == 404

    # Rollback create_ingredient + StockMovement
    mv_before = db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0]
    InventoryService.create_ingredient(
        db_conn,
        name="Hành lá test rollback",
        unit="Kg",
        min_threshold=1,
        stock_qty=3,
        commit=False,
    )
    db_conn.rollback()
    assert db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0] == mv_before
    assert db_conn.execute("SELECT id FROM Ingredient WHERE name = 'Hành lá test rollback';").fetchone() is None

    # Rollback save_dish_bom
    InventoryService.save_dish_bom(
        db_conn,
        8,
        [{"ingredient_id": 4, "qty_per_serving": 0.5}],
        commit=False,
    )
    db_conn.rollback()
    assert db_conn.execute("SELECT COUNT(*) FROM BomLine WHERE menu_item_id = 8;").fetchone()[0] == 0

