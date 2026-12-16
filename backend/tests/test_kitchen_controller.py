"""Unit tests & ASGI HTTP API tests cho KitchenController (PB-15, PB-16, PB-17, PB-18).

Bao phủ:
- PB-15 (R09): Đầu bếp trạm lấy danh sách món đúng trạm mình theo thứ tự FIFO (`created_at ASC`),
  sai trạm -> 403, trạm không tồn tại -> 404. Bếp trưởng xem được bất kỳ trạm nào.
- PB-16 (UC05 5.1): Đầu bếp bấm Nhận món (`pending -> cooking`), lưu `started_at`, ghi log.
- PB-17 (UC05 5.2, R11): Đầu bếp bấm Hoàn thành (`cooking -> ready`), lưu `ready_at`, ghi log,
  bắn thông báo `item_ready` tới ĐÚNG Waiter tạo đơn, và kích hoạt listener hook `item_ready`.
- PB-18 (UC05 5.3): Waiter xem `GET /api/order-items/ready` của riêng mình và bấm Đã bưng
  (`ready -> completed`), lưu `completed_at`, món rời khỏi danh sách ready.
- R10 & NFR-02 & NFR-05 & NFR-06: Phân quyền theo vai trò/sở hữu, từ chối nhảy cóc (409),
  và rollback sạch khi dùng `commit=False`.
"""

import asyncio
import json
import sqlite3
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from kitchen_controller import (
    KitchenController,
    clear_item_ready_listeners,
    register_item_ready_listener,
)
from main import app
from notification_service import NotificationService
from order_controller import OrderController
from order_item import OrderItem


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    clear_revoked_tokens()
    clear_item_ready_listeners()
    db_file = tmp_path / "test_kitchen_controller.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    yield conn
    clear_item_ready_listeners()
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
    """Gửi HTTP request qua FastAPI ASGI app để kiểm tra end-to-end routing & phân quyền."""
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


def _seed_confirmed_orders(conn: sqlite3.Connection):
    """Tạo 2 order từ waiter_01 và waiter_02 rồi để Bếp trưởng xác nhận tách trạm."""
    w1_id = conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    w2_id = conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_02",)).fetchone()["id"]
    chef_id = conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_truong",)).fetchone()["id"]

    # Đơn 1 (waiter_01): Món 7 -> ST01, Món 1 -> ST03
    o1 = OrderController.create_order(
        conn,
        "Bàn 02",
        [
            {"menu_item_id": 7, "quantity": 2, "note": "Cháy cạnh"},
            {"menu_item_id": 1, "quantity": 1, "note": "Ít bọt"},
        ],
        waiter_id=w1_id,
    )
    # Đơn 2 (waiter_02): Món 8 -> ST01 (gửi sau đơn 1 để test FIFO R09)
    o2 = OrderController.create_order(
        conn,
        "Bàn 05",
        [{"menu_item_id": 8, "quantity": 1, "note": "Không hành"}],
        waiter_id=w2_id,
    )

    c1 = OrderController.confirm_order(conn, o1["id"], by_user_id=chef_id)
    c2 = OrderController.confirm_order(conn, o2["id"], by_user_id=chef_id)
    return {
        "w1_id": w1_id,
        "w2_id": w2_id,
        "o1": c1,
        "o2": c2,
    }


def test_station_items_fifo_and_role_isolation_pb15(db_conn):
    """PB-15 / R09 / R10: Đầu bếp chỉ xem đúng trạm mình theo FIFO; Bếp trưởng xem tất cả trạm."""
    seeded = _seed_confirmed_orders(db_conn)
    st01_items_expected = [
        seeded["o1"]["items"][0]["id"],  # Bàn 02 (sớm hơn)
        seeded["o2"]["items"][0]["id"],  # Bàn 05 (muộn hơn)
    ]

    # Điều chỉnh timestamp để kiểm chứng chắc chắn thứ tự FIFO R09
    db_conn.execute(
        "UPDATE OrderItem SET created_at = '2026-12-06 10:00:00' WHERE id = ?;",
        (st01_items_expected[0],),
    )
    db_conn.execute(
        "UPDATE OrderItem SET created_at = '2026-12-06 10:05:00' WHERE id = ?;",
        (st01_items_expected[1],),
    )
    db_conn.commit()

    cook_nuong_token = _login_token(db_conn, "bep_nuong")  # ST01
    chef_token = _login_token(db_conn, "bep_truong")
    waiter_token = _login_token(db_conn, "waiter_01")

    # Đầu bếp nướng xem ST01 -> trả 200 theo FIFO (Bàn 02 trước, Bàn 05 sau)
    resp_st01 = _asgi_request(db_conn, "GET", "/api/stations/ST01/items", token=cook_nuong_token)
    assert resp_st01["status_code"] == 200
    assert [it["id"] for it in resp_st01["json"]] == st01_items_expected
    assert resp_st01["json"][0]["table_no"] == "Bàn 02"
    assert resp_st01["json"][1]["table_no"] == "Bàn 05"

    # Đầu bếp nướng cố xem trạm ST03 -> 403
    assert _asgi_request(db_conn, "GET", "/api/stations/ST03/items", token=cook_nuong_token)["status_code"] == 403

    # Waiter cố xem màn hình trạm bếp -> 403
    assert _asgi_request(db_conn, "GET", "/api/stations/ST01/items", token=waiter_token)["status_code"] == 403

    # Bếp trưởng xem được cả ST01 lẫn ST03 (PB-16 / MH-B2) và API 1-call /api/stations/board
    assert len(_asgi_request(db_conn, "GET", "/api/stations/ST01/items", token=chef_token)["json"]) == 2
    assert len(_asgi_request(db_conn, "GET", "/api/stations/ST03/items", token=chef_token)["json"]) == 1
    board_resp = _asgi_request(db_conn, "GET", "/api/stations/board", token=chef_token)
    assert board_resp["status_code"] == 200
    assert len(board_resp["json"]["ST01"]) == 2
    assert len(board_resp["json"]["ST03"]) == 1
    assert _asgi_request(db_conn, "GET", "/api/stations/board", token=cook_nuong_token)["status_code"] == 403

    # Trạm không tồn tại -> 404
    assert _asgi_request(db_conn, "GET", "/api/stations/ST99/items", token=chef_token)["status_code"] == 404


def test_cooking_ready_completed_full_lifecycle_notifications_and_hooks(db_conn):
    """PB-16, PB-17, PB-18: Đầy đủ luồng pending -> cooking -> ready -> completed + hook + notify."""
    seeded = _seed_confirmed_orders(db_conn)
    st01_item_id = seeded["o1"]["items"][0]["id"]  # Bàn 02 của waiter_01
    st03_item_id = seeded["o1"]["items"][1]["id"]  # Quầy bia của waiter_01

    ready_events = []
    register_item_ready_listener(
        lambda conn, item, by_uid: ready_events.append((item.id, item.menu_item_id, item.quantity, by_uid))
    )

    cook_nuong_token = _login_token(db_conn, "bep_nuong")  # ST01
    waiter1_token = _login_token(db_conn, "waiter_01")
    waiter2_token = _login_token(db_conn, "waiter_02")
    chef_token = _login_token(db_conn, "bep_truong")

    # Sai chuyển trạng thái: đang pending chưa nấu mà Waiter đòi completed -> 409 Conflict
    skip_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/order-items/{st01_item_id}/status",
        token=waiter1_token,
        json_body={"status": "completed"},
    )
    assert skip_resp["status_code"] == 409
    assert "pending" in skip_resp["json"]["detail"]

    # Đầu bếp nướng bấm vào món của ST03 -> 403
    cross_station = _asgi_request(
        db_conn,
        "PUT",
        f"/api/order-items/{st03_item_id}/status",
        token=cook_nuong_token,
        json_body={"status": "cooking"},
    )
    assert cross_station["status_code"] == 403

    # Bếp trưởng hoặc Waiter cố bấm cooking -> 403 (R10)
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{st01_item_id}/status",
            token=chef_token,
            json_body={"status": "cooking"},
        )["status_code"]
        == 403
    )

    # PB-16: Đầu bếp nướng bấm "Nhận món" (pending -> cooking)
    cook_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/order-items/{st01_item_id}/status",
        token=cook_nuong_token,
        json_body={"status": "cooking"},
    )
    assert cook_resp["status_code"] == 200
    assert cook_resp["json"]["status"] == "cooking"
    assert cook_resp["json"]["started_at"] is not None

    # PB-17: Đầu bếp nướng bấm "Hoàn thành" (cooking -> ready)
    ready_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/order-items/{st01_item_id}/status",
        token=cook_nuong_token,
        json_body={"status": "ready"},
    )
    assert ready_resp["status_code"] == 200
    assert ready_resp["json"]["status"] == "ready"
    assert ready_resp["json"]["ready_at"] is not None

    # Kiểm tra hook sự kiện `item_ready` cho module Kho (6.5) đã được phát đúng 1 lần
    assert len(ready_events) == 1
    assert ready_events[0][0] == st01_item_id
    assert ready_events[0][1] == 7
    assert ready_events[0][2] == 2

    # R11: Chỉ waiter_01 nhận thông báo `item_ready`; waiter_02 không nhận nhầm
    w1_notifs = NotificationService.list_for(
        db_conn, role="waiter", user_id=seeded["w1_id"], notif_type="item_ready"
    )
    w2_notifs = NotificationService.list_for(
        db_conn, role="waiter", user_id=seeded["w2_id"], notif_type="item_ready"
    )
    assert len(w1_notifs) == 1
    assert w1_notifs[0].to_dict()["data"]["table_no"] == "Bàn 02"
    assert w2_notifs == []

    # PB-18: GET /api/order-items/ready chỉ trả món ready của đúng Waiter tạo đơn
    w1_ready = _asgi_request(db_conn, "GET", "/api/order-items/ready", token=waiter1_token)
    w2_ready = _asgi_request(db_conn, "GET", "/api/order-items/ready", token=waiter2_token)
    assert w1_ready["status_code"] == 200
    assert [it["id"] for it in w1_ready["json"]] == [st01_item_id]
    assert w2_ready["json"] == []

    # waiter_02 không thể bấm "Đã bưng" món của waiter_01 -> 403
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{st01_item_id}/status",
            token=waiter2_token,
            json_body={"status": "completed"},
        )["status_code"]
        == 403
    )

    # waiter_01 bấm "Đã bưng" -> completed & rời khỏi cả danh sách ready lẫn KDS trạm
    comp_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/order-items/{st01_item_id}/status",
        token=waiter1_token,
        json_body={"status": "completed"},
    )
    assert comp_resp["status_code"] == 200
    assert comp_resp["json"]["status"] == "completed"
    assert comp_resp["json"]["completed_at"] is not None

    assert _asgi_request(db_conn, "GET", "/api/order-items/ready", token=waiter1_token)["json"] == []
    remaining_st01 = _asgi_request(db_conn, "GET", "/api/stations/ST01/items", token=cook_nuong_token)["json"]
    assert all(it["id"] != st01_item_id for it in remaining_st01)

    # NFR-05: ItemStatusLog ghi đầy đủ 5 bước (NULL -> awaiting_confirm -> pending -> cooking -> ready -> completed)
    logs = OrderItem.get_by_id(db_conn, st01_item_id).get_logs(db_conn)
    assert [entry["to_status"] for entry in logs] == [
        "awaiting_confirm",
        "pending",
        "cooking",
        "ready",
        "completed",
    ]


def test_kitchen_commit_false_rollback_and_invalid_inputs(db_conn):
    """NFR-03: Kiểm tra commit=False rollback sạch cả OrderItem lẫn Notification `item_ready`."""
    seeded = _seed_confirmed_orders(db_conn)
    st01_item_id = seeded["o1"]["items"][0]["id"]
    cook_id = db_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_nuong",)).fetchone()["id"]

    KitchenController.changeItemStatus(db_conn, st01_item_id, "cooking", by_user_id=cook_id, commit=True)
    KitchenController.change_item_status(db_conn, st01_item_id, "ready", by_user_id=cook_id, commit=False)
    db_conn.rollback()

    reloaded = OrderItem.get_by_id(db_conn, st01_item_id)
    assert reloaded.status == "cooking"
    assert reloaded.ready_at is None
    assert NotificationService.list_for(db_conn, role="waiter", user_id=seeded["w1_id"], notif_type="item_ready") == []

    # Invalid target status -> 400; non-existent item -> 404
    cook_token = _login_token(db_conn, "bep_nuong")
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/order-items/{st01_item_id}/status",
            token=cook_token,
            json_body={"status": "invalid_status"},
        )["status_code"]
        == 400
    )
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            "/api/order-items/99999/status",
            token=cook_token,
            json_body={"status": "cooking"},
        )["status_code"]
        == 404
    )

