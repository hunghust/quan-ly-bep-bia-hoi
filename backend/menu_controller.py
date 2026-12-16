"""Mô-đun quản lý thực đơn và tình trạng bán (PB-09).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (UC02 kịch bản 2.1, 2.2, 2.3; Phần V mục 1; Phần VI mục 2).
- Quy tắc nghiệp vụ R03, R10, R11, A4, NFR-02, NFR-03:
  + Bếp trưởng (head_chef) được thêm, sửa, ẩn món và bật/tắt trạng thái hết hàng (is_sold_out).
  + Bắt buộc có trạm mặc định hợp lệ và tên món không trùng.
  + Khi đổi tình trạng bán (hết hàng / mở lại món) hoặc thay đổi thực đơn, phát thông báo
    `menu_changed` tới Waiter qua NotificationService trong cùng transaction.
"""

import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef
from database import get_db
from notification_service import NotificationService


class MenuItemNotFoundError(LookupError):
    """Ném ra khi không tìm thấy món ăn theo ID."""


class InvalidMenuItemError(ValueError):
    """Ném ra khi dữ liệu món ăn hoặc trạm mặc định không hợp lệ."""


class DuplicateMenuItemError(ValueError):
    """Ném ra khi tên món ăn bị trùng với món đã có trong thực đơn."""


@dataclass
class MenuItem:
    """Thực thể món ăn / đồ uống trong bảng MenuItem (Phần V, mục 1)."""

    id: int
    name: str
    default_station_id: str
    price: int = 0
    is_sold_out: int = 0
    active: int = 1
    station_name: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "MenuItem":
        """Khởi tạo MenuItem từ một bản ghi sqlite3.Row."""
        keys = row.keys()
        return cls(
            id=row["id"],
            name=row["name"],
            default_station_id=row["default_station_id"],
            price=row["price"],
            is_sold_out=row["is_sold_out"],
            active=row["active"],
            station_name=row["station_name"] if "station_name" in keys else None,
        )

    @classmethod
    def get_by_id(cls, conn: sqlite3.Connection, menu_item_id: int) -> "MenuItem":
        """Tải MenuItem theo ID; ném MenuItemNotFoundError nếu không tồn tại."""
        row = conn.execute(
            """
            SELECT m.id, m.name, m.default_station_id, s.name AS station_name,
                   m.price, m.is_sold_out, m.active
            FROM MenuItem m
            LEFT JOIN Station s ON m.default_station_id = s.id
            WHERE m.id = ?;
            """,
            (menu_item_id,),
        ).fetchone()
        if row is None:
            raise MenuItemNotFoundError(f"Không tìm thấy món #{menu_item_id}.")
        return cls.from_row(row)

    def is_available(self) -> bool:
        """Kiểm tra món đang mở bán (active = 1 và is_sold_out = 0) theo R03."""
        return self.active == 1 and self.is_sold_out == 0

    isAvailable = is_available

    def _reload(self, conn: sqlite3.Connection) -> "MenuItem":
        fresh = self.get_by_id(conn, self.id)
        self.__dict__.update(fresh.__dict__)
        return self

    def mark_sold_out(
        self,
        conn: sqlite3.Connection,
        *,
        commit: bool = True,
    ) -> "MenuItem":
        """Kịch bản 2.2 (R03): Đánh dấu món hết hàng (is_sold_out = 1)."""
        conn.execute(
            "UPDATE MenuItem SET is_sold_out = 1 WHERE id = ?;",
            (self.id,),
        )
        if commit:
            conn.commit()
        return self._reload(conn)

    markSoldOut = mark_sold_out

    def reopen(
        self,
        conn: sqlite3.Connection,
        *,
        commit: bool = True,
    ) -> "MenuItem":
        """Kịch bản 2.3: Mở bán lại món (is_sold_out = 0)."""
        conn.execute(
            "UPDATE MenuItem SET is_sold_out = 0 WHERE id = ?;",
            (self.id,),
        )
        if commit:
            conn.commit()
        return self._reload(conn)

    def to_dict(self) -> Dict[str, Any]:
        """Chuyển thực thể MenuItem thành dict trả JSON qua API."""
        return {
            "id": self.id,
            "name": self.name,
            "default_station_id": self.default_station_id,
            "station_name": self.station_name,
            "price": self.price,
            "is_sold_out": bool(self.is_sold_out),
            "active": bool(self.active),
            "is_available": self.is_available(),
        }


_MENU_ACTION_LABELS: Dict[str, str] = {
    "created": "Món mới trong thực đơn",
    "updated": "Cập nhật thông tin món",
    "hidden": "Tạm ẩn món khỏi thực đơn",
    "restored": "Khôi phục món vào thực đơn",
    "sold_out": "Báo hết hàng",
    "reopened": "Mở bán lại món",
}


def _build_menu_notification_payload(action: str, item: MenuItem) -> Dict[str, Any]:
    """Chuẩn hóa payload `menu_changed` (kèm message tiếng Việt cho chuông MH-02)."""
    prefix = _MENU_ACTION_LABELS.get(action, "Cập nhật thực đơn")
    return {
        "action": action,
        "menu_item_id": item.id,
        "name": item.name,
        "default_station_id": item.default_station_id,
        "is_sold_out": bool(item.is_sold_out),
        "active": bool(item.active),
        "message": f"{prefix}: {item.name}",
    }


class MenuController:
    """Lớp điều khiển MenuController (mẫu BCE) xử lý thực đơn & tình trạng bán."""

    @staticmethod
    def _ensure_station_exists(conn: sqlite3.Connection, station_id: str) -> str:
        cleaned = station_id.strip() if isinstance(station_id, str) else ""
        if not cleaned:
            raise InvalidMenuItemError("Bắt buộc chọn trạm mặc định cho món.")
        row = conn.execute(
            "SELECT id FROM Station WHERE id = ?;",
            (cleaned,),
        ).fetchone()
        if row is None:
            raise InvalidMenuItemError(f"Trạm mặc định '{cleaned}' không tồn tại.")
        return cleaned

    @staticmethod
    def _ensure_unique_name(
        conn: sqlite3.Connection,
        name: str,
        *,
        exclude_id: Optional[int] = None,
    ) -> str:
        cleaned = name.strip() if isinstance(name, str) else ""
        if not cleaned:
            raise InvalidMenuItemError("Tên món không được để trống.")
        if exclude_id is None:
            dup = conn.execute(
                "SELECT id FROM MenuItem WHERE LOWER(TRIM(name)) = LOWER(?);",
                (cleaned,),
            ).fetchone()
        else:
            dup = conn.execute(
                "SELECT id FROM MenuItem WHERE LOWER(TRIM(name)) = LOWER(?) AND id != ?;",
                (cleaned, exclude_id),
            ).fetchone()
        if dup is not None:
            raise DuplicateMenuItemError(f"Tên món '{cleaned}' đã tồn tại trong thực đơn.")
        return cleaned

    @staticmethod
    def list_menu(
        conn: sqlite3.Connection,
        *,
        include_inactive: bool = False,
        station_id: Optional[str] = None,
        available_only: bool = False,
    ) -> List[MenuItem]:
        """Lấy danh sách thực đơn kèm tên trạm mặc định và cờ is_sold_out."""
        clauses: List[str] = []
        params: List[Any] = []

        if not include_inactive:
            clauses.append("m.active = 1")
        if available_only:
            clauses.append("m.active = 1 AND m.is_sold_out = 0")
        if station_id:
            clauses.append("m.default_station_id = ?")
            params.append(station_id.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT m.id, m.name, m.default_station_id, s.name AS station_name,
                   m.price, m.is_sold_out, m.active
            FROM MenuItem m
            LEFT JOIN Station s ON m.default_station_id = s.id
            {where_sql}
            ORDER BY m.default_station_id, m.id;
            """,
            params,
        ).fetchall()
        return [MenuItem.from_row(r) for r in rows]

    listMenu = list_menu

    @classmethod
    def save_menu_item(
        cls,
        conn: sqlite3.Connection,
        data: Dict[str, Any],
        *,
        menu_item_id: Optional[int] = None,
        commit: bool = True,
    ) -> MenuItem:
        """Kịch bản 2.1: Thêm món mới hoặc cập nhật/ẩn món hiện có trong thực đơn."""
        target_id = menu_item_id if menu_item_id is not None else data.get("id")

        if target_id is None:
            name = cls._ensure_unique_name(conn, data.get("name", ""))
            station_id = cls._ensure_station_exists(conn, data.get("default_station_id", ""))

            raw_price = data.get("price", 0)
            if raw_price is None:
                raw_price = 0
            if isinstance(raw_price, bool) or not isinstance(raw_price, int) or raw_price < 0:
                raise InvalidMenuItemError("Giá món phải là số nguyên không âm.")

            is_sold_out = 1 if data.get("is_sold_out", False) else 0
            active = 1 if data.get("active", True) else 0

            cur = conn.execute(
                """
                INSERT INTO MenuItem (name, default_station_id, price, is_sold_out, active)
                VALUES (?, ?, ?, ?, ?);
                """,
                (name, station_id, raw_price, is_sold_out, active),
            )
            created = MenuItem.get_by_id(conn, cur.lastrowid)
            NotificationService.notify(
                conn,
                {"role": "waiter"},
                "menu_changed",
                _build_menu_notification_payload("created", created),
                commit=False,
            )
            if commit:
                conn.commit()
            return created

        existing = MenuItem.get_by_id(conn, target_id)

        new_name = (
            cls._ensure_unique_name(conn, data["name"], exclude_id=existing.id)
            if "name" in data and data["name"] is not None
            else existing.name
        )
        new_station_id = (
            cls._ensure_station_exists(conn, data["default_station_id"])
            if "default_station_id" in data and data["default_station_id"] is not None
            else existing.default_station_id
        )

        if "price" in data and data["price"] is not None:
            raw_price = data["price"]
            if isinstance(raw_price, bool) or not isinstance(raw_price, int) or raw_price < 0:
                raise InvalidMenuItemError("Giá món phải là số nguyên không âm.")
            new_price = raw_price
        else:
            new_price = existing.price

        new_sold_out = (
            (1 if data["is_sold_out"] else 0)
            if "is_sold_out" in data and data["is_sold_out"] is not None
            else existing.is_sold_out
        )
        new_active = (
            (1 if data["active"] else 0)
            if "active" in data and data["active"] is not None
            else existing.active
        )

        conn.execute(
            """
            UPDATE MenuItem
            SET name = ?, default_station_id = ?, price = ?, is_sold_out = ?, active = ?
            WHERE id = ?;
            """,
            (new_name, new_station_id, new_price, new_sold_out, new_active, existing.id),
        )
        updated = MenuItem.get_by_id(conn, existing.id)

        action = "updated"
        if existing.active != updated.active:
            action = "restored" if updated.active == 1 else "hidden"
        elif existing.is_sold_out != updated.is_sold_out:
            action = "sold_out" if updated.is_sold_out == 1 else "reopened"

        NotificationService.notify(
            conn,
            {"role": "waiter"},
            "menu_changed",
            _build_menu_notification_payload(action, updated),
            commit=False,
        )
        if commit:
            conn.commit()
        return updated

    saveMenuItem = save_menu_item

    @staticmethod
    def set_sold_out(
        conn: sqlite3.Connection,
        menu_item_id: int,
        flag: bool,
        *,
        commit: bool = True,
    ) -> MenuItem:
        """Kịch bản 2.2 & 2.3 (R03, R11): Báo hết hàng hoặc mở bán lại và thông báo Waiter."""
        item = MenuItem.get_by_id(conn, menu_item_id)
        desired = 1 if flag else 0
        changed = item.is_sold_out != desired

        if flag:
            item.mark_sold_out(conn, commit=False)
        else:
            item.reopen(conn, commit=False)

        if changed:
            action = "sold_out" if flag else "reopened"
            NotificationService.notify(
                conn,
                {"role": "waiter"},
                "menu_changed",
                _build_menu_notification_payload(action, item),
                commit=False,
            )

        if commit:
            conn.commit()
        return item

    setSoldOut = set_sold_out

    @classmethod
    def set_active(
        cls,
        conn: sqlite3.Connection,
        menu_item_id: int,
        active: bool,
        *,
        commit: bool = True,
    ) -> MenuItem:
        """Ẩn hoặc hiện món ăn trong thực đơn (kịch bản 2.1)."""
        return cls.save_menu_item(
            conn,
            {"active": bool(active)},
            menu_item_id=menu_item_id,
            commit=commit,
        )


class MenuItemCreateRequest(BaseModel):
    """Payload tạo món ăn mới."""

    name: str = Field(..., min_length=1, description="Tên món ăn/đồ uống (duy nhất)")
    default_station_id: str = Field(..., min_length=1, description="Mã trạm mặc định (ST01..ST04)")
    price: int = Field(default=0, ge=0, description="Đơn giá (tùy chọn theo A4)")
    is_sold_out: bool = Field(default=False, description="Cờ hết hàng (R03)")
    active: bool = Field(default=True, description="Trạng thái hiển thị món")


class MenuItemUpdateRequest(BaseModel):
    """Payload cập nhật thông tin món ăn."""

    name: Optional[str] = Field(default=None, min_length=1)
    default_station_id: Optional[str] = Field(default=None, min_length=1)
    price: Optional[int] = Field(default=None, ge=0)
    is_sold_out: Optional[bool] = None
    active: Optional[bool] = None


class SoldOutRequest(BaseModel):
    """Payload bật/tắt trạng thái hết hàng."""

    is_sold_out: bool


class ActiveRequest(BaseModel):
    """Payload ẩn/hiện món trong thực đơn."""

    active: bool


router = APIRouter(prefix="/api/menu-items", tags=["Menu"])


@router.get("")
def list_menu_items_endpoint(
    include_inactive: bool = Query(default=False, description="Bao gồm cả món đã ẩn (cho Bếp trưởng MH-B4)"),
    station_id: Optional[str] = Query(default=None, description="Lọc theo trạm mặc định"),
    available_only: bool = Query(default=False, description="Chỉ lấy món đang bán và chưa hết hàng"),
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy danh sách thực đơn (PB-03, PB-09 - MH-W1 & MH-B4)."""
    items = MenuController.list_menu(
        db,
        include_inactive=include_inactive,
        station_id=station_id,
        available_only=available_only,
    )
    return [item.to_dict() for item in items]


@router.get("/{menu_item_id}")
def get_menu_item_endpoint(
    menu_item_id: int,
    db: sqlite3.Connection = Depends(get_db),
):
    """Lấy chi tiết một món trong thực đơn."""
    try:
        return MenuItem.get_by_id(db, menu_item_id).to_dict()
    except MenuItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("", status_code=status.HTTP_201_CREATED)
def create_menu_item_endpoint(
    body: MenuItemCreateRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 2.1: Bếp trưởng thêm món mới vào thực đơn."""
    try:
        item = MenuController.save_menu_item(db, body.model_dump())
        return item.to_dict()
    except DuplicateMenuItemError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidMenuItemError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.put("/{menu_item_id}")
def update_menu_item_endpoint(
    menu_item_id: int,
    body: MenuItemUpdateRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 2.1: Bếp trưởng cập nhật hoặc ẩn/hiện món trong thực đơn."""
    try:
        item = MenuController.save_menu_item(
            db,
            body.model_dump(exclude_unset=True),
            menu_item_id=menu_item_id,
        )
        return item.to_dict()
    except MenuItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except DuplicateMenuItemError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidMenuItemError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.patch("/{menu_item_id}/sold-out")
def set_sold_out_endpoint(
    menu_item_id: int,
    body: SoldOutRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 2.2 & 2.3: Bếp trưởng báo hết món hoặc mở bán lại (kèm thông báo Waiter)."""
    try:
        item = MenuController.set_sold_out(db, menu_item_id, body.is_sold_out)
        return item.to_dict()
    except MenuItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.patch("/{menu_item_id}/active")
def set_active_endpoint(
    menu_item_id: int,
    body: ActiveRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """Kịch bản 2.1: Bếp trưởng ẩn hoặc khôi phục món trong thực đơn."""
    try:
        item = MenuController.set_active(db, menu_item_id, body.active)
        return item.to_dict()
    except MenuItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
