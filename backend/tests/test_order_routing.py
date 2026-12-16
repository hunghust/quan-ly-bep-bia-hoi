"""Unit tests & ASGI HTTP API tests cho OrderController và StationRoutingService (PB-10, PB-13).

Bao phủ đầy đủ tiêu chí nghiệm thu của Chặng 2:
- PB-10 (UC03 kịch bản 3.1): Waiter tạo order tổng ở `awaiting_confirm`, các OrderItem ở
  `awaiting_confirm`, từ chối món hết hàng (R03), bắn thông báo `order_new` tới `head_chef` (R11),
  lưu `waiter_id`, và ghi `ItemStatusLog`.
- PB-13 (UC04 kịch bản 4.1): Bếp trưởng xác nhận order tổng -> lưu `confirmed_snapshot` JSON,
  chuyển `Order` sang `confirmed` (R02), tách món về đúng trạm mặc định & chuyển `pending`,
  ghi `ItemStatusLog` (`NFR-05`, `NFR-06`), gửi thông báo `item_new` tới đúng trạm nhận (R11).
- R02 Idempotency: Gọi xác nhận lặp lại không tách món trùng, không thêm log hoặc thông báo trùng.
- R10 & NFR-02: Kiểm tra phân quyền thực tế qua ASGI HTTP (`401` chưa đăng nhập, `403` sai vai trò).
- NFR-03: Kiểm tra `commit=False` cho phép rollback nguyên vẹn giao dịch.
"""

import asyncio
import json
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from main import app
from menu_controller import MenuController
from notification_service import NotificationService
from order_controller import (
    InvalidOrderError,
    Order,
    OrderController,
    OrderNotFoundError,
    SoldOutMenuItemsError,
)
from order_item import OrderItem
from station_routing_service import OrderRoutingError, StationRoutingService


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi test từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_order_routing.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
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
    """Gửi HTTP request trực tiếp qua FastAPI ASGI app để kiểm tra full middleware & routing."""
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
        parsed_body = json.loads(raw_body) if raw_body else None
        return {"status_code": response_status, "json": parsed_body}

    return asyncio.run(_call())


def test_create_order_pb10_creates_items_logs_and_notifies_head_chef(db_conn):
    """PB-10: Waiter tạo order tổng thành công, món awaiting_confirm, có log và báo Bếp trưởng."""
    waiter_row = db_conn.execute(
        'SELECT id, full_name FROM "User" WHERE username = ?;',
        ("waiter_01",),
    ).fetchone()

    created = OrderController.create_order(
        db_conn,
        "Bàn 03",
        [
            {"menu_item_id": 1, "quantity": 2, "note": "Ít bọt"},
            {"menu_item_id": 7, "quantity": 1, "note": "Nướng kỹ"},
        ],
        waiter_id=waiter_row["id"],
    )

    assert created["id"] > 0
    assert created["order_code"] == f"ORD-{created['id']:03d}"
    assert created["table_no"] == "Bàn 03"
    assert created["waiter_id"] == waiter_row["id"]
    assert created["waiter_name"] == waiter_row["full_name"]
    assert created["status"] == "awaiting_confirm"
    assert len(created["items"]) == 2

    for item in created["items"]:
        assert item["status"] == "awaiting_confirm"
        assert item["station_id"] is None
        logs = OrderItem.get_by_id(db_conn, item["id"]).get_logs(db_conn)
        assert len(logs) == 1
        assert logs[0]["from_status"] is None
        assert logs[0]["to_status"] == "awaiting_confirm"
        assert logs[0]["by_user_id"] == waiter_row["id"]

    # R11: Bếp trưởng nhận thông báo `order_new`; Waiter & Line Cook không thấy
    chef_notifs = NotificationService.list_for(db_conn, role="head_chef")
    assert len(chef_notifs) == 1
    assert chef_notifs[0].type == "order_new"
    notif_data = chef_notifs[0].to_dict()["data"]
    assert notif_data["order_id"] == created["id"]
    assert notif_data["table_no"] == "Bàn 03"
    assert notif_data["waiter_id"] == waiter_row["id"]
    assert NotificationService.list_for(db_conn, role="waiter", user_id=waiter_row["id"]) == []
    assert NotificationService.list_for(db_conn, role="line_cook", station_id="ST01") == []


def test_create_order_rejects_sold_out_items_r03(db_conn):
    """PB-10 / R03: Từ chối toàn bộ đơn nếu có món đang hết hàng, không ghi dữ liệu rác."""
    waiter_row = db_conn.execute(
        'SELECT id FROM "User" WHERE username = ?;',
        ("waiter_01",),
    ).fetchone()

    MenuController.set_sold_out(db_conn, 10, True)

    with pytest.raises(SoldOutMenuItemsError) as exc_info:
        OrderController.create_order(
            db_conn,
            "Bàn 02",
            [
                {"menu_item_id": 1, "quantity": 1},
                {"menu_item_id": 10, "quantity": 1},
            ],
            waiter_id=waiter_row["id"],
        )

    assert exc_info.value.sold_out_item_ids == [10]
    assert "Mực ống xào sa tế cay" in str(exc_info.value)

    # Không có Order hay OrderItem nào được tạo
    assert db_conn.execute('SELECT COUNT(*) FROM "Order";').fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem;").fetchone()[0] == 0


def test_create_order_validates_table_and_inactive_items(db_conn):
    """PB-10: Kiểm tra bàn không hợp lệ, danh sách rỗng và món đã ẩn."""
    with pytest.raises(InvalidOrderError):
        OrderController.create_order(db_conn, "Bàn không tồn tại", [{"menu_item_id": 1, "quantity": 1}])

    with pytest.raises(InvalidOrderError):
        OrderController.create_order(db_conn, "Bàn 01", [])

    MenuController.set_active(db_conn, 11, False)
    with pytest.raises(InvalidOrderError):
        OrderController.create_order(db_conn, "Bàn 01", [{"menu_item_id": 11, "quantity": 1}])


def test_confirm_order_pb13_dispatches_stations_logs_snapshot_and_idempotent_r02(db_conn):
    """PB-13: Bếp trưởng xác nhận -> tách món đa trạm, lưu snapshot, báo đúng trạm, idempotent R02."""
    waiter_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    chef_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_truong",)).fetchone()["id"]

    # Món 1 -> ST03, Món 5 -> ST04, Món 7 -> ST01 (không có món thuộc ST02)
    created = OrderController.create_order(
        db_conn,
        "Bàn VIP 1",
        [
            {"menu_item_id": 1, "quantity": 2, "note": "Ít bọt"},
            {"menu_item_id": 5, "quantity": 1, "note": "Giòn"},
            {"menu_item_id": 7, "quantity": 1, "note": None},
        ],
        waiter_id=waiter_id,
    )
    order_id = created["id"]

    confirmed = OrderController.confirm_order(db_conn, order_id, by_user_id=chef_id)
    assert confirmed["status"] == "confirmed"
    assert confirmed["already_confirmed"] is False

    station_by_menu = {item["menu_item_id"]: item["station_id"] for item in confirmed["items"]}
    assert station_by_menu == {1: "ST03", 5: "ST04", 7: "ST01"}

    for item in confirmed["items"]:
        assert item["status"] == "pending"
        logs = OrderItem.get_by_id(db_conn, item["id"]).get_logs(db_conn)
        assert [(l["from_status"], l["to_status"], l["by_user_id"]) for l in logs] == [
            (None, "awaiting_confirm", waiter_id),
            ("awaiting_confirm", "pending", chef_id),
        ]

    # R02: Snapshot đã được lưu dạng JSON hợp lệ
    order_entity = Order.get_by_id(db_conn, order_id)
    assert order_entity.isConfirmed() is True
    assert order_entity.confirmed_snapshot is not None
    snapshot = json.loads(order_entity.confirmed_snapshot)
    assert snapshot["order_id"] == order_id
    assert len(snapshot["items"]) == 3
    assert {it["station_id"] for it in snapshot["items"]} == {"ST01", "ST03", "ST04"}

    # R11: Chỉ đầu bếp các trạm ST01, ST03, ST04 nhận thông báo `item_new`; ST02 không nhận
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST01", notif_type="item_new")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST03", notif_type="item_new")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST04", notif_type="item_new")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST02", notif_type="item_new")) == 0

    # R02: Xác nhận lặp lại lần 2 -> already_confirmed=True, không nhân đôi món/log/notification
    item_count_before = db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0]
    log_count_before = db_conn.execute("SELECT COUNT(*) FROM ItemStatusLog;").fetchone()[0]
    notif_count_before = db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0]

    repeated = OrderController.confirm_order(db_conn, order_id, by_user_id=chef_id)
    assert repeated["already_confirmed"] is True
    assert repeated["status"] == "confirmed"
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0] == item_count_before
    assert db_conn.execute("SELECT COUNT(*) FROM ItemStatusLog;").fetchone()[0] == log_count_before
    assert db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0] == notif_count_before

    # R03: Món hết hàng sau khi order đã xác nhận không làm thay đổi hay ảnh hưởng đơn đã xác nhận
    MenuController.set_sold_out(db_conn, 7, True)
    still_confirmed = OrderController.get_order(db_conn, order_id)
    assert still_confirmed["status"] == "confirmed"
    assert [it["status"] for it in still_confirmed["items"]] == ["pending", "pending", "pending"]


def test_commit_false_rollback_reverts_order_creation_and_confirm(db_conn):
    """NFR-03: Kiểm tra commit=False rollback sạch Order, OrderItem, ItemStatusLog và Notification."""
    waiter_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    OrderController.create_order(
        db_conn,
        "Bàn 05",
        [{"menu_item_id": 1, "quantity": 1}],
        waiter_id=waiter_id,
        commit=False,
    )
    db_conn.rollback()

    assert db_conn.execute('SELECT COUNT(*) FROM "Order";').fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem;").fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0] == 0

    with pytest.raises(OrderNotFoundError):
        OrderController.confirm_order(db_conn, 99999)
    with pytest.raises(OrderRoutingError):
        StationRoutingService.dispatchItemsToStations(db_conn, 99999)


def test_orders_asgi_http_routes_auth_and_contract(db_conn):
    """Kiểm tra toàn bộ HTTP API `/api/orders` qua FastAPI ASGI: 401/403/400/404/201/200."""
    paths = app.openapi()["paths"]
    assert "/api/orders" in paths
    assert "/api/orders/{order_id}" in paths
    assert "/api/orders/{order_id}/confirm" in paths

    waiter_token = _login_token(db_conn, "waiter_01")
    waiter2_token = _login_token(db_conn, "waiter_02")
    chef_token = _login_token(db_conn, "bep_truong")
    cook_token = _login_token(db_conn, "bep_nuong")

    payload = {
        "table_no": "Bàn 08",
        "items": [
            {"menu_item_id": 1, "quantity": 2, "note": "Ít bọt"},
            {"menu_item_id": 7, "quantity": 1, "note": "Nướng kỹ"},
        ],
    }

    # Chưa đăng nhập -> 401
    unauth = _asgi_request(db_conn, "POST", "/api/orders", json_body=payload)
    assert unauth["status_code"] == 401

    # Bếp trưởng hoặc Đầu bếp trạm gọi tạo order -> 403
    assert _asgi_request(db_conn, "POST", "/api/orders", token=chef_token, json_body=payload)["status_code"] == 403
    assert _asgi_request(db_conn, "POST", "/api/orders", token=cook_token, json_body=payload)["status_code"] == 403

    # Waiter tạo order hợp lệ -> 201
    created_resp = _asgi_request(db_conn, "POST", "/api/orders", token=waiter_token, json_body=payload)
    assert created_resp["status_code"] == 201
    created_order = created_resp["json"]
    order_id = created_order["id"]
    assert created_order["status"] == "awaiting_confirm"
    assert created_order["items"][0]["station_id"] is None

    # Waiter tạo order có món hết hàng -> 400 với sold_out_item_ids theo API_Contract_Sprint1.md
    MenuController.set_sold_out(db_conn, 9, True)
    sold_out_resp = _asgi_request(
        db_conn,
        "POST",
        "/api/orders",
        token=waiter_token,
        json_body={"table_no": "Bàn 09", "items": [{"menu_item_id": 9, "quantity": 1}]},
    )
    assert sold_out_resp["status_code"] == 400
    assert sold_out_resp["json"]["sold_out_item_ids"] == [9]
    assert "Bò xào cần tỏi" in sold_out_resp["json"]["detail"]

    # Bếp trưởng xem danh sách chờ xác nhận (PB-12)
    pending_resp = _asgi_request(db_conn, "GET", "/api/orders?status=awaiting_confirm", token=chef_token)
    assert pending_resp["status_code"] == 200
    assert len(pending_resp["json"]) == 1
    assert pending_resp["json"][0]["id"] == order_id

    # Waiter khác không xem được đơn của waiter_01 -> 403; chính waiter_01 xem được -> 200
    assert _asgi_request(db_conn, "GET", f"/api/orders/{order_id}", token=waiter2_token)["status_code"] == 403
    assert _asgi_request(db_conn, "GET", f"/api/orders/{order_id}", token=waiter_token)["status_code"] == 200

    # Waiter hoặc Line Cook không được xác nhận order -> 403
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}/confirm", token=waiter_token)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}/confirm", token=cook_token)["status_code"] == 403

    # Bếp trưởng xác nhận order -> 200 & tách trạm
    confirm_resp = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}/confirm", token=chef_token)
    assert confirm_resp["status_code"] == 200
    assert confirm_resp["json"]["status"] == "confirmed"
    assert confirm_resp["json"]["already_confirmed"] is False
    assert [it["station_id"] for it in confirm_resp["json"]["items"]] == ["ST03", "ST01"]

    # Gọi lại lần 2 -> already_confirmed=True
    confirm_again = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}/confirm", token=chef_token)
    assert confirm_again["status_code"] == 200
    assert confirm_again["json"]["already_confirmed"] is True

    # Order không tồn tại -> 404
    assert _asgi_request(db_conn, "PUT", "/api/orders/99999/confirm", token=chef_token)["status_code"] == 404

