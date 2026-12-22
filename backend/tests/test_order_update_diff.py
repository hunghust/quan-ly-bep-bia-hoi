"""Unit tests & ASGI HTTP API tests cho cập nhật đơn và áp dụng diff (PB-21, PB-26..PB-29).

Bao phủ:
- Đơn vị tính diff 3 nhóm (`added`, `cancelled`, `note_changed`) gồm cả món bị lược bỏ.
- Ngoại lệ A2: Waiter cập nhật đơn `awaiting_confirm` -> ghi đè trực tiếp & báo `order_updated`.
- Kịch bản 3.2 (PB-21) & R03: Đơn `confirmed` tạo/upsert `OrderUpdateRequest`, chỉ chặn món hết hàng
  khi THÊM MỚI, không ảnh hưởng các `OrderItem` đang chạy dưới bếp.
- Kịch bản 4.3 (PB-26..PB-29):
  + PB-27: Thêm món mới tách thẳng về trạm mặc định ở `pending` và báo `item_new`.
  + PB-28: Huỷ món `pending` thành công; huỷ món `cooking`/`ready`/`completed` bị từ chối,
    giữ nguyên trạng thái và báo `item_cancel_rejected` tới CẢ Bếp trưởng và đúng Waiter (R01, R11).
  + PB-29: Sửa ghi chú/số lượng/làm lại (kể cả xoá trắng ghi chú) đưa món về `pending`,
    reset mốc giờ & `overdue_alerted`, giữ lịch sử `ItemStatusLog`, báo `item_new` tới trạm (R04).
- Quy tắc R02: Cập nhật `Order.confirmed_snapshot` sau apply; gọi `apply` lặp lại idempotent.
- Quy tắc R10 & NFR-02: Phân quyền `401`/`403`/`404` và sở hữu đơn theo Waiter.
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
from migrations import run_migrations
from notification_service import NotificationService
from order_controller import OrderController
from order_item import OrderItem
from station_routing_service import StationRoutingService


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi test từ init_db.sql + migrations Sprint 2."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_order_update_diff.db"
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


def _create_confirmed_order(conn: sqlite3.Connection, table_no: str = "Bàn 05"):
    waiter_id = _get_user_id(conn, "waiter_01")
    chef_id = _get_user_id(conn, "bep_truong")
    order = OrderController.create_order(
        conn,
        table_no,
        [
            {"menu_item_id": 7, "quantity": 1, "note": "Ít cay"},      # ST01
            {"menu_item_id": 8, "quantity": 2, "note": "Không hành"},  # ST01
            {"menu_item_id": 5, "quantity": 1, "note": "Giòn"},        # ST04
            {"menu_item_id": 9, "quantity": 1, "note": "Ít mặn"},      # ST02
            {"menu_item_id": 1, "quantity": 1, "note": "Cay vừa"},     # ST03
        ],
        waiter_id=waiter_id,
    )
    return OrderController.confirm_order(conn, order["id"], by_user_id=chef_id)


def test_compute_order_diff_three_groups_and_omitted_cancel():
    """Unit test PB-26: So khớp snapshot và đề xuất thành added, cancelled, note_changed."""
    snapshot_items = [
        {"order_item_id": 10, "menu_item_id": 1, "dish_name": "Món A", "quantity": 1, "note": "Ít cay", "station_id": "ST01", "status": "pending"},
        {"order_item_id": 11, "menu_item_id": 2, "dish_name": "Món B", "quantity": 2, "note": None, "station_id": "ST02", "status": "cooking"},
        {"order_item_id": 12, "menu_item_id": 3, "dish_name": "Món C", "quantity": 1, "note": "Giòn", "station_id": "ST03", "status": "pending"},
        {"order_item_id": 13, "menu_item_id": 4, "dish_name": "Món D", "quantity": 1, "note": None, "station_id": "ST04", "status": "pending"},
        {"order_item_id": 14, "menu_item_id": 5, "dish_name": "Món đã huỷ", "quantity": 1, "note": None, "station_id": "ST01", "status": "cancelled"},
    ]
    proposed_items = [
        {"order_item_id": 10, "menu_item_id": 1, "quantity": 1, "note": "  Ít cay  "},  # unchanged
        {"order_item_id": 11, "menu_item_id": 2, "quantity": 3, "note": "Không hành"},  # qty + note changed
        {"order_item_id": 12, "menu_item_id": 3, "quantity": 1, "note": "Giòn", "cancel": True},  # explicit cancel
        # order_item_id 13 vắng mặt -> implicit cancel
        {"menu_item_id": 7, "quantity": 2, "note": "Thêm mới"},  # added
        {"menu_item_id": 8, "quantity": 1, "note": "Bỏ nháp", "cancel": True},  # ignored draft cancel
    ]

    diff = StationRoutingService.compute_order_diff(
        snapshot_items,
        proposed_items,
        menu_names={7: {"name": "Cánh gà nướng", "default_station_id": "ST01"}},
    )

    assert len(diff["added"]) == 1
    assert diff["added"][0]["menu_item_id"] == 7
    assert diff["added"][0]["dish_name"] == "Cánh gà nướng"
    assert diff["added"][0]["default_station_id"] == "ST01"

    assert {c["order_item_id"] for c in diff["cancelled"]} == {12, 13}
    assert len(diff["note_changed"]) == 1
    assert diff["note_changed"][0]["order_item_id"] == 11
    assert diff["note_changed"][0]["old_quantity"] == 2
    assert diff["note_changed"][0]["new_quantity"] == 3
    assert diff["note_changed"][0]["note_changed"] is True
    assert diff["note_changed"][0]["quantity_changed"] is True


def test_update_awaiting_confirm_order_overwrites_and_notifies_a2(db_conn):
    """Ngoại lệ A2 (PB-21): Đơn awaiting_confirm được ghi đè trực tiếp & kiểm tra hết hàng (R03)."""
    waiter_token = _login_token(db_conn, "waiter_01")
    created = _asgi_request(
        db_conn,
        "POST",
        "/api/orders",
        token=waiter_token,
        json_body={
            "table_no": "Bàn 02",
            "items": [
                {"menu_item_id": 1, "quantity": 1, "note": "Ít cay"},
                {"menu_item_id": 2, "quantity": 2, "note": None},
            ],
        },
    )
    assert created["status_code"] == 201
    order_id = created["json"]["id"]
    first_item_id = created["json"]["items"][0]["id"]

    # Huỷ hết toàn bộ món -> 400
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/orders/{order_id}",
            token=waiter_token,
            json_body={
                "items": [{"order_item_id": first_item_id, "menu_item_id": 1, "quantity": 1, "cancel": True}]
            },
        )["status_code"]
        == 400
    )

    # Báo hết món 7 -> ghi đè kèm món 7 phải bị chặn với sold_out_item_ids (R03)
    db_conn.execute("UPDATE MenuItem SET is_sold_out = 1 WHERE id = 7;")
    db_conn.commit()
    sold_out_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/orders/{order_id}",
        token=waiter_token,
        json_body={"items": [{"menu_item_id": 7, "quantity": 1, "note": None}]},
    )
    assert sold_out_resp["status_code"] == 400
    assert sold_out_resp["json"]["sold_out_item_ids"] == [7]

    # ID dòng món lạ -> 400
    assert (
        _asgi_request(
            db_conn,
            "PUT",
            f"/api/orders/{order_id}",
            token=waiter_token,
            json_body={"items": [{"order_item_id": 99999, "menu_item_id": 1, "quantity": 1}]},
        )["status_code"]
        == 400
    )

    # Ghi đè hợp lệ -> giữ awaiting_confirm, thay danh sách món & gửi thông báo order_updated
    ok_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/orders/{order_id}",
        token=waiter_token,
        json_body={
            "items": [
                {"order_item_id": first_item_id, "menu_item_id": 1, "quantity": 3, "note": "Không ớt"},
                {"menu_item_id": 5, "quantity": 1, "note": "Giòn"},
            ]
        },
    )
    assert ok_resp["status_code"] == 200
    assert ok_resp["json"]["mode"] == "overwritten"
    order_after = ok_resp["json"]["order"]
    assert order_after["status"] == "awaiting_confirm"
    assert len(order_after["items"]) == 2
    assert {it["menu_item_id"] for it in order_after["items"]} == {1, 5}
    assert all(it["status"] == "awaiting_confirm" for it in order_after["items"])

    notifs = NotificationService.list_for(db_conn, role="head_chef", notif_type="order_updated")
    assert len(notifs) == 1
    assert notifs[0].to_dict()["data"]["mode"] == "overwritten"


def test_update_confirmed_order_sold_out_only_blocks_new_items_and_upserts(db_conn):
    """PB-21, PB-26 & R03: Chặn món hết hàng chỉ với món mới, giữ nguyên bếp đang nấu & upsert 1 pending request."""
    confirmed = _create_confirmed_order(db_conn)
    order_id = confirmed["id"]
    items = confirmed["items"]
    waiter_token = _login_token(db_conn, "waiter_01")
    chef_token = _login_token(db_conn, "bep_truong")

    # Đánh dấu món 7 (đã nằm trong đơn) là hết hàng sau khi đơn confirmed
    db_conn.execute("UPDATE MenuItem SET is_sold_out = 1 WHERE id = 7;")
    db_conn.commit()

    # Gửi nguyên trạng không đổi gì -> 400
    unchanged_payload = {
        "items": [
            {
                "order_item_id": it["id"],
                "menu_item_id": it["menu_item_id"],
                "quantity": it["quantity"],
                "note": it["note"],
            }
            for it in items
        ]
    }
    assert (
        _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=waiter_token, json_body=unchanged_payload)[
            "status_code"
        ]
        == 400
    )

    # Thêm dòng mới của món 7 đã hết hàng -> 400 kèm sold_out_item_ids (R03)
    add_sold_out = {
        "items": unchanged_payload["items"] + [{"menu_item_id": 7, "quantity": 1, "note": None}]
    }
    sold_out_resp = _asgi_request(
        db_conn, "PUT", f"/api/orders/{order_id}", token=waiter_token, json_body=add_sold_out
    )
    assert sold_out_resp["status_code"] == 400
    assert sold_out_resp["json"]["sold_out_item_ids"] == [7]

    # Sửa ghi chú món 7 đang có + thêm món 6 còn hàng -> thành công
    rev1_items = [dict(x) for x in unchanged_payload["items"]]
    rev1_items[0]["note"] = "Cay nhiều"
    rev1_items.append({"menu_item_id": 6, "quantity": 1, "note": "Nóng"})
    r1 = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=waiter_token, json_body={"items": rev1_items})
    assert r1["status_code"] == 200
    assert r1["json"]["mode"] == "update_requested"
    req_id_1 = r1["json"]["update_request"]["id"]
    assert r1["json"]["update_request"]["status"] == "pending"

    # Bếp chưa bị ảnh hưởng (PB-26)
    live_items = OrderController.get_order(db_conn, order_id)["items"]
    assert len(live_items) == 5
    assert live_items[0]["note"] == "Ít cay"

    # Gửi rev 2 khi rev 1 chưa apply -> upsert đúng 1 dòng pending
    rev2_items = [dict(x) for x in rev1_items]
    rev2_items[1]["cancel"] = True
    r2 = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=waiter_token, json_body={"items": rev2_items})
    assert r2["status_code"] == 200
    req_id_2 = r2["json"]["update_request"]["id"]
    assert req_id_2 == req_id_1

    pending_list = _asgi_request(db_conn, "GET", "/api/order-updates?status=pending", token=chef_token)
    assert pending_list["status_code"] == 200
    assert len(pending_list["json"]) == 1
    diff = pending_list["json"][0]["diff"]
    assert len(diff["added"]) == 1
    assert len(diff["cancelled"]) == 1
    assert diff["cancelled"][0]["current_status"] == "pending"
    assert len(diff["note_changed"]) == 1


def test_apply_order_diff_full_pb27_pb28_pb29_and_idempotency_r02(db_conn):
    """Kịch bản 4.3 (PB-26..PB-29): Test đủ thêm mới, huỷ OK, huỷ từ chối, làm lại/xoá note, snapshot & idempotent."""
    confirmed = _create_confirmed_order(db_conn, table_no="Bàn 09")
    order_id = confirmed["id"]
    item_pending_cancel = confirmed["items"][0]     # ST01 (menu 7) -> huỷ OK
    item_cooking_cancel = confirmed["items"][1]     # ST01 (menu 8) -> cooking -> từ chối huỷ
    item_ready_cancel = confirmed["items"][2]       # ST04 (menu 5) -> ready -> từ chối huỷ
    item_cooking_clear_note = confirmed["items"][3] # ST02 (menu 9) -> cooking -> xoá trắng ghi chú
    item_completed_rework = confirmed["items"][4]   # ST03 (menu 1) -> completed -> sửa note & qty

    cook_st01 = _get_user_id(db_conn, "bep_nuong")
    cook_st02 = _get_user_id(db_conn, "bep_xao")
    cook_st03 = _get_user_id(db_conn, "bep_bia")
    cook_st04 = _get_user_id(db_conn, "bep_chien")
    waiter_id = _get_user_id(db_conn, "waiter_01")
    waiter2_id = _get_user_id(db_conn, "waiter_02")

    # Đẩy các món tới đúng trạng thái bếp thực tế
    KitchenController.change_item_status(db_conn, item_cooking_cancel["id"], "cooking", by_user_id=cook_st01)

    KitchenController.change_item_status(db_conn, item_ready_cancel["id"], "cooking", by_user_id=cook_st04)
    KitchenController.change_item_status(db_conn, item_ready_cancel["id"], "ready", by_user_id=cook_st04)

    KitchenController.change_item_status(db_conn, item_cooking_clear_note["id"], "cooking", by_user_id=cook_st02)

    KitchenController.change_item_status(db_conn, item_completed_rework["id"], "cooking", by_user_id=cook_st03)
    KitchenController.change_item_status(db_conn, item_completed_rework["id"], "ready", by_user_id=cook_st03)
    KitchenController.change_item_status(db_conn, item_completed_rework["id"], "completed", by_user_id=waiter_id)
    db_conn.execute("UPDATE OrderItem SET overdue_alerted = 1 WHERE id = ?;", (item_completed_rework["id"],))
    db_conn.commit()
    logs_before_rework = len(OrderItem.get_by_id(db_conn, item_completed_rework["id"]).get_logs(db_conn))

    waiter_token = _login_token(db_conn, "waiter_01")
    chef_token = _login_token(db_conn, "bep_truong")

    # Xóa sạch thông báo item_new cũ từ lúc confirm để assert chính xác thông báo phát mới
    db_conn.execute("DELETE FROM Notification;")
    db_conn.commit()

    # Waiter gửi yêu cầu cập nhật tổng hợp
    update_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/orders/{order_id}",
        token=waiter_token,
        json_body={
            "items": [
                {"order_item_id": item_pending_cancel["id"], "menu_item_id": 7, "quantity": 1, "cancel": True},
                {"order_item_id": item_cooking_cancel["id"], "menu_item_id": 8, "quantity": 2, "cancel": True},
                {"order_item_id": item_ready_cancel["id"], "menu_item_id": 5, "quantity": 1, "cancel": True},
                {"order_item_id": item_cooking_clear_note["id"], "menu_item_id": 9, "quantity": 1, "note": ""},
                {"order_item_id": item_completed_rework["id"], "menu_item_id": 1, "quantity": 2, "note": "Không cay, làm lại"},
                {"menu_item_id": 6, "quantity": 1, "note": "Thêm mới"},  # ST04
            ]
        },
    )
    assert update_resp["status_code"] == 200
    update_id = update_resp["json"]["update_request"]["id"]

    # Bếp trưởng áp dụng diff
    apply_resp = _asgi_request(db_conn, "PUT", f"/api/order-updates/{update_id}/apply", token=chef_token)
    assert apply_resp["status_code"] == 200
    body = apply_resp["json"]
    assert body["already_applied"] is False
    assert body["status"] == "applied"
    assert body["applied_at"] is not None

    res = body["result"]
    assert len(res["added_applied"]) == 1
    added_item = res["added_applied"][0]
    assert added_item["status"] == "pending"
    assert added_item["station_id"] == "ST04"

    assert [c["order_item_id"] for c in res["cancelled_applied"]] == [item_pending_cancel["id"]]
    assert OrderItem.get_by_id(db_conn, item_pending_cancel["id"]).status == "cancelled"

    # Huỷ bị từ chối cho cooking & ready -> giữ nguyên status & báo CẢ head_chef lẫn waiter_01 (R01, R11)
    assert {r["order_item_id"] for r in res["cancel_rejected"]} == {
        item_cooking_cancel["id"],
        item_ready_cancel["id"],
    }
    assert OrderItem.get_by_id(db_conn, item_cooking_cancel["id"]).status == "cooking"
    assert OrderItem.get_by_id(db_conn, item_ready_cancel["id"]).status == "ready"

    chef_reject_notifs = NotificationService.list_for(
        db_conn, role="head_chef", notif_type="item_cancel_rejected"
    )
    waiter1_reject_notifs = NotificationService.list_for(
        db_conn, role="waiter", user_id=waiter_id, notif_type="item_cancel_rejected"
    )
    waiter2_reject_notifs = NotificationService.list_for(
        db_conn, role="waiter", user_id=waiter2_id, notif_type="item_cancel_rejected"
    )
    assert len(chef_reject_notifs) == 2
    assert len(waiter1_reject_notifs) == 2
    assert len(waiter2_reject_notifs) == 0

    # PB-29: Món completed & cooking được mở lại về pending, reset mốc giờ, giữ log & cập nhật note/qty
    reworked_completed = OrderItem.get_by_id(db_conn, item_completed_rework["id"])
    assert reworked_completed.status == "pending"
    assert reworked_completed.quantity == 2
    assert reworked_completed.note == "Không cay, làm lại"
    assert reworked_completed.started_at is None
    assert reworked_completed.ready_at is None
    assert reworked_completed.completed_at is None
    assert reworked_completed.overdue_alerted == 0
    rework_logs = reworked_completed.get_logs(db_conn)
    assert len(rework_logs) == logs_before_rework + 1
    assert rework_logs[-1]["from_status"] == "completed"
    assert rework_logs[-1]["to_status"] == "pending"

    reworked_cleared = OrderItem.get_by_id(db_conn, item_cooking_clear_note["id"])
    assert reworked_cleared.status == "pending"
    assert reworked_cleared.note is None
    assert reworked_cleared.started_at is None

    # Thông báo item_new tới ST04 (thêm mới), ST03 (làm lại), ST02 (xoá trắng ghi chú)
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST04", notif_type="item_new")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST03", notif_type="item_new")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST02", notif_type="item_new")) == 1

    # Snapshot của Order đã được cập nhật bỏ món huỷ & thêm món mới (R02)
    snap_raw = db_conn.execute('SELECT confirmed_snapshot FROM "Order" WHERE id = ?;', (order_id,)).fetchone()[
        "confirmed_snapshot"
    ]
    snap_ids = {it["order_item_id"] for it in json.loads(snap_raw)["items"]}
    assert item_pending_cancel["id"] not in snap_ids
    assert added_item["order_item_id"] in snap_ids

    # Idempotency R02: Gọi apply lặp lại không tạo thêm item, log hay notification
    item_count_before = db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0]
    log_count_before = db_conn.execute("SELECT COUNT(*) FROM ItemStatusLog;").fetchone()[0]
    notif_count_before = db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0]

    replay_resp = _asgi_request(db_conn, "PUT", f"/api/order-updates/{update_id}/apply", token=chef_token)
    assert replay_resp["status_code"] == 200
    assert replay_resp["json"]["already_applied"] is True
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0] == item_count_before
    assert db_conn.execute("SELECT COUNT(*) FROM ItemStatusLog;").fetchone()[0] == log_count_before
    assert db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0] == notif_count_before


def test_order_update_and_apply_rbac_and_errors(db_conn):
    """Kiểm tra phân quyền 401/403/404 và validate đổi loại món trực tiếp trên dòng cũ."""
    confirmed = _create_confirmed_order(db_conn)
    order_id = confirmed["id"]
    first_item = confirmed["items"][0]

    waiter1_token = _login_token(db_conn, "waiter_01")
    waiter2_token = _login_token(db_conn, "waiter_02")
    chef_token = _login_token(db_conn, "bep_truong")
    cook_token = _login_token(db_conn, "bep_nuong")

    # Đổi menu_item_id trực tiếp trên dòng đã confirmed -> 400
    swap_resp = _asgi_request(
        db_conn,
        "PUT",
        f"/api/orders/{order_id}",
        token=waiter1_token,
        json_body={
            "items": [{"order_item_id": first_item["id"], "menu_item_id": 6, "quantity": 1, "note": None}]
        },
    )
    assert swap_resp["status_code"] == 400

    valid_payload = {"items": [{"menu_item_id": 6, "quantity": 1, "note": "Gọi thêm"}]}
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", json_body=valid_payload)["status_code"] == 401
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=chef_token, json_body=valid_payload)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=cook_token, json_body=valid_payload)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=waiter2_token, json_body=valid_payload)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", "/api/orders/99999", token=waiter1_token, json_body=valid_payload)["status_code"] == 404

    ok = _asgi_request(db_conn, "PUT", f"/api/orders/{order_id}", token=waiter1_token, json_body=valid_payload)
    update_id = ok["json"]["update_request"]["id"]

    assert _asgi_request(db_conn, "GET", f"/api/order-updates/{update_id}", token=waiter2_token)["status_code"] == 403
    assert _asgi_request(db_conn, "GET", f"/api/order-updates/{update_id}", token=cook_token)["status_code"] == 403
    assert _asgi_request(db_conn, "GET", "/api/order-updates/99999", token=chef_token)["status_code"] == 404
    assert _asgi_request(db_conn, "GET", "/api/order-updates?status=unknown", token=chef_token)["status_code"] == 400

    assert _asgi_request(db_conn, "PUT", f"/api/order-updates/{update_id}/apply", token=waiter1_token)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", f"/api/order-updates/{update_id}/apply", token=cook_token)["status_code"] == 403
    assert _asgi_request(db_conn, "PUT", "/api/order-updates/99999/apply", token=chef_token)["status_code"] == 404

    # Waiter 2 không thấy request của Waiter 1 trong danh sách
    assert _asgi_request(db_conn, "GET", "/api/order-updates", token=waiter2_token)["json"] == []
    assert len(_asgi_request(db_conn, "GET", "/api/order-updates", token=waiter1_token)["json"]) == 1


def test_apply_order_diff_commit_false_rollback_nfr03(db_conn):
    """NFR-03: Kiểm tra commit=False rollback sạch cả OrderItem, snapshot, request và notification."""
    confirmed = _create_confirmed_order(db_conn)
    order_id = confirmed["id"]
    first_item_id = confirmed["items"][0]["id"]
    waiter_id = _get_user_id(db_conn, "waiter_01")
    chef_id = _get_user_id(db_conn, "bep_truong")

    res = OrderController.updateOrder(
        db_conn,
        order_id,
        [
            {"order_item_id": first_item_id, "menu_item_id": 7, "quantity": 1, "cancel": True},
            {"menu_item_id": 6, "quantity": 1, "note": "Thử rollback"},
        ],
        actor_user_id=waiter_id,
    )
    update_id = res["update_request"]["id"]
    db_conn.execute("DELETE FROM Notification;")
    db_conn.commit()
    item_count_before = db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0]

    StationRoutingService.applyOrderDiff(db_conn, update_id, by_user_id=chef_id, commit=False)
    db_conn.rollback()

    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order_id,)).fetchone()[0] == item_count_before
    assert OrderItem.get_by_id(db_conn, first_item_id).status == "pending"
    assert db_conn.execute("SELECT status FROM OrderUpdateRequest WHERE id = ?;", (update_id,)).fetchone()["status"] == "pending"
    assert db_conn.execute("SELECT COUNT(*) FROM Notification;").fetchone()[0] == 0

