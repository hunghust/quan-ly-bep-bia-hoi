"""Unit tests và API handler tests cho StationRoutingService & confirmOrder (PB-13).

Bao phủ:
- UC04 (4.1): Bếp trưởng xác nhận order (`confirmed`), lưu `confirmed_snapshot` (R02),
  gán trạm mặc định cho từng `OrderItem` qua PB-14 (`awaiting_confirm -> pending` + `ItemStatusLog`),
  và phát thông báo `item_new` xuống đúng từng trạm bếp (R11).
- R02: Xác nhận lặp không tạo trùng món, không ghi trùng log, không phát thông báo lặp.
- R03: Món hết hàng sau khi xác nhận không làm hỏng order đã confirmed.
- R10 & NFR-02: Chỉ `head_chef` được xác nhận order (403 với waiter/line_cook; 404 khi không thấy).
- Transaction `commit=False` + `rollback()`.
"""

import json
import sqlite3
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from auth_controller import AuthController, clear_revoked_tokens, get_current_user, require_head_chef
from database import INIT_SQL_PATH
from main import app
from menu_controller import MenuController
from notification_service import NotificationService
from order_controller import (
    OrderController,
    OrderNotFoundError,
    confirm_order_endpoint,
)
from order_item import OrderItem
from station_routing_service import StationRoutingError, StationRoutingService


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_routing.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    yield conn
    conn.close()
    clear_revoked_tokens()


def _user_for(conn: sqlite3.Connection, username: str):
    token = AuthController.login(conn, username, "123456")["access_token"]
    return get_current_user(
        credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
        db=conn,
    )


def test_confirm_order_dispatches_to_stations_saves_snapshot_and_notifies(db_conn):
    """UC04 (4.1): Tách món về đúng trạm mặc định, lưu snapshot R02 và bắn item_new theo trạm."""
    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")

    # Tạo đơn gồm 4 món thuộc 3 trạm: ST03 (id=1), ST04 (id=5), ST01 (id=7, 8)
    created = OrderController.create_order(
        db_conn,
        table_no="Bàn 08",
        items=[
            {"menu_item_id": 1, "quantity": 2, "note": "Cốc lạnh"},
            {"menu_item_id": 5, "quantity": 1},
            {"menu_item_id": 7, "quantity": 1, "note": "Ít cay"},
            {"menu_item_id": 8, "quantity": 1},
        ],
        waiter_id=waiter.id,
    )

    confirmed = OrderController.confirm_order(db_conn, created.id, by_user_id=chef.id)

    assert confirmed.status == "confirmed"
    assert confirmed.is_confirmed() is True
    assert confirmed.confirmed_snapshot is not None

    snapshot = json.loads(confirmed.confirmed_snapshot)
    assert snapshot["order_id"] == created.id
    assert len(snapshot["items"]) == 4

    # Kiểm tra từng OrderItem đã gán đúng trạm & chuyển pending + có đủ 2 dòng log
    station_by_menu = {it["menu_item_id"]: it["station_id"] for it in confirmed.items}
    assert station_by_menu == {1: "ST03", 5: "ST04", 7: "ST01", 8: "ST01"}

    for it in confirmed.items:
        assert it["status"] == "pending"
        logs = OrderItem.get_by_id(db_conn, it["id"]).get_logs(db_conn)
        assert [(l["from_status"], l["to_status"], l["by_user_id"]) for l in logs] == [
            (None, "awaiting_confirm", waiter.id),
            ("awaiting_confirm", "pending", chef.id),
        ]

    # Kiểm tra thông báo item_new tới từng trạm (ST01: 2 món, ST03: 1 món, ST04: 1 món, ST02: 0)
    st01_notifs = NotificationService.list_for(db_conn, role="line_cook", station_id="ST01")
    st02_notifs = NotificationService.list_for(db_conn, role="line_cook", station_id="ST02")
    st03_notifs = NotificationService.list_for(db_conn, role="line_cook", station_id="ST03")
    st04_notifs = NotificationService.list_for(db_conn, role="line_cook", station_id="ST04")

    assert len(st01_notifs) == 1
    assert st01_notifs[0].type == "item_new"
    assert st01_notifs[0].to_dict()["data"]["item_count"] == 2

    assert st02_notifs == []
    assert len(st03_notifs) == 1 and st03_notifs[0].to_dict()["data"]["item_count"] == 1
    assert len(st04_notifs) == 1 and st04_notifs[0].to_dict()["data"]["item_count"] == 1


def test_confirm_order_idempotent_prevents_duplicate_dispatch_r02(db_conn):
    """R02: Xác nhận lặp không tạo trùng OrderItem, không ghi trùng log, không bắn thông báo lặp."""
    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")

    created = OrderController.create_order(
        db_conn,
        table_no="Bàn 03",
        items=[{"menu_item_id": 7, "quantity": 1}],
        waiter_id=waiter.id,
    )

    first = OrderController.confirm_order(db_conn, created.id, by_user_id=chef.id)
    logs_before = len(OrderItem.get_by_id(db_conn, first.items[0]["id"]).get_logs(db_conn))
    notifs_before = len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST01"))

    # Xác nhận lặp lần 2
    second = OrderController.confirm_order(db_conn, created.id, by_user_id=chef.id)
    assert second.status == "confirmed"
    assert len(second.items) == 1
    assert len(OrderItem.get_by_id(db_conn, second.items[0]["id"]).get_logs(db_conn)) == logs_before
    assert (
        len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST01"))
        == notifs_before
    )


def test_confirmed_order_unaffected_when_menu_item_marked_sold_out_r03(db_conn):
    """R03: Order đã xác nhận không bị ảnh hưởng khi món bị đánh dấu hết hàng sau đó."""
    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")

    created = OrderController.create_order(
        db_conn,
        table_no="Bàn 04",
        items=[{"menu_item_id": 5, "quantity": 2}],
        waiter_id=waiter.id,
    )
    confirmed = OrderController.confirm_order(db_conn, created.id, by_user_id=chef.id)

    MenuController.set_sold_out(db_conn, 5, True)
    reloaded = OrderController.list_orders(db_conn, status_filter="confirmed")[0]
    assert reloaded.id == confirmed.id
    assert reloaded.items[0]["status"] == "pending"


def test_commit_false_rollback_and_invalid_order_id(db_conn):
    """Kiểm tra commit=False + rollback và lỗi khi order_id không tồn tại."""
    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")

    created = OrderController.create_order(
        db_conn,
        table_no="Bàn 06",
        items=[{"menu_item_id": 1, "quantity": 1}],
        waiter_id=waiter.id,
    )

    OrderController.confirm_order(db_conn, created.id, by_user_id=chef.id, commit=False)
    db_conn.rollback()

    reloaded = OrderController.list_orders(db_conn)[0]
    assert reloaded.status == "awaiting_confirm"
    assert reloaded.items[0]["status"] == "awaiting_confirm"
    assert reloaded.items[0]["station_id"] is None
    assert NotificationService.list_for(db_conn, role="line_cook", station_id="ST03") == []

    with pytest.raises(OrderNotFoundError):
        OrderController.confirm_order(db_conn, 99999, by_user_id=chef.id)

    with pytest.raises(StationRoutingError):
        StationRoutingService.dispatch_items_to_stations(db_conn, 99999)


def test_confirm_order_api_route_and_head_chef_authorization(db_conn):
    """R10 & NFR-02: Route POST /api/orders/{order_id}/confirm chỉ cho head_chef, 403/404 chuẩn."""
    paths = app.openapi()["paths"]
    assert "/api/orders/{order_id}/confirm" in paths

    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")
    cook = _user_for(db_conn, "bep_nuong")

    with pytest.raises(HTTPException) as exc_waiter:
        require_head_chef(waiter)
    assert exc_waiter.value.status_code == 403

    with pytest.raises(HTTPException) as exc_cook:
        require_head_chef(cook)
    assert exc_cook.value.status_code == 403

    created = OrderController.create_order(
        db_conn,
        table_no="Bàn VIP 2",
        items=[{"menu_item_id": 9, "quantity": 1}],
        waiter_id=waiter.id,
    )

    res = confirm_order_endpoint(created.id, current_user=chef, db=db_conn)
    assert res["status"] == "confirmed"
    assert res["is_confirmed"] is True
    assert res["has_snapshot"] is True
    assert res["items"][0]["station_id"] == "ST02"
    assert res["items"][0]["status"] == "pending"

    with pytest.raises(HTTPException) as exc_404:
        confirm_order_endpoint(99999, current_user=chef, db=db_conn)
    assert exc_404.value.status_code == 404
