"""Mô-đun dịch vụ thông báo thời gian thực qua polling (PB-04).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần V mục 1; Phần VI mục 2 & 4).
- Quy tắc nghiệp vụ R06, R07, R10, R11, NFR-01, NFR-03, NFR-06:
  + Hỗ trợ đầy đủ 8 loại thông báo chuẩn của hệ thống.
  + Cho phép truyền `conn` và `commit=False` để dùng chung transaction với các
    controller/service khác (`OrderController`, `StationRoutingService`,
    `MenuController`, `KitchenController`, `InventoryService`, `OverdueScheduler`).
  + Hỗ trợ polling theo `since_id`, `unread_only`, `role`, `station_id`, `user_id`.
"""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Query

from database import get_db


VALID_NOTIFICATION_TYPES: Set[str] = {
    "order_new",
    "order_updated",
    "item_new",
    "item_ready",
    "item_overdue",
    "item_cancel_rejected",
    "low_stock",
    "menu_changed",
}

VALID_TARGET_ROLES: Set[str] = {
    "waiter",
    "head_chef",
    "line_cook",
}


class NotificationNotFoundError(LookupError):
    """Ném ra khi không tìm thấy thông báo theo ID."""


class InvalidNotificationError(ValueError):
    """Ném ra khi loại thông báo, người nhận hoặc nội dung payload không hợp lệ."""


class NotificationAccessDeniedError(PermissionError):
    """Ném ra khi người dùng cố thao tác trên thông báo không thuộc phạm vi nhận của mình."""


def _parse_payload(raw_payload: str) -> Optional[Any]:
    """Giải mã payload JSON nếu hợp lệ; trả None nếu là chuỗi văn bản thuần."""
    try:
        parsed = json.loads(raw_payload)
        if isinstance(parsed, (dict, list)):
            return parsed
    except (TypeError, ValueError):
        pass
    return None


def _serialize_payload(payload: Union[str, Dict[str, Any], List[Any]]) -> str:
    """Chuẩn hóa payload thành chuỗi không rỗng để lưu cột TEXT NOT NULL."""
    if payload is None:
        raise InvalidNotificationError("Nội dung thông báo (payload) không được để trống.")
    if isinstance(payload, str):
        cleaned = payload.strip()
        if not cleaned:
            raise InvalidNotificationError("Nội dung thông báo (payload) không được rỗng.")
        return cleaned
    if isinstance(payload, (dict, list)):
        if len(payload) == 0:
            raise InvalidNotificationError("Nội dung thông báo (payload) không được rỗng.")
        return json.dumps(payload, ensure_ascii=False)
    raise InvalidNotificationError("Định dạng payload thông báo không được hỗ trợ.")


def _normalize_target(
    target: Union[str, int, Dict[str, Any]],
) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Chuẩn hóa tham số `target` về bộ (target_role, target_user_id, target_station_id)."""
    target_role: Optional[str] = None
    target_user_id: Optional[int] = None
    target_station_id: Optional[str] = None

    if isinstance(target, int) and not isinstance(target, bool):
        target_user_id = target
    elif isinstance(target, str):
        cleaned = target.strip()
        if cleaned in VALID_TARGET_ROLES:
            target_role = cleaned
        elif cleaned:
            target_station_id = cleaned
    elif isinstance(target, dict):
        raw_role = target.get("role") or target.get("target_role")
        raw_user_id = target.get("user_id") if "user_id" in target else target.get("target_user_id")
        raw_station_id = target.get("station_id") or target.get("target_station_id")

        if raw_role is not None:
            target_role = str(raw_role).strip() or None
        if raw_user_id is not None:
            if isinstance(raw_user_id, bool) or not isinstance(raw_user_id, int):
                raise InvalidNotificationError("target_user_id phải là số nguyên.")
            target_user_id = raw_user_id
        if raw_station_id is not None:
            target_station_id = str(raw_station_id).strip() or None
    else:
        raise InvalidNotificationError("Định dạng đối tượng nhận thông báo (target) không hợp lệ.")

    if target_role is not None and target_role not in VALID_TARGET_ROLES:
        raise InvalidNotificationError(
            f"Vai trò nhận thông báo không hợp lệ: '{target_role}'."
        )

    if target_role is None and target_user_id is None and target_station_id is None:
        raise InvalidNotificationError(
            "Thông báo phải có ít nhất một đích nhận (target_role, target_user_id hoặc target_station_id)."
        )

    return target_role, target_user_id, target_station_id


def _build_visibility_clause(
    conn: sqlite3.Connection,
    *,
    role: Optional[str] = None,
    user_id: Optional[int] = None,
    station_id: Optional[str] = None,
) -> Tuple[str, List[Any]]:
    """Tạo mệnh đề WHERE lọc đúng thông báo dành cho người nhận, tránh lộ chéo trạm/vai trò."""
    resolved_role = role.strip() if isinstance(role, str) and role.strip() else None
    resolved_station = station_id.strip() if isinstance(station_id, str) and station_id.strip() else None

    if resolved_role is not None and resolved_role not in VALID_TARGET_ROLES:
        raise InvalidNotificationError(f"Vai trò '{resolved_role}' không hợp lệ.")

    # Nếu truyền user_id mà chưa truyền role/station_id thì tự tra thông tin User từ CSDL
    if user_id is not None and (resolved_role is None or resolved_station is None):
        user_row = conn.execute(
            'SELECT id, role, station_id FROM "User" WHERE id = ?;',
            (user_id,),
        ).fetchone()
        if user_row is not None:
            if resolved_role is None:
                resolved_role = user_row["role"]
            if resolved_station is None:
                resolved_station = user_row["station_id"]

    # Không có bộ lọc định danh nào -> trả tất cả (dùng cho debug/kiểm tra tổng)
    if resolved_role is None and user_id is None and resolved_station is None:
        return "1=1", []

    clauses: List[str] = []
    params: List[Any] = []

    if resolved_role is not None:
        clauses.append("(target_role IS NULL OR target_role = ?)")
        params.append(resolved_role)
    else:
        clauses.append("target_role IS NULL")

    if user_id is not None:
        clauses.append("(target_user_id IS NULL OR target_user_id = ?)")
        params.append(user_id)
    else:
        clauses.append("target_user_id IS NULL")

    if resolved_station is not None:
        clauses.append("(target_station_id IS NULL OR target_station_id = ?)")
        params.append(resolved_station)
    else:
        clauses.append("target_station_id IS NULL")

    return " AND ".join(clauses), params


@dataclass
class Notification:
    """Thực thể thông báo trong bảng Notification."""

    id: int
    target_role: Optional[str]
    target_user_id: Optional[int]
    target_station_id: Optional[str]
    type: str
    payload: str
    created_at: Optional[str] = None
    read_at: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Notification":
        """Khởi tạo Notification từ bản ghi sqlite3.Row."""
        return cls(
            id=row["id"],
            target_role=row["target_role"],
            target_user_id=row["target_user_id"],
            target_station_id=row["target_station_id"],
            type=row["type"],
            payload=row["payload"],
            created_at=row["created_at"],
            read_at=row["read_at"],
        )

    @classmethod
    def get_by_id(cls, conn: sqlite3.Connection, notification_id: int) -> "Notification":
        """Tải thông báo theo ID; ném NotificationNotFoundError nếu không tồn tại."""
        row = conn.execute(
            "SELECT * FROM Notification WHERE id = ?;",
            (notification_id,),
        ).fetchone()
        if row is None:
            raise NotificationNotFoundError(f"Không tìm thấy thông báo #{notification_id}.")
        return cls.from_row(row)

    def mark_as_read(
        self,
        conn: sqlite3.Connection,
        *,
        commit: bool = True,
    ) -> "Notification":
        """Đánh dấu thông báo đã đọc (idempotent: giữ nguyên mốc read_at đầu tiên)."""
        conn.execute(
            """
            UPDATE Notification
            SET read_at = CURRENT_TIMESTAMP
            WHERE id = ? AND read_at IS NULL;
            """,
            (self.id,),
        )
        if commit:
            conn.commit()
        fresh = self.get_by_id(conn, self.id)
        self.__dict__.update(fresh.__dict__)
        return self

    markAsRead = mark_as_read

    def to_dict(self) -> Dict[str, Any]:
        """Chuyển đổi thực thể thành dict phục vụ trả JSON qua REST API."""
        return {
            "id": self.id,
            "target_role": self.target_role,
            "target_user_id": self.target_user_id,
            "target_station_id": self.target_station_id,
            "type": self.type,
            "payload": self.payload,
            "data": _parse_payload(self.payload),
            "created_at": self.created_at,
            "read_at": self.read_at,
            "is_read": self.read_at is not None,
        }


class NotificationService:
    """Lớp điều khiển NotificationService (mẫu BCE) phục vụ phát & lấy thông báo."""

    VALID_TYPES: Set[str] = VALID_NOTIFICATION_TYPES
    VALID_ROLES: Set[str] = VALID_TARGET_ROLES

    @staticmethod
    def notify(
        conn: sqlite3.Connection,
        target: Union[str, int, Dict[str, Any]],
        notif_type: str,
        payload: Union[str, Dict[str, Any], List[Any]],
        *,
        commit: bool = True,
    ) -> Notification:
        """Tạo và lưu một thông báo mới xuống bảng Notification."""
        if notif_type not in VALID_NOTIFICATION_TYPES:
            raise InvalidNotificationError(
                f"Loại thông báo '{notif_type}' không hợp lệ. "
                f"Chỉ chấp nhận: {', '.join(sorted(VALID_NOTIFICATION_TYPES))}."
            )

        target_role, target_user_id, target_station_id = _normalize_target(target)
        serialized_payload = _serialize_payload(payload)

        if target_user_id is not None:
            user_exists = conn.execute(
                'SELECT 1 FROM "User" WHERE id = ?;',
                (target_user_id,),
            ).fetchone()
            if user_exists is None:
                raise InvalidNotificationError(f"Không tồn tại người dùng #{target_user_id}.")

        if target_station_id is not None:
            station_exists = conn.execute(
                "SELECT 1 FROM Station WHERE id = ?;",
                (target_station_id,),
            ).fetchone()
            if station_exists is None:
                raise InvalidNotificationError(f"Không tồn tại trạm bếp '{target_station_id}'.")

        cur = conn.execute(
            """
            INSERT INTO Notification (
                target_role, target_user_id, target_station_id, type, payload
            )
            VALUES (?, ?, ?, ?, ?);
            """,
            (target_role, target_user_id, target_station_id, notif_type, serialized_payload),
        )
        notif_id = cur.lastrowid
        if commit:
            conn.commit()
        return Notification.get_by_id(conn, notif_id)

    @staticmethod
    def list_for(
        conn: sqlite3.Connection,
        user: Optional[Dict[str, Any]] = None,
        *,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
        station_id: Optional[str] = None,
        since_id: Optional[int] = None,
        unread_only: bool = False,
        notif_type: Optional[str] = None,
        limit: int = 50,
    ) -> List[Notification]:
        """Lấy danh sách thông báo phù hợp với vai trò/người dùng/trạm để polling."""
        if user is not None:
            role = role if role is not None else user.get("role")
            user_id = user_id if user_id is not None else user.get("id")
            station_id = station_id if station_id is not None else user.get("station_id")

        if notif_type is not None and notif_type not in VALID_NOTIFICATION_TYPES:
            raise InvalidNotificationError(f"Loại thông báo '{notif_type}' không hợp lệ.")

        visibility_sql, params = _build_visibility_clause(
            conn,
            role=role,
            user_id=user_id,
            station_id=station_id,
        )

        clauses = [visibility_sql]
        if since_id is not None:
            clauses.append("id > ?")
            params.append(since_id)
        if unread_only:
            clauses.append("read_at IS NULL")
        if notif_type is not None:
            clauses.append("type = ?")
            params.append(notif_type)

        order_clause = "ORDER BY id ASC" if since_id is not None else "ORDER BY id DESC"
        params.append(limit)

        rows = conn.execute(
            f"""
            SELECT id, target_role, target_user_id, target_station_id, type, payload, created_at, read_at
            FROM Notification
            WHERE {' AND '.join(clauses)}
            {order_clause}
            LIMIT ?;
            """,
            params,
        ).fetchall()
        return [Notification.from_row(r) for r in rows]

    listFor = list_for

    @staticmethod
    def unread_count(
        conn: sqlite3.Connection,
        user: Optional[Dict[str, Any]] = None,
        *,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
        station_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Đếm số thông báo chưa đọc và trả về ID mới nhất để hỗ trợ polling nhẹ."""
        if user is not None:
            role = role if role is not None else user.get("role")
            user_id = user_id if user_id is not None else user.get("id")
            station_id = station_id if station_id is not None else user.get("station_id")

        visibility_sql, params = _build_visibility_clause(
            conn,
            role=role,
            user_id=user_id,
            station_id=station_id,
        )
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_unread,
                MAX(id) AS latest_id
            FROM Notification
            WHERE {visibility_sql} AND read_at IS NULL;
            """,
            params,
        ).fetchone()
        latest_all_row = conn.execute(
            f"SELECT MAX(id) AS latest_id FROM Notification WHERE {visibility_sql};",
            params,
        ).fetchone()
        return {
            "unread_count": row["total_unread"] if row else 0,
            "latest_unread_id": row["latest_id"] if row else None,
            "latest_id": latest_all_row["latest_id"] if latest_all_row else None,
        }

    @staticmethod
    def mark_as_read(
        conn: sqlite3.Connection,
        notification_id: int,
        *,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
        station_id: Optional[str] = None,
        commit: bool = True,
    ) -> Notification:
        """Đánh dấu một thông báo là đã đọc, kiểm tra phạm vi nhận nếu có truyền người nhận."""
        notif = Notification.get_by_id(conn, notification_id)

        # Nếu có truyền định danh người gọi thì kiểm tra thông báo có thuộc người đó không
        if role is not None or user_id is not None or station_id is not None:
            visibility_sql, params = _build_visibility_clause(
                conn,
                role=role,
                user_id=user_id,
                station_id=station_id,
            )
            allowed = conn.execute(
                f"SELECT 1 FROM Notification WHERE id = ? AND {visibility_sql};",
                [notification_id, *params],
            ).fetchone()
            if allowed is None:
                raise NotificationAccessDeniedError(
                    f"Không có quyền đánh dấu đã đọc thông báo #{notification_id}."
                )

        return notif.mark_as_read(conn, commit=commit)

    markAsRead = mark_as_read

    @staticmethod
    def mark_all_read(
        conn: sqlite3.Connection,
        user: Optional[Dict[str, Any]] = None,
        *,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
        station_id: Optional[str] = None,
        up_to_id: Optional[int] = None,
        commit: bool = True,
    ) -> int:
        """Đánh dấu đã đọc toàn bộ thông báo chưa đọc thuộc phạm vi người nhận."""
        if user is not None:
            role = role if role is not None else user.get("role")
            user_id = user_id if user_id is not None else user.get("id")
            station_id = station_id if station_id is not None else user.get("station_id")

        visibility_sql, params = _build_visibility_clause(
            conn,
            role=role,
            user_id=user_id,
            station_id=station_id,
        )
        clauses = [visibility_sql, "read_at IS NULL"]
        if up_to_id is not None:
            clauses.append("id <= ?")
            params.append(up_to_id)

        cur = conn.execute(
            f"""
            UPDATE Notification
            SET read_at = CURRENT_TIMESTAMP
            WHERE {' AND '.join(clauses)};
            """,
            params,
        )
        if commit:
            conn.commit()
        return cur.rowcount


router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("")
def get_notifications(
    role: Optional[str] = Query(default=None, description="Vai trò người nhận (waiter, head_chef, line_cook)"),
    station_id: Optional[str] = Query(default=None, description="Mã trạm bếp (ST01..ST04)"),
    user_id: Optional[int] = Query(default=None, description="ID người dùng đang polling"),
    since_id: Optional[int] = Query(default=None, ge=0, description="Chỉ lấy thông báo mới có id > since_id"),
    unread_only: bool = Query(default=False, description="Chỉ lấy thông báo chưa đọc"),
    type: Optional[str] = Query(default=None, description="Lọc theo một trong 8 loại thông báo"),
    limit: int = Query(default=50, ge=1, le=200, description="Số bản ghi tối đa mỗi lần polling"),
    db: sqlite3.Connection = Depends(get_db),
):
    """API polling lấy danh sách thông báo theo vai trò, người dùng hoặc trạm (PB-04, R11)."""
    try:
        items = NotificationService.list_for(
            db,
            role=role,
            user_id=user_id,
            station_id=station_id,
            since_id=since_id,
            unread_only=unread_only,
            notif_type=type,
            limit=limit,
        )
        return [item.to_dict() for item in items]
    except InvalidNotificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/unread-count")
def get_unread_count(
    role: Optional[str] = Query(default=None),
    station_id: Optional[str] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy số lượng thông báo chưa đọc và ID thông báo mới nhất để hiển thị chuông (MH-02)."""
    try:
        return NotificationService.unread_count(
            db,
            role=role,
            user_id=user_id,
            station_id=station_id,
        )
    except InvalidNotificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/read-all")
def mark_all_notifications_read(
    role: Optional[str] = Query(default=None),
    station_id: Optional[str] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    up_to_id: Optional[int] = Query(default=None, ge=1),
    db: sqlite3.Connection = Depends(get_db),
):
    """Đánh dấu đã đọc tất cả thông báo chưa đọc trong phạm vi người nhận."""
    if role is None and user_id is None and station_id is None:
        raise HTTPException(
            status_code=400,
            detail="Cần cung cấp ít nhất role, user_id hoặc station_id khi đánh dấu đã đọc hàng loạt.",
        )
    try:
        marked_count = NotificationService.mark_all_read(
            db,
            role=role,
            user_id=user_id,
            station_id=station_id,
            up_to_id=up_to_id,
        )
        return {"marked_count": marked_count}
    except InvalidNotificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    role: Optional[str] = Query(default=None),
    station_id: Optional[str] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: sqlite3.Connection = Depends(get_db),
):
    """Đánh dấu một thông báo cụ thể là đã đọc."""
    try:
        notif = NotificationService.mark_as_read(
            db,
            notification_id,
            role=role,
            user_id=user_id,
            station_id=station_id,
        )
        return notif.to_dict()
    except NotificationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except NotificationAccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except InvalidNotificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
