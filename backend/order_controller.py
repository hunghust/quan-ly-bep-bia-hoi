"""Mô-đun thực thể Order và lớp điều khiển OrderController (PB-10, PB-12, PB-13).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC03 kịch bản 3.1, UC04 kịch bản 4.1;
  Phần V mục 1-2; Phần VI mục 2).
- Quy tắc nghiệp vụ R02, R03, R10, R11, NFR-02, NFR-03, NFR-05, NFR-06:
  + Waiter tạo order tổng ở trạng thái `awaiting_confirm`, các OrderItem ở `awaiting_confirm`
    qua máy trạng thái `OrderItem.create` (ghi nhận `ItemStatusLog`).
  + Từ chối tạo order nếu có bất kỳ món nào hết hàng (`is_sold_out = 1`, R03).
  + Bắn thông báo `order_new` tới Bếp trưởng (`head_chef`, R11).
  + Bếp trưởng xác nhận order tổng (`confirmOrder`): gọi `StationRoutingService` tách món
    theo trạm mặc định, lưu `confirmed_snapshot` và chuyển `Order` sang `confirmed` (R02).
  + Xác nhận lặp lại không tách trùng món, không ghi trùng log/thông báo (R02 idempotent).
"""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Union

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef, require_roles, require_waiter
from database import VALID_TABLE_NOS, get_db
from notification_service import NotificationService
from order_item import InvalidStateTransitionError, OrderItem
from station_routing_service import OrderRoutingError, StationRoutingService


VALID_ORDER_STATUSES = {"awaiting_confirm", "confirmed"}


class OrderNotFoundError(LookupError):
    """Ném ra khi không tìm thấy Order theo ID."""


class InvalidOrderError(ValueError):
    """Ném ra khi dữ liệu đầu vào hoặc trạng thái tạo/xác nhận order không hợp lệ."""


class SoldOutMenuItemsError(InvalidOrderError):
    """Ném ra khi có ít nhất một món đang báo hết hàng trong đơn gọi mới (R03)."""

    def __init__(self, sold_out_items: List[Dict[str, Any]]):
        self.sold_out_items = sold_out_items
        self.sold_out_item_ids = [int(item["id"]) for item in sold_out_items]
        names = ", ".join(item["name"] for item in sold_out_items)
        super().__init__(f"Có món đã hết hàng: {names}")


@dataclass
class Order:
    """Thực thể đơn gọi món tổng (Order) theo sơ đồ lớp miền."""

    id: int
    order_code: Optional[str]
    table_no: str
    waiter_id: Optional[int]
    status: str
    confirmed_snapshot: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    waiter_name: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Order":
        """Khởi tạo đối tượng Order từ bản ghi sqlite3.Row."""
        row_keys = row.keys()
        return cls(
            id=row["id"],
            order_code=row["order_code"],
            table_no=row["table_no"],
            waiter_id=row["waiter_id"],
            status=row["status"],
            confirmed_snapshot=row["confirmed_snapshot"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            waiter_name=row["waiter_name"] if "waiter_name" in row_keys else None,
        )

    @classmethod
    def get_by_id(cls, conn: sqlite3.Connection, order_id: int) -> "Order":
        """Tải Order từ CSDL theo ID; ném OrderNotFoundError nếu không tồn tại."""
        row = conn.execute(
            """
            SELECT o.*, u.full_name AS waiter_name
            FROM "Order" o
            LEFT JOIN "User" u ON o.waiter_id = u.id
            WHERE o.id = ?;
            """,
            (order_id,),
        ).fetchone()
        if row is None:
            raise OrderNotFoundError(f"Không tìm thấy đơn hàng #{order_id}.")
        return cls.from_row(row)

    def is_confirmed(self) -> bool:
        """Kiểm tra đơn hàng đã được Bếp trưởng xác nhận hay chưa."""
        return self.status == "confirmed"

    isConfirmed = is_confirmed

    def confirm(
        self,
        conn: sqlite3.Connection,
        snapshot: Union[str, Dict[str, Any]],
        *,
        commit: bool = True,
    ) -> "Order":
        """Lưu snapshot JSON và chuyển trạng thái Order sang `confirmed` (R02)."""
        snapshot_text = (
            snapshot
            if isinstance(snapshot, str)
            else json.dumps(snapshot, ensure_ascii=False)
        )
        conn.execute(
            """
            UPDATE "Order"
            SET status = 'confirmed',
                confirmed_snapshot = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'awaiting_confirm';
            """,
            (snapshot_text, self.id),
        )
        if commit:
            conn.commit()
        fresh = self.get_by_id(conn, self.id)
        self.__dict__.update(fresh.__dict__)
        return self

    def update_snapshot(
        self,
        conn: sqlite3.Connection,
        snapshot: Union[str, Dict[str, Any]],
        *,
        commit: bool = True,
    ) -> "Order":
        """Cập nhật confirmed_snapshot JSON cho đơn đã xác nhận (R02)."""
        snapshot_text = (
            snapshot
            if isinstance(snapshot, str)
            else json.dumps(snapshot, ensure_ascii=False)
        )
        conn.execute(
            """
            UPDATE "Order"
            SET confirmed_snapshot = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (snapshot_text, self.id),
        )
        if commit:
            conn.commit()
        fresh = self.get_by_id(conn, self.id)
        self.__dict__.update(fresh.__dict__)
        return self

    def to_dict(
        self,
        *,
        items: Optional[List[Dict[str, Any]]] = None,
        include_snapshot: bool = False,
    ) -> Dict[str, Any]:
        """Chuyển đổi thực thể Order sang dict chuẩn hóa trả JSON qua API."""
        data: Dict[str, Any] = {
            "id": self.id,
            "order_code": self.order_code or f"ORD-{self.id:03d}",
            "table_no": self.table_no,
            "waiter_id": self.waiter_id,
            "waiter_name": self.waiter_name,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if include_snapshot:
            data["confirmed_snapshot"] = self.confirmed_snapshot
        if items is not None:
            data["items"] = items
        return data


def _fetch_items_for_orders(
    conn: sqlite3.Connection,
    order_ids: Sequence[int],
) -> Dict[int, List[Dict[str, Any]]]:
    """Tải hàng loạt danh sách OrderItem kèm tên món và tên trạm cho nhiều order."""
    if not order_ids:
        return {}

    placeholders = ",".join("?" for _ in order_ids)
    rows = conn.execute(
        f"""
        SELECT oi.*, m.name AS dish_name, s.name AS station_name
        FROM OrderItem oi
        JOIN MenuItem m ON m.id = oi.menu_item_id
        LEFT JOIN Station s ON s.id = oi.station_id
        WHERE oi.order_id IN ({placeholders})
        ORDER BY oi.order_id ASC, oi.id ASC;
        """,
        tuple(order_ids),
    ).fetchall()

    grouped: Dict[int, List[Dict[str, Any]]] = {oid: [] for oid in order_ids}
    for row in rows:
        item_dict = OrderItem.from_row(row).to_dict()
        item_dict["dish_name"] = row["dish_name"]
        item_dict["station_name"] = row["station_name"]
        grouped[row["order_id"]].append(item_dict)
    return grouped


def _normalize_order_items_input(
    conn: sqlite3.Connection,
    items: Sequence[Union[Dict[str, Any], BaseModel]],
) -> tuple[List[Dict[str, Any]], Dict[int, sqlite3.Row]]:
    """Kiểm tra dữ liệu món đầu vào, xác minh tồn tại và cờ hết hàng (R03)."""
    if not items:
        raise InvalidOrderError("Đơn hàng phải có ít nhất 1 món.")

    normalized: List[Dict[str, Any]] = []
    requested_ids: List[int] = []

    for raw in items:
        entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
        menu_item_id = entry.get("menu_item_id")
        quantity = entry.get("quantity")
        raw_note = entry.get("note")

        if isinstance(menu_item_id, bool) or not isinstance(menu_item_id, int) or menu_item_id <= 0:
            raise InvalidOrderError("Mã món ăn (menu_item_id) phải là số nguyên dương.")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise InvalidOrderError("Số lượng món phải lớn hơn 0.")

        note = raw_note.strip() if isinstance(raw_note, str) else None
        if note == "":
            note = None

        normalized.append(
            {
                "menu_item_id": menu_item_id,
                "quantity": quantity,
                "note": note,
            }
        )
        if menu_item_id not in requested_ids:
            requested_ids.append(menu_item_id)

    placeholders = ",".join("?" for _ in requested_ids)
    menu_rows = conn.execute(
        f"""
        SELECT id, name, default_station_id, is_sold_out, active
        FROM MenuItem
        WHERE id IN ({placeholders});
        """,
        tuple(requested_ids),
    ).fetchall()
    menu_map = {row["id"]: row for row in menu_rows}

    missing_ids = [mid for mid in requested_ids if mid not in menu_map]
    if missing_ids:
        raise InvalidOrderError(
            f"Không tìm thấy món ăn trong thực đơn (ID: {', '.join(map(str, missing_ids))})."
        )

    inactive_names = [menu_map[mid]["name"] for mid in requested_ids if menu_map[mid]["active"] != 1]
    if inactive_names:
        raise InvalidOrderError(
            f"Có món đã ngừng phục vụ trong thực đơn: {', '.join(inactive_names)}."
        )

    sold_out_items = [
        {"id": mid, "name": menu_map[mid]["name"]}
        for mid in requested_ids
        if menu_map[mid]["is_sold_out"] == 1
    ]
    if sold_out_items:
        raise SoldOutMenuItemsError(sold_out_items)

    return normalized, menu_map


class OrderController:
    """Lớp điều khiển OrderController (mẫu BCE) xử lý tạo, xem và xác nhận order."""

    @classmethod
    def create_order(
        cls,
        conn: sqlite3.Connection,
        table_no: str,
        items: Sequence[Union[Dict[str, Any], BaseModel]],
        *,
        waiter_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản 3.1 (PB-10): Tạo order tổng và các OrderItem ở `awaiting_confirm`."""
        cleaned_table = table_no.strip() if isinstance(table_no, str) else ""
        if not cleaned_table:
            raise InvalidOrderError("Vui lòng chọn bàn cho đơn gọi món.")
        if cleaned_table not in VALID_TABLE_NOS:
            raise InvalidOrderError(f"Bàn '{cleaned_table}' không nằm trong danh sách bàn phục vụ.")

        normalized_items, menu_map = _normalize_order_items_input(conn, items)

        waiter_name: Optional[str] = None
        if waiter_id is not None:
            user_row = conn.execute(
                'SELECT id, full_name FROM "User" WHERE id = ?;',
                (waiter_id,),
            ).fetchone()
            if user_row is None:
                raise InvalidOrderError(f"Không tìm thấy nhân viên phục vụ #{waiter_id}.")
            waiter_name = user_row["full_name"]

        cur = conn.execute(
            """
            INSERT INTO "Order" (table_no, waiter_id, status)
            VALUES (?, ?, 'awaiting_confirm');
            """,
            (cleaned_table, waiter_id),
        )
        order_id = cur.lastrowid
        order_code = f"ORD-{order_id:03d}"
        conn.execute(
            'UPDATE "Order" SET order_code = ? WHERE id = ?;',
            (order_code, order_id),
        )

        created_summaries: List[Dict[str, Any]] = []
        for entry in normalized_items:
            created_item = OrderItem.create(
                conn,
                order_id=order_id,
                menu_item_id=entry["menu_item_id"],
                quantity=entry["quantity"],
                note=entry["note"],
                by_user_id=waiter_id,
                commit=False,
            )
            dish_name = menu_map[entry["menu_item_id"]]["name"]
            created_summaries.append(
                {
                    "order_item_id": created_item.id,
                    "menu_item_id": created_item.menu_item_id,
                    "dish_name": dish_name,
                    "quantity": created_item.quantity,
                    "note": created_item.note,
                }
            )

        summary_text = ", ".join(
            f"{it['dish_name']} (×{it['quantity']})" for it in created_summaries
        )
        NotificationService.notify(
            conn,
            "head_chef",
            "order_new",
            {
                "order_id": order_id,
                "order_code": order_code,
                "table_no": cleaned_table,
                "waiter_id": waiter_id,
                "waiter_name": waiter_name,
                "item_count": len(created_summaries),
                "items": created_summaries,
                "message": (
                    f"Order mới {order_code} • {cleaned_table} "
                    f"({len(created_summaries)} món): {summary_text}"
                ),
            },
            commit=False,
        )

        if commit:
            conn.commit()
        return cls.get_order(conn, order_id)

    @classmethod
    def get_order(cls, conn: sqlite3.Connection, order_id: int) -> Dict[str, Any]:
        """Lấy chi tiết một order tổng kèm danh sách món."""
        order = Order.get_by_id(conn, order_id)
        items_map = _fetch_items_for_orders(conn, [order.id])
        return order.to_dict(items=items_map.get(order.id, []))

    @classmethod
    def list_orders(
        cls,
        conn: sqlite3.Connection,
        *,
        status_filter: Optional[str] = None,
        waiter_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy danh sách các order tổng theo bộ lọc trạng thái / người tạo (phục vụ MH-B1, MH-W2)."""
        clauses: List[str] = []
        params: List[Any] = []

        if status_filter is not None:
            cleaned_status = status_filter.strip()
            if cleaned_status not in VALID_ORDER_STATUSES:
                raise InvalidOrderError(
                    f"Trạng thái lọc '{cleaned_status}' không hợp lệ "
                    f"(chỉ hỗ trợ awaiting_confirm hoặc confirmed)."
                )
            clauses.append("o.status = ?")
            params.append(cleaned_status)

        if waiter_id is not None:
            clauses.append("o.waiter_id = ?")
            params.append(waiter_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT o.*, u.full_name AS waiter_name
            FROM "Order" o
            LEFT JOIN "User" u ON o.waiter_id = u.id
            {where_sql}
            ORDER BY o.created_at ASC, o.id ASC;
            """,
            params,
        ).fetchall()

        orders = [Order.from_row(r) for r in rows]
        items_map = _fetch_items_for_orders(conn, [o.id for o in orders])
        return [o.to_dict(items=items_map.get(o.id, [])) for o in orders]

    @classmethod
    def confirm_order(
        cls,
        conn: sqlite3.Connection,
        order_id: int,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản 4.1 (PB-13): Xác nhận order tổng, tách món xuống trạm & lưu snapshot (R02)."""
        order = Order.get_by_id(conn, order_id)

        # R02: Idempotent nếu Bếp trưởng bấm xác nhận lại trên đơn đã confirmed
        if order.is_confirmed():
            result = cls.get_order(conn, order_id)
            result["already_confirmed"] = True
            return result

        StationRoutingService.dispatch_items_to_stations(
            conn,
            order,
            by_user_id=by_user_id,
            commit=False,
        )

        detailed_items = _fetch_items_for_orders(conn, [order.id]).get(order.id, [])
        snapshot = {
            "order_id": order.id,
            "order_code": order.order_code or f"ORD-{order.id:03d}",
            "table_no": order.table_no,
            "waiter_id": order.waiter_id,
            "confirmed_by_user_id": by_user_id,
            "items": [
                {
                    "order_item_id": it["id"],
                    "menu_item_id": it["menu_item_id"],
                    "dish_name": it["dish_name"],
                    "quantity": it["quantity"],
                    "note": it["note"],
                    "station_id": it["station_id"],
                    "status": it["status"],
                }
                for it in detailed_items
            ],
        }
        order.confirm(conn, snapshot=snapshot, commit=False)

        if commit:
            conn.commit()

        result = cls.get_order(conn, order_id)
        result["already_confirmed"] = False
        return result

    @classmethod
    def update_order(
        cls,
        conn: sqlite3.Connection,
        order_id: int,
        items: Sequence[Union[Dict[str, Any], BaseModel]],
        *,
        actor_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """Kịch bản A2 & 3.2 (PB-21): Cập nhật đơn `awaiting_confirm` (ghi đè) hoặc `confirmed` (tạo OrderUpdateRequest)."""
        order = Order.get_by_id(conn, order_id)
        if not items:
            raise InvalidOrderError("Danh sách món cập nhật không được để trống.")

        parsed_entries: List[Dict[str, Any]] = []
        seen_item_ids = set()
        for raw in items:
            entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
            order_item_id = entry.get("order_item_id")
            menu_item_id = entry.get("menu_item_id")
            quantity = entry.get("quantity")
            raw_note = entry.get("note")
            cancel = bool(entry.get("cancel", False))
            rework = bool(entry.get("rework", False))

            if order_item_id is not None:
                if isinstance(order_item_id, bool) or not isinstance(order_item_id, int) or order_item_id <= 0:
                    raise InvalidOrderError("Mã dòng món (order_item_id) phải là số nguyên dương.")
                if order_item_id in seen_item_ids:
                    raise InvalidOrderError(
                        f"Dòng món #{order_item_id} bị lặp lại trong yêu cầu cập nhật."
                    )
                seen_item_ids.add(order_item_id)

            if isinstance(menu_item_id, bool) or not isinstance(menu_item_id, int) or menu_item_id <= 0:
                raise InvalidOrderError("Mã món ăn (menu_item_id) phải là số nguyên dương.")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise InvalidOrderError("Số lượng món phải lớn hơn 0.")

            note = raw_note.strip() if isinstance(raw_note, str) else None
            if note == "":
                note = None

            parsed_entries.append(
                {
                    "order_item_id": order_item_id,
                    "menu_item_id": menu_item_id,
                    "quantity": quantity,
                    "note": note,
                    "cancel": cancel,
                    "rework": rework,
                }
            )

        order_code = order.order_code or f"ORD-{order.id:03d}"

        # Ngoại lệ A2: Đơn chưa được Bếp trưởng xác nhận -> ghi đè trực tiếp các OrderItem awaiting_confirm
        if order.status == "awaiting_confirm":
            existing_rows = conn.execute(
                "SELECT id FROM OrderItem WHERE order_id = ?;",
                (order.id,),
            ).fetchall()
            existing_ids = {r["id"] for r in existing_rows}
            for entry in parsed_entries:
                if entry["order_item_id"] is not None and entry["order_item_id"] not in existing_ids:
                    raise InvalidOrderError(
                        f"Dòng món #{entry['order_item_id']} không thuộc đơn hàng {order_code}."
                    )

            active_entries = [e for e in parsed_entries if not e["cancel"]]
            if not active_entries:
                raise InvalidOrderError("Đơn hàng phải có ít nhất 1 món còn hiệu lực.")

            normalized_items, menu_map = _normalize_order_items_input(conn, active_entries)
            conn.execute("DELETE FROM OrderItem WHERE order_id = ?;", (order.id,))

            updated_summaries: List[Dict[str, Any]] = []
            for entry in normalized_items:
                created_item = OrderItem.create(
                    conn,
                    order_id=order.id,
                    menu_item_id=entry["menu_item_id"],
                    quantity=entry["quantity"],
                    note=entry["note"],
                    by_user_id=actor_user_id or order.waiter_id,
                    commit=False,
                )
                updated_summaries.append(
                    {
                        "order_item_id": created_item.id,
                        "menu_item_id": created_item.menu_item_id,
                        "dish_name": menu_map[entry["menu_item_id"]]["name"],
                        "quantity": created_item.quantity,
                        "note": created_item.note,
                    }
                )

            conn.execute(
                'UPDATE "Order" SET updated_at = CURRENT_TIMESTAMP WHERE id = ?;',
                (order.id,),
            )
            summary_text = ", ".join(
                f"{it['dish_name']} (×{it['quantity']})" for it in updated_summaries
            )
            NotificationService.notify(
                conn,
                "head_chef",
                "order_updated",
                {
                    "order_id": order.id,
                    "order_code": order_code,
                    "table_no": order.table_no,
                    "mode": "overwritten",
                    "item_count": len(updated_summaries),
                    "items": updated_summaries,
                    "message": (
                        f"Cập nhật order chờ duyệt {order_code} • {order.table_no} "
                        f"({len(updated_summaries)} món): {summary_text}"
                    ),
                },
                commit=False,
            )

            if commit:
                conn.commit()
            return {"mode": "overwritten", "order": cls.get_order(conn, order.id)}

        # Kịch bản 3.2: Đơn đã xác nhận -> chỉ kiểm tra hết hàng với món THÊM MỚI (R03), lưu OrderUpdateRequest
        snapshot_data: Dict[str, Any] = {}
        if order.confirmed_snapshot:
            try:
                loaded = json.loads(order.confirmed_snapshot)
                if isinstance(loaded, dict):
                    snapshot_data = loaded
            except (TypeError, ValueError):
                snapshot_data = {}

        snapshot_items = snapshot_data.get("items")
        if not isinstance(snapshot_items, list):
            live_items = _fetch_items_for_orders(conn, [order.id]).get(order.id, [])
            snapshot_items = [
                {
                    "order_item_id": it["id"],
                    "menu_item_id": it["menu_item_id"],
                    "dish_name": it["dish_name"],
                    "quantity": it["quantity"],
                    "note": it["note"],
                    "station_id": it["station_id"],
                    "status": it["status"],
                }
                for it in live_items
                if it["status"] != "cancelled"
            ]

        snapshot_by_id = {
            int(it["order_item_id"]): it
            for it in snapshot_items
            if it.get("order_item_id") is not None and it.get("status") != "cancelled"
        }

        added_entries: List[Dict[str, Any]] = []
        for entry in parsed_entries:
            oid = entry["order_item_id"]
            if oid is None:
                if not entry["cancel"]:
                    added_entries.append(entry)
                continue
            if oid not in snapshot_by_id:
                raise InvalidOrderError(
                    f"Dòng món #{oid} không thuộc đơn đã xác nhận {order_code} hoặc đã bị huỷ."
                )
            if entry["menu_item_id"] != int(snapshot_by_id[oid]["menu_item_id"]):
                raise InvalidOrderError(
                    f"Không thể đổi loại món trực tiếp trên dòng #{oid}; vui lòng huỷ dòng cũ và thêm món mới."
                )

        menu_names: Dict[int, Dict[str, Any]] = {}
        if added_entries:
            _, menu_map = _normalize_order_items_input(conn, added_entries)
            for mid, mrow in menu_map.items():
                menu_names[int(mid)] = {
                    "name": mrow["name"],
                    "default_station_id": mrow["default_station_id"],
                }

        diff = StationRoutingService.compute_order_diff(
            snapshot_items,
            parsed_entries,
            menu_names=menu_names,
        )
        if not diff["added"] and not diff["cancelled"] and not diff["note_changed"]:
            raise InvalidOrderError("Không phát hiện thay đổi nào so với đơn đã xác nhận.")

        proposed_json = json.dumps(parsed_entries, ensure_ascii=False)
        diff_json = json.dumps(diff, ensure_ascii=False)
        existing_req = conn.execute(
            """
            SELECT id FROM OrderUpdateRequest
            WHERE order_id = ? AND status = 'pending'
            ORDER BY id DESC
            LIMIT 1;
            """,
            (order.id,),
        ).fetchone()
        if existing_req is not None:
            update_id = existing_req["id"]
            conn.execute(
                """
                UPDATE OrderUpdateRequest
                SET waiter_id = ?,
                    proposed_items_json = ?,
                    diff_json = ?,
                    created_at = CURRENT_TIMESTAMP
                WHERE id = ?;
                """,
                (actor_user_id or order.waiter_id, proposed_json, diff_json, update_id),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO OrderUpdateRequest (order_id, waiter_id, proposed_items_json, diff_json, status)
                VALUES (?, ?, ?, ?, 'pending');
                """,
                (order.id, actor_user_id or order.waiter_id, proposed_json, diff_json),
            )
            update_id = cur.lastrowid

        added_count = len(diff["added"])
        cancelled_count = len(diff["cancelled"])
        note_changed_count = len(diff["note_changed"])
        parts: List[str] = []
        if added_count:
            parts.append(f"+{added_count} thêm")
        if cancelled_count:
            parts.append(f"{cancelled_count} huỷ")
        if note_changed_count:
            parts.append(f"{note_changed_count} sửa/làm lại")

        NotificationService.notify(
            conn,
            "head_chef",
            "order_updated",
            {
                "order_id": order.id,
                "order_code": order_code,
                "table_no": order.table_no,
                "update_request_id": update_id,
                "mode": "update_requested",
                "diff_summary": {
                    "added_count": added_count,
                    "cancelled_count": cancelled_count,
                    "note_changed_count": note_changed_count,
                },
                "message": (
                    f"Yêu cầu cập nhật {order_code} • {order.table_no}: "
                    + ", ".join(parts)
                ),
            },
            commit=False,
        )

        if commit:
            conn.commit()
        update_request = StationRoutingService.get_order_update(conn, update_id)
        update_request.pop("order_waiter_id", None)
        return {"mode": "update_requested", "update_request": update_request}

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    createOrder = create_order
    confirmOrder = confirm_order
    updateOrder = update_order


class OrderItemInput(BaseModel):
    """Dòng món khi Waiter tạo order mới."""

    menu_item_id: int = Field(..., gt=0, description="ID món ăn trong MenuItem")
    quantity: int = Field(..., gt=0, description="Số lượng suất gọi (> 0)")
    note: Optional[str] = Field(default=None, description="Ghi chú chế biến cho món")


class OrderCreateRequest(BaseModel):
    """Payload tạo order tổng mới (POST /api/orders)."""

    table_no: str = Field(..., min_length=1, description="Tên bàn ăn (ví dụ: Bàn 03)")
    items: List[OrderItemInput] = Field(..., min_length=1, description="Danh sách món gọi")


class OrderUpdateItemInput(BaseModel):
    """Dòng món khi Waiter cập nhật đơn hàng đã tạo (PB-21)."""

    order_item_id: Optional[int] = Field(
        default=None,
        gt=0,
        description="ID dòng món cũ (bỏ trống nếu là món thêm mới)",
    )
    menu_item_id: int = Field(..., gt=0, description="ID món ăn trong MenuItem")
    quantity: int = Field(..., gt=0, description="Số lượng suất gọi (> 0)")
    note: Optional[str] = Field(default=None, description="Ghi chú chế biến cho món")
    cancel: bool = Field(default=False, description="Đánh dấu yêu cầu huỷ dòng món cũ")
    rework: bool = Field(default=False, description="Đánh dấu yêu cầu làm lại dòng món cũ")


class OrderUpdateRequestBody(BaseModel):
    """Payload cập nhật đơn hàng (PUT /api/orders/{order_id})."""

    items: List[OrderUpdateItemInput] = Field(
        ..., min_length=1, description="Danh sách món đề xuất sau cập nhật"
    )


router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_order_endpoint(
    body: OrderCreateRequest,
    current_user: User = Depends(require_waiter),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 3.1 (PB-10): Waiter tạo order tổng mới gửi Bếp trưởng."""
    try:
        return OrderController.create_order(
            db,
            body.table_no,
            body.items,
            waiter_id=current_user.id,
        )
    except SoldOutMenuItemsError as exc:
        # Khớp API_Contract_Sprint1.md: trả top-level detail và sold_out_item_ids (R03)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": str(exc),
                "sold_out_item_ids": exc.sold_out_item_ids,
            },
        )
    except InvalidOrderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("")
def list_orders_endpoint(
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="Lọc theo trạng thái order (awaiting_confirm | confirmed)",
    ),
    mine: bool = Query(default=False, description="Chỉ lấy các đơn do tài khoản hiện tại tạo"),
    current_user: User = Depends(require_roles("head_chef", "waiter")),
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy danh sách order tổng (phục vụ MH-B1 chờ xác nhận và theo dõi đơn)."""
    try:
        waiter_filter = current_user.id if (mine or current_user.role == "waiter") else None
        return OrderController.list_orders(
            db,
            status_filter=status_filter,
            waiter_id=waiter_filter,
        )
    except InvalidOrderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/{order_id}")
def get_order_endpoint(
    order_id: int,
    current_user: User = Depends(require_roles("head_chef", "waiter")),
    db: sqlite3.Connection = Depends(get_db),
):
    """Xem chi tiết một order tổng theo ID."""
    try:
        order = OrderController.get_order(db, order_id)
        if current_user.role == "waiter" and order.get("waiter_id") != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền xem đơn hàng của nhân viên phục vụ khác.",
            )
        return order
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.put("/{order_id}/confirm")
def confirm_order_endpoint(
    order_id: int,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 4.1 (PB-13): Bếp trưởng xác nhận order tổng và tách món về từng trạm."""
    try:
        return OrderController.confirm_order(
            db,
            order_id,
            by_user_id=current_user.id,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except (OrderRoutingError, InvalidOrderError, InvalidStateTransitionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.put("/{order_id}")
def update_order_endpoint(
    order_id: int,
    body: OrderUpdateRequestBody,
    current_user: User = Depends(require_waiter),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản A2 & 3.2 (PB-21): Waiter cập nhật đơn hàng (ghi đè hoặc tạo OrderUpdateRequest)."""
    try:
        order = Order.get_by_id(db, order_id)
        if order.waiter_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền cập nhật đơn hàng của nhân viên phục vụ khác.",
            )
        return OrderController.update_order(
            db,
            order_id,
            body.items,
            actor_user_id=current_user.id,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except SoldOutMenuItemsError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": str(exc),
                "sold_out_item_ids": exc.sold_out_item_ids,
            },
        )
    except (InvalidOrderError, OrderRoutingError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

