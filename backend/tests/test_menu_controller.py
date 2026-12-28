"""Unit tests và API handler tests cho MenuController (PB-09).

Bao phủ:
- UC02 (2.1): Xem thực đơn, thêm món, sửa món, ẩn/hiện món, kiểm tra trạm mặc định & tên duy nhất.
- UC02 (2.2, 2.3): Báo hết hàng / mở bán lại món theo R03 và bắn thông báo `menu_changed` tới Waiter (R11).
- R10 & NFR-02: Phân quyền chỉ Bếp trưởng (head_chef) được chỉnh sửa thực đơn; Waiter/Line Cook bị chặn 403.
- Tích hợp router `/api/menu-items` vào FastAPI app và transaction `commit=False`.
"""

import asyncio
import json
import sqlite3
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from auth_controller import AuthController, clear_revoked_tokens, get_current_user, require_head_chef
from database import INIT_SQL_PATH, get_db
from main import app
from menu_controller import (
    ActiveRequest,
    DuplicateMenuItemError,
    InvalidMenuItemError,
    MenuController,
    MenuItem,
    MenuItemCreateRequest,
    MenuItemNotFoundError,
    MenuItemUpdateRequest,
    SoldOutRequest,
    create_menu_item_endpoint,
    get_menu_item_endpoint,
    list_menu_items_endpoint,
    set_active_endpoint,
    set_sold_out_endpoint,
    update_menu_item_endpoint,
)
from notification_service import NotificationService


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_menu.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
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


def test_list_menu_seed_and_filters(db_conn):
    """PB-09: Lấy danh sách món ăn mẫu và lọc theo trạm / trạng thái còn bán."""
    all_items = MenuController.list_menu(db_conn)
    assert len(all_items) == 11
    assert all(isinstance(i, MenuItem) and i.station_name for i in all_items)

    st01_items = MenuController.list_menu(db_conn, station_id="ST01")
    assert len(st01_items) == 2
    assert all(i.default_station_id == "ST01" for i in st01_items)

    # Báo hết 1 món -> available_only phải loại món đó ra
    MenuController.set_sold_out(db_conn, st01_items[0].id, True)
    avail_st01 = MenuController.list_menu(db_conn, station_id="ST01", available_only=True)
    assert len(avail_st01) == 1
    assert avail_st01[0].id == st01_items[1].id


def test_create_update_and_hide_menu_item_2_1(db_conn):
    """UC02 (2.1): Thêm, sửa, ẩn món ăn hợp lệ và kiểm tra ràng buộc dữ liệu."""
    created = MenuController.save_menu_item(
        db_conn,
        {
            "name": "Cá chỉ vàng nướng than hoa",
            "default_station_id": "ST01",
            "price": 65000,
        },
    )
    assert created.id > 0
    assert created.default_station_id == "ST01"
    assert created.station_name == "Trạm Nướng"
    assert created.is_available() is True

    # Cập nhật tên, trạm và giá
    updated = MenuController.save_menu_item(
        db_conn,
        {
            "name": "Cá chỉ vàng chiên giòn",
            "default_station_id": "ST04",
            "price": 70000,
        },
        menu_item_id=created.id,
    )
    assert updated.name == "Cá chỉ vàng chiên giòn"
    assert updated.default_station_id == "ST04"
    assert updated.price == 70000

    # Ẩn món (active = False)
    hidden = MenuController.set_active(db_conn, created.id, False)
    assert hidden.active == 0
    assert hidden.is_available() is False
    assert all(i.id != created.id for i in MenuController.list_menu(db_conn))
    assert any(i.id == created.id for i in MenuController.list_menu(db_conn, include_inactive=True))

    # Kiểm tra thông báo menu_changed đã phát cho Waiter
    waiter_notifs = NotificationService.list_for(db_conn, role="waiter")
    actions = [n.to_dict()["data"]["action"] for n in waiter_notifs]
    assert actions == ["hidden", "updated", "created"]


@pytest.mark.parametrize(
    "payload,expected_exc",
    [
        ({"name": "", "default_station_id": "ST01"}, InvalidMenuItemError),
        ({"name": "Món test", "default_station_id": ""}, InvalidMenuItemError),
        ({"name": "Món test", "default_station_id": "ST99"}, InvalidMenuItemError),
        ({"name": "Món test", "default_station_id": "ST01", "price": -5000}, InvalidMenuItemError),
        ({"name": "  bò xào cần tỏi  ", "default_station_id": "ST02"}, DuplicateMenuItemError),
    ],
)
def test_save_menu_item_validation_and_duplicate_name(db_conn, payload, expected_exc):
    """UC02 (2.1): Từ chối tên rỗng, thiếu/sai trạm mặc định, giá âm và trùng tên món."""
    with pytest.raises(expected_exc):
        MenuController.save_menu_item(db_conn, payload)


def test_set_sold_out_and_reopen_notifies_waiter_r03_r11(db_conn):
    """UC02 (2.2, 2.3), R03, R11: Đánh dấu hết hàng / mở lại món và thông báo Waiter."""
    sold = MenuController.set_sold_out(db_conn, 5, True)
    assert sold.is_sold_out == 1
    assert sold.is_available() is False

    # Gọi lặp lại không sinh thông báo trùng
    MenuController.set_sold_out(db_conn, 5, True)
    notifs_after_sold = NotificationService.list_for(db_conn, role="waiter")
    assert len(notifs_after_sold) == 1
    assert notifs_after_sold[0].type == "menu_changed"
    assert notifs_after_sold[0].to_dict()["data"]["action"] == "sold_out"
    assert notifs_after_sold[0].to_dict()["data"]["is_sold_out"] is True

    # Mở bán lại
    reopened = MenuController.set_sold_out(db_conn, 5, False)
    assert reopened.is_sold_out == 0
    assert reopened.is_available() is True

    notifs_after_reopen = NotificationService.list_for(db_conn, role="waiter")
    assert len(notifs_after_reopen) == 2
    assert notifs_after_reopen[0].to_dict()["data"]["action"] == "reopened"
    assert notifs_after_reopen[0].to_dict()["data"]["is_sold_out"] is False

    with pytest.raises(MenuItemNotFoundError):
        MenuController.set_sold_out(db_conn, 99999, True)


def test_commit_false_rollback_reverts_menu_and_notification(db_conn):
    """Kiểm tra commit=False cho phép rollback đồng thời cả MenuItem lẫn Notification."""
    MenuController.set_sold_out(db_conn, 1, True, commit=False)
    db_conn.rollback()

    reloaded = MenuItem.get_by_id(db_conn, 1)
    assert reloaded.is_sold_out == 0
    assert NotificationService.list_for(db_conn, role="waiter") == []


def test_menu_api_routes_and_head_chef_authorization(db_conn):
    """R10 & NFR-02: Kiểm tra route FastAPI, mã lỗi 400/403/404/409 và phân quyền head_chef."""
    paths = app.openapi()["paths"]
    assert "/api/menu-items" in paths
    assert "/api/menu-items/{menu_item_id}" in paths
    assert "/api/menu-items/{menu_item_id}/sold-out" in paths
    assert "/api/menu-items/{menu_item_id}/active" in paths

    chef = _user_for(db_conn, "bep_truong")
    waiter = _user_for(db_conn, "waiter_01")
    cook = _user_for(db_conn, "bep_nuong")

    # Waiter và Line Cook bị chặn 403 khi gọi dependency head_chef
    with pytest.raises(HTTPException) as exc_waiter:
        require_head_chef(waiter)
    assert exc_waiter.value.status_code == 403

    with pytest.raises(HTTPException) as exc_cook:
        require_head_chef(cook)
    assert exc_cook.value.status_code == 403

    # Bếp trưởng tạo món mới
    created = create_menu_item_endpoint(
        MenuItemCreateRequest(name="Ngô chiên bơ cay", default_station_id="ST04", price=35000),
        _current_user=chef,
        db=db_conn,
    )
    assert created["name"] == "Ngô chiên bơ cay"
    assert created["is_available"] is True

    # Trùng tên -> 409
    with pytest.raises(HTTPException) as exc_409:
        create_menu_item_endpoint(
            MenuItemCreateRequest(name="Ngô chiên bơ cay", default_station_id="ST04", price=35000),
            _current_user=chef,
            db=db_conn,
        )
    assert exc_409.value.status_code == 409

    # Trạm không tồn tại -> 400
    with pytest.raises(HTTPException) as exc_400:
        create_menu_item_endpoint(
            MenuItemCreateRequest(name="Món lạ", default_station_id="ST99", price=10000),
            _current_user=chef,
            db=db_conn,
        )
    assert exc_400.value.status_code == 400

    # Cập nhật, báo hết hàng, ẩn món
    updated = update_menu_item_endpoint(
        created["id"],
        MenuItemUpdateRequest(price=38000),
        _current_user=chef,
        db=db_conn,
    )
    assert updated["price"] == 38000

    sold = set_sold_out_endpoint(
        created["id"],
        SoldOutRequest(is_sold_out=True),
        _current_user=chef,
        db=db_conn,
    )
    assert sold["is_sold_out"] is True

    hidden = set_active_endpoint(
        created["id"],
        ActiveRequest(active=False),
        _current_user=chef,
        db=db_conn,
    )
    assert hidden["active"] is False

    # GET chi tiết và danh sách
    detail = get_menu_item_endpoint(created["id"], db=db_conn)
    assert detail["id"] == created["id"]

    active_list = list_menu_items_endpoint(
        include_inactive=False, station_id=None, available_only=False, db=db_conn
    )
    assert all(m["id"] != created["id"] for m in active_list)

    # Không tìm thấy -> 404
    with pytest.raises(HTTPException) as exc_404:
        get_menu_item_endpoint(99999, db=db_conn)
    assert exc_404.value.status_code == 404


def _asgi_request(conn: sqlite3.Connection, method: str, url: str, *, token=None, json_body=None):
    split = urlsplit(url)
    body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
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
        return {"status_code": response_status, "json": json.loads(raw_body) if raw_body else None}

    return asyncio.run(_call())


def test_menu_http_asgi_pb19_rbac_edit_duplicate_and_hide(db_conn):
    """PB-19 / R10: Full HTTP ASGI CRUD menu, trùng tên khi sửa, ẩn/hiện món và phân quyền 401/403."""
    chef_token = AuthController.login(db_conn, "bep_truong", "123456")["access_token"]
    waiter_token = AuthController.login(db_conn, "waiter_01", "123456")["access_token"]
    cook_token = AuthController.login(db_conn, "bep_nuong", "123456")["access_token"]

    # Chưa đăng nhập -> 401; Waiter / Đầu bếp trạm sửa menu -> 403
    sample = {"name": "Dưa chuột chẻ", "default_station_id": "ST03", "price": 20000}
    assert _asgi_request(db_conn, "POST", "/api/menu-items", json_body=sample)["status_code"] == 401
    assert _asgi_request(db_conn, "POST", "/api/menu-items", token=waiter_token, json_body=sample)["status_code"] == 403
    assert _asgi_request(db_conn, "POST", "/api/menu-items", token=cook_token, json_body=sample)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", "/api/menu-items/1", token=waiter_token, json_body={"price": 1000})["status_code"] == 403
    assert _asgi_request(db_conn, "PATCH", "/api/menu-items/1/active", token=cook_token, json_body={"active": False})["status_code"] == 403

    # Bếp trưởng tạo món mới không cần giá bắt buộc (A4)
    created = _asgi_request(
        db_conn,
        "POST",
        "/api/menu-items",
        token=chef_token,
        json_body={"name": "Dưa chuột chẻ", "default_station_id": "ST03"},
    )
    assert created["status_code"] == 201
    new_id = created["json"]["id"]
    assert created["json"]["price"] == 0

    # Sửa món giữ nguyên tên hiện tại (chỉ đổi trạm/giá) -> 200 OK
    same_name_edit = _asgi_request(
        db_conn,
        "PUT",
        f"/api/menu-items/{new_id}",
        token=chef_token,
        json_body={"name": "Dưa chuột chẻ", "default_station_id": "ST03", "price": 25000},
    )
    assert same_name_edit["status_code"] == 200
    assert same_name_edit["json"]["price"] == 25000

    # Sửa tên trùng với món khác đang có (không phân biệt hoa/thường + khoảng trắng) -> 409
    dup_edit = _asgi_request(
        db_conn,
        "PUT",
        f"/api/menu-items/{new_id}",
        token=chef_token,
        json_body={"name": "  bò xào cần tỏi "},
    )
    assert dup_edit["status_code"] == 409

    # Ẩn món -> GET mặc định không thấy, include_inactive=true mới thấy; khôi phục -> hiện lại
    assert _asgi_request(db_conn, "PATCH", f"/api/menu-items/{new_id}/active", token=chef_token, json_body={"active": False})["status_code"] == 200
    public_ids = [m["id"] for m in _asgi_request(db_conn, "GET", "/api/menu-items")["json"]]
    admin_ids = [m["id"] for m in _asgi_request(db_conn, "GET", "/api/menu-items?include_inactive=true")["json"]]
    assert new_id not in public_ids
    assert new_id in admin_ids

    assert _asgi_request(db_conn, "PATCH", f"/api/menu-items/{new_id}/active", token=chef_token, json_body={"active": True})["status_code"] == 200
    public_ids_after = [m["id"] for m in _asgi_request(db_conn, "GET", "/api/menu-items")["json"]]
    assert new_id in public_ids_after

    # Waiter nhận đủ thông báo menu_changed kèm message tiếng Việt
    waiter_notifs = NotificationService.list_for(db_conn, role="waiter", notif_type="menu_changed")
    assert all(bool(n.to_dict()["data"].get("message")) for n in waiter_notifs)


def test_menu_sold_out_http_asgi_pb36_rbac_idempotent_and_r03(db_conn):
    """PB-36 / R03 / R10 / R11: API PATCH /api/menu-items/{id}/sold-out kiểm tra 401/403/404, idempotent & không ảnh hưởng đơn đã confirmed."""
    from order_controller import OrderController

    chef_token = AuthController.login(db_conn, "bep_truong", "123456")["access_token"]
    waiter_token = AuthController.login(db_conn, "waiter_01", "123456")["access_token"]
    cook_token = AuthController.login(db_conn, "bep_nuong", "123456")["access_token"]

    waiter_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    chef_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_truong",)).fetchone()["id"]

    # Tạo và xác nhận 1 đơn chứa món ID=5 trước khi báo hết
    order = OrderController.create_order(
        db_conn,
        "Bàn 03",
        [{"menu_item_id": 5, "quantity": 1, "note": "Giòn"}],
        waiter_id=waiter_id,
    )
    confirmed = OrderController.confirm_order(db_conn, order["id"], by_user_id=chef_id)
    item_id = confirmed["items"][0]["id"]

    # Phân quyền 401 / 403 / 404
    assert _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", json_body={"is_sold_out": True})["status_code"] == 401
    assert _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", token=waiter_token, json_body={"is_sold_out": True})["status_code"] == 403
    assert _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", token=cook_token, json_body={"is_sold_out": True})["status_code"] == 403
    assert _asgi_request(db_conn, "PATCH", "/api/menu-items/99999/sold-out", token=chef_token, json_body={"is_sold_out": True})["status_code"] == 404

    # Bếp trưởng báo hết món 5 -> 200 & phát 1 menu_changed (sold_out)
    sold_resp = _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", token=chef_token, json_body={"is_sold_out": True})
    assert sold_resp["status_code"] == 200
    assert sold_resp["json"]["is_sold_out"] is True
    assert sold_resp["json"]["is_available"] is False

    # Gọi lặp lại không phát trùng thông báo
    sold_again = _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", token=chef_token, json_body={"is_sold_out": True})
    assert sold_again["status_code"] == 200
    menu_notifs = NotificationService.list_for(db_conn, role="waiter", notif_type="menu_changed")
    assert len(menu_notifs) == 1
    assert menu_notifs[0].to_dict()["data"]["action"] == "sold_out"

    # Đơn đã confirmed chứa món 5 tuyệt đối không bị ảnh hưởng (R03)
    live_order = OrderController.get_order(db_conn, confirmed["id"])
    assert live_order["items"][0]["id"] == item_id
    assert live_order["items"][0]["status"] == "pending"

    # Tạo đơn mới chứa món 5 phải bị chặn 400 + sold_out_item_ids (R03)
    blocked = _asgi_request(
        db_conn,
        "POST",
        "/api/orders",
        token=waiter_token,
        json_body={"table_no": "Bàn 04", "items": [{"menu_item_id": 5, "quantity": 1, "note": None}]},
    )
    assert blocked["status_code"] == 400
    assert blocked["json"]["sold_out_item_ids"] == [5]

    # Mở bán lại -> 200, phát menu_changed (reopened) và tạo đơn mới được ngay
    reopen_resp = _asgi_request(db_conn, "PATCH", "/api/menu-items/5/sold-out", token=chef_token, json_body={"is_sold_out": False})
    assert reopen_resp["status_code"] == 200
    assert reopen_resp["json"]["is_sold_out"] is False
    assert reopen_resp["json"]["is_available"] is True

    menu_notifs_after = NotificationService.list_for(db_conn, role="waiter", notif_type="menu_changed")
    assert len(menu_notifs_after) == 2
    assert menu_notifs_after[0].to_dict()["data"]["action"] == "reopened"

    allowed = _asgi_request(
        db_conn,
        "POST",
        "/api/orders",
        token=waiter_token,
        json_body={"table_no": "Bàn 04", "items": [{"menu_item_id": 5, "quantity": 1, "note": None}]},
    )
    assert allowed["status_code"] == 201
