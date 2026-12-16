"""Dịch vụ điều phối, tách món và điều chuyển món giữa các trạm bếp (PB-13, PB-24 - StationRoutingService).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC04 kịch bản 4.1, 4.2; Phần V mục 1-2; Phần VI mục 2).
- Quy tắc nghiệp vụ R01, R02, R10, R11, NFR-02, NFR-03, NFR-05, NFR-06:
  + Kịch bản 4.1 (PB-13): Tách từng `OrderItem` đang `awaiting_confirm` về `default_station_id`,
    chuyển sang `pending` qua `OrderItem.confirm_dispatch(...)` và báo trạm (`item_new`).
  + Kịch bản 4.2 (PB-24): Điều chuyển một hoặc nhiều món đang `pending` sang trạm khác qua
    `OrderItem.reassign_to(...)` (R01); từ chối kèm lý do nếu món đang `cooking`/`ready`/`completed`/`cancelled`.
"""

import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Union

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef
from database import get_db
from notification_service import NotificationService
from order_item import (
    InvalidStateTransitionError,
    OrderItem,
    OrderItemNotFoundError,
)


STATUS_VI_LABELS: Dict[str, str] = {
    "awaiting_confirm": "chờ bếp trưởng duyệt",
    "pending": "chờ chế biến",
    "cooking": "đang nấu",
    "ready": "sẵn sàng ra đồ",
    "completed": "đã bưng ra bàn",
    "cancelled": "đã huỷ",
}


class OrderRoutingError(ValueError):
    """Ném ra khi quá trình tách/điều chuyển món xuống trạm gặp dữ liệu không hợp lệ."""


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

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    dispatchItemsToStations = dispatch_items_to_stations
    reassignItem = reassign_item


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
