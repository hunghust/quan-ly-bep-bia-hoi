"""Kiểm thử end-to-end luồng chính theo 2 sơ đồ tuần tự (PB-46).

Kịch bản đầy đủ:
1. Waiter tạo order nhiều món thuộc 3 trạm khác nhau (ST01, ST02, ST03).
2. Bếp trưởng xác nhận order tổng -> tách món về đúng trạm & lưu `confirmed_snapshot`.
3. Đầu bếp từng trạm nhận món (`cooking`) và hoàn thành (`ready`).
4. Hệ thống tự động trừ kho theo BOM trong cùng giao dịch (`StockMovement` loại `consume`).
5. Waiter xem danh sách `ready` và bấm `Đã bưng` (`completed`).
6. Kiểm chứng đầy đủ `ItemStatusLog`, `Notification`, `StockMovement`, và `Order.confirmed_snapshot`.
"""

import asyncio
import json
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from inventory_service import InventoryService, register_bom_deduction_listener
from kitchen_controller import clear_item_ready_listeners
from main import app
from migrations import run_migrations
from notification_service import NotificationService
from order_item import OrderItem


@pytest.fixture
def db_conn(tmp_path):
    clear_revoked_tokens()
    clear_item_ready_listeners()
    register_bom_deduction_listener()
    db_file = tmp_path / "test_e2e_main_flow.db"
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


def test_e2e_main_order_to_bom_deduction_and_serve_pb46(db_conn):
    """PB-46: Chạy trọn kịch bản 3.1 -> 4.1 -> 5.1 -> 5.2 (6.5 trừ kho) -> 5.3."""
    waiter_token = _login_token(db_conn, "waiter_01")
    chef_token = _login_token(db_conn, "bep_truong")
    cook_st01 = _login_token(db_conn, "bep_nuong")
    cook_st02 = _login_token(db_conn, "bep_xao")
    cook_st03 = _login_token(db_conn, "bep_bia")

    # Tồn ban đầu: Bia keg(1)=250L, Bò(2)=15Kg, Chân gà(4)=12Kg
    assert InventoryService.get_ingredient(db_conn, 1)["stock_qty"] == 250.0
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 15.0
    assert InventoryService.get_ingredient(db_conn, 4)["stock_qty"] == 12.0

    # 1. Waiter tạo order 3 món cho 3 trạm khác nhau
    create_resp = _asgi_request(
        db_conn,
        "POST",
        "/api/orders",
        token=waiter_token,
        json_body={
            "table_no": "Bàn VIP 1",
            "items": [
                {"menu_item_id": 7, "quantity": 2, "note": "Cháy cạnh"},   # ST01: 0.5*2 = 1.0 Kg chân gà
                {"menu_item_id": 9, "quantity": 1, "note": "Ít tỏi"},      # ST02: 0.25*1 = 0.25 Kg bò
                {"menu_item_id": 1, "quantity": 3, "note": "Lạnh sâu"},    # ST03: 2.0*3 = 6.0 L bia
            ],
        },
    )
    assert create_resp["status_code"] == 201
    order_id = create_resp["json"]["id"]
    assert create_resp["json"]["status"] == "awaiting_confirm"
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="order_new")) == 1

    # 2. Bếp trưởng duyệt & tách trạm
    confirm_resp = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}/confirm", token=chef_token)
    assert confirm_resp["status_code"] == 200
    assert confirm_resp["json"]["status"] == "confirmed"
    items_by_station = {it["station_id"]: it for it in confirm_resp["json"]["items"]}
    assert set(items_by_station.keys()) == {"ST01", "ST02", "ST03"}

    # Xác minh confirmed_snapshot được lưu (R02)
    snap_raw = db_conn.execute('SELECT confirmed_snapshot FROM "Order" WHERE id = ?;', (order_id,)).fetchone()[0]
    assert len(json.loads(snap_raw)["items"]) == 3

    # Mỗi trạm nhận đúng thông báo item_new
    for st in ("ST01", "ST02", "ST03"):
        assert len(NotificationService.list_for(db_conn, role="line_cook", station_id=st, notif_type="item_new")) == 1

    # 3 & 4. Đầu bếp 3 trạm nhận món & hoàn thành -> tự động trừ kho BOM
    cook_tokens = {"ST01": cook_st01, "ST02": cook_st02, "ST03": cook_st03}
    for st, token in cook_tokens.items():
        item_id = items_by_station[st]["id"]
        assert _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=token, json_body={"status": "cooking"})["status_code"] == 200
        assert _asgi_request(db_conn, "PUT", f"/api/order-items/{item_id}/status", token=token, json_body={"status": "ready"})["status_code"] == 200

    # Kiểm chứng tồn kho sau trừ BOM chính xác tuyệt đối
    assert InventoryService.get_ingredient(db_conn, 4)["stock_qty"] == 11.0   # 12 - 1.0
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 14.75  # 15 - 0.25
    assert InventoryService.get_ingredient(db_conn, 1)["stock_qty"] == 244.0  # 250 - 6.0

    # 5. Waiter thấy đủ 3 món ready, nhận đủ 3 thông báo item_ready và bưng từng món (completed)
    ready_list = _asgi_request(db_conn, "GET", "/api/order-items/ready", token=waiter_token)["json"]
    assert len(ready_list) == 3

    waiter_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    assert len(NotificationService.list_for(db_conn, role="waiter", user_id=waiter_id, notif_type="item_ready")) == 3

    for it in ready_list:
        done = _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{it['id']}/status",
            token=waiter_token,
            json_body={"status": "completed"},
        )
        assert done["status_code"] == 200
        assert done["json"]["status"] == "completed"

        # 6. Mỗi dòng món ghi đủ 5 bước chuyển trạng thái (NFR-05)
        logs = OrderItem.get_by_id(db_conn, it["id"]).get_logs(db_conn)
        assert [lg["to_status"] for lg in logs] == [
            "awaiting_confirm",
            "pending",
            "cooking",
            "ready",
            "completed",
        ]

    # Danh sách chờ bưng & bảng các trạm đã trống sạch
    assert _asgi_request(db_conn, "GET", "/api/order-items/ready", token=waiter_token)["json"] == []
    board = _asgi_request(db_conn, "GET", "/api/stations/board", token=chef_token)["json"]
    assert all(len(items) == 0 for items in board.values())

    # Đủ 3 dòng StockMovement loại 'consume'
    mv_count = db_conn.execute("SELECT COUNT(*) FROM StockMovement WHERE type = 'consume';").fetchone()[0]
    assert mv_count == 3

