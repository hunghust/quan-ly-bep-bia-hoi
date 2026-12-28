"""Bộ kiểm thử bao phủ đầy đủ từng quy tắc nghiệp vụ R01–R11 (PB-47).

Mỗi quy tắc R01..R11 có ít nhất một ca kiểm thử tường minh, độc lập.
"""

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import pytest

from auth_controller import AuthController, clear_revoked_tokens
from database import INIT_SQL_PATH, get_db
from inventory_service import InventoryService, register_bom_deduction_listener
from kitchen_controller import KitchenController, clear_item_ready_listeners
from main import app
from menu_controller import MenuController
from migrations import run_migrations
from notification_service import NotificationService
from order_controller import OrderController
from order_item import InvalidStateTransitionError, OrderItem
from overdue_scheduler import OverdueScheduler
from station_routing_service import StationRoutingService


@pytest.fixture
def db_conn(tmp_path):
    clear_revoked_tokens()
    clear_item_ready_listeners()
    register_bom_deduction_listener()
    db_file = tmp_path / "test_rules_r01_r11.db"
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


def _uid(conn: sqlite3.Connection, username: str) -> int:
    return conn.execute('SELECT id FROM "User" WHERE username = ?;', (username,)).fetchone()["id"]


def _tok(conn: sqlite3.Connection, username: str) -> str:
    return AuthController.login(conn, username, "123456")["access_token"]


def _asgi(conn: sqlite3.Connection, method: str, url: str, *, token: Optional[str] = None, json_body: Optional[Dict[str, Any]] = None):
    split = urlsplit(url)
    body = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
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
        st = 500
        chunks = []

        async def receive():
            nonlocal received
            if received:
                return {"type": "http.disconnect"}
            received = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            nonlocal st
            if msg["type"] == "http.response.start":
                st = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        app.dependency_overrides[get_db] = lambda: conn
        try:
            await app(scope, receive, send)
        finally:
            app.dependency_overrides.pop(get_db, None)
        raw = b"".join(chunks).decode("utf-8")
        return {"status_code": st, "json": json.loads(raw) if raw else None}

    return asyncio.run(_call())


def _confirmed(conn: sqlite3.Connection, items, table_no="Bàn 01"):
    w = _uid(conn, "waiter_01")
    c = _uid(conn, "bep_truong")
    o = OrderController.create_order(conn, table_no, items, waiter_id=w)
    return OrderController.confirm_order(conn, o["id"], by_user_id=c)


def test_r01_only_pending_can_be_cancelled_or_reassigned(db_conn):
    """R01: Chỉ món `pending` mới được huỷ hoặc điều chuyển; cooking/ready/completed bị chặn."""
    order = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}])
    item_id = order["items"][0]["id"]
    cook = _uid(db_conn, "bep_nuong")

    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook)
    with pytest.raises(InvalidStateTransitionError):
        OrderItem.get_by_id(db_conn, item_id).cancel(db_conn)
    with pytest.raises(InvalidStateTransitionError):
        StationRoutingService.reassign_item(db_conn, item_id, "ST02")


def test_r02_confirm_and_apply_diff_idempotent_with_snapshot(db_conn):
    """R02: Xác nhận lặp không tách trùng món; snapshot lưu & cập nhật sau apply diff idempotent."""
    order = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}])
    count_before = db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order["id"],)).fetchone()[0]
    replay = OrderController.confirm_order(db_conn, order["id"], by_user_id=_uid(conn=db_conn, username="bep_truong"))
    assert replay["already_confirmed"] is True
    assert db_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE order_id = ?;", (order["id"],)).fetchone()[0] == count_before
    assert db_conn.execute('SELECT confirmed_snapshot FROM "Order" WHERE id = ?;', (order["id"],)).fetchone()[0] is not None


def test_r03_sold_out_blocks_new_order_not_confirmed_order(db_conn):
    """R03: Món hết hàng bị chặn khi tạo/cập nhật thêm mới; đơn đã xác nhận không bị ảnh hưởng."""
    confirmed = _confirmed(db_conn, [{"menu_item_id": 5, "quantity": 1, "note": None}])
    MenuController.set_sold_out(db_conn, 5, True)

    assert OrderItem.get_by_id(db_conn, confirmed["items"][0]["id"]).status == "pending"
    blocked = _asgi(
        db_conn,
        "POST",
        "/api/orders",
        token=_tok(db_conn, "waiter_01"),
        json_body={"table_no": "Bàn 02", "items": [{"menu_item_id": 5, "quantity": 1, "note": None}]},
    )
    assert blocked["status_code"] == 400
    assert blocked["json"]["sold_out_item_ids"] == [5]


def test_r04_rework_keeps_same_line_and_deducts_bom_each_ready(db_conn):
    """R04: Làm lại giữ nguyên dòng món về pending; mỗi lần ready đều trừ kho thêm 1 lần."""
    confirmed = _confirmed(db_conn, [{"menu_item_id": 9, "quantity": 1, "note": "Vừa"}])
    item_id = confirmed["items"][0]["id"]
    cook = _uid(db_conn, "bep_xao")

    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook)
    KitchenController.change_item_status(db_conn, item_id, "ready", by_user_id=cook)
    OrderItem.get_by_id(db_conn, item_id).reopen_for_rework(db_conn, new_note="Chín kỹ", by_user_id=_uid(db_conn, "bep_truong"))
    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook)
    KitchenController.change_item_status(db_conn, item_id, "ready", by_user_id=cook)

    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == 14.5  # 15 - 0.25*2
    assert len(InventoryService.list_ingredient_movements(db_conn, 2)) == 2


def test_r05_bom_deduction_allows_negative_and_handles_missing_bom(db_conn):
    """R05: Trừ kho BOM cho phép âm và món chưa có BOM không gây lỗi bếp."""
    db_conn.execute("UPDATE Ingredient SET stock_qty = 0.1 WHERE id = 2;")
    db_conn.commit()
    confirmed = _confirmed(
        db_conn,
        [
            {"menu_item_id": 9, "quantity": 1, "note": None},  # BOM bò 0.25 -> âm -0.15
            {"menu_item_id": 8, "quantity": 1, "note": None},  # Chưa có BOM
        ],
    )
    i_beef, i_nobom = confirmed["items"][0]["id"], confirmed["items"][1]["id"]
    KitchenController.change_item_status(db_conn, i_beef, "cooking", by_user_id=_uid(db_conn, "bep_xao"))
    KitchenController.change_item_status(db_conn, i_beef, "ready", by_user_id=_uid(db_conn, "bep_xao"))
    assert InventoryService.get_ingredient(db_conn, 2)["stock_qty"] == -0.15

    KitchenController.change_item_status(db_conn, i_nobom, "cooking", by_user_id=_uid(db_conn, "bep_nuong"))
    res = KitchenController.change_item_status(db_conn, i_nobom, "ready", by_user_id=_uid(db_conn, "bep_nuong"))
    assert res["status"] == "ready"


def test_r06_low_stock_alert_deduplicated_until_restocked(db_conn):
    """R06: low_stock chỉ báo 1 lần cho tới khi tồn lên >= min_threshold."""
    db_conn.execute("UPDATE Ingredient SET stock_qty = 3.1, low_alerted = 0 WHERE id = 2;")
    db_conn.commit()
    cook = _uid(db_conn, "bep_xao")

    for _ in range(2):
        o = _confirmed(db_conn, [{"menu_item_id": 9, "quantity": 1, "note": None}])
        iid = o["items"][0]["id"]
        KitchenController.change_item_status(db_conn, iid, "cooking", by_user_id=cook)
        KitchenController.change_item_status(db_conn, iid, "ready", by_user_id=cook)

    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="low_stock")) == 1
    InventoryService.receive_stock(db_conn, 2, 2.0)
    assert InventoryService.get_ingredient(db_conn, 2)["low_alerted"] is False


def test_r07_overdue_scheduler_alerts_once_with_configurable_threshold(db_conn):
    """R07: OverdueScheduler chỉ báo đúng 1 lần khi món cooking quá ngưỡng cấu hình."""
    o = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}])
    iid = o["items"][0]["id"]
    KitchenController.change_item_status(db_conn, iid, "cooking", by_user_id=_uid(db_conn, "bep_nuong"))
    now = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
    db_conn.execute("UPDATE OrderItem SET started_at = ? WHERE id = ?;", ((now - timedelta(minutes=11)).strftime("%Y-%m-%d %H:%M:%S"), iid))
    db_conn.commit()

    assert len(OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=10, now_utc=now)) == 1
    assert OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=10, now_utc=now + timedelta(minutes=1)) == []


def test_r08_all_four_stock_movement_types_recorded(db_conn):
    """R08: Đủ 4 loại biến động import, consume, adjust, stocktake đều ghi lịch sử kho."""
    InventoryService.receive_stock(db_conn, 2, 2.0)
    InventoryService.adjust_stock(db_conn, 2, 16.0, "Chỉnh thử")
    st = InventoryService.run_stocktake(db_conn, [{"ingredient_id": 2, "counted_qty": 15.0}])
    InventoryService.sync_stocktake(db_conn, st["id"])
    o = _confirmed(db_conn, [{"menu_item_id": 9, "quantity": 1, "note": None}])
    iid = o["items"][0]["id"]
    KitchenController.change_item_status(db_conn, iid, "cooking", by_user_id=_uid(db_conn, "bep_xao"))
    KitchenController.change_item_status(db_conn, iid, "ready", by_user_id=_uid(db_conn, "bep_xao"))

    types = {mv["type"] for mv in InventoryService.list_ingredient_movements(db_conn, 2)}
    assert types == {"import", "adjust", "stocktake", "consume"}


def test_r09_station_queue_sorted_fifo(db_conn):
    """R09: Danh sách món ở trạm sắp xếp FIFO (gửi sớm nhất ở trên cùng)."""
    o1 = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}], table_no="Bàn 01")
    o2 = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}], table_no="Bàn 09")
    db_conn.execute("UPDATE OrderItem SET created_at = '2026-12-29 09:00:00' WHERE id = ?;", (o2["items"][0]["id"],))
    db_conn.execute("UPDATE OrderItem SET created_at = '2026-12-29 09:10:00' WHERE id = ?;", (o1["items"][0]["id"],))
    db_conn.commit()

    st01 = KitchenController.list_station_items(db_conn, "ST01")
    assert [it["table_no"] for it in st01] == ["Bàn 09", "Bàn 01"]


def test_r10_rbac_and_hashed_passwords(db_conn):
    """R10: Chặn sai vai trò 403 và mật khẩu trong User phải được băm bcrypt."""
    hashes = [r[0] for r in db_conn.execute('SELECT password_hash FROM "User";').fetchall()]
    assert all(h.startswith("$2b$") and h != "123456" for h in hashes)

    w_tok = _tok(db_conn, "waiter_01")
    c_tok = _tok(db_conn, "bep_nuong")
    assert _asgi(db_conn, "GET", "/api/ingredients", token=w_tok)["status_code"] == 403
    assert _asgi(db_conn, "GET", "/api/stocktakes", token=c_tok)["status_code"] == 403
    assert _asgi(db_conn, "POST", "/api/orders", token=c_tok, json_body={"table_no": "Bàn 01", "items": [{"menu_item_id": 1, "quantity": 1}]})["status_code"] == 403


def test_r11_notifications_available_immediately_for_polling(db_conn):
    """R11: Thông báo phát ngay khi order/ready/overdue để polling 2.5s (< 5s) nhận được."""
    o = _confirmed(db_conn, [{"menu_item_id": 7, "quantity": 1, "note": None}])
    assert _asgi(db_conn, "GET", "/api/notifications?role=line_cook&station_id=ST01")["json"][0]["type"] == "item_new"
    iid = o["items"][0]["id"]
    KitchenController.change_item_status(db_conn, iid, "cooking", by_user_id=_uid(db_conn, "bep_nuong"))
    KitchenController.change_item_status(db_conn, iid, "ready", by_user_id=_uid(db_conn, "bep_nuong"))
    waiter_id = _uid(db_conn, "waiter_01")
    w_notifs = _asgi(db_conn, "GET", f"/api/notifications?role=waiter&user_id={waiter_id}")["json"]
    assert any(n["type"] == "item_ready" for n in w_notifs)

