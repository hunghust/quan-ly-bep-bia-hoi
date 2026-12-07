"""Mô-đun điều khiển tạo và truy vấn đơn gọi món (PB-10).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (UC03 kịch bản 3.1; Phần V mục 1; Phần VI mục 2 & 3.1).
- Quy tắc nghiệp vụ R02, R03, R10, R11, A3, NFR-02, NFR-03, NFR-06:
  + Chỉ Waiter được phép tạo order (403 nếu vai trò khác).
  + Kiểm tra tất cả món trong giỏ phải đang mở bán (active=1, is_sold_out=0) theo R03;
    nếu có món hết hàng thì từ chối tạo order và nêu rõ tên các món hết hàng.
  + Tạo `"Order"` ở trạng thái `awaiting_confirm` và các `OrderItem` thông qua
    `OrderItem.create(..., commit=False)` để tự động ghi `ItemStatusLog`.
  + Phát thông báo `order_new` tới `head_chef` qua `NotificationService` trong cùng transaction.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from auth_controller import User, get_current_user, require_head_chef, require_waiter
from database import get_db
from notification_service import NotificationService
from order_item import OrderItem
from station_routing_service import StationRoutingService


VALID_ORDER_STATUSES = {"awaiting_confirm", "confirmed"}


class OrderNotFoundError(LookupError):
    """Ném ra khi không tìm thấy đơn gọi món theo ID."""


class InvalidOrderError(ValueError):
    """Ném ra khi dữ liệu đơn gọi món không hợp lệ (trống bàn, trống món, số lượng sai...)."""


class SoldOutMenuItemsError(ValueError):
    """Ném ra khi có món trong đơn đang hết hàng hoặc ngừng bán (R03)."""

    def __init__(self, sold_out_items: List[Dict[str, Any]]):
        self.sold_out_items = sold_out_items
        names = ", ".join(item["name"] for item in sold_out_items)
        super().__init__(f"Không thể tạo đơn vì có món đã hết hàng: {names}.")


@dataclass
class Order:
    """Thực thể đơn gọi món trong bảng \"Order\" (Phần V, mục 1)."""

    id: int
    order_code: Optional[str]
    table_no: str
    waiter_id: Optional[int]
    status: str
    confirmed_snapshot: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    waiter_name: Optional[str] = None
    items: List[Dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_row(cls, row: sqlite3.Row, items: Optional[List[Dict[str, Any]]] = None) -> "Order":
        """Khởi tạo đối tượng Order từ bản ghi sqlite3.Row."""
        keys = row.keys()
        return cls(
            id=row["id"],
            order_code=row["order_code"],
            table_no=row["table_no"],
            waiter_id=row["waiter_id"],
            status=row["status"],
            confirmed_snapshot=row["confirmed_snapshot"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            waiter_name=row["waiter_name"] if "waiter_name" in keys else None,
            items=items if items is not None else [],
        )

    def is_confirmed(self) -> bool:
        """Kiểm tra đơn đã được Bếp trưởng xác nhận hay chưa."""
        return self.status == "confirmed"

    isConfirmed = is_confirmed

    @classmethod
    def get_by_id(cls, conn: sqlite3.Connection, order_id: int) -> "Order":
        """Tải Order kèm danh sách OrderItem chi tiết; ném OrderNotFoundError nếu không tồn tại."""
        row = conn.execute(
            """
            SELECT o.id, o.order_code, o.table_no, o.waiter_id, o.status,
                   o.confirmed_snapshot, o.created_at, o.updated_at,
                   u.full_name AS waiter_name
            FROM "Order" o
            LEFT JOIN "User" u ON o.waiter_id = u.id
            WHERE o.id = ?;
            """,
            (order_id,),
        ).fetchone()
        if row is None:
            raise OrderNotFoundError(f"Không tìm thấy đơn hàng #{order_id}.")

        item_rows = conn.execute(
            """
            SELECT oi.*, m.name AS menu_item_name, m.default_station_id,
                   s.name AS station_name
            FROM OrderItem oi
            JOIN MenuItem m ON oi.menu_item_id = m.id
            LEFT JOIN Station s ON oi.station_id = s.id
            WHERE oi.order_id = ?
            ORDER BY oi.id ASC;
            """,
            (order_id,),
        ).fetchall()
        items = [
            {
                **OrderItem.from_row(r).to_dict(),
                "menu_item_name": r["menu_item_name"],
                "default_station_id": r["default_station_id"],
                "station_name": r["station_name"],
            }
            for r in item_rows
        ]
        return cls.from_row(row, items=items)

    def to_dict(self) -> Dict[str, Any]:
        """Chuyển thực thể Order thành dict trả JSON qua REST API."""
        return {
            "id": self.id,
            "order_code": self.order_code,
            "table_no": self.table_no,
            "waiter_id": self.waiter_id,
            "waiter_name": self.waiter_name,
            "status": self.status,
            "is_confirmed": self.is_confirmed(),
            "has_snapshot": self.confirmed_snapshot is not None,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "items": self.items,
        }


class OrderController:
    """Lớp điều khiển OrderController (mẫu BCE) xử lý tạo & truy vấn đơn gọi món."""

    @staticmethod
    def create_order(
        conn: sqlite3.Connection,
        table_no: str,
        items: List[Dict[str, Any]],
        waiter_id: int,
        *,
        commit: bool = True,
    ) -> Order:
        """Kịch bản 3.1: Waiter tạo order mới (awaiting_confirm), kiểm tra R03 và báo Bếp trưởng."""
        cleaned_table = table_no.strip() if isinstance(table_no, str) else ""
        if not cleaned_table:
            raise InvalidOrderError("Bắt buộc chọn bàn khi tạo đơn gọi món.")

        if not items or not isinstance(items, list):
            raise InvalidOrderError("Đơn gọi món phải có ít nhất 1 món.")

        normalized_items: List[Dict[str, Any]] = []
        for idx, raw in enumerate(items, start=1):
            if not isinstance(raw, dict):
                raise InvalidOrderError(f"Dòng món thứ {idx} không hợp lệ.")
            menu_item_id = raw.get("menu_item_id")
            quantity = raw.get("quantity", 1)
            raw_note = raw.get("note")
            note = raw_note.strip() if isinstance(raw_note, str) and raw_note.strip() else None

            if isinstance(menu_item_id, bool) or not isinstance(menu_item_id, int):
                raise InvalidOrderError(f"Dòng món thứ {idx} thiếu mã món hợp lệ.")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise InvalidOrderError(f"Số lượng của món #{menu_item_id} phải lớn hơn 0.")
            normalized_items.append(
                {
                    "menu_item_id": menu_item_id,
                    "quantity": quantity,
                    "note": note,
                }
            )

        # Kiểm tra sự tồn tại và tình trạng bán (R03) của toàn bộ món trước khi ghi DB
        unique_ids = sorted({item["menu_item_id"] for item in normalized_items})
        placeholders = ", ".join("?" for _ in unique_ids)
        menu_rows = conn.execute(
            f"""
            SELECT id, name, default_station_id, is_sold_out, active
            FROM MenuItem
            WHERE id IN ({placeholders});
            """,
            unique_ids,
        ).fetchall()
        menu_map = {r["id"]: r for r in menu_rows}

        missing_ids = [mid for mid in unique_ids if mid not in menu_map]
        if missing_ids:
            raise InvalidOrderError(
                f"Không tìm thấy món trong thực đơn: {', '.join(str(x) for x in missing_ids)}."
            )

        inactive_names = [menu_map[mid]["name"] for mid in unique_ids if menu_map[mid]["active"] != 1]
        if inactive_names:
            raise InvalidOrderError(
                f"Món hiện đã ngừng phục vụ: {', '.join(inactive_names)}."
            )

        sold_out = [
            {"id": menu_map[mid]["id"], "name": menu_map[mid]["name"]}
            for mid in unique_ids
            if menu_map[mid]["is_sold_out"] == 1
        ]
        if sold_out:
            raise SoldOutMenuItemsError(sold_out)

        # Tạo Order và các OrderItem trong cùng 1 transaction
        cur = conn.execute(
            """
            INSERT INTO "Order" (table_no, waiter_id, status)
            VALUES (?, ?, 'awaiting_confirm');
            """,
            (cleaned_table, waiter_id),
        )
        order_id = cur.lastrowid
        order_code = f"ORD-{order_id:04d}"
        conn.execute(
            'UPDATE "Order" SET order_code = ? WHERE id = ?;',
            (order_code, order_id),
        )

        for item in normalized_items:
            OrderItem.create(
                conn,
                order_id=order_id,
                menu_item_id=item["menu_item_id"],
                quantity=item["quantity"],
                note=item["note"],
                by_user_id=waiter_id,
                commit=False,
            )

        NotificationService.notify(
            conn,
            {"role": "head_chef"},
            "order_new",
            {
                "order_id": order_id,
                "order_code": order_code,
                "table_no": cleaned_table,
                "waiter_id": waiter_id,
                "item_count": len(normalized_items),
            },
            commit=False,
        )

        if commit:
            conn.commit()
        return Order.get_by_id(conn, order_id)

    createOrder = create_order

    @staticmethod
    def list_orders(
        conn: sqlite3.Connection,
        *,
        status_filter: Optional[str] = None,
        table_no: Optional[str] = None,
        waiter_id: Optional[int] = None,
        limit: int = 50,
    ) -> List[Order]:
        """Lấy danh sách đơn gọi món kèm chi tiết món (phục vụ MH-B1 & MH-W2)."""
        if status_filter is not None and status_filter not in VALID_ORDER_STATUSES:
            raise InvalidOrderError(
                f"Trạng thái đơn '{status_filter}' không hợp lệ."
            )

        clauses: List[str] = []
        params: List[Any] = []
        if status_filter is not None:
            clauses.append("status = ?")
            params.append(status_filter)
        if table_no is not None and table_no.strip():
            clauses.append("table_no = ?")
            params.append(table_no.strip())
        if waiter_id is not None:
            clauses.append("waiter_id = ?")
            params.append(waiter_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY created_at ASC, id ASC"
            if status_filter == "awaiting_confirm"
            else "ORDER BY id DESC"
        )
        params.append(limit)

        rows = conn.execute(
            f'SELECT id FROM "Order" {where_sql} {order_sql} LIMIT ?;',
            params,
        ).fetchall()
        return [Order.get_by_id(conn, r["id"]) for r in rows]

    @staticmethod
    def confirm_order(
        conn: sqlite3.Connection,
        order_id: int,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Order:
        """Kịch bản 4.1 (PB-13, R02): Bếp trưởng xác nhận order, lưu snapshot và tách xuống trạm."""
        order = Order.get_by_id(conn, order_id)
        if order.is_confirmed():
            # R02: Xác nhận lặp không tách lại món trùng và không phát thông báo trùng
            return order

        StationRoutingService.dispatch_items_to_stations(
            conn,
            order_id,
            by_user_id=by_user_id,
            commit=False,
        )

        # Tải lại danh sách món sau khi gán trạm & chuyển pending để lưu snapshot chuẩn xác (R02)
        refreshed = Order.get_by_id(conn, order_id)
        snapshot = {
            "order_id": refreshed.id,
            "order_code": refreshed.order_code,
            "table_no": refreshed.table_no,
            "items": [
                {
                    "order_item_id": it["id"],
                    "menu_item_id": it["menu_item_id"],
                    "menu_item_name": it["menu_item_name"],
                    "quantity": it["quantity"],
                    "note": it["note"],
                    "station_id": it["station_id"],
                    "status": it["status"],
                }
                for it in refreshed.items
            ],
        }
        conn.execute(
            """
            UPDATE "Order"
            SET status = 'confirmed',
                confirmed_snapshot = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?;
            """,
            (json.dumps(snapshot, ensure_ascii=False), order_id),
        )

        if commit:
            conn.commit()
        return Order.get_by_id(conn, order_id)

    confirmOrder = confirm_order


class OrderItemInput(BaseModel):
    """Dòng món gửi lên khi tạo đơn."""

    menu_item_id: int = Field(..., ge=1)
    quantity: int = Field(default=1, ge=1)
    note: Optional[str] = None


class CreateOrderRequest(BaseModel):
    """Payload tạo đơn gọi món mới (UC03 - 3.1)."""

    table_no: str = Field(..., min_length=1, description="Tên bàn, ví dụ: Bàn 01")
    items: List[OrderItemInput] = Field(..., min_length=1)


router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("", status_code=status.HTTP_201_CREATED)
def create_order_endpoint(
    body: CreateOrderRequest,
    current_user: User = Depends(require_waiter),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 3.1: Waiter tạo order mới ở trạng thái awaiting_confirm."""
    try:
        order = OrderController.create_order(
            db,
            body.table_no,
            [item.model_dump() for item in body.items],
            waiter_id=current_user.id,
        )
        return order.to_dict()
    except SoldOutMenuItemsError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": str(exc),
                "sold_out_items": exc.sold_out_items,
            },
        )
    except InvalidOrderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("")
def list_orders_endpoint(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    table_no: Optional[str] = Query(default=None),
    waiter_id: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    _current_user: User = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy danh sách đơn gọi món (MH-B1 lọc ?status=awaiting_confirm, MH-W2 lọc ?table_no=...)."""
    try:
        orders = OrderController.list_orders(
            db,
            status_filter=status_filter,
            table_no=table_no,
            waiter_id=waiter_id,
            limit=limit,
        )
        return [o.to_dict() for o in orders]
    except InvalidOrderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/{order_id}")
def get_order_endpoint(
    order_id: int,
    _current_user: User = Depends(get_current_user),
    db: sqlite3.Connection = Depends(get_db),
):
    """Xem chi tiết một đơn gọi món kèm danh sách OrderItem."""
    try:
        return Order.get_by_id(db, order_id).to_dict()
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/{order_id}/confirm")
def confirm_order_endpoint(
    order_id: int,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 4.1 (PB-13): Bếp trưởng xác nhận order và tách món xuống từng trạm."""
    try:
        order = OrderController.confirm_order(
            db,
            order_id,
            by_user_id=current_user.id,
        )
        return order.to_dict()
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
