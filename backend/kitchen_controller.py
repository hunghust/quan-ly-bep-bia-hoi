"""Mô-đun điều khiển chế biến tại trạm bếp và phục vụ ra bàn (PB-15..PB-18 - KitchenController).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC05 kịch bản 5.1, 5.2, 5.3; Phần VI mục 2).
- Quy tắc nghiệp vụ R09, R10, R11, NFR-02, NFR-03, NFR-05, NFR-06:
  + Đầu bếp trạm chỉ xem và thao tác các món thuộc trạm được phân công, sắp xếp FIFO (R09).
  + Mọi chuyển trạng thái đi qua máy trạng thái trung tâm `OrderItem` (`start_cooking`,
    `mark_ready`, `mark_completed`) và tự động ghi `ItemStatusLog` (NFR-05, NFR-06).
  + Khi món chuyển sang `ready`, gửi thông báo `item_ready` tới đúng Waiter tạo đơn (R11)
    và phát sự kiện nội bộ `item_ready` để module Kho (kịch bản 6.5) gắn vào cùng giao dịch.
  + Waiter xem các món `ready` của đơn mình và xác nhận `completed` ("Đã bưng").
"""

import sqlite3
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from auth_controller import User, require_roles, require_waiter
from database import get_db
from notification_service import NotificationService
from order_item import (
    InvalidStateTransitionError,
    OrderItem,
    OrderItemNotFoundError,
)


ACTIVE_STATION_STATUSES: Tuple[str, ...] = ("pending", "cooking", "ready")
ALLOWED_KITCHEN_TARGET_STATUSES = {"cooking", "ready", "completed"}

ItemReadyListener = Callable[[sqlite3.Connection, OrderItem, Optional[int]], Any]
_item_ready_listeners: List[ItemReadyListener] = []


class StationNotFoundError(LookupError):
    """Ném ra khi mã trạm bếp không tồn tại trong bảng Station."""


class KitchenAccessDeniedError(PermissionError):
    """Ném ra khi người dùng thao tác trên trạm hoặc đơn không thuộc quyền phụ trách."""


class InvalidKitchenActionError(ValueError):
    """Ném ra khi yêu cầu chuyển trạng thái tại trạm/bưng món không hợp lệ."""


def register_item_ready_listener(listener: ItemReadyListener) -> None:
    """Đăng ký hàm lắng nghe sự kiện `item_ready` (dành cho module Kho BOM 6.5)."""
    if listener not in _item_ready_listeners:
        _item_ready_listeners.append(listener)


def unregister_item_ready_listener(listener: ItemReadyListener) -> None:
    """Gỡ một hàm lắng nghe sự kiện `item_ready`."""
    if listener in _item_ready_listeners:
        _item_ready_listeners.remove(listener)


def clear_item_ready_listeners() -> None:
    """Xóa toàn bộ listener đã đăng ký (hữu ích khi thiết lập/dọn dẹp kiểm thử)."""
    _item_ready_listeners.clear()


_BASE_ITEM_SELECT = """
    SELECT
        oi.*,
        o.order_code AS order_code,
        o.table_no AS table_no,
        o.waiter_id AS waiter_id,
        u.full_name AS waiter_name,
        m.name AS dish_name,
        s.name AS station_name
    FROM OrderItem oi
    JOIN "Order" o ON o.id = oi.order_id
    JOIN MenuItem m ON m.id = oi.menu_item_id
    LEFT JOIN Station s ON s.id = oi.station_id
    LEFT JOIN "User" u ON u.id = o.waiter_id
"""


def _serialize_item_row(row: sqlite3.Row) -> Dict[str, Any]:
    """Chuyển bản ghi OrderItem đã JOIN ngữ cảnh đơn/món/trạm thành dict JSON chuẩn."""
    data = OrderItem.from_row(row).to_dict()
    data["order_code"] = row["order_code"] or f"ORD-{row['order_id']:03d}"
    data["table_no"] = row["table_no"]
    data["waiter_id"] = row["waiter_id"]
    data["waiter_name"] = row["waiter_name"]
    data["dish_name"] = row["dish_name"]
    data["station_name"] = row["station_name"]
    return data


def _load_item_context_row(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    """Tải OrderItem kèm ngữ cảnh đơn/món/trạm theo ID."""
    row = conn.execute(
        f"{_BASE_ITEM_SELECT} WHERE oi.id = ?;",
        (item_id,),
    ).fetchone()
    if row is None:
        raise OrderItemNotFoundError(f"Không tìm thấy OrderItem #{item_id}.")
    return row


class KitchenController:
    """Lớp điều khiển KitchenController (mẫu BCE) xử lý hiển thị trạm, nấu và bưng món."""

    @classmethod
    def list_station_items(
        cls,
        conn: sqlite3.Connection,
        station_id: str,
        *,
        statuses: Sequence[str] = ACTIVE_STATION_STATUSES,
        actor: Optional[User] = None,
    ) -> List[Dict[str, Any]]:
        """PB-15: Lấy danh sách món của một trạm theo thứ tự FIFO gửi sớm nhất (R09)."""
        cleaned_station = station_id.strip() if isinstance(station_id, str) else ""
        if not cleaned_station:
            raise InvalidKitchenActionError("Mã trạm bếp không được để trống.")

        station_exists = conn.execute(
            "SELECT 1 FROM Station WHERE id = ?;",
            (cleaned_station,),
        ).fetchone()
        if station_exists is None:
            raise StationNotFoundError(f"Không tìm thấy trạm bếp '{cleaned_station}'.")

        if actor is not None:
            if actor.role == "line_cook" and actor.station_id != cleaned_station:
                raise KitchenAccessDeniedError(
                    f"Bạn chỉ được xem danh sách món của trạm {actor.station_id or 'được phân công'}."
                )
            if actor.role not in ("line_cook", "head_chef"):
                raise KitchenAccessDeniedError("Bạn không có quyền xem màn hình trạm bếp.")

        cleaned_statuses = [s.strip() for s in statuses if isinstance(s, str) and s.strip()]
        if not cleaned_statuses:
            cleaned_statuses = list(ACTIVE_STATION_STATUSES)

        placeholders = ",".join("?" for _ in cleaned_statuses)
        rows = conn.execute(
            f"""
            {_BASE_ITEM_SELECT}
            WHERE oi.station_id = ? AND oi.status IN ({placeholders})
            ORDER BY oi.created_at ASC, oi.id ASC;
            """,
            (cleaned_station, *cleaned_statuses),
        ).fetchall()
        return [_serialize_item_row(row) for row in rows]

    @classmethod
    def list_all_stations_board(
        cls,
        conn: sqlite3.Connection,
        *,
        statuses: Sequence[str] = ACTIVE_STATION_STATUSES,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """PB-23: Tải toàn bộ danh sách món đang mở của tất cả trạm chỉ trong 1 truy vấn."""
        station_rows = conn.execute("SELECT id FROM Station ORDER BY id ASC;").fetchall()
        board: Dict[str, List[Dict[str, Any]]] = {row["id"]: [] for row in station_rows}

        cleaned_statuses = [s.strip() for s in statuses if isinstance(s, str) and s.strip()]
        if not cleaned_statuses:
            cleaned_statuses = list(ACTIVE_STATION_STATUSES)

        placeholders = ",".join("?" for _ in cleaned_statuses)
        rows = conn.execute(
            f"""
            {_BASE_ITEM_SELECT}
            WHERE oi.station_id IS NOT NULL AND oi.status IN ({placeholders})
            ORDER BY oi.created_at ASC, oi.id ASC;
            """,
            tuple(cleaned_statuses),
        ).fetchall()

        for row in rows:
            serialized = _serialize_item_row(row)
            st_id = serialized.get("station_id")
            if st_id is not None:
                board.setdefault(st_id, []).append(serialized)
        return board

    @classmethod
    def list_ready_items_for_waiter(
        cls,
        conn: sqlite3.Connection,
        waiter_id: int,
    ) -> List[Dict[str, Any]]:
        """PB-18: Lấy các món đang ở trạng thái `ready` thuộc đơn của Waiter."""
        if isinstance(waiter_id, bool) or not isinstance(waiter_id, int) or waiter_id <= 0:
            raise InvalidKitchenActionError("Mã nhân viên phục vụ không hợp lệ.")

        rows = conn.execute(
            f"""
            {_BASE_ITEM_SELECT}
            WHERE o.waiter_id = ? AND oi.status = 'ready'
            ORDER BY COALESCE(oi.ready_at, oi.created_at) ASC, oi.id ASC;
            """,
            (waiter_id,),
        ).fetchall()
        return [_serialize_item_row(row) for row in rows]

    @classmethod
    def list_all_stations_board(
        cls,
        conn: sqlite3.Connection,
        *,
        statuses: Sequence[str] = ACTIVE_STATION_STATUSES,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """PB-23: Tải toàn bộ danh sách món đang mở của tất cả trạm chỉ trong 1 truy vấn."""
        station_rows = conn.execute("SELECT id FROM Station ORDER BY id ASC;").fetchall()
        board: Dict[str, List[Dict[str, Any]]] = {row["id"]: [] for row in station_rows}

        cleaned_statuses = [s.strip() for s in statuses if isinstance(s, str) and s.strip()]
        if not cleaned_statuses:
            cleaned_statuses = list(ACTIVE_STATION_STATUSES)

        placeholders = ",".join("?" for _ in cleaned_statuses)
        rows = conn.execute(
            f"""
            {_BASE_ITEM_SELECT}
            WHERE oi.station_id IS NOT NULL AND oi.status IN ({placeholders})
            ORDER BY oi.created_at ASC, oi.id ASC;
            """,
            tuple(cleaned_statuses),
        ).fetchall()

        for row in rows:
            serialized = _serialize_item_row(row)
            st_id = serialized.get("station_id")
            if st_id is not None:
                board.setdefault(st_id, []).append(serialized)
        return board

    @classmethod
    def _emit_item_ready_event(
        cls,
        conn: sqlite3.Connection,
        item: OrderItem,
        by_user_id: Optional[int],
    ) -> None:
        """Phát sự kiện nội bộ `item_ready` cho các module đăng ký (vd: InventoryService BOM 6.5)."""
        for listener in list(_item_ready_listeners):
            listener(conn, item, by_user_id)

    @classmethod
    def change_item_status(
        cls,
        conn: sqlite3.Connection,
        item_id: int,
        new_status: str,
        *,
        actor: Optional[User] = None,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-16, PB-17, PB-18: Chuyển trạng thái món (`cooking`, `ready`, `completed`)."""
        target_status = new_status.strip() if isinstance(new_status, str) else ""
        if target_status not in ALLOWED_KITCHEN_TARGET_STATUSES:
            raise InvalidKitchenActionError(
                f"Trạng thái '{target_status}' không hợp lệ cho thao tác chế biến/phục vụ "
                "(chỉ chấp nhận: cooking, ready, completed)."
            )

        ctx_row = _load_item_context_row(conn, item_id)
        item = OrderItem.from_row(ctx_row)

        if actor is not None:
            if target_status in ("cooking", "ready"):
                if actor.role != "line_cook":
                    raise KitchenAccessDeniedError(
                        "Chỉ Đầu bếp trạm mới được phép nhận nấu hoặc báo hoàn thành món."
                    )
                if not item.station_id or actor.station_id != item.station_id:
                    raise KitchenAccessDeniedError(
                        "Bạn chỉ có thể thao tác trên các món thuộc trạm mình phụ trách."
                    )
            elif target_status == "completed":
                if actor.role != "waiter":
                    raise KitchenAccessDeniedError(
                        "Chỉ Nhân viên phục vụ mới được xác nhận đã bưng món ra bàn."
                    )
                if ctx_row["waiter_id"] is not None and actor.id != ctx_row["waiter_id"]:
                    raise KitchenAccessDeniedError(
                        "Bạn chỉ được xác nhận đã bưng đối với các món thuộc đơn của mình."
                    )

        resolved_user_id = (
            by_user_id
            if by_user_id is not None
            else (actor.id if actor is not None else None)
        )

        # NFR-06: Mọi thay đổi trạng thái đi qua duy nhất các phương thức của OrderItem
        if target_status == "cooking":
            updated = item.start_cooking(conn, by_user_id=resolved_user_id, commit=False)
        elif target_status == "ready":
            updated = item.mark_ready(conn, by_user_id=resolved_user_id, commit=False)

            waiter_id = ctx_row["waiter_id"]
            notif_target: Any = (
                {"role": "waiter", "user_id": waiter_id}
                if waiter_id is not None
                else "waiter"
            )
            order_code = ctx_row["order_code"] or f"ORD-{updated.order_id:03d}"
            table_no = ctx_row["table_no"]
            dish_name = ctx_row["dish_name"]
            NotificationService.notify(
                conn,
                notif_target,
                "item_ready",
                {
                    "order_id": updated.order_id,
                    "order_code": order_code,
                    "order_item_id": updated.id,
                    "table_no": table_no,
                    "menu_item_id": updated.menu_item_id,
                    "dish_name": dish_name,
                    "quantity": updated.quantity,
                    "station_id": updated.station_id,
                    "station_name": ctx_row["station_name"],
                    "message": (
                        f"{table_no} ({order_code}): Món xong — "
                        f"{dish_name} (×{updated.quantity})"
                    ),
                },
                commit=False,
            )
            cls._emit_item_ready_event(conn, updated, resolved_user_id)
        else:
            updated = item.mark_completed(conn, by_user_id=resolved_user_id, commit=False)

        if commit:
            conn.commit()

        fresh_row = _load_item_context_row(conn, updated.id)
        return _serialize_item_row(fresh_row)

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    changeItemStatus = change_item_status


class ItemStatusUpdateRequest(BaseModel):
    """Payload đổi trạng thái món tại trạm hoặc khi Waiter bưng ra bàn."""

    status: str = Field(..., min_length=1, description="Trạng thái đích: cooking | ready | completed")


router = APIRouter(prefix="/api", tags=["Kitchen & Serving"])


@router.get("/stations/board")
def get_stations_board_endpoint(
    status_filter: Optional[Iterable[str]] = Query(
        default=None,
        alias="status",
        description="Lọc tùy chọn theo trạng thái (mặc định: pending, cooking, ready)",
    ),
    _current_user: User = Depends(require_roles("head_chef")),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-23: Bếp trưởng lấy sơ đồ món của toàn bộ các trạm trong 1 request duy nhất."""
    statuses = list(status_filter) if status_filter else ACTIVE_STATION_STATUSES
    return KitchenController.list_all_stations_board(db, statuses=statuses)


@router.get("/stations/{station_id}/items")
def get_station_items_endpoint(
    station_id: str,
    status_filter: Optional[Iterable[str]] = Query(
        default=None,
        alias="status",
        description="Lọc tùy chọn theo trạng thái (mặc định: pending, cooking, ready)",
    ),
    current_user: User = Depends(require_roles("line_cook", "head_chef")),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-15: Lấy danh sách món của trạm sắp xếp theo FIFO gửi sớm nhất (R09)."""
    try:
        statuses = list(status_filter) if status_filter else ACTIVE_STATION_STATUSES
        return KitchenController.list_station_items(
            db,
            station_id,
            statuses=statuses,
            actor=current_user,
        )
    except StationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except KitchenAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except InvalidKitchenActionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/order-items/ready")
def get_ready_items_endpoint(
    current_user: User = Depends(require_waiter),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-18: Lấy các món sẵn sàng (`ready`) thuộc đơn của Waiter để bưng ra bàn (MH-W2)."""
    return KitchenController.list_ready_items_for_waiter(db, current_user.id)


@router.put("/order-items/{item_id}/status")
def change_item_status_endpoint(
    item_id: int,
    body: ItemStatusUpdateRequest,
    current_user: User = Depends(require_roles("line_cook", "waiter")),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-16, PB-17, PB-18: Đầu bếp chuyển `cooking`/`ready`; Waiter xác nhận `completed`."""
    try:
        return KitchenController.change_item_status(
            db,
            item_id,
            body.status,
            actor=current_user,
        )
    except OrderItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except KitchenAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidKitchenActionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

