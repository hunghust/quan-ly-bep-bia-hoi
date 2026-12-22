"""Dịch vụ điều phối, tách món, điều chuyển trạm và áp dụng diff cập nhật đơn (PB-13, PB-24, PB-26..PB-29).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC04 kịch bản 4.1, 4.2, 4.3; Phần V mục 1-2; Phần VI mục 2).
- Quy tắc nghiệp vụ R01, R02, R04, R10, R11, NFR-02, NFR-03, NFR-05, NFR-06:
  + Kịch bản 4.1 (PB-13): Tách từng `OrderItem` đang `awaiting_confirm` về `default_station_id`,
    chuyển sang `pending` qua `OrderItem.confirm_dispatch(...)` và báo trạm (`item_new`).
  + Kịch bản 4.2 (PB-24): Điều chuyển một hoặc nhiều món đang `pending` sang trạm khác qua
    `OrderItem.reassign_to(...)` (R01); từ chối kèm lý do nếu món đang `cooking`/`ready`/`completed`/`cancelled`.
  + Kịch bản 4.3 (PB-26..PB-29): Tính diff 3 nhóm (`added`, `cancelled`, `note_changed`) giữa
    `Order.confirmed_snapshot` và danh sách món đề xuất; áp dụng diff trong 1 giao dịch nguyên tử,
    hỗ trợ idempotent (R02), báo `item_cancel_rejected` cho cả Bếp trưởng và Phục vụ khi huỷ bị từ chối (R01, R11),
    và mở lại món làm lại qua `OrderItem.reopen_for_rework(...)` (R04).
"""

import json
import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Union

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef, require_roles
from database import get_db
from notification_service import NotificationService
from order_item import (
    InvalidStateTransitionError,
    OrderItem,
    OrderItemNotFoundError,
)


VALID_UPDATE_STATUSES = {"pending", "applied"}

STATUS_VI_LABELS: Dict[str, str] = {
    "awaiting_confirm": "chờ bếp trưởng duyệt",
    "pending": "chờ chế biến",
    "cooking": "đang nấu",
    "ready": "sẵn sàng ra đồ",
    "completed": "đã bưng ra bàn",
    "cancelled": "đã huỷ",
}


class OrderRoutingError(ValueError):
    """Ném ra khi quá trình tách/điều chuyển/cập nhật món xuống trạm gặp dữ liệu không hợp lệ."""


class OrderUpdateNotFoundError(LookupError):
    """Ném ra khi không tìm thấy yêu cầu cập nhật đơn OrderUpdateRequest theo ID."""


def _normalize_note(raw_note: Any) -> Optional[str]:
    """Chuẩn hóa ghi chú: trim khoảng trắng, chuỗi rỗng đổi về None."""
    if not isinstance(raw_note, str):
        return None
    cleaned = raw_note.strip()
    return cleaned if cleaned else None


def _safe_json_loads(raw: Optional[str], fallback: Any) -> Any:
    """Giải mã JSON an toàn với giá trị mặc định nếu cột NULL hoặc lỗi định dạng."""
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _build_order_snapshot_dict(
    conn: sqlite3.Connection,
    order_id: int,
    *,
    existing_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Dựng lại snapshot JSON các dòng món còn hiệu lực (không gồm cancelled) cho đơn hàng."""
    order_row = conn.execute(
        'SELECT id, order_code, table_no, waiter_id FROM "Order" WHERE id = ?;',
        (order_id,),
    ).fetchone()
    if order_row is None:
        raise OrderRoutingError(f"Không tìm thấy đơn hàng #{order_id} khi cập nhật snapshot.")

    active_rows = conn.execute(
        """
        SELECT oi.id, oi.menu_item_id, m.name AS dish_name,
               oi.quantity, oi.note, oi.station_id, oi.status
        FROM OrderItem oi
        JOIN MenuItem m ON m.id = oi.menu_item_id
        WHERE oi.order_id = ? AND oi.status != 'cancelled'
        ORDER BY oi.id ASC;
        """,
        (order_id,),
    ).fetchall()

    confirmed_by_user_id = (
        existing_snapshot.get("confirmed_by_user_id")
        if isinstance(existing_snapshot, dict)
        else None
    )
    return {
        "order_id": order_row["id"],
        "order_code": order_row["order_code"] or f"ORD-{order_row['id']:03d}",
        "table_no": order_row["table_no"],
        "waiter_id": order_row["waiter_id"],
        "confirmed_by_user_id": confirmed_by_user_id,
        "items": [
            {
                "order_item_id": row["id"],
                "menu_item_id": row["menu_item_id"],
                "dish_name": row["dish_name"],
                "quantity": row["quantity"],
                "note": row["note"],
                "station_id": row["station_id"],
                "status": row["status"],
            }
            for row in active_rows
        ],
    }


def _enrich_live_diff_statuses(
    conn: sqlite3.Connection,
    order_id: int,
    diff_data: Dict[str, Any],
) -> Dict[str, Any]:
    """Bổ sung current_status và current_station_id thực tế cho yêu cầu pending để MH-B3 hiển thị."""
    item_ids: List[int] = []
    for group_key in ("cancelled", "note_changed"):
        for entry in diff_data.get(group_key, []) or []:
            oid = entry.get("order_item_id")
            if isinstance(oid, int) and oid not in item_ids:
                item_ids.append(oid)

    if not item_ids:
        return diff_data

    placeholders = ",".join("?" for _ in item_ids)
    rows = conn.execute(
        f"SELECT id, status, station_id, quantity, note FROM OrderItem WHERE order_id = ? AND id IN ({placeholders});",
        (order_id, *item_ids),
    ).fetchall()
    live_map = {row["id"]: row for row in rows}

    enriched = dict(diff_data)
    for group_key in ("cancelled", "note_changed"):
        updated_entries = []
        for entry in diff_data.get(group_key, []) or []:
            copy_entry = dict(entry)
            live = live_map.get(entry.get("order_item_id"))
            if live is not None:
                copy_entry["current_status"] = live["status"]
                copy_entry["current_station_id"] = live["station_id"]
            updated_entries.append(copy_entry)
        enriched[group_key] = updated_entries
    return enriched


def _load_order_update_row(conn: sqlite3.Connection, update_id: int) -> sqlite3.Row:
    """Tải bản ghi OrderUpdateRequest kèm thông tin đơn hàng và người gửi."""
    row = conn.execute(
        """
        SELECT ureq.*,
               o.order_code AS order_code,
               o.table_no AS table_no,
               o.status AS order_status,
               o.waiter_id AS order_waiter_id,
               o.confirmed_snapshot AS confirmed_snapshot,
               u.full_name AS waiter_name
        FROM OrderUpdateRequest ureq
        JOIN "Order" o ON o.id = ureq.order_id
        LEFT JOIN "User" u ON u.id = ureq.waiter_id
        WHERE ureq.id = ?;
        """,
        (update_id,),
    ).fetchone()
    if row is None:
        raise OrderUpdateNotFoundError(f"Không tìm thấy yêu cầu cập nhật đơn #{update_id}.")
    return row


def _format_order_update_row(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    """Chuẩn hóa dict trả API cho một bản ghi OrderUpdateRequest."""
    proposed_items = _safe_json_loads(row["proposed_items_json"], [])
    diff_data = _safe_json_loads(
        row["diff_json"],
        {"added": [], "cancelled": [], "note_changed": []},
    )
    if row["status"] == "pending" and isinstance(diff_data, dict):
        diff_data = _enrich_live_diff_statuses(conn, row["order_id"], diff_data)

    return {
        "id": row["id"],
        "order_id": row["order_id"],
        "order_code": row["order_code"] or f"ORD-{row['order_id']:03d}",
        "table_no": row["table_no"],
        "order_status": row["order_status"],
        "waiter_id": row["waiter_id"],
        "waiter_name": row["waiter_name"],
        "proposed_items": proposed_items,
        "diff": diff_data,
        "status": row["status"],
        "created_at": row["created_at"],
        "applied_at": row["applied_at"],
    }


def _notify_update_stations(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    order_code: str,
    table_no: str,
    update_id: int,
    station_buckets: Dict[str, List[Dict[str, Any]]],
) -> None:
    """Phát thông báo `item_new` tới các trạm có món thêm mới (PB-27) hoặc mở lại làm lại (PB-29)."""
    for target_station_id, items in station_buckets.items():
        parts: List[str] = []
        for entry in items:
            if entry.get("change_type") == "rework":
                note_suffix = f" [{entry['note']}]" if entry.get("note") else ""
                parts.append(
                    f"Làm lại/sửa ghi chú {entry['dish_name']} (×{entry['quantity']}){note_suffix}"
                )
            else:
                note_suffix = f" [{entry['note']}]" if entry.get("note") else ""
                parts.append(
                    f"Thêm {entry['dish_name']} (×{entry['quantity']}){note_suffix}"
                )

        NotificationService.notify(
            conn,
            {"role": "line_cook", "station_id": target_station_id},
            "item_new",
            {
                "order_id": order_id,
                "order_code": order_code,
                "table_no": table_no,
                "update_request_id": update_id,
                "station_id": target_station_id,
                "update_applied": True,
                "item_count": len(items),
                "items": items,
                "message": (
                    f"{table_no} ({order_code}) cập nhật đơn: " + "; ".join(parts)
                ),
            },
            commit=False,
        )


def _load_item_routing_row(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    """Tải thông tin OrderItem kèm đơn hàng, tên món và trạm hiện tại."""
    row = conn.execute(
        """
        SELECT oi.*, o.order_code AS order_code, o.table_no AS table_no,
               m.name AS dish_name, s.name AS station_name
        FROM OrderItem oi
        JOIN "Order" o ON o.id = oi.order_id
        JOIN MenuItem m ON m.id = oi.menu_item_id
        LEFT JOIN Station s ON s.id = oi.station_id
        WHERE oi.id = ?;
        """,
        (item_id,),
    ).fetchone()
    if row is None:
        raise OrderItemNotFoundError(f"Không tìm thấy OrderItem #{item_id}.")
    return row


def _ensure_valid_station(conn: sqlite3.Connection, station_id: str) -> sqlite3.Row:
    """Kiểm tra mã trạm đích có tồn tại trong bảng Station hay không."""
    cleaned = station_id.strip() if isinstance(station_id, str) else ""
    if not cleaned:
        raise OrderRoutingError("Thiếu mã trạm đích cần điều chuyển.")
    row = conn.execute(
        "SELECT id, name FROM Station WHERE id = ?;",
        (cleaned,),
    ).fetchone()
    if row is None:
        raise OrderRoutingError(f"Không tồn tại trạm bếp '{cleaned}'.")
    return row


def _notify_reassigned_stations(
    conn: sqlite3.Connection,
    station_buckets: Dict[str, List[Dict[str, Any]]],
) -> None:
    """Phát thông báo `item_new` tới các đầu bếp ở trạm mới vừa nhận món điều chuyển (R11)."""
    for target_station_id, items in station_buckets.items():
        summary_dishes = ", ".join(
            f"{it['dish_name']} ({it['table_no']} ×{it['quantity']})" for it in items
        )
        from_stations = sorted({it["from_station_id"] for it in items if it.get("from_station_id")})
        from_label = ", ".join(from_stations) if from_stations else "trạm khác"
        NotificationService.notify(
            conn,
            {"role": "line_cook", "station_id": target_station_id},
            "item_new",
            {
                "station_id": target_station_id,
                "reassigned": True,
                "from_stations": from_stations,
                "item_count": len(items),
                "items": items,
                "message": (
                    f"Điều chuyển từ {from_label} sang {target_station_id}: "
                    f"{len(items)} món — {summary_dishes}"
                ),
            },
            commit=False,
        )


class StationRoutingService:
    """Lớp điều khiển StationRoutingService (mẫu BCE) xử lý tách & điều chuyển món giữa trạm."""

    @classmethod
    def dispatch_items_to_stations(
        cls,
        conn: sqlite3.Connection,
        order: Any,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> List[OrderItem]:
        """Tách các món `awaiting_confirm` của một order về đúng trạm mặc định (Kịch bản 4.1).

        Hỗ trợ nhận vào đối tượng `Order` hoặc `order_id: int` và cờ `commit=False`
        để dùng chung giao dịch SQLite với `OrderController.confirm_order`.
        """
        order_id = order.id if hasattr(order, "id") else int(order)
        order_row = conn.execute(
            'SELECT id, order_code, table_no, status FROM "Order" WHERE id = ?;',
            (order_id,),
        ).fetchone()
        if order_row is None:
            raise OrderRoutingError(f"Không tìm thấy đơn hàng #{order_id} để tách món.")

        # R02: Đơn đã confirmed thì tuyệt đối không tách trùng thêm lần nữa
        if order_row["status"] == "confirmed":
            return []

        rows = conn.execute(
            """
            SELECT oi.*, m.name AS dish_name, m.default_station_id AS default_station_id
            FROM OrderItem oi
            JOIN MenuItem m ON m.id = oi.menu_item_id
            WHERE oi.order_id = ? AND oi.status = 'awaiting_confirm'
            ORDER BY oi.id ASC;
            """,
            (order_id,),
        ).fetchall()

        if not rows:
            raise OrderRoutingError(
                f"Đơn hàng #{order_id} không có món nào ở trạng thái 'awaiting_confirm'."
            )

        dispatched_items: List[OrderItem] = []
        station_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        for row in rows:
            station_id = row["default_station_id"]
            if not station_id:
                raise OrderRoutingError(
                    f"Món '{row['dish_name']}' (#{row['menu_item_id']}) chưa có trạm mặc định."
                )

            item = OrderItem.from_row(row)
            dispatched = item.confirm_dispatch(
                conn,
                station_id=station_id,
                by_user_id=by_user_id,
                commit=False,
            )
            dispatched_items.append(dispatched)
            station_buckets[station_id].append(
                {
                    "order_item_id": dispatched.id,
                    "menu_item_id": dispatched.menu_item_id,
                    "dish_name": row["dish_name"],
                    "quantity": dispatched.quantity,
                    "note": dispatched.note,
                }
            )

        order_code = order_row["order_code"] or f"ORD-{order_id:03d}"
        table_no = order_row["table_no"]

        for station_id, bucket_items in station_buckets.items():
            summary_dishes = ", ".join(
                f"{entry['dish_name']} (×{entry['quantity']})" for entry in bucket_items
            )
            payload = {
                "order_id": order_id,
                "order_code": order_code,
                "table_no": table_no,
                "station_id": station_id,
                "item_count": len(bucket_items),
                "items": bucket_items,
                "message": (
                    f"{table_no} ({order_code}): {len(bucket_items)} món mới — {summary_dishes}"
                ),
            }
            NotificationService.notify(
                conn,
                {"role": "line_cook", "station_id": station_id},
                "item_new",
                payload,
                commit=False,
            )

        if commit:
            conn.commit()
        return dispatched_items

    @classmethod
    def _execute_single_reassignment(
        cls,
        conn: sqlite3.Connection,
        item_id: int,
        station_id: str,
    ) -> Dict[str, Any]:
        """Thực thi điều chuyển 1 món qua OrderItem.reassign_to (không commit)."""
        row = _load_item_routing_row(conn, item_id)
        station_row = _ensure_valid_station(conn, station_id)
        target_station_id = station_row["id"]

        item = OrderItem.from_row(row)
        if item.station_id == target_station_id:
            raise OrderRoutingError(
                f"Món '{row['dish_name']}' ({row['table_no']}) hiện đã nằm ở trạm {target_station_id}."
            )

        from_station_id = item.station_id
        updated = item.reassign_to(conn, target_station_id, commit=False)
        return {
            "id": updated.id,
            "order_item_id": updated.id,
            "order_id": updated.order_id,
            "order_code": row["order_code"] or f"ORD-{updated.order_id:03d}",
            "table_no": row["table_no"],
            "dish_name": row["dish_name"],
            "quantity": updated.quantity,
            "note": updated.note,
            "from_station_id": from_station_id,
            "station_id": updated.station_id,
            "station_name": station_row["name"],
            "status": updated.status,
        }

    @classmethod
    def reassign_item(
        cls,
        conn: sqlite3.Connection,
        item_id: int,
        station_id: str,
        *,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản 4.2 (PB-24): Điều chuyển 1 dòng món `pending` sang trạm khác (R01)."""
        result = cls._execute_single_reassignment(conn, item_id, station_id)
        _notify_reassigned_stations(conn, {result["station_id"]: [result]})
        if commit:
            conn.commit()
        return result

    @classmethod
    def reassign_items_batch(
        cls,
        conn: sqlite3.Connection,
        reassignments: Sequence[Union[Dict[str, Any], BaseModel]],
        *,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản 4.2 (PB-24): Chuyển nhiều món trong một lần xác nhận, ghi rõ món bị từ chối."""
        if not reassignments:
            raise OrderRoutingError("Vui lòng chọn ít nhất 1 món để điều chuyển trạm.")

        reassigned: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        station_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        seen_item_ids = set()

        for raw in reassignments:
            entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
            item_id = entry.get("item_id")
            target_station_id = str(entry.get("station_id") or "").strip()

            if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
                rejected.append(
                    {
                        "item_id": item_id,
                        "table_no": None,
                        "dish_name": None,
                        "current_status": None,
                        "station_id": None,
                        "target_station_id": target_station_id or None,
                        "reason": "Mã dòng món không hợp lệ.",
                    }
                )
                continue

            if item_id in seen_item_ids:
                rejected.append(
                    {
                        "item_id": item_id,
                        "table_no": None,
                        "dish_name": None,
                        "current_status": None,
                        "station_id": None,
                        "target_station_id": target_station_id or None,
                        "reason": "Dòng món bị lặp lại trong cùng yêu cầu điều chuyển.",
                    }
                )
                continue
            seen_item_ids.add(item_id)

            ctx_row: Optional[sqlite3.Row] = None
            try:
                ctx_row = _load_item_routing_row(conn, item_id)
                moved = cls._execute_single_reassignment(conn, item_id, target_station_id)
                reassigned.append(moved)
                station_buckets[moved["station_id"]].append(moved)
            except OrderItemNotFoundError as exc:
                rejected.append(
                    {
                        "item_id": item_id,
                        "table_no": None,
                        "dish_name": None,
                        "current_status": None,
                        "station_id": None,
                        "target_station_id": target_station_id or None,
                        "reason": str(exc),
                    }
                )
            except InvalidStateTransitionError:
                cur_status = ctx_row["status"] if ctx_row is not None else None
                status_vi = STATUS_VI_LABELS.get(cur_status or "", cur_status or "")
                rejected.append(
                    {
                        "item_id": item_id,
                        "table_no": ctx_row["table_no"] if ctx_row is not None else None,
                        "dish_name": ctx_row["dish_name"] if ctx_row is not None else None,
                        "current_status": cur_status,
                        "station_id": ctx_row["station_id"] if ctx_row is not None else None,
                        "target_station_id": target_station_id or None,
                        "reason": f"Món hiện đang ở trạng thái '{status_vi}' — chỉ món 'pending' mới được chuyển trạm (R01).",
                    }
                )
            except OrderRoutingError as exc:
                rejected.append(
                    {
                        "item_id": item_id,
                        "table_no": ctx_row["table_no"] if ctx_row is not None else None,
                        "dish_name": ctx_row["dish_name"] if ctx_row is not None else None,
                        "current_status": ctx_row["status"] if ctx_row is not None else None,
                        "station_id": ctx_row["station_id"] if ctx_row is not None else None,
                        "target_station_id": target_station_id or None,
                        "reason": str(exc),
                    }
                )

        if station_buckets:
            _notify_reassigned_stations(conn, station_buckets)

        if commit:
            conn.commit()

        return {
            "reassigned": reassigned,
            "rejected": rejected,
            "reassigned_count": len(reassigned),
            "rejected_count": len(rejected),
        }

    @classmethod
    def compute_order_diff(
        cls,
        snapshot_items: Sequence[Dict[str, Any]],
        proposed_items: Sequence[Dict[str, Any]],
        *,
        menu_names: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Kịch bản 4.3 (PB-26): So sánh danh sách đề xuất với snapshot đã xác nhận thành 3 nhóm."""
        menu_lookup = menu_names or {}
        snapshot_by_id: Dict[int, Dict[str, Any]] = {}
        for snap in snapshot_items:
            raw_id = snap.get("order_item_id")
            if raw_id is None or snap.get("status") == "cancelled":
                continue
            snapshot_by_id[int(raw_id)] = snap

        seen_ids = set()
        added: List[Dict[str, Any]] = []
        cancelled: List[Dict[str, Any]] = []
        note_changed: List[Dict[str, Any]] = []

        for raw in proposed_items:
            entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
            order_item_id = entry.get("order_item_id")
            is_cancel = bool(entry.get("cancel", False))
            is_rework = bool(entry.get("rework", False))
            new_note = _normalize_note(entry.get("note"))

            if order_item_id is None:
                if is_cancel:
                    continue
                menu_item_id = int(entry["menu_item_id"])
                menu_info = menu_lookup.get(menu_item_id, {})
                added.append(
                    {
                        "menu_item_id": menu_item_id,
                        "dish_name": entry.get("dish_name") or menu_info.get("name"),
                        "quantity": int(entry["quantity"]),
                        "note": new_note,
                        "default_station_id": entry.get("default_station_id")
                        or menu_info.get("default_station_id"),
                    }
                )
                continue

            oid = int(order_item_id)
            if oid not in snapshot_by_id:
                continue
            seen_ids.add(oid)
            snap = snapshot_by_id[oid]

            if is_cancel:
                cancelled.append(
                    {
                        "order_item_id": oid,
                        "menu_item_id": int(snap["menu_item_id"]),
                        "dish_name": snap.get("dish_name"),
                        "quantity": int(snap["quantity"]),
                        "note": _normalize_note(snap.get("note")),
                        "station_id": snap.get("station_id"),
                        "status_at_snapshot": snap.get("status"),
                    }
                )
                continue

            old_note = _normalize_note(snap.get("note"))
            old_qty = int(snap["quantity"])
            new_qty = int(entry["quantity"])
            if new_note != old_note or new_qty != old_qty or is_rework:
                note_changed.append(
                    {
                        "order_item_id": oid,
                        "menu_item_id": int(snap["menu_item_id"]),
                        "dish_name": snap.get("dish_name"),
                        "old_quantity": old_qty,
                        "new_quantity": new_qty,
                        "quantity": new_qty,
                        "quantity_changed": new_qty != old_qty,
                        "old_note": old_note,
                        "new_note": new_note,
                        "note_changed": new_note != old_note,
                        "rework": is_rework,
                        "station_id": snap.get("station_id"),
                        "status_at_snapshot": snap.get("status"),
                    }
                )

        # Các món có trong snapshot nhưng vắng mặt ở danh sách đề xuất được coi là yêu cầu huỷ
        for oid, snap in snapshot_by_id.items():
            if oid not in seen_ids:
                cancelled.append(
                    {
                        "order_item_id": oid,
                        "menu_item_id": int(snap["menu_item_id"]),
                        "dish_name": snap.get("dish_name"),
                        "quantity": int(snap["quantity"]),
                        "note": _normalize_note(snap.get("note")),
                        "station_id": snap.get("station_id"),
                        "status_at_snapshot": snap.get("status"),
                    }
                )

        return {
            "added": added,
            "cancelled": cancelled,
            "note_changed": note_changed,
        }

    @classmethod
    def list_order_updates(
        cls,
        conn: sqlite3.Connection,
        *,
        status_filter: Optional[str] = None,
        waiter_id: Optional[int] = None,
        order_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy danh sách yêu cầu cập nhật đơn OrderUpdateRequest (phục vụ MH-B3, MH-W2)."""
        clauses: List[str] = []
        params: List[Any] = []

        if status_filter is not None:
            cleaned = status_filter.strip()
            if cleaned not in VALID_UPDATE_STATUSES:
                raise OrderRoutingError(
                    f"Trạng thái lọc '{cleaned}' không hợp lệ (chỉ hỗ trợ pending hoặc applied)."
                )
            clauses.append("ureq.status = ?")
            params.append(cleaned)

        if waiter_id is not None:
            clauses.append("o.waiter_id = ?")
            params.append(waiter_id)

        if order_id is not None:
            clauses.append("ureq.order_id = ?")
            params.append(order_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT ureq.*,
                   o.order_code AS order_code,
                   o.table_no AS table_no,
                   o.status AS order_status,
                   o.waiter_id AS order_waiter_id,
                   u.full_name AS waiter_name
            FROM OrderUpdateRequest ureq
            JOIN "Order" o ON o.id = ureq.order_id
            LEFT JOIN "User" u ON u.id = ureq.waiter_id
            {where_sql}
            ORDER BY ureq.created_at ASC, ureq.id ASC;
            """,
            params,
        ).fetchall()
        return [_format_order_update_row(conn, r) for r in rows]

    @classmethod
    def get_order_update(
        cls,
        conn: sqlite3.Connection,
        update_id: int,
    ) -> Dict[str, Any]:
        """Lấy chi tiết một yêu cầu cập nhật đơn theo ID."""
        row = _load_order_update_row(conn, update_id)
        data = _format_order_update_row(conn, row)
        data["order_waiter_id"] = row["order_waiter_id"]
        return data

    @classmethod
    def apply_order_diff(
        cls,
        conn: sqlite3.Connection,
        update_id: int,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản 4.3 (PB-26..PB-29): Áp dụng diff yêu cầu cập nhật đơn trong 1 giao dịch nguyên tử."""
        row = _load_order_update_row(conn, update_id)

        # R02: Idempotent nếu Bếp trưởng bấm áp dụng lại yêu cầu đã applied
        if row["status"] == "applied":
            existing = _format_order_update_row(conn, row)
            existing["already_applied"] = True
            existing["result"] = (
                existing["diff"].get("result")
                if isinstance(existing.get("diff"), dict)
                else None
            )
            return existing

        order_id = row["order_id"]
        order_code = row["order_code"] or f"ORD-{order_id:03d}"
        table_no = row["table_no"]
        order_waiter_id = row["order_waiter_id"]
        existing_snapshot = _safe_json_loads(row["confirmed_snapshot"], {})

        raw_diff = _safe_json_loads(row["diff_json"], None)
        if not isinstance(raw_diff, dict):
            snap_items = (
                existing_snapshot.get("items", [])
                if isinstance(existing_snapshot, dict)
                else []
            )
            proposed = _safe_json_loads(row["proposed_items_json"], [])
            raw_diff = cls.compute_order_diff(snap_items, proposed)

        added_applied: List[Dict[str, Any]] = []
        cancelled_applied: List[Dict[str, Any]] = []
        cancel_rejected: List[Dict[str, Any]] = []
        rework_applied: List[Dict[str, Any]] = []
        station_new_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        # PB-27: Thêm món mới -> tạo OrderItem và tách thẳng về trạm mặc định ở pending
        for entry in raw_diff.get("added", []) or []:
            menu_item_id = int(entry["menu_item_id"])
            quantity = int(entry["quantity"])
            if quantity <= 0:
                raise OrderRoutingError("Số lượng món thêm mới phải lớn hơn 0.")
            note = _normalize_note(entry.get("note"))

            menu_row = conn.execute(
                "SELECT id, name, default_station_id, active FROM MenuItem WHERE id = ?;",
                (menu_item_id,),
            ).fetchone()
            if menu_row is None:
                raise OrderRoutingError(f"Không tìm thấy món ăn #{menu_item_id} trong thực đơn.")
            if menu_row["active"] != 1:
                raise OrderRoutingError(
                    f"Món '{menu_row['name']}' đã ngừng phục vụ trong thực đơn."
                )
            target_station_id = menu_row["default_station_id"]
            if not target_station_id:
                raise OrderRoutingError(
                    f"Món '{menu_row['name']}' chưa được cấu hình trạm mặc định."
                )

            created_item = OrderItem.create(
                conn,
                order_id=order_id,
                menu_item_id=menu_item_id,
                quantity=quantity,
                note=note,
                by_user_id=row["waiter_id"] or by_user_id,
                commit=False,
            )
            dispatched = created_item.confirm_dispatch(
                conn,
                station_id=target_station_id,
                by_user_id=by_user_id,
                commit=False,
            )
            summary = {
                "order_item_id": dispatched.id,
                "menu_item_id": dispatched.menu_item_id,
                "dish_name": menu_row["name"],
                "quantity": dispatched.quantity,
                "note": dispatched.note,
                "station_id": dispatched.station_id,
                "status": dispatched.status,
                "change_type": "added",
            }
            added_applied.append(summary)
            station_new_buckets[dispatched.station_id].append(summary)

        # PB-28: Huỷ món -> pending thì huỷ qua OrderItem.cancel(); khác pending thì từ chối + báo R11
        for entry in raw_diff.get("cancelled", []) or []:
            item_id = int(entry["order_item_id"])
            item_row = conn.execute(
                """
                SELECT oi.*, m.name AS dish_name
                FROM OrderItem oi
                JOIN MenuItem m ON m.id = oi.menu_item_id
                WHERE oi.id = ? AND oi.order_id = ?;
                """,
                (item_id, order_id),
            ).fetchone()
            if item_row is None:
                raise OrderRoutingError(
                    f"Không tìm thấy dòng món #{item_id} thuộc đơn hàng {order_code}."
                )

            item = OrderItem.from_row(item_row)
            if item.status == "cancelled":
                continue

            try:
                cancelled_item = item.cancel(conn, by_user_id=by_user_id, commit=False)
                cancelled_applied.append(
                    {
                        "order_item_id": cancelled_item.id,
                        "menu_item_id": cancelled_item.menu_item_id,
                        "dish_name": item_row["dish_name"],
                        "quantity": cancelled_item.quantity,
                        "station_id": cancelled_item.station_id,
                        "status": cancelled_item.status,
                    }
                )
            except InvalidStateTransitionError:
                status_vi = STATUS_VI_LABELS.get(item.status, item.status)
                reason = (
                    f"Món '{item_row['dish_name']}' ({table_no}) đang '{status_vi}', "
                    f"không thể huỷ (R01)."
                )
                rejected_entry = {
                    "order_item_id": item.id,
                    "menu_item_id": item.menu_item_id,
                    "dish_name": item_row["dish_name"],
                    "quantity": item.quantity,
                    "station_id": item.station_id,
                    "current_status": item.status,
                    "reason": reason,
                }
                cancel_rejected.append(rejected_entry)

                notif_payload = {
                    "order_id": order_id,
                    "order_code": order_code,
                    "table_no": table_no,
                    "update_request_id": update_id,
                    **rejected_entry,
                    "message": f"Từ chối huỷ món: {reason}",
                }
                NotificationService.notify(
                    conn,
                    "head_chef",
                    "item_cancel_rejected",
                    notif_payload,
                    commit=False,
                )
                waiter_target: Union[str, Dict[str, Any]] = (
                    {"role": "waiter", "user_id": order_waiter_id}
                    if order_waiter_id is not None
                    else "waiter"
                )
                NotificationService.notify(
                    conn,
                    waiter_target,
                    "item_cancel_rejected",
                    notif_payload,
                    commit=False,
                )

        # PB-29: Sửa ghi chú / số lượng / làm lại -> mở lại về pending, reset mốc giờ & giữ log (R04)
        for entry in raw_diff.get("note_changed", []) or []:
            item_id = int(entry["order_item_id"])
            item_row = conn.execute(
                """
                SELECT oi.*, m.name AS dish_name
                FROM OrderItem oi
                JOIN MenuItem m ON m.id = oi.menu_item_id
                WHERE oi.id = ? AND oi.order_id = ?;
                """,
                (item_id, order_id),
            ).fetchone()
            if item_row is None:
                raise OrderRoutingError(
                    f"Không tìm thấy dòng món #{item_id} thuộc đơn hàng {order_code}."
                )

            item = OrderItem.from_row(item_row)
            if item.status == "cancelled":
                continue

            prev_status = item.status
            prev_note = _normalize_note(item.note)
            prev_qty = int(item.quantity)
            new_qty = int(entry.get("new_quantity", entry.get("quantity", prev_qty)))
            if new_qty <= 0:
                raise OrderRoutingError("Số lượng món sau điều chỉnh phải lớn hơn 0.")
            new_note = _normalize_note(entry.get("new_note", entry.get("note")))
            note_was_changed = new_note != prev_note

            if new_qty != prev_qty:
                conn.execute(
                    "UPDATE OrderItem SET quantity = ? WHERE id = ?;",
                    (new_qty, item.id),
                )

            reopened = item.reopen_for_rework(
                conn,
                new_note=new_note,
                by_user_id=by_user_id,
                commit=False,
            )
            # OrderItem.reopen_for_rework chỉ cập nhật note khi new_note != None; xử lý riêng khi xoá trắng ghi chú
            if note_was_changed and new_note is None:
                conn.execute("UPDATE OrderItem SET note = NULL WHERE id = ?;", (item.id,))
                reopened = OrderItem.get_by_id(conn, item.id)

            summary = {
                "order_item_id": reopened.id,
                "menu_item_id": reopened.menu_item_id,
                "dish_name": item_row["dish_name"],
                "old_quantity": prev_qty,
                "quantity": reopened.quantity,
                "old_note": prev_note,
                "note": reopened.note,
                "station_id": reopened.station_id,
                "previous_status": prev_status,
                "status": reopened.status,
                "change_type": "rework",
            }
            rework_applied.append(summary)
            station_new_buckets[reopened.station_id].append(summary)

        if station_new_buckets:
            _notify_update_stations(
                conn,
                order_id=order_id,
                order_code=order_code,
                table_no=table_no,
                update_id=update_id,
                station_buckets=station_new_buckets,
            )

        new_snapshot = _build_order_snapshot_dict(
            conn,
            order_id,
            existing_snapshot=existing_snapshot if isinstance(existing_snapshot, dict) else None,
        )
        conn.execute(
            """
            UPDATE "Order"
            SET confirmed_snapshot = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (json.dumps(new_snapshot, ensure_ascii=False), order_id),
        )

        result_summary = {
            "added_applied": added_applied,
            "cancelled_applied": cancelled_applied,
            "cancel_rejected": cancel_rejected,
            "rework_applied": rework_applied,
        }
        stored_diff = {
            "added": raw_diff.get("added", []) or [],
            "cancelled": raw_diff.get("cancelled", []) or [],
            "note_changed": raw_diff.get("note_changed", []) or [],
            "result": result_summary,
        }
        conn.execute(
            """
            UPDATE OrderUpdateRequest
            SET status = 'applied',
                diff_json = ?,
                applied_at = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (json.dumps(stored_diff, ensure_ascii=False), update_id),
        )

        if commit:
            conn.commit()

        fresh = _format_order_update_row(conn, _load_order_update_row(conn, update_id))
        fresh["already_applied"] = False
        fresh["result"] = result_summary
        return fresh

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    dispatchItemsToStations = dispatch_items_to_stations
    reassignItem = reassign_item
    applyOrderDiff = apply_order_diff


class SingleReassignRequest(BaseModel):
    """Payload điều chuyển một dòng món sang trạm đích."""

    station_id: str = Field(..., min_length=1, description="Mã trạm đích (ST01..ST04)")


class BatchReassignEntry(BaseModel):
    """Một mục điều chuyển trạm cho món trong lô xác nhận."""

    item_id: int = Field(..., gt=0, description="ID dòng món OrderItem")
    station_id: str = Field(..., min_length=1, description="Mã trạm đích (ST01..ST04)")


class BatchReassignRequest(BaseModel):
    """Payload điều chuyển nhiều món cùng lúc (PB-24 / PB-25)."""

    reassignments: List[BatchReassignEntry] = Field(
        ..., min_length=1, description="Danh sách món và trạm đích"
    )


router = APIRouter(prefix="/api/order-items", tags=["Station Routing"])


@router.put("/reassign")
def reassign_items_batch_endpoint(
    body: BatchReassignRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 4.2 (PB-24, PB-25): Bếp trưởng điều chuyển nhiều món `pending` sang trạm khác."""
    try:
        return StationRoutingService.reassign_items_batch(db, body.reassignments)
    except OrderRoutingError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.put("/{item_id}/reassign")
def reassign_single_item_endpoint(
    item_id: int,
    body: SingleReassignRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 4.2 (PB-24): Bếp trưởng điều chuyển một dòng món `pending` sang trạm khác."""
    try:
        return StationRoutingService.reassign_item(db, item_id, body.station_id)
    except OrderItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except OrderRoutingError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


order_updates_router = APIRouter(prefix="/api/order-updates", tags=["Order Updates"])


@order_updates_router.get("")
def list_order_updates_endpoint(
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="Lọc theo trạng thái yêu cầu cập nhật (pending | applied)",
    ),
    order_id: Optional[int] = Query(
        default=None,
        gt=0,
        description="Lọc theo mã đơn hàng gốc",
    ),
    current_user: User = Depends(require_roles("head_chef", "waiter")),
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy danh sách yêu cầu cập nhật đơn (MH-B3 cho Bếp trưởng, MH-W2 cho Phục vụ)."""
    try:
        waiter_filter = current_user.id if current_user.role == "waiter" else None
        return StationRoutingService.list_order_updates(
            db,
            status_filter=status_filter,
            waiter_id=waiter_filter,
            order_id=order_id,
        )
    except OrderRoutingError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@order_updates_router.get("/{update_id}")
def get_order_update_endpoint(
    update_id: int,
    current_user: User = Depends(require_roles("head_chef", "waiter")),
    db: sqlite3.Connection = Depends(get_db),
):
    """Xem chi tiết diff 3 nhóm của một yêu cầu cập nhật đơn."""
    try:
        data = StationRoutingService.get_order_update(db, update_id)
        order_waiter_id = data.pop("order_waiter_id", None)
        if current_user.role == "waiter" and order_waiter_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền xem yêu cầu cập nhật của nhân viên phục vụ khác.",
            )
        return data
    except OrderUpdateNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@order_updates_router.put("/{update_id}/apply")
def apply_order_update_endpoint(
    update_id: int,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 4.3 (PB-26..PB-29): Bếp trưởng áp dụng diff cập nhật đơn xuống bếp."""
    try:
        return StationRoutingService.apply_order_diff(
            db,
            update_id,
            by_user_id=current_user.id,
        )
    except OrderUpdateNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (OrderRoutingError, OrderItemNotFoundError, InvalidStateTransitionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
