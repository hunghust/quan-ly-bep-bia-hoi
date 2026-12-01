"""Unit tests và API handler tests cho NotificationService (PB-04).

Bao phủ:
- Đủ 8 loại thông báo chuẩn của hệ thống.
- Kiểm tra ràng buộc dữ liệu đầu vào (type, target, payload, FK user/station).
- Cách ly phạm vi nhận thông báo theo vai trò, trạm bếp và người dùng cụ thể.
- Cơ chế polling (since_id, unread_only, limit, unread_count).
- Đánh dấu đã đọc đơn lẻ & hàng loạt (idempotent + kiểm tra quyền phạm vi).
- Tham gia transaction chung với commit=False / rollback.
- Tích hợp router vào FastAPI app (main.py) và xử lý mã lỗi HTTP 400/403/404.
"""

import sqlite3
import pytest
from fastapi import HTTPException

from database import INIT_SQL_PATH
from main import app
from notification_service import (
    VALID_NOTIFICATION_TYPES,
    InvalidNotificationError,
    Notification,
    NotificationAccessDeniedError,
    NotificationNotFoundError,
    NotificationService,
    get_notifications,
    get_unread_count,
    mark_all_notifications_read,
    mark_notification_read,
)


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    db_file = tmp_path / "test_notifications.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    yield conn
    conn.close()


def _get_user(conn: sqlite3.Connection, username: str) -> dict:
    row = conn.execute(
        'SELECT id, username, role, station_id FROM "User" WHERE username = ?;',
        (username,),
    ).fetchone()
    return dict(row)


def test_notify_all_eight_supported_types(db_conn):
    """PB-04: Phát được đầy đủ 8 loại thông báo chuẩn với payload JSON hoặc chuỗi."""
    waiter_01 = _get_user(db_conn, "waiter_01")

    samples = [
        ("order_new", {"role": "head_chef"}, {"order_id": 1, "table_no": "Bàn 01"}),
        ("order_updated", {"role": "head_chef"}, {"order_id": 1, "changed": 2}),
        ("item_new", {"role": "line_cook", "station_id": "ST01"}, {"item_id": 10, "name": "Chân gà nướng"}),
        ("item_ready", {"role": "waiter", "user_id": waiter_01["id"]}, {"item_id": 10, "table_no": "Bàn 01"}),
        ("item_overdue", {"role": "line_cook", "station_id": "ST01"}, {"item_id": 10, "minutes": 11}),
        ("item_cancel_rejected", {"role": "waiter", "user_id": waiter_01["id"]}, "Không thể huỷ món đang nấu"),
        ("low_stock", {"role": "head_chef"}, {"ingredient": "Mực ống tươi", "stock_qty": 1.5}),
        ("menu_changed", "waiter", {"menu_item_id": 5, "is_sold_out": True}),
    ]

    assert {t for t, _, _ in samples} == VALID_NOTIFICATION_TYPES

    created = [
        NotificationService.notify(db_conn, target, notif_type, payload)
        for notif_type, target, payload in samples
    ]

    assert len(created) == 8
    assert all(isinstance(n, Notification) and n.id > 0 for n in created)
    assert all(n.read_at is None for n in created)

    dict_payload = created[0].to_dict()
    assert dict_payload["data"] == {"order_id": 1, "table_no": "Bàn 01"}
    assert dict_payload["is_read"] is False

    text_payload = created[5].to_dict()
    assert text_payload["payload"] == "Không thể huỷ món đang nấu"
    assert text_payload["data"] is None


@pytest.mark.parametrize(
    "target,notif_type,payload",
    [
        ({"role": "head_chef"}, "unknown_type", {"msg": "x"}),
        ({"role": "admin"}, "order_new", {"msg": "x"}),
        ({}, "order_new", {"msg": "x"}),
        ({"role": "waiter"}, "order_new", ""),
        ({"role": "waiter"}, "order_new", "   "),
        ({"role": "waiter"}, "order_new", {}),
        ({"role": "waiter"}, "order_new", None),
        ({"role": "waiter", "user_id": 99999}, "item_ready", {"msg": "x"}),
        ({"role": "line_cook", "station_id": "ST99"}, "item_new", {"msg": "x"}),
    ],
)
def test_notify_rejects_invalid_inputs(db_conn, target, notif_type, payload):
    """Từ chối loại thông báo sai, target thiếu/không tồn tại hoặc payload rỗng."""
    with pytest.raises(InvalidNotificationError):
        NotificationService.notify(db_conn, target, notif_type, payload)


def test_notification_isolation_by_role_station_and_user(db_conn):
    """Đảm bảo thông báo chỉ đến đúng vai trò, đúng trạm bếp và đúng người nhận."""
    chef = _get_user(db_conn, "bep_truong")
    cook_st01 = _get_user(db_conn, "bep_nuong")
    cook_st02 = _get_user(db_conn, "bep_xao")
    waiter_01 = _get_user(db_conn, "waiter_01")
    waiter_02 = _get_user(db_conn, "waiter_02")

    # 1. Order mới -> chỉ head_chef
    NotificationService.notify(db_conn, {"role": "head_chef"}, "order_new", {"table": "Bàn 01"})
    # 2. Món mới trạm ST01 -> chỉ line_cook ở ST01
    NotificationService.notify(
        db_conn, {"role": "line_cook", "station_id": "ST01"}, "item_new", {"dish": "Chân gà"}
    )
    # 3. Nhắm trực tiếp theo station_id (không truyền role) -> không được lộ sang waiter/head_chef
    NotificationService.notify(db_conn, "ST01", "item_overdue", {"dish": "Dải lợn"})
    # 4. Món sẵn sàng cho riêng waiter_01
    NotificationService.notify(
        db_conn, {"role": "waiter", "user_id": waiter_01["id"]}, "item_ready", {"table": "Bàn 01"}
    )
    # 5. Đổi tình trạng menu -> toàn bộ waiter
    NotificationService.notify(db_conn, "waiter", "menu_changed", {"menu_item_id": 1, "is_sold_out": True})

    chef_notifs = NotificationService.list_for(db_conn, chef)
    st01_notifs = NotificationService.list_for(db_conn, cook_st01)
    st02_notifs = NotificationService.list_for(db_conn, cook_st02)
    w1_notifs = NotificationService.list_for(db_conn, waiter_01)
    w2_notifs = NotificationService.list_for(db_conn, waiter_02)
    anon_waiter_notifs = NotificationService.list_for(db_conn, role="waiter")

    assert [n.type for n in chef_notifs] == ["order_new"]
    assert {n.type for n in st01_notifs} == {"item_new", "item_overdue"}
    assert st02_notifs == []
    assert {n.type for n in w1_notifs} == {"item_ready", "menu_changed"}
    assert [n.type for n in w2_notifs] == ["menu_changed"]
    assert [n.type for n in anon_waiter_notifs] == ["menu_changed"]


def test_polling_since_id_unread_only_and_unread_count(db_conn):
    """Kiểm tra polling theo since_id (tăng dần), unread_only và unread_count."""
    chef = _get_user(db_conn, "bep_truong")

    n1 = NotificationService.notify(db_conn, "head_chef", "order_new", {"order_id": 1})
    n2 = NotificationService.notify(db_conn, "head_chef", "order_new", {"order_id": 2})
    n3 = NotificationService.notify(db_conn, "head_chef", "low_stock", {"ingredient": "Bia"})

    # Không có since_id -> mới nhất lên đầu
    latest_first = NotificationService.list_for(db_conn, chef, limit=2)
    assert [n.id for n in latest_first] == [n3.id, n2.id]

    # Polling với since_id=n1.id -> chỉ lấy n2, n3 theo thứ tự tăng dần
    incremental = NotificationService.list_for(db_conn, chef, since_id=n1.id)
    assert [n.id for n in incremental] == [n2.id, n3.id]

    # Đếm chưa đọc ban đầu
    counts = NotificationService.unread_count(db_conn, chef)
    assert counts == {"unread_count": 3, "latest_unread_id": n3.id, "latest_id": n3.id}

    # Đọc n1 -> còn 2 chưa đọc
    NotificationService.mark_as_read(db_conn, n1.id, role="head_chef")
    unread_list = NotificationService.list_for(db_conn, chef, unread_only=True)
    assert [n.id for n in unread_list] == [n3.id, n2.id]
    assert NotificationService.unread_count(db_conn, chef)["unread_count"] == 2


def test_mark_as_read_idempotent_access_control_and_mark_all(db_conn):
    """Kiểm tra đánh dấu đã đọc idempotent, chặn sai phạm vi và mark_all_read."""
    cook_st01 = _get_user(db_conn, "bep_nuong")
    cook_st02 = _get_user(db_conn, "bep_xao")

    n_st01_a = NotificationService.notify(
        db_conn, {"role": "line_cook", "station_id": "ST01"}, "item_new", {"item": 1}
    )
    n_st01_b = NotificationService.notify(
        db_conn, {"role": "line_cook", "station_id": "ST01"}, "item_new", {"item": 2}
    )
    n_st02 = NotificationService.notify(
        db_conn, {"role": "line_cook", "station_id": "ST02"}, "item_new", {"item": 3}
    )

    # Trạm ST02 không thể đánh dấu đã đọc thông báo của ST01
    with pytest.raises(NotificationAccessDeniedError):
        NotificationService.mark_as_read(
            db_conn,
            n_st01_a.id,
            role=cook_st02["role"],
            user_id=cook_st02["id"],
            station_id=cook_st02["station_id"],
        )

    # Đánh dấu lần 1 và lần 2 (idempotent)
    first_read = NotificationService.mark_as_read(
        db_conn, n_st01_a.id, role="line_cook", station_id="ST01"
    )
    assert first_read.read_at is not None
    second_read = first_read.markAsRead(db_conn)
    assert second_read.read_at == first_read.read_at

    # Đọc hàng loạt của ST01 không làm ảnh hưởng ST02
    marked = NotificationService.mark_all_read(db_conn, cook_st01)
    assert marked == 1  # Chỉ còn n_st01_b chưa đọc
    assert NotificationService.unread_count(db_conn, cook_st01)["unread_count"] == 0
    assert NotificationService.unread_count(db_conn, cook_st02)["unread_count"] == 1

    # Đánh dấu ID không tồn tại
    with pytest.raises(NotificationNotFoundError):
        NotificationService.mark_as_read(db_conn, 99999)


def test_commit_false_supports_transaction_rollback(db_conn):
    """Kiểm tra commit=False cho phép rollback đồng bộ trong transaction của caller."""
    NotificationService.notify(
        db_conn,
        {"role": "head_chef"},
        "order_new",
        {"order_id": 99},
        commit=False,
    )
    db_conn.rollback()

    rows = NotificationService.list_for(db_conn, role="head_chef")
    assert rows == []


def test_fastapi_router_and_endpoints_integration(db_conn):
    """Kiểm tra route đã đăng ký trên FastAPI app và hoạt động đúng mã trạng thái."""
    paths = app.openapi()["paths"]
    assert "/api/notifications" in paths
    assert "/api/notifications/unread-count" in paths
    assert "/api/notifications/read-all" in paths
    assert "/api/notifications/{notification_id}/read" in paths

    created = NotificationService.notify(
        db_conn,
        {"role": "line_cook", "station_id": "ST01"},
        "item_new",
        {"item_id": 5, "table_no": "Bàn 03"},
    )

    items = get_notifications(
        role="line_cook",
        station_id="ST01",
        user_id=None,
        since_id=None,
        unread_only=False,
        type="item_new",
        limit=20,
        db=db_conn,
    )
    assert len(items) == 1
    assert items[0]["id"] == created.id
    assert items[0]["data"] == {"item_id": 5, "table_no": "Bàn 03"}

    counts = get_unread_count(role="line_cook", station_id="ST01", user_id=None, db=db_conn)
    assert counts["unread_count"] == 1

    # Sai quyền -> 403
    with pytest.raises(HTTPException) as exc_403:
        mark_notification_read(
            created.id, role="line_cook", station_id="ST02", user_id=None, db=db_conn
        )
    assert exc_403.value.status_code == 403

    # Không tìm thấy -> 404
    with pytest.raises(HTTPException) as exc_404:
        mark_notification_read(99999, role=None, station_id=None, user_id=None, db=db_conn)
    assert exc_404.value.status_code == 404

    # Sai role query -> 400
    with pytest.raises(HTTPException) as exc_400:
        get_notifications(
            role="invalid_role",
            station_id=None,
            user_id=None,
            since_id=None,
            unread_only=False,
            type=None,
            limit=20,
            db=db_conn,
        )
    assert exc_400.value.status_code == 400

    # Đọc tất cả thành công
    res = mark_all_notifications_read(
        role="line_cook", station_id="ST01", user_id=None, up_to_id=None, db=db_conn
    )
    assert res == {"marked_count": 1}
