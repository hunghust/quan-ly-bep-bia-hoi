"""Unit tests cho OverdueScheduler (PB-34, R07, R11, R04, NFR-03).

Bao phủ:
- Món đang `cooking` chưa đủ 10 phút -> không cảnh báo, `overdue_alerted = 0`.
- Món đang `cooking` quá 10 phút -> đặt `overdue_alerted = 1` và phát `item_overdue`
  tới ĐÚNG trạm `line_cook` (không lộ sang trạm khác) lẫn `head_chef` (R11).
- Quét lặp lại -> không phát trùng thông báo (R07).
- Món ở `pending`, `ready`, `completed`, `cancelled` -> không cảnh báo.
- Món làm lại (`reopen_for_rework`, R04) reset `overdue_alerted = 0` -> quá hạn lần sau vẫn báo lại.
- Ngưỡng thời gian cấu hình linh hoạt (`threshold_minutes`) và rollback `commit=False` (NFR-03).
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from database import INIT_SQL_PATH
from kitchen_controller import KitchenController
from migrations import run_migrations
from notification_service import NotificationService
from order_controller import OrderController
from order_item import OrderItem
from overdue_scheduler import OverdueScheduler


@pytest.fixture
def db_conn(tmp_path):
    db_file = tmp_path / "test_overdue.db"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    run_migrations(conn)
    yield conn
    conn.close()


def _get_user_id(conn: sqlite3.Connection, username: str) -> int:
    return conn.execute('SELECT id FROM "User" WHERE username = ?;', (username,)).fetchone()["id"]


def _seed_confirmed_order(conn: sqlite3.Connection):
    waiter_id = _get_user_id(conn, "waiter_01")
    chef_id = _get_user_id(conn, "bep_truong")
    order = OrderController.create_order(
        conn,
        "Bàn 06",
        [
            {"menu_item_id": 7, "quantity": 2, "note": "Ít cay"},  # ST01
            {"menu_item_id": 5, "quantity": 1, "note": None},       # ST04
            {"menu_item_id": 9, "quantity": 1, "note": None},       # ST02
        ],
        waiter_id=waiter_id,
    )
    return OrderController.confirm_order(conn, order["id"], by_user_id=chef_id)


def test_scan_alerts_only_overdue_cooking_items_once_r07_r11(db_conn):
    """PB-34 / R07 / R11: Chỉ báo đúng 1 lần cho món cooking quá hạn tới đúng trạm & Bếp trưởng."""
    confirmed = _seed_confirmed_order(db_conn)
    item_overdue = confirmed["items"][0]["id"]      # ST01 -> cooking 12m
    item_fresh_cook = confirmed["items"][1]["id"]   # ST04 -> cooking 5m
    item_pending = confirmed["items"][2]["id"]      # ST02 -> pending

    cook_st01 = _get_user_id(db_conn, "bep_nuong")
    cook_st04 = _get_user_id(db_conn, "bep_chien")

    KitchenController.change_item_status(db_conn, item_overdue, "cooking", by_user_id=cook_st01)
    KitchenController.change_item_status(db_conn, item_fresh_cook, "cooking", by_user_id=cook_st04)

    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
    twelve_min_ago = (now - timedelta(minutes=12)).strftime("%Y-%m-%d %H:%M:%S")
    five_min_ago = (now - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    db_conn.execute("UPDATE OrderItem SET started_at = ? WHERE id = ?;", (twelve_min_ago, item_overdue))
    db_conn.execute("UPDATE OrderItem SET started_at = ? WHERE id = ?;", (five_min_ago, item_fresh_cook))
    db_conn.commit()

    # Lần quét 1: chỉ báo món item_overdue
    alerted = OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=10.0, now_utc=now)
    assert len(alerted) == 1
    assert alerted[0]["order_item_id"] == item_overdue
    assert alerted[0]["station_id"] == "ST01"
    assert "Quá giờ" in alerted[0]["message"]

    assert OrderItem.get_by_id(db_conn, item_overdue).overdue_alerted == 1
    assert OrderItem.get_by_id(db_conn, item_fresh_cook).overdue_alerted == 0
    assert OrderItem.get_by_id(db_conn, item_pending).overdue_alerted == 0

    # Đúng trạm ST01 và head_chef nhận được; ST04 / ST02 / waiter không bị nhận nhầm
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST01", notif_type="item_overdue")) == 1
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="item_overdue")) == 1
    assert len(NotificationService.list_for(db_conn, role="line_cook", station_id="ST04", notif_type="item_overdue")) == 0
    assert len(NotificationService.list_for(db_conn, role="waiter", notif_type="item_overdue")) == 0

    # Lần quét 2: R07 không được gửi trùng
    alerted_again = OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=10.0, now_utc=now + timedelta(minutes=2))
    assert alerted_again == []
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="item_overdue")) == 1

    # Chuyển sang ready và quét tiếp -> không báo thêm
    KitchenController.change_item_status(db_conn, item_fresh_cook, "ready", by_user_id=cook_st04)
    assert OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=1.0, now_utc=now + timedelta(minutes=10)) == []


def test_rework_resets_overdue_flag_and_alerts_again_r04(db_conn):
    """R04 + R07: Sau khi làm lại, món reset overdue_alerted = 0 nên quá hạn lượt nấu mới vẫn cảnh báo."""
    confirmed = _seed_confirmed_order(db_conn)
    item_id = confirmed["items"][0]["id"]  # ST01
    cook_st01 = _get_user_id(db_conn, "bep_nuong")
    chef_id = _get_user_id(db_conn, "bep_truong")

    now = datetime(2026, 12, 29, 13, 0, 0, tzinfo=timezone.utc)
    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook_st01)
    db_conn.execute(
        "UPDATE OrderItem SET started_at = ? WHERE id = ?;",
        ((now - timedelta(minutes=11)).strftime("%Y-%m-%d %H:%M:%S"), item_id),
    )
    db_conn.commit()

    assert len(OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=10.0, now_utc=now)) == 1
    assert OrderItem.get_by_id(db_conn, item_id).overdue_alerted == 1

    # Làm lại theo R04 -> reset về pending và overdue_alerted = 0
    OrderItem.get_by_id(db_conn, item_id).reopen_for_rework(db_conn, new_note="Nướng kỹ hơn", by_user_id=chef_id)
    assert OrderItem.get_by_id(db_conn, item_id).overdue_alerted == 0

    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook_st01)
    db_conn.execute(
        "UPDATE OrderItem SET started_at = ? WHERE id = ?;",
        ((now + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S"), item_id),
    )
    db_conn.commit()

    second_alert = OverdueScheduler.scan_overdue_items(
        db_conn,
        threshold_minutes=10.0,
        now_utc=now + timedelta(minutes=26),
    )
    assert len(second_alert) == 1
    assert len(NotificationService.list_for(db_conn, role="head_chef", notif_type="item_overdue")) == 2


def test_overdue_custom_threshold_and_commit_false_rollback(db_conn):
    """PB-34 & NFR-03: Kiểm tra ngưỡng cấu hình được, validation và rollback commit=False."""
    confirmed = _seed_confirmed_order(db_conn)
    item_id = confirmed["items"][0]["id"]
    cook_st01 = _get_user_id(db_conn, "bep_nuong")
    KitchenController.change_item_status(db_conn, item_id, "cooking", by_user_id=cook_st01)

    now = datetime(2026, 12, 29, 14, 0, 0, tzinfo=timezone.utc)
    db_conn.execute(
        "UPDATE OrderItem SET started_at = ? WHERE id = ?;",
        ((now - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S"), item_id),
    )
    db_conn.commit()

    with pytest.raises(ValueError):
        OverdueScheduler.scan_overdue_items(db_conn, threshold_minutes=0)

    # Rollback khi commit=False
    alerted = OverdueScheduler.scan_overdue_items(
        db_conn,
        threshold_minutes=0.25,  # 15 giây
        now_utc=now,
        commit=False,
    )
    assert len(alerted) == 1
    db_conn.rollback()

    assert OrderItem.get_by_id(db_conn, item_id).overdue_alerted == 0
    assert NotificationService.list_for(db_conn, role="head_chef", notif_type="item_overdue") == []

