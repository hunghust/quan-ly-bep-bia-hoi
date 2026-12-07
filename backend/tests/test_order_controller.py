"""Unit tests và API handler tests cho OrderController (PB-10).

Bao phủ:
- UC03 (3.1): Waiter tạo order mới (`awaiting_confirm`), sinh mã đơn, tạo `OrderItem` qua máy trạng thái
  PB-14 (tự ghi `ItemStatusLog`) và phát thông báo `order_new` tới `head_chef` (R11).
- UC03 (6a) & R03: Từ chối tạo order khi có món hết hàng (`is_sold_out = 1`), nêu tên món và không ghi DB.
- Từ chối dữ liệu lỗi (thiếu bàn, giỏ trống, số lượng <= 0, món ẩn/không tồn tại).
- Truy vấn danh sách đơn (lọc `status=awaiting_confirm`, `table_no`, `waiter_id`) và chi tiết đơn.
- R10 & NFR-02: Chỉ `waiter` được tạo order (`head_chef`/`line_cook` bị 403).
"""

import sqlite3
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from auth_controller import AuthController, clear_revoked_tokens, get_current_user, require_waiter
from database import INIT_SQL_PATH
from main import app
from menu_controller import MenuController
from notification_service import NotificationService
from order_controller import (
    CreateOrderRequest,
    InvalidOrderError,
    Order,
    OrderController,
    OrderItemInput,
    OrderNotFoundError,
    SoldOutMenuItemsError,
    create_order_endpoint,
    get_order_endpoint,
    list_orders_endpoint,
)
from order_item import OrderItem


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_order.db"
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


def test_create_order_happy_path_logs_and_notifies_head_chef(db_conn):
    """UC03 (3.1): Tạo order awaiting_confirm, tạo OrderItem + ItemStatusLog và báo Bếp trưởng."""
    waiter = _user_for(db_conn, "waiter_01")

    order = OrderController.create_order(
        db_conn,
        table_no="Bàn 05",
        items=[
            {"menu_item_id": 1, "quantity": 2, "note": "Ít bọt"},
            {"menu_item_id": 5, "quantity": 1, "note": "Chấm mắm tôm"},
            {"menu_item_id": 7, "quantity": 1},
        ],
        waiter_id=waiter.id,
    )

    assert order.id == 1
    assert order.order_code == "ORD-0001"
    assert order.table_no == "Bàn 05"
    assert order.status == "awaiting_confirm"
    assert order.is_confirmed() is False
    assert len(order.items) == 3

    for item_dict in order.items:
        assert item_dict["status"] == "awaiting_confirm"
        assert item_dict["station_id"] is None
        oi = OrderItem.get_by_id(db_conn, item_dict["id"])
        logs = oi.get_logs(db_conn)
        assert len(logs) == 1
        assert (logs[0]["from_status"], logs[0]["to_status"], logs[0]["by_user_id"]) == (
            None,
            "awaiting_confirm",
            waiter.id,
        )

    chef_notifs = NotificationService.list_for(db_conn, role="head_chef")
    assert len(chef_notifs) == 1
    assert chef_notifs[0].type == "order_new"
    assert chef_notifs[0].to_dict()["data"]["order_id"] == order.id
    assert chef_notifs[0].to_dict()["data"]["table_no"] == "Bàn 05"
    assert chef_notifs[0].to_dict()["data"]["item_count"] == 3


def test_create_order_rejects_sold_out_items_r03(db_conn):
    """UC03 (6a) & R03: Từ chối tạo order khi có món hết hàng, không ghi Order/Notification."""
    waiter = _user_for(db_conn, "waiter_01")
    MenuController.set_sold_out(db_conn, 5, True)
    MenuController.set_sold_out(db_conn, 7, True)

    with pytest.raises(SoldOutMenuItemsError) as exc_info:
        OrderController.create_order(
            db_conn,
            table_no="Bàn 02",
            items=[
                {"menu_item_id": 1, "quantity": 2},
                {"menu_item_id": 5, "quantity": 1},
                {"menu_item_id": 7, "quantity": 1},
            ],
            waiter_id=waiter.id,
        )

    sold_ids = [x["id"] for x in exc_info.value.sold_out_items]
    assert sold_ids == [5, 7]
    assert "Đậu phụ lướt ván" in str(exc_info.value)
    assert "Chân gà nướng" in str(exc_info.value)

    assert db_conn.execute('SELECT COUNT(*) FROM "Order";').fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem;").fetchone()[0] == 0
    assert NotificationService.list_for(db_conn, role="head_chef") == []


@pytest.mark.parametrize(
    "table_no,items",
    [
        ("", [{"menu_item_id": 1, "quantity": 1}]),
        ("   ", [{"menu_item_id": 1, "quantity": 1}]),
        ("Bàn 01", []),
        ("Bàn 01", [{"menu_item_id": 1, "quantity": 0}]),
        ("Bàn 01", [{"menu_item_id": 1, "quantity": -2}]),
        ("Bàn 01", [{"menu_item_id": 99999, "quantity": 1}]),
    ],
)
def test_create_order_rejects_invalid_inputs(db_conn, table_no, items):
    """Từ chối tạo order khi thiếu bàn, giỏ trống, số lượng <= 0 hoặc món không tồn tại."""
    waiter = _user_for(db_conn, "waiter_01")
    with pytest.raises(InvalidOrderError):
        OrderController.create_order(db_conn, table_no, items, waiter_id=waiter.id)


def test_create_order_rejects_inactive_menu_item(db_conn):
    """Từ chối món đã bị ẩn (active=0)."""
    waiter = _user_for(db_conn, "waiter_01")
    MenuController.set_active(db_conn, 3, False)

    with pytest.raises(InvalidOrderError):
        OrderController.create_order(
            db_conn,
            "Bàn 01",
            [{"menu_item_id": 3, "quantity": 1}],
            waiter_id=waiter.id,
        )


def test_list_orders_and_commit_false_rollback(db_conn):
    """Kiểm tra lọc danh sách order và rollback đồng bộ khi commit=False."""
    w1 = _user_for(db_conn, "waiter_01")
    w2 = _user_for(db_conn, "waiter_02")

    o1 = OrderController.create_order(db_conn, "Bàn 01", [{"menu_item_id": 1, "quantity": 1}], w1.id)
    o2 = OrderController.create_order(db_conn, "Bàn VIP 1", [{"menu_item_id": 9, "quantity": 2}], w2.id)

    awaiting = OrderController.list_orders(db_conn, status_filter="awaiting_confirm")
    assert [o.id for o in awaiting] == [o1.id, o2.id]

    vip_orders = OrderController.list_orders(db_conn, table_no="Bàn VIP 1")
    assert [o.id for o in vip_orders] == [o2.id]

    # commit=False + rollback()
    OrderController.create_order(
        db_conn, "Bàn 09", [{"menu_item_id": 2, "quantity": 3}], w1.id, commit=False
    )
    db_conn.rollback()
    assert len(OrderController.list_orders(db_conn)) == 2

    with pytest.raises(OrderNotFoundError):
        Order.get_by_id(db_conn, 99999)


def test_order_api_routes_and_waiter_authorization(db_conn):
    """R10 & NFR-02: Kiểm tra route FastAPI, chỉ Waiter được tạo order, lỗi 400/403/404."""
    paths = app.openapi()["paths"]
    assert "/api/orders" in paths
    assert "/api/orders/{order_id}" in paths

    waiter = _user_for(db_conn, "waiter_01")
    chef = _user_for(db_conn, "bep_truong")
    cook = _user_for(db_conn, "bep_nuong")

    with pytest.raises(HTTPException) as exc_chef:
        require_waiter(chef)
    assert exc_chef.value.status_code == 403

    with pytest.raises(HTTPException) as exc_cook:
        require_waiter(cook)
    assert exc_cook.value.status_code == 403

    created = create_order_endpoint(
        CreateOrderRequest(
            table_no="Bàn 03",
            items=[OrderItemInput(menu_item_id=1, quantity=2, note="Lạnh sâu")],
        ),
        current_user=waiter,
        db=db_conn,
    )
    assert created["order_code"] == "ORD-0001"
    assert created["status"] == "awaiting_confirm"

    listed = list_orders_endpoint(
        status_filter="awaiting_confirm",
        table_no=None,
        waiter_id=None,
        limit=20,
        _current_user=chef,
        db=db_conn,
    )
    assert len(listed) == 1

    detail = get_order_endpoint(created["id"], _current_user=chef, db=db_conn)
    assert detail["id"] == created["id"]

    # Báo hết món -> gọi endpoint trả 400 kèm sold_out_items
    MenuController.set_sold_out(db_conn, 1, True)
    with pytest.raises(HTTPException) as exc_sold:
        create_order_endpoint(
            CreateOrderRequest(
                table_no="Bàn 03",
                items=[OrderItemInput(menu_item_id=1, quantity=1)],
            ),
            current_user=waiter,
            db=db_conn,
        )
    assert exc_sold.value.status_code == 400
    assert exc_sold.value.detail["sold_out_items"][0]["id"] == 1

    with pytest.raises(HTTPException) as exc_404:
        get_order_endpoint(99999, _current_user=chef, db=db_conn)
    assert exc_404.value.status_code == 404
