"""Unit tests & ASGI HTTP tests cho tự động trừ kho theo BOM & cảnh báo tồn thấp (PB-42, PB-43).

Bao phủ:
- PB-42 (R05, R08): Khi món sang `ready`, tự động trừ `BOM × quantity` trong CÙNG giao dịch CSDL
  và ghi `StockMovement(type='consume', order_item_id=...)`.
- Món chưa có BOM: bếp vẫn chuyển `ready` bình thường, không trừ kho, ghi cảnh báo log.
- Tồn không đủ: cho phép âm (`< 0`), ghi cảnh báo log và `StockMovement`.
- PB-42 (R04): Món làm lại quay về `pending` rồi sang `ready` lần nữa bị trừ thêm 1 lần.
- PB-43 (R06, R11): Gửi thông báo `low_stock` tới `head_chef` đúng 1 lần khi dưới ngưỡng,
  không báo lặp cho tới khi nhập kho / điều chỉnh lên lại `>= min_threshold`.
- Lọc `GET /api/ingredients?low_stock_only=true` phục vụ danh sách sắp hết trên MH-B5.
- NFR-03: Rollback sạch khi `change_item_status(..., commit=False)`.
"""

import asyncio
import json
import logging
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from inventory_service import InventoryService, register_bom_deduction_listener
from kitchen_controller import KitchenController, clear_item_ready_listeners
from main import app
from migrations import run_migrations
from notification_service import NotificationService
from order_controller import OrderController
from order_item import OrderItem


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch kèm listener BOM PB-42 được đăng ký sẵn."""
    clear_revoked_tokens()
    clear_item_ready_listeners()
    register_bom_deduction_listener()
    db_file = tmp_path / "test_bom_deduction.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    run_migrations(conn)
    yield conn
    clear_item_ready_listeners()
    register_bom_deduction_listener()
    conn.close()
    clear_revoked_tokens()


def _login_token(conn: sqlite3.Connection, username: str) -> str:
    return AuthController.login(conn, username, "123456")["access_token"]


def _get_user_id(conn: sqlite3.Connection, username: str) -> int:
    return conn.execute('SELECT id FROM "User" WHERE username = ?;', (username,)).fetchone()["id"]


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


def _create_confirmed_order(conn: sqlite3.Connection, items):
    waiter_id = _get_user_id(conn, "waiter_01")
    chef_id = _get_user_id(conn, "bep_truong")
    order = OrderController.create_order(conn, "Bàn 05", items, waiter_id=waiter_id)
    return OrderController.confirm_order(conn, order["id"], by_user_id=chef_id)


def test_ready_deducts_bom_in_same_transaction_and_rework_deducts_again_r04_r05_r08(db_conn):
    """PB-42 / R04 / R05 / R08: Món ×2 sang ready trừ BOM ×2, ghi consume; làm lại trừ thêm lần nữa."""
    # Món 9 = Bò xào cần tỏi (ST02), BOM: ingredient 2 (Thịt bò bắp tươi, stock=15.0) = 0.25 Kg/suất
    confirmed = _create_confirmed_order(db_conn, [{"menu_item_id": 9, "quantity": 2, "note": "Ít mặn"}])
    item_id = confirmed["items"][0]["id"]
    cook_token = _login_token(db_conn, "bep_xao")
    chef_id = _get_user_id(db_conn, "bep_truong")

    assert _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=cook_token, json_body={"status": "cooking"})["status_code"] == 200
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 15.0  # Chưa trừ khi mới cooking

    # Chuyển ready lần 1 qua HTTP API -> trừ 0.25 * 2 = 0.5 Kg -> 14.5 Kg
    r1 = _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=cook_token, json_body={"status": "ready"})
    assert r1["status_code"] == 200
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 14.5

    mvs_1 = InventoryService.list_ingredient_movements(db_conn, 2)
    assert len(mvs_1) == 1
    assert mvs_1[0]["type"] == "consume"
    assert mvs_1[0]["qty_delta"] == -0.5
    assert mvs_1[0]["order_item_id"] == item_id

    # R04: Làm lại (reopen -> cooking -> ready) -> trừ thêm 0.5 Kg nữa -> 14.0 Kg
    OrderItem.get_by_id(db_conn, item_id).reopen_for_rework(db_conn, new_note="Xào chín kỹ", by_user_id=chef_id)
    assert _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=cook_token, json_body={"status": "cooking"})["status_code"] == 200
    assert _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=cook_token, json_body={"status": "ready"})["status_code"] == 200

    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 14.0
    mvs_2 = InventoryService.list_ingredient_movements(db_conn, 2)
    assert len(mvs_2) == 2
    assert all(m["type"] == "consume" and m["order_item_id"] == item_id for m in mvs_2)


def test_ready_without_bom_succeeds_and_logs_warning(db_conn, caplog):
    """PB-42 / R05: Món chưa khai báo BOM (món #8 Dải lợn nướng) không lỗi bếp, không trừ kho, có cảnh báo."""
    confirmed = _create_confirmed_order(db_conn, [{"menu_item_id": 8, "quantity": 1, "note": None}])
    item_id = confirmed["items"][0]["id"]
    cook_st01 = _get_user_id(db_conn, "bep_nuong")
    mv_before = db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0]

    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook_st01)
    with caplog.at_level(logging.WARNING):
        res = KitchenController.change_item_status(db_conn, item_id, "ready", by_user_id=cook_st01)

    assert res["status"] == "ready"
    assert db_conn.execute("SELECT COUNT(*) FROM StockMovement;").fetchone()[0] == mv_before
    assert any("chưa có công thức BOM" in rec.message for rec in caplog.records)


def test_negative_stock_allowed_and_low_stock_alert_dedup_r05_r06_pb43(db_conn, caplog):
    """PB-42 & PB-43 (R05, R06, R11): Cho phép tồn âm, báo low_stock 1 lần, reset sau khi nhập kho lên >= ngưỡng."""
    # Món 9 dùng 0.25 Kg thịt bò (ID=2, min_threshold=3.0). Đặt tồn = 3.2 Kg, low_alerted = 0.
    db_conn.execute("UPDATE Ingredient SET stock_qty = 3.2, low_alerted = 0 WHERE id = 2;")
    db_conn.commit()

    cook_st02 = _get_user_id(db_conn, "bep_xao")
    chef_token = _login_token(db_conn, "bep_truong")

    # Đơn 1: 1 suất -> 3.2 - 0.25 = 2.95 (< 3.0) => báo low_stock lần 1 & đặt low_alerted = 1
    o1 = _create_confirmed_order(db_conn, [{"menu_item_id": 9, "quantity": 1, "note": None}])
    id1 = o1["items"][0]["id"]
    KitchenController.change_item_status(db_conn, id1, "cooking", by_user_id=cook_st02)
    KitchenController.change_item_status(db_conn, id1, "ready", by_user_id=cook_st02)

    ing1 = InventoryService.get_ingredient(db_conn, 2)
    assert ing1["stock_qty"] == 2.95
    assert ing1["low_alerted"] is True
    assert ing1["is_low_stock"] is True
    alerts_1 = NotificationService.list_for(db_conn, role="head_chef", notif_type="low_stock")
    assert len(alerts_1) == 1
    assert "cần nhập thêm" in alerts_1[0].to_dict()["data"]["message"]

    # Endpoint lọc low_stock_only trả đúng nguyên liệu ID=2
    low_resp = _asgi_request(db_conn, "GET", "/api/ingredients?low_stock_only=true", token=chef_token)
    assert low_resp["status_code"] == 200
    assert [it["id"] for it in low_resp["json"]] == [2]

    # Đơn 2: 14 suất -> 2.95 - 3.5 = -0.55 (ÂM KHO, vẫn thành công R05) nhưng không spam lặp low_stock (R06)
    o2 = _create_confirmed_order(db_conn, [{"menu_item_id": 9, "quantity": 14, "note": None}])
    id2 = o2["items"][0]["id"]
    KitchenController.change_item_status(db_conn, id2, "cooking", by_user_id=cook_st02)
    with caplog.at_level(logging.WARNING):
        KitchenController.change_item_status(db_conn, id2, "ready", by_user_id=cook_st02)

    ing2 = InventoryService.get_ingredient(db_conn, 2)
    assert ing2["stock_qty"] == -0.55
    assert ing2["is_negative_stock"] is True
    assert any("tồn âm" in rec.message.lower() for rec in caplog.records)
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="low_stock")) == 1

    # Nhập kho +4.0 Kg -> 3.45 (>= 3.0) => reset low_alerted = 0 (R06)
    InventoryService.receive_stock(db_conn, 2, 4.0, note="Nhập bù tồn âm")
    assert InventoryService.get_ingredient(db_conn, 2)["low_alerted"] is False

    # Đơn 3: 2 suất -> 3.45 - 0.5 = 2.95 (< 3.0) => phát cảnh báo low_stock lần 2!
    o3 = _create_confirmed_order(db_conn, [{"menu_item_id": 9, "quantity": 2, "note": None}])
    id3 = o3["items"][0]["id"]
    KitchenController.change_item_status(db_conn, id3, "cooking", by_user_id=cook_st02)
    KitchenController.change_item_status(db_conn, id3, "ready", by_user_id=cook_st02)
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="low_stock")) == 2


def test_bom_deduction_rolls_back_with_kitchen_commit_false_nfr03(db_conn):
    """NFR-03: commit=False trên KitchenController rollback đồng thời trạng thái món, tồn kho, StockMovement và low_stock."""
    db_conn.execute("UPDATE Ingredient SET stock_qty = 3.1, low_alerted = 0 WHERE id = 2;")
    db_conn.commit()
    o = _create_confirmed_order(db_conn, [{"menu_item_id": 9, "quantity": 1, "note": None}])
    item_id = o["items"][0]["id"]
    cook_st02 = _get_user_id(db_conn, "bep_xao")

    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook_st02, commit=True)
    KitchenController.change_item_status(db_conn, item_id, "ready", by_user_id=cook_st02, commit=False)
    db_conn.rollback()

    assert OrderItem.get_by_id(db_conn, item_id).status == "cooking"
    ing = InventoryService.get_ingredient(db_conn, 2)
    assert ing["stock_qty"] == 3.1
    assert ing["low_alerted"] is False
    assert InventoryService.list_ingredient_movements(db_conn, 2) == []
    assert NotificationService.list_for(db_conn, role="head_chef", notif_type="low_stock") == []

