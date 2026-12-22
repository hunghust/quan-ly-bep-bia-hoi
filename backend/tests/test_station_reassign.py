"""Unit tests & ASGI HTTP API tests cho điều chuyển món giữa các trạm (PB-24 / Kịch bản 4.2).

Bao phủ:
- Điều chuyển đơn lẻ & hàng loạt nhiều món `pending` trong 1 lần xác nhận.
- Trạm cũ mất món, trạm mới nhận món ngay (`GET /api/stations/{id}/items`) và có thông báo `item_new`.
- Quy tắc R01: Từ chối chuyển món đang `cooking`, `ready`, `completed`, `cancelled` kèm lý do rõ ràng.
- Quy tắc R10 & NFR-02: Chỉ Bếp trưởng (`head_chef`) được điều chuyển (`401` / `403`).
- Quy tắc NFR-03: Hỗ trợ `commit=False` rollback sạch.
"""

import asyncio
import json
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from kitchen_controller import KitchenController
from main import app
from notification_service import NotificationService
from order_controller import OrderController
from order_item import InvalidStateTransitionError, OrderItem
from station_routing_service import OrderRoutingError, StationRoutingService


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi test từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_station_reassign.db"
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


def _seed_confirmed_order(conn: sqlite3.Connection):
    w_id = conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    c_id = conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_truong",)).fetchone()["id"]
    order = OrderController.create_order(
        conn,
        "Bàn 04",
        [
            {"menu_item_id": 7, "quantity": 1, "note": "Nướng vừa"},  # ST01
            {"menu_item_id": 8, "quantity": 2, "note": None},          # ST01
            {"menu_item_id": 5, "quantity": 1, "note": "Giòn"},       # ST04
        ],
        waiter_id=w_id,
    )
    return OrderController.confirm_order(conn, order["id"], by_user_id=c_id)


def test_reassign_single_item_moves_station_and_notifies(db_conn):
    """PB-24: Chuyển 1 món `pending` sang trạm mới -> trạm cũ mất, trạm mới nhận & có thông báo."""
    confirmed = _seed_confirmed_order(db_conn)
    item_st01_a = confirmed["items"][0]["id"]

    res = StationRoutingService.reassignItem(db_conn, item_st01_a, "ST02")
    assert res["from_station_id"] == "ST01"
    assert res["station_id"] == "ST02"
    assert res["status"] == "pending"

    st01_ids = [it["id"] for it in KitchenController.list_station_items(db_conn, "ST01")]
    st02_ids = [it["id"] for it in KitchenController.list_station_items(db_conn, "ST02")]
    assert item_st01_a not in st01_ids
    assert item_st01_a in st02_ids

    st02_notifs = NotificationService.list_for(db_conn, role="line_cook", station_id="ST02", notif_type="item_new")
    assert len(st02_notifs) == 1
    assert st02_notifs[0].to_dict()["data"]["reassigned"] is True


def test_reassign_rejects_non_pending_items_r01_and_validates_station(db_conn):
    """PB-24 / R01: Từ chối chuyển món đang cooking, ready, completed hoặc cancelled."""
    confirmed = _seed_confirmed_order(db_conn)
    item_cooking = confirmed["items"][0]["id"]  # ST01
    item_ready = confirmed["items"][1]["id"]    # ST01
    item_cancel = confirmed["items"][2]["id"]   # ST04

    cook_st01_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_nuong",)).fetchone()["id"]
    KitchenController.change_item_status(db_conn, item_cooking, "cooking", by_user_id=cook_st01_id)

    KitchenController.change_item_status(db_conn, item_ready, "cooking", by_user_id=cook_st01_id)
    KitchenController.change_item_status(db_conn, item_ready, "ready", by_user_id=cook_st01_id)

    OrderItem.get_by_id(db_conn, item_cancel).cancel(db_conn)

    for bad_id in (item_cooking, item_ready, item_cancel):
        with pytest.raises(InvalidStateTransitionError):
            StationRoutingService.reassign_item(db_conn, bad_id, "ST02")

    with pytest.raises(OrderRoutingError):
        StationRoutingService.reassign_item(db_conn, item_cooking, "ST99")


def test_reassign_batch_http_api_partial_success_and_rbac(db_conn):
    """PB-24 & PB-25: API batch chuyển nhiều món `pending`, trả lý do món lỗi & kiểm tra 401/403/409."""
    confirmed = _seed_confirmed_order(db_conn)
    item_p1 = confirmed["items"][0]["id"]  # ST01 -> sẽ chuyển sang ST02
    item_p2 = confirmed["items"][1]["id"]  # ST01 -> chuyển sang cooking rồi test từ chối
    item_p3 = confirmed["items"][2]["id"]  # ST04 -> sẽ chuyển sang ST02

    chef_token = _login_token(db_conn, "bep_truong")
    waiter_token = _login_token(db_conn, "waiter_01")
    cook_token = _login_token(db_conn, "bep_nuong")

    # Đầu bếp nướng bắt đầu nấu item_p2 -> không còn là pending
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{item_p2}/status",
            token=cook_token,
            json_body={"status": "cooking"},
        )["status_code"]
        == 200
    )

    batch_payload = {
        "reassignments": [
            {"item_id": item_p1, "station_id": "ST02"},
            {"item_id": item_p2, "station_id": "ST02"},
            {"item_id": item_p3, "station_id": "ST02"},
        ]
    }

    # Chưa đăng nhập -> 401; Waiter hoặc Line Cook -> 403
    assert _asgi_request(db_conn, "PUT", "/api/order-items/reassign", json_body=batch_payload)["status_code"] == 401
    assert _asgi_request(db_conn, "PUT", "/api/order-items/reassign", token=waiter_token, json_body=batch_payload)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", "/api/order-items/reassign", token=cook_token, json_body=batch_payload)["status_code"] == 403

    # Bếp trưởng gọi chuyển lô 3 món -> 2 món pending chuyển thành công, item_p2 (cooking) bị từ chối kèm lý do
    resp = _asgi_request(db_conn, "PUT", "/api/order-items/reassign", token=chef_token, json_body=batch_payload)
    assert resp["status_code"] == 200
    body = resp["json"]
    assert body["reassigned_count"] == 2
    assert body["rejected_count"] == 1
    assert {r["order_item_id"] for r in body["reassigned"]} == {item_p1, item_p3}
    assert body["rejected"][0]["item_id"] == item_p2
    assert body["rejected"][0]["current_status"] == "cooking"
    assert "R01" in body["rejected"][0]["reason"]

    # Trạm ST02 nhận đủ 2 món mới, trạm ST04 trống, trạm ST01 chỉ còn item_p2
    st02_items = _asgi_request(db_conn, "GET", "/api/stations/ST02/items", token=chef_token)["json"]
    st01_items = _asgi_request(db_conn, "GET", "/api/stations/ST01/items", token=chef_token)["json"]
    st04_items = _asgi_request(db_conn, "GET", "/api/stations/ST04/items", token=chef_token)["json"]
    assert {it["id"] for it in st02_items} == {item_p1, item_p3}
    assert [it["id"] for it in st01_items] == [item_p2]
    assert st04_items == []

    # API đơn lẻ cho món cooking -> 409; không tồn tại -> 404
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{item_p2}/reassign",
            token=chef_token,
            json_body={"station_id": "ST03"},
        )["status_code"]
        == 409
    )
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            "/api/order-items/99999/reassign",
            token=chef_token,
            json_body={"station_id": "ST03"},
        )["status_code"]
        == 404
    )


def test_reassign_commit_false_rollback(db_conn):
    """NFR-03: Kiểm tra commit=False rollback sạch cả OrderItem lẫn Notification."""
    confirmed = _seed_confirmed_order(db_conn)
    item_id = confirmed["items"][0]["id"]

    StationRoutingService.reassign_item(db_conn, item_id, "ST02", commit=False)
    db_conn.rollback()

    assert OrderItem.get_by_id(db_conn, item_id).station_id == "ST01"
    assert NotificationService.list_for(db_conn, role="line_cook", station_id="ST02", notif_type="item_new") == []

