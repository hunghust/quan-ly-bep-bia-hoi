"""Unit tests & ASGI HTTP tests cho Kiểm kê & Đồng bộ hàng tồn (PB-44, PB-45).

Bao phủ:
- PB-44 (`runStocktake`): Lưu phiên kiểm kê cuối ngày, tính đúng `diff = counted_qty - system_qty`
  từ view `stocktake_lines` (hao hụt âm, dư dương, khớp 0); chặn trùng nguyên liệu, rỗng, số âm.
- PB-45 (`syncStocktake`): Đồng bộ tồn bằng `counted_qty`, ghi `StockMovement(type='stocktake')`
  (R08), reset `low_alerted = 0` khi lên lại `>= min_threshold` (R06).
- Chặn đồng bộ lại phiên đã đồng bộ (`409 Conflict`), không ghi trùng `StockMovement`.
- Phân quyền `401`/`403`/`404` (R10, NFR-02) và rollback `commit=False` (NFR-03).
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
    clear_revoked_tokens()
    db_file = tmp_path / "test_stocktake.db"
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


def test_stocktake_run_sync_and_prevent_resync_pb44_pb45_r06_r08(db_conn):
    """PB-44 & PB-45: Tạo phiên kiểm kê, tính chênh lệch, đồng bộ 1 lần, ghi stocktake & reset R06."""
    chef_token = _login_token(db_conn, "bep_truong")

    # Giả lập nguyên liệu ID=2 (Thịt bò, min=3) đang dưới ngưỡng và low_alerted=1
    db_conn.execute("UPDATE Ingredient SET stock_qty = 2.0, low_alerted = 1 WHERE id = 2;")
    db_conn.commit()

    # Validate đầu vào: rỗng, trùng ID, âm, ID không tồn tại
    assert _asgi_request(db_conn, "POST", "/api/stocktakes", token=chef_token, json_body={"lines": []})["status_code"] == 422
    assert (
        _asgi_request(
            db_conn,
            "POST",
            "/api/stocktakes",
            token=chef_token,
            json_body={
                "lines": [
                    {"ingredient_id": 2, "counted_qty": 4},
                    {"ingredient_id": 2, "counted_qty": 5},
                ]
            },
        )["status_code"]
        == 400
    )
    assert (
        _asgi_request(
            db_conn,
            "POST",
            "/api/stocktakes",
            token=chef_token,
            json_body={"lines": [{"ingredient_id": 2, "counted_qty": -1}]},
        )["status_code"]
        == 422
    )
    assert (
        _asgi_request(
            db_conn,
            "POST",
            "/api/stocktakes",
            token=chef_token,
            json_body={"lines": [{"ingredient_id": 99999, "counted_qty": 1}]},
        )["status_code"]
        == 400
    )

    # Tạo phiên kiểm kê: ID=1 (bia 250 -> 248, -2), ID=2 (bò 2 -> 4.5, +2.5), ID=3 (đậu 80 -> 80, 0)
    create_resp = _asgi_request(
        db_conn,
        "POST",
        "/api/stocktakes",
        token=chef_token,
        json_body={
            "lines": [
                {"ingredient_id": 1, "counted_qty": 248},
                {"ingredient_id": 2, "counted_qty": 4.5},
                {"ingredient_id": 3, "counted_qty": 80},
            ]
        },
    )
    assert create_resp["status_code"] == 201
    st = create_resp["json"]
    st_id = st["id"]
    assert st["synced"] is False
    assert st["line_count"] == 3
    assert st["discrepancy_count"] == 2

    by_ing = {ln["ingredient_id"]: ln for ln in st["lines"]}
    assert by_ing[1]["diff"] == -2.0
    assert by_ing[2]["diff"] == 2.5
    assert by_ing[3]["diff"] == 0.0

    # Chưa đồng bộ thì tồn kho vẫn giữ nguyên
    assert InventoryService.get_ingredient(db_conn, 1)["stock_qty"] == 250.0
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 2.0

    # Danh sách phiên kiểm kê
    list_resp = _asgi_request(db_conn, "GET", "/api/stocktakes", token=chef_token)
    assert list_resp["status_code"] == 200
    assert len(list_resp["json"]) == 1
    assert list_resp["json"][0]["discrepancy_count"] == 2

    # Đồng bộ phiên kiểm kê (PB-45)
    sync_resp = _asgi_request(db_conn, "PUT", f"/api/stocktakes/{st_id}/sync", token=chef_token)
    assert sync_resp["status_code"] == 200
    synced = sync_resp["json"]
    assert synced["synced"] is True
    assert synced["updated_count"] == 3
    assert synced["synced_movements_count"] == 2  # ID=1 (-2) và ID=2 (+2.5); ID=3 khớp 0
    assert synced["low_alert_reset_ids"] == [2]

    # Tồn kho cập nhật đúng & low_alerted của bò đã reset về 0 (R06)
    assert InventoryService.get_ingredient(db_conn, 1)["stock_qty"] == 248.0
    ing2 = InventoryService.get_ingredient(db_conn, 2)
    assert ing2["stock_qty"] == 4.5
    assert ing2["low_alerted"] is False
    assert InventoryService.get_ingredient(db_conn, 3)["stock_qty"] == 80.0

    # R08: StockMovement loại 'stocktake'
    mv1 = InventoryService.list_ingredient_movements(db_conn, 1)
    mv2 = InventoryService.list_ingredient_movements(db_conn, 2)
    assert len(mv1) == 1 and mv1[0]["type"] == "stocktake" and mv1[0]["qty_delta"] == -2.0
    assert len(mv2) == 1 and mv2[0]["type"] == "stocktake" and mv2[0]["qty_delta"] == 2.5

    # Chặn đồng bộ lại (409 Conflict) và không tạo thêm StockMovement
    mv_count_before = db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0]
    resync = _asgi_request(db_conn, "PUT", f"/api/stocktakes/{st_id}/sync", token=chef_token)
    assert resync["status_code"] == 409
    assert db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0] == mv_count_before


def test_stocktake_rbac_and_commit_false_rollback(db_conn):
    """R10 / NFR-02 / NFR-03: Chỉ Bếp trưởng truy cập; commit=False rollback sạch."""
    waiter_token = _login_token(db_conn, "waiter_01")
    cook_token = _login_token(db_conn, "bep_nuong")
    chef_token = _login_token(db_conn, "bep_truong")

    assert _asgi_request(db_conn, "GET", "/api/stocktakes")["status_code"] == 401
    assert _asgi_request(db_conn, "GET", "/api/stocktakes", token=waiter_token)["status_code"] == 403
    assert _asgi_request(db_conn, "POST", "/api/stocktakes", token=cook_token, json_body={"lines": [{"ingredient_id": 1, "counted_qty": 1}]})["status_code"] == 403
    assert _asgi_request(db_conn, "GET", "/api/stocktakes/9999", token=chef_token)["status_code"] == 404
    assert _asgi_request(db_conn, "PUT", "/api/stocktakes/9999/sync", token=chef_token)["status_code"] == 404

    # Alias camelCase & rollback commit=False
    st = InventoryService.runStocktake(db_conn, [{"ingredient_id": 1, "counted_qty": 240}], commit=False)
    db_conn.rollback()
    assert InventoryService.list_stocktakes(db_conn) == []

    st_saved = InventoryService.runStocktake(db_conn, [{"ingredient_id": 1, "counted_qty": 240}], commit=True)
    InventoryService.syncStocktake(db_conn, st_saved["id"], commit=False)
    db_conn.rollback()
    assert InventoryService.get_stocktake(db_conn, st_saved["id"])["synced"] is False
    assert InventoryService.get_ingredient(db_conn, 1)["stock_qty"] == 250.0
    assert InventoryService.list_ingredient_movements(db_conn, 1) == []

