"""Dịch vụ quản lý nguyên liệu kho và công thức định mức BOM (PB-32, PB-33 - InventoryService).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC06 kịch bản 6.1, 6.2, 6.3; Phần VI mục 2 & 4).
- Quy tắc nghiệp vụ R06, R08, R10, NFR-02, NFR-03:
  + PB-32 (MH-B5): Thêm/sửa danh mục nguyên liệu, đặt ngưỡng tồn tối thiểu, ghi nhận tồn đầu
    qua StockMovement loại `import` (R08) khi stock_qty > 0. Chặn xoá nguyên liệu đang dùng trong
    BOM hoặc đã có lịch sử biến động/kiểm kê kho (409 Conflict).
  + PB-33 (MH-B6): Khai báo/cập nhật công thức định mức BOM theo từng món, lưu thời gian nhập
    (`BomLine.updated_at`), cảnh báo khi một nguyên liệu bị thêm trùng hai lần trong cùng công thức.
  + Chỉ Bếp trưởng (`head_chef`) được truy cập và chỉnh sửa phân hệ Kho & BOM (R10).
"""

import math
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Union

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef
from database import get_db


class InventoryNotFoundError(LookupError):
    """Ném ra khi không tìm thấy nguyên liệu hoặc món ăn."""


class InvalidInventoryError(ValueError):
    """Ném ra khi dữ liệu đầu vào cho nguyên liệu/BOM không hợp lệ."""


class InventoryConflictError(ValueError):
    """Ném ra khi trùng tên nguyên liệu hoặc vi phạm ràng buộc không thể xoá."""


class DuplicateBomIngredientError(InvalidInventoryError):
    """Ném ra khi một nguyên liệu xuất hiện từ 2 lần trở lên trong cùng công thức BOM."""

    def __init__(self, duplicate_ids: List[int], duplicate_names: List[str]):
        self.duplicate_ingredient_ids = duplicate_ids
        self.duplicate_names = duplicate_names
        label = ", ".join(duplicate_names) if duplicate_names else ", ".join(map(str, duplicate_ids))
        super().__init__(
            f"Nguyên liệu bị thêm trùng trong cùng công thức BOM: {label}. "
            "Mỗi nguyên liệu chỉ được xuất hiện một lần."
        )


def _clean_text(raw: Any, field_label: str, *, max_len: int = 120) -> str:
    if not isinstance(raw, str):
        raise InvalidInventoryError(f"{field_label} phải là chuỗi văn bản hợp lệ.")
    cleaned = raw.strip()
    if not cleaned:
        raise InvalidInventoryError(f"{field_label} không được để trống.")
    if len(cleaned) > max_len:
        raise InvalidInventoryError(f"{field_label} không được vượt quá {max_len} ký tự.")
    return cleaned


def _parse_number(raw: Any, field_label: str, *, allow_zero: bool) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise InvalidInventoryError(f"{field_label} phải là số hợp lệ.")
    val = float(raw)
    if not math.isfinite(val):
        raise InvalidInventoryError(f"{field_label} phải là số hữu hạn.")
    if allow_zero and val < 0:
        raise InvalidInventoryError(f"{field_label} không được nhỏ hơn 0.")
    if not allow_zero and val <= 0:
        raise InvalidInventoryError(f"{field_label} phải lớn hơn 0.")
    return round(val, 4)


def _fetch_ingredient_usage(
    conn: sqlite3.Connection,
    ingredient_ids: Sequence[int],
) -> Dict[int, Dict[str, Any]]:
    """Tải hàng loạt số lượng món dùng BOM, biến động kho và kiểm kê cho các nguyên liệu."""
    if not ingredient_ids:
        return {}

    placeholders = ",".join("?" for _ in ingredient_ids)
    usage: Dict[int, Dict[str, Any]] = {
        int(iid): {"bom_dishes": [], "movement_count": 0, "stocktake_count": 0}
        for iid in ingredient_ids
    }

    bom_rows = conn.execute(
        f"""
        SELECT bl.ingredient_id, bl.menu_item_id, m.name AS dish_name, m.active AS dish_active
        FROM BomLine bl
        JOIN MenuItem m ON m.id = bl.menu_item_id
        WHERE bl.ingredient_id IN ({placeholders})
        ORDER BY m.name ASC;
        """,
        tuple(ingredient_ids),
    ).fetchall()
    for row in bom_rows:
        usage[int(row["ingredient_id"])]["bom_dishes"].append(
            {
                "menu_item_id": row["menu_item_id"],
                "name": row["dish_name"],
                "active": bool(row["dish_active"]),
            }
        )

    mv_rows = conn.execute(
        f"""
        SELECT ingredient_id, COUNT(*) AS cnt
        FROM StockMovement
        WHERE ingredient_id IN ({placeholders})
        GROUP BY ingredient_id;
        """,
        tuple(ingredient_ids),
    ).fetchall()
    for row in mv_rows:
        usage[int(row["ingredient_id"])]["movement_count"] = int(row["cnt"])

    st_rows = conn.execute(
        f"""
        SELECT ingredient_id, COUNT(*) AS cnt
        FROM StocktakeLine
        WHERE ingredient_id IN ({placeholders})
        GROUP BY ingredient_id;
        """,
        tuple(ingredient_ids),
    ).fetchall()
    for row in st_rows:
        usage[int(row["ingredient_id"])]["stocktake_count"] = int(row["cnt"])

    return usage


def _format_ingredient_row(row: sqlite3.Row, usage: Dict[str, Any]) -> Dict[str, Any]:
    stock_qty = round(float(row["stock_qty"]), 4)
    min_threshold = round(float(row["min_threshold"]), 4)
    bom_dishes = usage.get("bom_dishes", [])
    movement_count = int(usage.get("movement_count", 0))
    stocktake_count = int(usage.get("stocktake_count", 0))
    return {
        "id": row["id"],
        "name": row["name"],
        "unit": row["unit"],
        "stock_qty": stock_qty,
        "min_threshold": min_threshold,
        "low_alerted": bool(row["low_alerted"]),
        "is_low_stock": stock_qty < min_threshold,
        "bom_dish_count": len(bom_dishes),
        "bom_dishes": bom_dishes,
        "movement_count": movement_count,
        "stocktake_count": stocktake_count,
        "can_delete": len(bom_dishes) == 0 and movement_count == 0 and stocktake_count == 0,
    }


class InventoryService:
    """Lớp điều khiển InventoryService (mẫu BCE) quản lý nguyên liệu và công thức BOM."""

    @classmethod
    def list_ingredients(
        cls,
        conn: sqlite3.Connection,
        *,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy danh sách nguyên liệu kèm thông tin liên kết BOM & lịch sử biến động kho."""
        params: List[Any] = []
        where_sql = ""
        if isinstance(search, str) and search.strip():
            where_sql = "WHERE LOWER(name) LIKE ?"
            params.append(f"%{search.strip().lower()}%")

        rows = conn.execute(
            f"""
            SELECT id, name, unit, stock_qty, min_threshold, low_alerted
            FROM Ingredient
            {where_sql}
            ORDER BY id ASC;
            """,
            params,
        ).fetchall()
        usage_map = _fetch_ingredient_usage(conn, [r["id"] for r in rows])
        return [_format_ingredient_row(r, usage_map.get(r["id"], {})) for r in rows]

    @classmethod
    def get_ingredient(cls, conn: sqlite3.Connection, ingredient_id: int) -> Dict[str, Any]:
        """Lấy chi tiết một nguyên liệu theo ID."""
        row = conn.execute(
            "SELECT id, name, unit, stock_qty, min_threshold, low_alerted FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if row is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")
        usage_map = _fetch_ingredient_usage(conn, [row["id"]])
        return _format_ingredient_row(row, usage_map.get(row["id"], {}))

    @classmethod
    def create_ingredient(
        cls,
        conn: sqlite3.Connection,
        *,
        name: str,
        unit: str,
        min_threshold: float = 0.0,
        stock_qty: float = 0.0,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-32: Thêm mới nguyên liệu, ghi nhận StockMovement `import` nếu có tồn ban đầu > 0."""
        cleaned_name = _clean_text(name, "Tên nguyên liệu")
        cleaned_unit = _clean_text(unit, "Đơn vị tính", max_len=30)
        threshold = _parse_number(min_threshold, "Ngưỡng tồn tối thiểu", allow_zero=True)
        initial_qty = _parse_number(stock_qty, "Số tồn ban đầu", allow_zero=True)

        dup = conn.execute(
            "SELECT id, name FROM Ingredient WHERE LOWER(TRIM(name)) = LOWER(?);",
            (cleaned_name,),
        ).fetchone()
        if dup is not None:
            raise InventoryConflictError(
                f"Nguyên liệu '{dup['name']}' đã tồn tại trong danh mục kho."
            )

        cur = conn.execute(
            """
            INSERT INTO Ingredient (name, unit, stock_qty, min_threshold, low_alerted)
            VALUES (?, ?, ?, ?, 0);
            """,
            (cleaned_name, cleaned_unit, initial_qty, threshold),
        )
        ingredient_id = cur.lastrowid

        if initial_qty > 0:
            conn.execute(
                """
                INSERT INTO StockMovement (ingredient_id, type, qty_delta, by_user_id, note)
                VALUES (?, 'import', ?, ?, ?);
                """,
                (ingredient_id, initial_qty, by_user_id, "Tồn kho ban đầu"),
            )

        if commit:
            conn.commit()
        return cls.get_ingredient(conn, ingredient_id)

    @classmethod
    def update_ingredient(
        cls,
        conn: sqlite3.Connection,
        ingredient_id: int,
        *,
        name: str,
        unit: str,
        min_threshold: float = 0.0,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-32: Cập nhật tên, đơn vị và ngưỡng tồn tối thiểu của nguyên liệu."""
        existing = conn.execute(
            "SELECT id, stock_qty, low_alerted FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if existing is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")

        cleaned_name = _clean_text(name, "Tên nguyên liệu")
        cleaned_unit = _clean_text(unit, "Đơn vị tính", max_len=30)
        threshold = _parse_number(min_threshold, "Ngưỡng tồn tối thiểu", allow_zero=True)

        dup = conn.execute(
            "SELECT id, name FROM Ingredient WHERE LOWER(TRIM(name)) = LOWER(?) AND id != ?;",
            (cleaned_name, ingredient_id),
        ).fetchone()
        if dup is not None:
            raise InventoryConflictError(
                f"Tên nguyên liệu '{dup['name']}' đã được sử dụng ở mục khác."
            )

        # R06: Nếu tồn hiện tại >= ngưỡng mới thì đặt lại low_alerted = 0
        next_low_alerted = 0 if float(existing["stock_qty"]) >= threshold else int(existing["low_alerted"])
        conn.execute(
            """
            UPDATE Ingredient
            SET name = ?, unit = ?, min_threshold = ?, low_alerted = ?
            WHERE id = ?;
            """,
            (cleaned_name, cleaned_unit, threshold, next_low_alerted, ingredient_id),
        )
        if commit:
            conn.commit()
        return cls.get_ingredient(conn, ingredient_id)

    @classmethod
    def delete_ingredient(
        cls,
        conn: sqlite3.Connection,
        ingredient_id: int,
        *,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-32: Xoá nguyên liệu; chặn cứng (409) nếu đang dùng trong BOM hoặc có lịch sử kho."""
        existing = conn.execute(
            "SELECT id, name FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if existing is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")

        usage = _fetch_ingredient_usage(conn, [ingredient_id]).get(ingredient_id, {})
        bom_dishes = usage.get("bom_dishes", [])
        if bom_dishes:
            dish_names = ", ".join(d["name"] for d in bom_dishes)
            raise InventoryConflictError(
                f"Không thể xoá nguyên liệu '{existing['name']}' vì đang được dùng trong công thức BOM của món: {dish_names}."
            )

        mv_count = int(usage.get("movement_count", 0))
        st_count = int(usage.get("stocktake_count", 0))
        if mv_count > 0 or st_count > 0:
            raise InventoryConflictError(
                f"Không thể xoá nguyên liệu '{existing['name']}' vì đã có lịch sử biến động hoặc kiểm kê kho (R08)."
            )

        conn.execute("DELETE FROM Ingredient WHERE id = ?;", (ingredient_id,))
        if commit:
            conn.commit()
        return {"deleted": True, "id": ingredient_id, "name": existing["name"]}

    @classmethod
    def list_bom_overview(cls, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        """PB-33: Danh sách toàn bộ món ăn kèm trạng thái khai báo BOM và thời gian cập nhật."""
        rows = conn.execute(
            """
            SELECT m.id AS menu_item_id,
                   m.name AS dish_name,
                   m.default_station_id,
                   s.name AS station_name,
                   m.active,
                   m.is_sold_out,
                   COUNT(bl.id) AS ingredient_count,
                   MAX(bl.updated_at) AS updated_at
            FROM MenuItem m
            LEFT JOIN Station s ON s.id = m.default_station_id
            LEFT JOIN BomLine bl ON bl.menu_item_id = m.id
            WHERE m.active = 1
            GROUP BY m.id, m.name, m.default_station_id, s.name, m.active, m.is_sold_out
            ORDER BY m.default_station_id ASC, m.id ASC;
            """
        ).fetchall()
        return [
            {
                "menu_item_id": r["menu_item_id"],
                "dish_name": r["dish_name"],
                "default_station_id": r["default_station_id"],
                "station_name": r["station_name"],
                "active": bool(r["active"]),
                "is_sold_out": bool(r["is_sold_out"]),
                "ingredient_count": int(r["ingredient_count"]),
                "has_bom": int(r["ingredient_count"]) > 0,
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    @classmethod
    def get_dish_bom(cls, conn: sqlite3.Connection, menu_item_id: int) -> Dict[str, Any]:
        """PB-33: Lấy chi tiết công thức định mức BOM cho 1 suất của một món ăn."""
        dish_row = conn.execute(
            """
            SELECT m.id, m.name, m.default_station_id, s.name AS station_name, m.active
            FROM MenuItem m
            LEFT JOIN Station s ON s.id = m.default_station_id
            WHERE m.id = ?;
            """,
            (menu_item_id,),
        ).fetchone()
        if dish_row is None:
            raise InventoryNotFoundError(f"Không tìm thấy món ăn #{menu_item_id} trong thực đơn.")

        line_rows = conn.execute(
            """
            SELECT bl.id, bl.ingredient_id, i.name AS ingredient_name, i.unit,
                   bl.qty_per_serving, bl.updated_at
            FROM BomLine bl
            JOIN Ingredient i ON i.id = bl.ingredient_id
            WHERE bl.menu_item_id = ?
            ORDER BY bl.id ASC;
            """,
            (menu_item_id,),
        ).fetchall()

        updated_candidates = [r["updated_at"] for r in line_rows if r["updated_at"]]
        return {
            "menu_item_id": dish_row["id"],
            "dish_name": dish_row["name"],
            "default_station_id": dish_row["default_station_id"],
            "station_name": dish_row["station_name"],
            "active": bool(dish_row["active"]),
            "ingredient_count": len(line_rows),
            "has_bom": len(line_rows) > 0,
            "updated_at": max(updated_candidates) if updated_candidates else None,
            "lines": [
                {
                    "id": r["id"],
                    "ingredient_id": r["ingredient_id"],
                    "ingredient_name": r["ingredient_name"],
                    "unit": r["unit"],
                    "qty_per_serving": round(float(r["qty_per_serving"]), 4),
                    "updated_at": r["updated_at"],
                }
                for r in line_rows
            ],
        }

    @classmethod
    def save_dish_bom(
        cls,
        conn: sqlite3.Connection,
        menu_item_id: int,
        lines: Sequence[Union[Dict[str, Any], BaseModel]],
        *,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-33: Lưu/cập nhật trọn bộ công thức BOM 1 suất cho món ăn trong 1 transaction."""
        dish_exists = conn.execute(
            "SELECT id, name FROM MenuItem WHERE id = ?;",
            (menu_item_id,),
        ).fetchone()
        if dish_exists is None:
            raise InventoryNotFoundError(f"Không tìm thấy món ăn #{menu_item_id} trong thực đơn.")

        parsed_lines: List[Dict[str, Any]] = []
        seen_ids = set()
        duplicate_ids: List[int] = []
        all_ids: List[int] = []

        for raw in lines:
            entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
            ingredient_id = entry.get("ingredient_id")
            if isinstance(ingredient_id, bool) or not isinstance(ingredient_id, int) or ingredient_id <= 0:
                raise InvalidInventoryError("Mã nguyên liệu (ingredient_id) phải là số nguyên dương.")
            qty = _parse_number(entry.get("qty_per_serving"), "Định lượng cho 1 suất", allow_zero=False)

            if ingredient_id in seen_ids:
                if ingredient_id not in duplicate_ids:
                    duplicate_ids.append(ingredient_id)
            else:
                seen_ids.add(ingredient_id)
                all_ids.append(ingredient_id)

            parsed_lines.append({"ingredient_id": ingredient_id, "qty_per_serving": qty})

        ing_map: Dict[int, sqlite3.Row] = {}
        if all_ids:
            placeholders = ",".join("?" for _ in all_ids)
            ing_rows = conn.execute(
                f"SELECT id, name FROM Ingredient WHERE id IN ({placeholders});",
                tuple(all_ids),
            ).fetchall()
            ing_map = {int(r["id"]): r for r in ing_rows}

        if duplicate_ids:
            dup_names = [
                ing_map[iid]["name"] if iid in ing_map else f"#{iid}"
                for iid in duplicate_ids
            ]
            raise DuplicateBomIngredientError(duplicate_ids, dup_names)

        missing_ids = [iid for iid in all_ids if iid not in ing_map]
        if missing_ids:
            raise InvalidInventoryError(
                f"Không tìm thấy nguyên liệu trong kho (ID: {', '.join(map(str, missing_ids))})."
            )

        conn.execute("DELETE FROM BomLine WHERE menu_item_id = ?;", (menu_item_id,))
        for line in parsed_lines:
            conn.execute(
                """
                INSERT INTO BomLine (menu_item_id, ingredient_id, qty_per_serving, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP);
                """,
                (menu_item_id, line["ingredient_id"], line["qty_per_serving"]),
            )

        if commit:
            conn.commit()
        return cls.get_dish_bom(conn, menu_item_id)


class IngredientCreateRequest(BaseModel):
    """Payload thêm mới nguyên liệu kho (PB-32)."""

    name: str = Field(..., min_length=1, max_length=120, description="Tên nguyên liệu")
    unit: str = Field(..., min_length=1, max_length=30, description="Đơn vị tính (Lít, Kg, Bìa, ...)")
    min_threshold: float = Field(default=0, ge=0, description="Ngưỡng tồn tối thiểu (>= 0)")
    stock_qty: float = Field(default=0, ge=0, description="Số tồn ban đầu (>= 0)")


class IngredientUpdateRequest(BaseModel):
    """Payload chỉnh sửa thông tin danh mục nguyên liệu (PB-32)."""

    name: str = Field(..., min_length=1, max_length=120, description="Tên nguyên liệu")
    unit: str = Field(..., min_length=1, max_length=30, description="Đơn vị tính")
    min_threshold: float = Field(default=0, ge=0, description="Ngưỡng tồn tối thiểu (>= 0)")


class BomLineInput(BaseModel):
    """Một dòng định lượng nguyên liệu cho 1 suất ăn (PB-33)."""

    ingredient_id: int = Field(..., gt=0, description="ID nguyên liệu")
    qty_per_serving: float = Field(..., gt=0, description="Định lượng tiêu hao cho 1 suất (> 0)")


class BomSaveRequest(BaseModel):
    """Payload lưu/ghi đè trọn bộ công thức BOM cho một món ăn (PB-33)."""

    lines: List[BomLineInput] = Field(default_factory=list, description="Danh sách định lượng BOM")


ingredients_router = APIRouter(prefix="/api/ingredients", tags=["Ingredients"])


@ingredients_router.get("")
def list_ingredients_endpoint(
    search: Optional[str] = Query(default=None, description="Tìm kiếm nguyên liệu theo tên"),
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32: Bếp trưởng xem danh sách nguyên liệu kho."""
    return InventoryService.list_ingredients(db, search=search)


@ingredients_router.get("/{ingredient_id}")
def get_ingredient_endpoint(
    ingredient_id: int,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32: Xem chi tiết một nguyên liệu kho."""
    try:
        return InventoryService.get_ingredient(db, ingredient_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@ingredients_router.post("", status_code=status.HTTP_201_CREATED)
def create_ingredient_endpoint(
    body: IngredientCreateRequest,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32: Bếp trưởng thêm mới nguyên liệu kèm tồn ban đầu."""
    try:
        return InventoryService.create_ingredient(
            db,
            name=body.name,
            unit=body.unit,
            min_threshold=body.min_threshold,
            stock_qty=body.stock_qty,
            by_user_id=current_user.id,
        )
    except InventoryConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@ingredients_router.put("/{ingredient_id}")
def update_ingredient_endpoint(
    ingredient_id: int,
    body: IngredientUpdateRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32: Bếp trưởng sửa tên, đơn vị và ngưỡng tồn tối thiểu."""
    try:
        return InventoryService.update_ingredient(
            db,
            ingredient_id,
            name=body.name,
            unit=body.unit,
            min_threshold=body.min_threshold,
        )
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InventoryConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@ingredients_router.delete("/{ingredient_id}")
def delete_ingredient_endpoint(
    ingredient_id: int,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32: Xoá nguyên liệu nếu chưa gắn BOM và chưa có lịch sử biến động/kiểm kê."""
    try:
        return InventoryService.delete_ingredient(db, ingredient_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InventoryConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


bom_router = APIRouter(prefix="/api/bom", tags=["BOM"])


@bom_router.get("")
def list_bom_overview_endpoint(
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-33: Bếp trưởng xem tổng quan trạng thái công thức BOM của toàn bộ món ăn."""
    return InventoryService.list_bom_overview(db)


@bom_router.get("/{menu_item_id}")
def get_dish_bom_endpoint(
    menu_item_id: int,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-33: Xem chi tiết công thức định mức BOM của một món ăn."""
    try:
        return InventoryService.get_dish_bom(db, menu_item_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@bom_router.put("/{menu_item_id}")
def save_dish_bom_endpoint(
    menu_item_id: int,
    body: BomSaveRequest,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-33: Bếp trưởng lưu công thức BOM cho một món (chặn trùng nguyên liệu)."""
    try:
        return InventoryService.save_dish_bom(db, menu_item_id, body.lines)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except DuplicateBomIngredientError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": str(exc),
                "duplicate_ingredient_ids": exc.duplicate_ingredient_ids,
                "duplicate_names": exc.duplicate_names,
            },
        )
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

