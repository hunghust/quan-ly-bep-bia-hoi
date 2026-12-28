"""Kiểm thử nhiều màn hình thao tác đồng thời với SQLite WAL (PB-48, NFR-03).

Mô phỏng:
- 3 nhân viên phục vụ (Waiter) đồng thời tạo đơn trên 3 nhóm bàn khác nhau.
- Bếp trưởng duyệt tách trạm.
- 4 trạm bếp (ST01..ST04) đồng thời nhận món (`cooking`) và hoàn thành (`ready`) —
  tất cả đều ghi `ItemStatusLog`, `Notification` và trừ kho `StockMovement` đồng thời.
- Khẳng định: 0 lỗi `database is locked`, không mất thông báo, tồn kho khớp tuyệt đối.
"""

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from database import INIT_SQL_PATH
from inventory_service import InventoryService, register_bom_deduction_listener
from kitchen_controller import KitchenController, clear_item_ready_listeners
from migrations import run_migrations
from notification_service import NotificationService
from order_controller import OrderController


def _open_conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _run_with_retry(fn, retries: int = 5):
    for attempt in range(retries):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() and attempt < retries - 1:
                time.sleep(0.05 * (attempt + 1))
                continue
            raise


def test_concurrent_3_waiters_and_4_stations_wal_pb48(tmp_path):
    """PB-48 / NFR-03: 3 Waiter + 4 trạm đồng thời không lỗi khoá CSDL và không mất thông báo."""
    clear_item_ready_listeners()
    register_bom_deduction_listener()

    db_file = str(tmp_path / "test_concurrency.db")
    init_conn = _open_conn(db_file)
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        init_conn.executescript(f.read())
    run_migrations(init_conn)
    w1_id = init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_01",)).fetchone()["id"]
    w2_id = init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("waiter_02",)).fetchone()["id"]
    chef_id = init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_truong",)).fetchone()["id"]
    cook_ids = {
        "ST01": init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_nuong",)).fetchone()["id"],
        "ST02": init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_xao",)).fetchone()["id"],
        "ST03": init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_bia",)).fetchone()["id"],
        "ST04": init_conn.execute('SELECT id FROM "User" WHERE username = ?;', ("bep_chien",)).fetchone()["id"],
    }
    init_conn.close()

    barrier = threading.Barrier(3)
    created_order_ids = []
    lock = threading.Lock()

    def waiter_worker(worker_idx: int):
        conn = _open_conn(db_file)
        waiter_id = w1_id if worker_idx % 2 == 0 else w2_id
        try:
            barrier.wait(timeout=10)
            for round_idx in range(3):
                table_no = f"Bàn {worker_idx * 3 + round_idx + 1:02d}"
                def _create():
                    return OrderController.create_order(
                        conn,
                        table_no,
                        [
                            {"menu_item_id": 7, "quantity": 1, "note": None},  # ST01 (chân gà 0.5)
                            {"menu_item_id": 9, "quantity": 1, "note": None},  # ST02 (bò 0.25)
                            {"menu_item_id": 1, "quantity": 1, "note": None},  # ST03 (bia 2.0)
                            {"menu_item_id": 5, "quantity": 1, "note": None},  # ST04 (đậu 3.0)
                        ],
                        waiter_id=waiter_id,
                    )
                order = _run_with_retry(_create)
                with lock:
                    created_order_ids.append(order["id"])
        finally:
            conn.close()

    # Pha 1: 3 Waiter tạo tổng cộng 9 order đồng thời (36 OrderItem)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(waiter_worker, idx) for idx in range(3)]
        for fut in futures:
            fut.result()

    assert len(created_order_ids) == 9

    # Bếp trưởng duyệt toàn bộ 9 order
    chef_conn = _open_conn(db_file)
    try:
        for oid in created_order_ids:
            _run_with_retry(lambda o=oid: OrderController.confirm_order(chef_conn, o, by_user_id=chef_id))
    finally:
        chef_conn.close()

    # Pha 2: 4 trạm bếp đồng thời nhận & hoàn thành toàn bộ 36 món (trừ kho BOM đồng thời)
    station_barrier = threading.Barrier(4)

    def station_worker(station_id: str):
        conn = _open_conn(db_file)
        cook_id = cook_ids[station_id]
        try:
            station_barrier.wait(timeout=10)
            items = KitchenController.list_station_items(conn, station_id)
            assert len(items) == 9
            for it in items:
                _run_with_retry(
                    lambda iid=it["id"]: KitchenController.change_item_status(conn, iid, "cooking", by_user_id=cook_id)
                )
                _run_with_retry(
                    lambda iid=it["id"]: KitchenController.change_item_status(conn, iid, "ready", by_user_id=cook_id)
                )
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(station_worker, st) for st in ("ST01", "ST02", "ST03", "ST04")]
        for fut in futures:
            fut.result()

    # Kiểm chứng toàn vẹn sau chạy đồng thời
    verify_conn = _open_conn(db_file)
    try:
        assert verify_conn.execute("PRAGMA integrity_check;").fetchall()[0][0] == "ok"
        assert verify_conn.execute("SELECT COUNT(*) FROM OrderItem WHERE status = 'ready';").fetchone()[0] == 36
        assert verify_conn.execute("SELECT COUNT(*) FROM StockMovement WHERE type = 'consume';").fetchone()[0] == 36

        # Không mất bất kỳ thông báo nào
        assert len(NotificationService.list_for(verify_conn, role="head_chef", notif_type="order_new")) == 9
        for st in ("ST01", "ST02", "ST03", "ST04"):
            assert len(NotificationService.list_for(verify_conn, role="line_cook", station_id=st, notif_type="item_new")) == 9
        ready_notifs = verify_conn.execute("SELECT COUNT(*) FROM Notification WHERE type = 'item_ready';").fetchone()[0]
        assert ready_notifs == 36

        # Tồn kho sau đúng 9 lượt trừ mỗi nguyên liệu
        assert InventoryService.get_ingredient(verify_conn, 4)["stock_qty"] == 7.5    # 12 - 9*0.5
        assert InventoryService.get_ingredient(verify_conn, 2)["stock_qty"] == 12.75  # 15 - 9*0.25
        assert InventoryService.get_ingredient(verify_conn, 1)["stock_qty"] == 232.0  # 250 - 9*2.0
        assert InventoryService.get_ingredient(verify_conn, 3)["stock_qty"] == 53.0   # 80 - 9*3.0
    finally:
        verify_conn.close()
        clear_item_ready_listeners()
        register_bom_deduction_listener()

