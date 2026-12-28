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


def test_receive_stock_adjust_stock_and_movements_pb39_pb40_r06_r08(db_conn):
    """PB-39 & PB-40: Nhập kho, điều chỉnh tồn, lịch sử StockMovement (R08), reset low_alerted (R06) & RBAC."""
    chef_token = _login_token(db_conn, "bep_truong")
    waiter_token = _login_token(db_conn, "waiter_01")
    cook_token = _login_token(db_conn, "bep_nuong")

    # Đưa nguyên liệu ID=2 (Thịt bò bắp tươi, min_threshold=3.0) về tồn thấp và low_alerted=1
    db_conn.execute("UPDATE Ingredient SET stock_qty = 1.5, low_alerted = 1 WHERE id = 2;")
    db_conn.commit()

    # Phân quyền 401 / 403 / 404
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/receive", json_body={"qty": 1})["status_code"] == 401
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/receive", token=waiter_token, json_body={"qty": 1})["status_code"] == 403
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/adjust", token=cook_token, json_body={"new_stock_qty": 5, "reason": "Test"})["status_code"] == 403
    assert _asgi_request(db_conn, "GET", "/api/ingredients/2/movements", token=waiter_token)["status_code"] == 403
    assert _asgi_request(db_conn, "POST", "/api/ingredients/9999/receive", token=chef_token, json_body={"qty": 1})["status_code"] == 404
    assert _asgi_request(db_conn, "POST", "/api/ingredients/9999/adjust", token=chef_token, json_body={"new_stock_qty": 5, "reason": "Test"})["status_code"] == 404
    assert _asgi_request(db_conn, "GET", "/api/ingredients/9999/movements", token=chef_token)["status_code"] == 404

    # Validate đầu vào
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/receive", token=chef_token, json_body={"qty": 0})["status_code"] == 422
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/adjust", token=chef_token, json_body={"new_stock_qty": 1.5, "reason": "Không đổi"})["status_code"] == 400
    assert _asgi_request(db_conn, "POST", "/api/ingredients/2/adjust", token=chef_token, json_body={"new_stock_qty": 5.0, "reason": "   "})["status_code"] == 400

    # PB-39: Nhập thêm 1.0 -> 2.5 (< 3.0) => vẫn giữ low_alerted = 1
    r_small = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients/2/receive",
        token=chef_token,
        json_body={"qty": 1.0, "note": "Giao tạm đợt 1"},
    )
    assert r_small["status_code"] == 200
    assert r_small["json"]["new_stock_qty"] == 2.5
    assert r_small["json"]["ingredient"]["low_alerted"] is True
    assert r_small["json"]["low_alert_reset"] is False
    assert r_small["json"]["movement"]["type"] == "import"
    assert r_small["json"]["movement"]["qty_delta"] == 1.0
    assert r_small["json"]["movement"]["by_user_name"] == "Nguyễn Văn Hùng (Bếp Trưởng)"

    # Nhập thêm 2.5 -> 5.0 (>= 3.0) => reset low_alerted = 0 (R06)
    r_ok = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients/2/receive",
        token=chef_token,
        json_body={"qty": 2.5, "note": "Phiếu nhập #102"},
    )
    assert r_ok["status_code"] == 200
    assert r_ok["json"]["new_stock_qty"] == 5.0
    assert r_ok["json"]["ingredient"]["low_alerted"] is False
    assert r_ok["json"]["low_alert_reset"] is True

    # PB-40: Điều chỉnh giảm do hỏng -> 1.2 (qty_delta = -3.8), ghi type='adjust' & bắt buộc lý do
    adj_down = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients/2/adjust",
        token=chef_token,
        json_body={"new_stock_qty": 1.2, "reason": "Hỏng do bảo quản lạnh"},
    )
    assert adj_down["status_code"] == 200
    assert adj_down["json"]["movement"]["type"] == "adjust"
    assert adj_down["json"]["movement"]["qty_delta"] == -3.8
    assert adj_down["json"]["movement"]["note"] == "Hỏng do bảo quản lạnh"
    assert adj_down["json"]["ingredient"]["is_low_stock"] is True

    # Điều chỉnh tăng lên lại >= ngưỡng (từ low_alerted=1) -> reset low_alerted=0 (R06)
    db_conn.execute("UPDATE Ingredient SET low_alerted = 1 WHERE id = 2;")
    db_conn.commit()
    adj_up = _asgi_request(
        db_conn,
        "POST",
        "/api/ingredients/2/adjust",
        token=chef_token,
        json_body={"new_stock_qty": 4.0, "reason": "Đính chính nhập sai số liệu"},
    )
    assert adj_up["status_code"] == 200
    assert adj_up["json"]["movement"]["qty_delta"] == 2.8
    assert adj_up["json"]["low_alert_reset"] is True
    assert adj_up["json"]["ingredient"]["low_alerted"] is False

    # Kiểm tra lịch sử biến động kho trả mới nhất trước
    mv_list = _asgi_request(db_conn, "GET", "/api/ingredients/2/movements", token=chef_token)
    assert mv_list["status_code"] == 200
    types = [m["type"] for m in mv_list["json"]]
    assert types == ["adjust", "adjust", "import", "import"]

    # Alias camelCase & rollback commit=False (NFR-03)
    InventoryService.receiveStock(db_conn, 2, 10.0, note="Rollback test", commit=False)
    db_conn.rollback()
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 4.0
    InventoryService.adjustStock(db_conn, 2, 9.0, "Rollback adjust", commit=False)
    db_conn.rollback()
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 4.0


def test_bom_update_add_remove_preserves_old_movements_pb41(db_conn):
    """PB-41: Sửa/thêm/xoá dòng định lượng BOM cập nhật updated_at và không chạm lịch sử trừ kho cũ."""
    chef_token = _login_token(db_conn, "bep_truong")

    # Giả lập 1 dòng biến động consume cũ trước khi sửa BOM của món 7 (Chân gà nướng)
    db_conn.execute(
        "INSERT INTO StockMovement (ingredient_id, type, qty_delta, note) VALUES (4, 'consume', -1.0, 'Trừ cũ');"
    )
    db_conn.commit()
    old_mv = db_conn.execute("SELECT qty_delta, note FROM StockMovement WHERE note = 'Trừ cũ';").fetchone()

    # Lưu sửa BOM: thay đổi định lượng chân gà (4) 0.5 -> 0.65, thêm lạc củ (6) 0.05
    upd = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/7",
        token=chef_token,
        json_body={
            "lines": [
                {"ingredient_id": 4, "qty_per_serving": 0.65},
                {"ingredient_id": 6, "qty_per_serving": 0.05},
            ]
        },
    )
    assert upd["status_code"] == 200
    assert upd["json"]["ingredient_count"] == 2
    assert upd["json"]["updated_at"] is not None

    # Xoá dòng lạc củ (6) bằng cách lưu lại chỉ còn 1 dòng
    removed = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/7",
        token=chef_token,
        json_body={"lines": [{"ingredient_id": 4, "qty_per_serving": 0.65}]},
    )
    assert removed["status_code"] == 200
    assert removed["json"]["ingredient_count"] == 1
    assert removed["json"]["lines"][0]["qty_per_serving"] == 0.65

    # Xoá sạch công thức BOM (lines=[])
    cleared = _asgi_request(
        db_conn,
        "PUT",
        "/api/bom/7",
        token=chef_token,
        json_body={"lines": []},
    )
    assert cleared["status_code"] == 200
    assert cleared["json"]["has_bom"] is False
    assert cleared["json"]["ingredient_count"] == 0

    # Giao dịch tiêu hao cũ tuyệt đối giữ nguyên
    old_mv_after = db_conn.execute("SELECT qty_delta, note FROM StockMovement WHERE note = 'Trừ cũ';").fetchone()
    assert tuple(old_mv_after) == tuple(old_mv)

