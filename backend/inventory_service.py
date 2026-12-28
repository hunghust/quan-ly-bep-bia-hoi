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

import logging
import math
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Union

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth_controller import User, require_head_chef
from database import get_db
from notification_service import NotificationService


logger = logging.getLogger(__name__)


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
        "is_negative_stock": stock_qty < 0,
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
        low_stock_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Lấy danh sách nguyên liệu kèm thông tin liên kết BOM & lịch sử biến động kho."""
        clauses: List[str] = []
        params: List[Any] = []
        if isinstance(search, str) and search.strip():
            clauses.append("LOWER(name) LIKE ?")
            params.append(f"%{search.strip().lower()}%")
        if low_stock_only:
            clauses.append("stock_qty < min_threshold")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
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
    def _get_movement_by_id(cls, conn: sqlite3.Connection, movement_id: int) -> Dict[str, Any]:
        row = conn.execute(
            """
            SELECT sm.id, sm.ingredient_id, i.name AS ingredient_name, i.unit,
                   sm.type, sm.qty_delta, sm.order_item_id, sm.by_user_id,
                   u.full_name AS by_user_name, sm.note, sm.at
            FROM StockMovement sm
            JOIN Ingredient i ON i.id = sm.ingredient_id
            LEFT JOIN "User" u ON u.id = sm.by_user_id
            WHERE sm.id = ?;
            """,
            (movement_id,),
        ).fetchone()
        if row is None:
            raise InventoryNotFoundError(f"Không tìm thấy bản ghi biến động kho #{movement_id}.")
        return {
            "id": row["id"],
            "ingredient_id": row["ingredient_id"],
            "ingredient_name": row["ingredient_name"],
            "unit": row["unit"],
            "type": row["type"],
            "qty_delta": round(float(row["qty_delta"]), 4),
            "order_item_id": row["order_item_id"],
            "by_user_id": row["by_user_id"],
            "by_user_name": row["by_user_name"],
            "note": row["note"],
            "at": row["at"],
        }

    @classmethod
    def list_ingredient_movements(
        cls,
        conn: sqlite3.Connection,
        ingredient_id: int,
        *,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Lấy lịch sử biến động kho (`StockMovement`) của một nguyên liệu, mới nhất trước (R08)."""
        exists = conn.execute(
            "SELECT 1 FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if exists is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")

        safe_limit = max(1, min(int(limit), 200))
        rows = conn.execute(
            """
            SELECT sm.id, sm.ingredient_id, i.name AS ingredient_name, i.unit,
                   sm.type, sm.qty_delta, sm.order_item_id, sm.by_user_id,
                   u.full_name AS by_user_name, sm.note, sm.at
            FROM StockMovement sm
            JOIN Ingredient i ON i.id = sm.ingredient_id
            LEFT JOIN "User" u ON u.id = sm.by_user_id
            WHERE sm.ingredient_id = ?
            ORDER BY sm.id DESC
            LIMIT ?;
            """,
            (ingredient_id, safe_limit),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "ingredient_id": r["ingredient_id"],
                "ingredient_name": r["ingredient_name"],
                "unit": r["unit"],
                "type": r["type"],
                "qty_delta": round(float(r["qty_delta"]), 4),
                "order_item_id": r["order_item_id"],
                "by_user_id": r["by_user_id"],
                "by_user_name": r["by_user_name"],
                "note": r["note"],
                "at": r["at"],
            }
            for r in rows
        ]

    @classmethod
    def receive_stock(
        cls,
        conn: sqlite3.Connection,
        ingredient_id: int,
        qty: float,
        *,
        note: Optional[str] = None,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-39: Nhập kho nguyên liệu, ghi StockMovement loại `import` (R08) & reset `low_alerted` (R06)."""
        existing = conn.execute(
            "SELECT id, name, unit, stock_qty, min_threshold, low_alerted FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if existing is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")

        delta = _parse_number(qty, "Số lượng nhập kho", allow_zero=False)
        cleaned_note = note.strip() if isinstance(note, str) and note.strip() else "Nhập kho nguyên liệu"
        if len(cleaned_note) > 250:
            raise InvalidInventoryError("Ghi chú nhập kho không được vượt quá 250 ký tự.")

        old_qty = round(float(existing["stock_qty"]), 4)
        new_qty = round(old_qty + delta, 4)
        threshold = float(existing["min_threshold"])
        next_low_alerted = 0 if new_qty >= threshold else int(existing["low_alerted"])

        conn.execute(
            """
            UPDATE Ingredient
            SET stock_qty = ?, low_alerted = ?
            WHERE id = ?;
            """,
            (new_qty, next_low_alerted, ingredient_id),
        )
        cur = conn.execute(
            """
            INSERT INTO StockMovement (ingredient_id, type, qty_delta, by_user_id, note)
            VALUES (?, 'import', ?, ?, ?);
            """,
            (ingredient_id, delta, by_user_id, cleaned_note),
        )
        movement_id = cur.lastrowid

        if commit:
            conn.commit()
        return {
            "previous_stock_qty": old_qty,
            "new_stock_qty": new_qty,
            "low_alert_reset": bool(existing["low_alerted"] == 1 and next_low_alerted == 0),
            "ingredient": cls.get_ingredient(conn, ingredient_id),
            "movement": cls._get_movement_by_id(conn, movement_id),
        }

    @classmethod
    def adjust_stock(
        cls,
        conn: sqlite3.Connection,
        ingredient_id: int,
        new_stock_qty: float,
        reason: str,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-40: Điều chỉnh tồn thủ công kèm lý do, ghi StockMovement `adjust` (R08) & reset `low_alerted` (R06)."""
        existing = conn.execute(
            "SELECT id, name, unit, stock_qty, min_threshold, low_alerted FROM Ingredient WHERE id = ?;",
            (ingredient_id,),
        ).fetchone()
        if existing is None:
            raise InventoryNotFoundError(f"Không tìm thấy nguyên liệu #{ingredient_id}.")

        target_qty = _parse_number(new_stock_qty, "Số tồn kho sau điều chỉnh", allow_zero=True)
        cleaned_reason = _clean_text(reason, "Lý do điều chỉnh kho", max_len=250)

        old_qty = round(float(existing["stock_qty"]), 4)
        qty_delta = round(target_qty - old_qty, 4)
        if qty_delta == 0:
            raise InvalidInventoryError(
                f"Số tồn mới ({target_qty}) trùng với tồn hiện tại ({old_qty}); không có thay đổi để điều chỉnh."
            )

        threshold = float(existing["min_threshold"])
        next_low_alerted = 0 if target_qty >= threshold else int(existing["low_alerted"])

        conn.execute(
            """
            UPDATE Ingredient
            SET stock_qty = ?, low_alerted = ?
            WHERE id = ?;
            """,
            (target_qty, next_low_alerted, ingredient_id),
        )
        cur = conn.execute(
            """
            INSERT INTO StockMovement (ingredient_id, type, qty_delta, by_user_id, note)
            VALUES (?, 'adjust', ?, ?, ?);
            """,
            (ingredient_id, qty_delta, by_user_id, cleaned_reason),
        )
        movement_id = cur.lastrowid

        if commit:
            conn.commit()
        return {
            "previous_stock_qty": old_qty,
            "new_stock_qty": target_qty,
            "low_alert_reset": bool(existing["low_alerted"] == 1 and next_low_alerted == 0),
            "ingredient": cls.get_ingredient(conn, ingredient_id),
            "movement": cls._get_movement_by_id(conn, movement_id),
        }

    @classmethod
    def deduct_stock_by_bom(
        cls,
        conn: sqlite3.Connection,
        order_item: Any,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-42 & PB-43: Tự động trừ kho theo BOM khi món sang `ready` (R04, R05, R06, R08).

        - Chạy an toàn với `commit=False` để dùng chung giao dịch với `KitchenController`.
        - Món chưa có BOM: không trừ kho, ghi log cảnh báo và trả `status='no_bom'`.
        - Tồn không đủ: cho phép âm, ghi log cảnh báo và trả danh sách `negative_stock`.
        - Dưới ngưỡng & `low_alerted == 0`: đặt `low_alerted = 1` và gửi `low_stock` cho Bếp trưởng (R06).
        - Món làm lại quay lại `ready`: trừ thêm một lần nữa (R04).
        """
        if hasattr(order_item, "id"):
            item_id = int(order_item.id)
        else:
            item_id = int(order_item)

        item_row = conn.execute(
            """
            SELECT oi.id, oi.order_id, oi.menu_item_id, oi.quantity,
                   o.order_code, o.table_no, m.name AS dish_name
            FROM OrderItem oi
            JOIN "Order" o ON o.id = oi.order_id
            JOIN MenuItem m ON m.id = oi.menu_item_id
            WHERE oi.id = ?;
            """,
            (item_id,),
        ).fetchone()
        if item_row is None:
            raise InventoryNotFoundError(f"Không tìm thấy dòng món OrderItem #{item_id} để trừ kho.")

        order_code = item_row["order_code"] or f"ORD-{item_row['order_id']:03d}"
        table_no = item_row["table_no"]
        dish_name = item_row["dish_name"]
        servings = int(item_row["quantity"])

        bom_rows = conn.execute(
            """
            SELECT bl.ingredient_id, bl.qty_per_serving,
                   i.name AS ingredient_name, i.unit,
                   i.stock_qty, i.min_threshold, i.low_alerted
            FROM BomLine bl
            JOIN Ingredient i ON i.id = bl.ingredient_id
            WHERE bl.menu_item_id = ?
            ORDER BY bl.id ASC;
            """,
            (item_row["menu_item_id"],),
        ).fetchall()

        if not bom_rows:
            warning_msg = (
                f"Món '{dish_name}' ({table_no}, {order_code}, OrderItem #{item_id}) "
                "chưa có công thức BOM — không trừ kho (R05)."
            )
            logger.warning("[InventoryService] %s", warning_msg)
            return {
                "order_item_id": item_id,
                "menu_item_id": item_row["menu_item_id"],
                "dish_name": dish_name,
                "quantity": servings,
                "status": "no_bom",
                "deductions": [],
                "negative_stock": [],
                "low_stock_alerts": [],
                "warnings": [warning_msg],
            }

        deductions: List[Dict[str, Any]] = []
        negative_stock: List[Dict[str, Any]] = []
        low_stock_alerts: List[Dict[str, Any]] = []
        warnings: List[str] = []

        for bom in bom_rows:
            ingredient_id = int(bom["ingredient_id"])
            ingredient_name = bom["ingredient_name"]
            unit = bom["unit"]
            qty_per_serving = float(bom["qty_per_serving"])
            used_qty = round(qty_per_serving * servings, 4)

            old_stock = round(float(bom["stock_qty"]), 4)
            new_stock = round(old_stock - used_qty, 4)
            min_threshold = round(float(bom["min_threshold"]), 4)

            conn.execute(
                "UPDATE Ingredient SET stock_qty = ? WHERE id = ?;",
                (new_stock, ingredient_id),
            )
            mv_note = f"Trừ kho BOM: {dish_name} ×{servings} ({table_no}, {order_code})"
            if new_stock < 0:
                mv_note += " [Cảnh báo: Tồn âm]"

            cur_mv = conn.execute(
                """
                INSERT INTO StockMovement (ingredient_id, type, qty_delta, order_item_id, by_user_id, note)
                VALUES (?, 'consume', ?, ?, ?, ?);
                """,
                (ingredient_id, -used_qty, item_id, by_user_id, mv_note),
            )
            entry = {
                "ingredient_id": ingredient_id,
                "ingredient_name": ingredient_name,
                "unit": unit,
                "qty_per_serving": round(qty_per_serving, 4),
                "used_qty": used_qty,
                "previous_stock_qty": old_stock,
                "new_stock_qty": new_stock,
                "min_threshold": min_threshold,
                "movement_id": cur_mv.lastrowid,
                "is_negative": new_stock < 0,
            }
            deductions.append(entry)

            if new_stock < 0:
                neg_msg = (
                    f"Cảnh báo tồn âm (R05): '{ingredient_name}' còn {new_stock:g} {unit} "
                    f"(ngưỡng tối thiểu: {min_threshold:g} {unit}) sau khi ra món {dish_name} ×{servings}."
                )
                logger.warning("[InventoryService] %s", neg_msg)
                warnings.append(neg_msg)
                negative_stock.append(entry)

            # R06 & PB-43: Chỉ thông báo `low_stock` đúng 1 lần khi dưới ngưỡng và chưa cảnh báo
            if new_stock < min_threshold and int(bom["low_alerted"]) == 0:
                alert_cur = conn.execute(
                    """
                    UPDATE Ingredient
                    SET low_alerted = 1
                    WHERE id = ? AND low_alerted = 0;
                    """,
                    (ingredient_id,),
                )
                if alert_cur.rowcount == 1:
                    neg_tag = " (ÂM KHO!)" if new_stock < 0 else ""
                    alert_payload = {
                        "ingredient_id": ingredient_id,
                        "ingredient_name": ingredient_name,
                        "unit": unit,
                        "stock_qty": new_stock,
                        "min_threshold": min_threshold,
                        "is_negative": new_stock < 0,
                        "order_item_id": item_id,
                        "order_code": order_code,
                        "table_no": table_no,
                        "dish_name": dish_name,
                        "message": (
                            f"Nguyên liệu sắp hết{neg_tag}: {ingredient_name} còn {new_stock:g} {unit} "
                            f"(ngưỡng {min_threshold:g} {unit}) — cần nhập thêm."
                        ),
                    }
                    NotificationService.notify(
                        conn,
                        "head_chef",
                        "low_stock",
                        alert_payload,
                        commit=False,
                    )
                    low_stock_alerts.append(alert_payload)

        if commit:
            conn.commit()

        return {
            "order_item_id": item_id,
            "menu_item_id": item_row["menu_item_id"],
            "dish_name": dish_name,
            "quantity": servings,
            "status": "deducted",
            "deductions": deductions,
            "negative_stock": negative_stock,
            "low_stock_alerts": low_stock_alerts,
            "warnings": warnings,
        }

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

    @classmethod
    def list_stocktakes(cls, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        """PB-44: Lấy danh sách các phiên kiểm kê kho (mới nhất trước)."""
        rows = conn.execute(
            """
            SELECT st.id, st.date, st.by_user_id, st.synced,
                   u.full_name AS by_user_name,
                   COUNT(sl.id) AS line_count,
                   SUM(CASE WHEN ABS(sl.counted_qty - sl.system_qty) > 1e-9 THEN 1 ELSE 0 END) AS discrepancy_count
            FROM Stocktake st
            LEFT JOIN "User" u ON u.id = st.by_user_id
            LEFT JOIN StocktakeLine sl ON sl.stocktake_id = st.id
            GROUP BY st.id, st.date, st.by_user_id, st.synced, u.full_name
            ORDER BY st.id DESC;
            """
        ).fetchall()
        return [
            {
                "id": r["id"],
                "code": f"KK-{r['id']:03d}",
                "date": r["date"],
                "by_user_id": r["by_user_id"],
                "by_user_name": r["by_user_name"],
                "synced": bool(r["synced"]),
                "line_count": int(r["line_count"] or 0),
                "discrepancy_count": int(r["discrepancy_count"] or 0),
            }
            for r in rows
        ]

    @classmethod
    def get_stocktake(cls, conn: sqlite3.Connection, stocktake_id: int) -> Dict[str, Any]:
        """PB-44: Lấy chi tiết một phiên kiểm kê kèm chênh lệch tính từ view `stocktake_lines`."""
        header = conn.execute(
            """
            SELECT st.id, st.date, st.by_user_id, st.synced, u.full_name AS by_user_name
            FROM Stocktake st
            LEFT JOIN "User" u ON u.id = st.by_user_id
            WHERE st.id = ?;
            """,
            (stocktake_id,),
        ).fetchone()
        if header is None:
            raise InventoryNotFoundError(f"Không tìm thấy phiên kiểm kê #{stocktake_id}.")

        line_rows = conn.execute(
            """
            SELECT stl.id, stl.ingredient_id, i.name AS ingredient_name, i.unit,
                   stl.system_qty, stl.counted_qty, stl.diff
            FROM stocktake_lines stl
            JOIN Ingredient i ON i.id = stl.ingredient_id
            WHERE stl.stocktake_id = ?
            ORDER BY stl.ingredient_id ASC;
            """,
            (stocktake_id,),
        ).fetchall()

        lines = [
            {
                "id": r["id"],
                "ingredient_id": r["ingredient_id"],
                "ingredient_name": r["ingredient_name"],
                "unit": r["unit"],
                "system_qty": round(float(r["system_qty"]), 4),
                "counted_qty": round(float(r["counted_qty"]), 4),
                "diff": round(float(r["diff"]), 4),
            }
            for r in line_rows
        ]
        discrepancy_count = sum(1 for ln in lines if abs(ln["diff"]) > 1e-9)
        return {
            "id": header["id"],
            "code": f"KK-{header['id']:03d}",
            "date": header["date"],
            "by_user_id": header["by_user_id"],
            "by_user_name": header["by_user_name"],
            "synced": bool(header["synced"]),
            "line_count": len(lines),
            "discrepancy_count": discrepancy_count,
            "lines": lines,
        }

    @classmethod
    def run_stocktake(
        cls,
        conn: sqlite3.Connection,
        lines: Sequence[Union[Dict[str, Any], BaseModel]],
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-44: Lưu phiên kiểm kê cuối ngày và tính chênh lệch (system_qty vs counted_qty)."""
        if not lines:
            raise InvalidInventoryError("Phiên kiểm kê phải có ít nhất 1 nguyên liệu.")

        parsed_lines: List[Dict[str, Any]] = []
        seen_ids = set()
        duplicate_ids: List[int] = []
        all_ids: List[int] = []

        for raw in lines:
            entry = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
            ingredient_id = entry.get("ingredient_id")
            if isinstance(ingredient_id, bool) or not isinstance(ingredient_id, int) or ingredient_id <= 0:
                raise InvalidInventoryError("Mã nguyên liệu (ingredient_id) phải là số nguyên dương.")
            counted_qty = _parse_number(entry.get("counted_qty"), "Số lượng đếm thực tế", allow_zero=True)

            if ingredient_id in seen_ids:
                if ingredient_id not in duplicate_ids:
                    duplicate_ids.append(ingredient_id)
            else:
                seen_ids.add(ingredient_id)
                all_ids.append(ingredient_id)

            parsed_lines.append({"ingredient_id": ingredient_id, "counted_qty": counted_qty})

        if duplicate_ids:
            raise InvalidInventoryError(
                f"Nguyên liệu bị lặp lại trong phiên kiểm kê (ID: {', '.join(map(str, duplicate_ids))})."
            )

        placeholders = ",".join("?" for _ in all_ids)
        ing_rows = conn.execute(
            f"SELECT id, name, stock_qty FROM Ingredient WHERE id IN ({placeholders});",
            tuple(all_ids),
        ).fetchall()
        ing_map = {int(r["id"]): r for r in ing_rows}
        missing_ids = [iid for iid in all_ids if iid not in ing_map]
        if missing_ids:
            raise InvalidInventoryError(
                f"Không tìm thấy nguyên liệu trong kho (ID: {', '.join(map(str, missing_ids))})."
            )

        cur = conn.execute(
            "INSERT INTO Stocktake (by_user_id, synced) VALUES (?, 0);",
            (by_user_id,),
        )
        stocktake_id = cur.lastrowid

        for line in parsed_lines:
            sys_qty = round(float(ing_map[line["ingredient_id"]]["stock_qty"]), 4)
            conn.execute(
                """
                INSERT INTO StocktakeLine (stocktake_id, ingredient_id, system_qty, counted_qty)
                VALUES (?, ?, ?, ?);
                """,
                (stocktake_id, line["ingredient_id"], sys_qty, line["counted_qty"]),
            )

        if commit:
            conn.commit()
        return cls.get_stocktake(conn, stocktake_id)

    @classmethod
    def sync_stocktake(
        cls,
        conn: sqlite3.Connection,
        stocktake_id: int,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> Dict[str, Any]:
        """PB-45: Đồng bộ tồn kho bằng số thực tế của phiên kiểm kê (R06, R08; chỉ chạy 1 lần)."""
        header = conn.execute(
            "SELECT id, synced FROM Stocktake WHERE id = ?;",
            (stocktake_id,),
        ).fetchone()
        if header is None:
            raise InventoryNotFoundError(f"Không tìm thấy phiên kiểm kê #{stocktake_id}.")
        if header["synced"] == 1:
            raise InventoryConflictError(
                f"Phiên kiểm kê KK-{stocktake_id:03d} đã được đồng bộ trước đó — không thể đồng bộ lại."
            )

        # Cập nhật nguyên tử chống bấm lặp đồng thời
        lock_cur = conn.execute(
            "UPDATE Stocktake SET synced = 1 WHERE id = ? AND synced = 0;",
            (stocktake_id,),
        )
        if lock_cur.rowcount != 1:
            raise InventoryConflictError(
                f"Phiên kiểm kê KK-{stocktake_id:03d} đã được đồng bộ trước đó — không thể đồng bộ lại."
            )

        line_rows = conn.execute(
            """
            SELECT stl.ingredient_id, stl.system_qty, stl.counted_qty, stl.diff,
                   i.name AS ingredient_name, i.min_threshold, i.low_alerted, i.stock_qty AS live_stock_qty
            FROM stocktake_lines stl
            JOIN Ingredient i ON i.id = stl.ingredient_id
            WHERE stl.stocktake_id = ?
            ORDER BY stl.ingredient_id ASC;
            """,
            (stocktake_id,),
        ).fetchall()

        updated_count = 0
        synced_movements_count = 0
        low_alert_reset_ids: List[int] = []
        code = f"KK-{stocktake_id:03d}"

        for row in line_rows:
            ingredient_id = int(row["ingredient_id"])
            counted_qty = round(float(row["counted_qty"]), 4)
            live_qty = round(float(row["live_stock_qty"]), 4)
            threshold = float(row["min_threshold"])
            qty_delta = round(counted_qty - live_qty, 4)

            next_low_alerted = 0 if counted_qty >= threshold else int(row["low_alerted"])
            if row["low_alerted"] == 1 and next_low_alerted == 0:
                low_alert_reset_ids.append(ingredient_id)

            conn.execute(
                """
                UPDATE Ingredient
                SET stock_qty = ?, low_alerted = ?
                WHERE id = ?;
                """,
                (counted_qty, next_low_alerted, ingredient_id),
            )
            updated_count += 1

            # R08: Ghi nhận StockMovement loại 'stocktake' khi tồn thay đổi
            if abs(qty_delta) > 1e-9:
                conn.execute(
                    """
                    INSERT INTO StockMovement (ingredient_id, type, qty_delta, by_user_id, note)
                    VALUES (?, 'stocktake', ?, ?, ?);
                    """,
                    (
                        ingredient_id,
                        qty_delta,
                        by_user_id,
                        f"Đồng bộ kiểm kê {code} (hệ thống {live_qty:g} → thực tế {counted_qty:g})",
                    ),
                )
                synced_movements_count += 1

        if commit:
            conn.commit()

        detail = cls.get_stocktake(conn, stocktake_id)
        detail["updated_count"] = updated_count
        detail["synced_movements_count"] = synced_movements_count
        detail["low_alert_reset_ids"] = low_alert_reset_ids
        return detail

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    receiveStock = receive_stock
    adjustStock = adjust_stock
    deductStockByBom = deduct_stock_by_bom
    runStocktake = run_stocktake
    syncStocktake = sync_stocktake


def _on_item_ready_deduct_stock(
    conn: sqlite3.Connection,
    order_item: Any,
    by_user_id: Optional[int],
) -> None:
    """Listener gắn vào KitchenController để trừ kho BOM trong cùng giao dịch `ready` (R05)."""
    InventoryService.deduct_stock_by_bom(
        conn,
        order_item,
        by_user_id=by_user_id,
        commit=False,
    )


def register_bom_deduction_listener() -> None:
    """Đăng ký idempotent listener trừ kho BOM tự động cho sự kiện `item_ready` (PB-42)."""
    from kitchen_controller import register_item_ready_listener

    register_item_ready_listener(_on_item_ready_deduct_stock)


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


class StockReceiveRequest(BaseModel):
    """Payload nhập kho nguyên liệu (PB-39)."""

    qty: float = Field(..., gt=0, description="Số lượng nhập thêm (> 0)")
    note: Optional[str] = Field(default=None, max_length=250, description="Ghi chú / số phiếu nhập")


class StockAdjustRequest(BaseModel):
    """Payload điều chỉnh tồn kho thủ công kèm lý do (PB-40)."""

    new_stock_qty: float = Field(..., ge=0, description="Số tồn kho mới sau điều chỉnh (>= 0)")
    reason: str = Field(..., min_length=1, max_length=250, description="Lý do điều chỉnh bắt buộc")


class BomLineInput(BaseModel):
    """Một dòng định lượng nguyên liệu cho 1 suất ăn (PB-33)."""

    ingredient_id: int = Field(..., gt=0, description="ID nguyên liệu")
    qty_per_serving: float = Field(..., gt=0, description="Định lượng tiêu hao cho 1 suất (> 0)")


class BomSaveRequest(BaseModel):
    """Payload lưu/ghi đè trọn bộ công thức BOM cho một món ăn (PB-33)."""

    lines: List[BomLineInput] = Field(default_factory=list, description="Danh sách định lượng BOM")


class StocktakeLineInput(BaseModel):
    """Một dòng đếm thực tế trong phiên kiểm kê (PB-44)."""

    ingredient_id: int = Field(..., gt=0, description="ID nguyên liệu")
    counted_qty: float = Field(..., ge=0, description="Số lượng đếm thực tế (>= 0)")


class StocktakeCreateRequest(BaseModel):
    """Payload tạo phiên kiểm kê cuối ngày (PB-44)."""

    lines: List[StocktakeLineInput] = Field(..., min_length=1, description="Danh sách số đếm thực tế")


ingredients_router = APIRouter(prefix="/api/ingredients", tags=["Ingredients"])


@ingredients_router.get("")
def list_ingredients_endpoint(
    search: Optional[str] = Query(default=None, description="Tìm kiếm nguyên liệu theo tên"),
    low_stock_only: bool = Query(default=False, description="Chỉ lấy nguyên liệu tồn dưới ngưỡng"),
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-32 & PB-43: Bếp trưởng xem danh sách nguyên liệu kho (hỗ trợ lọc sắp hết)."""
    return InventoryService.list_ingredients(db, search=search, low_stock_only=low_stock_only)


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


@ingredients_router.get("/{ingredient_id}/movements")
def list_ingredient_movements_endpoint(
    ingredient_id: int,
    limit: int = Query(default=50, ge=1, le=200, description="Số bản ghi biến động tối đa"),
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-39 / PB-40 / R08: Xem lịch sử biến động kho của một nguyên liệu."""
    try:
        return InventoryService.list_ingredient_movements(db, ingredient_id, limit=limit)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@ingredients_router.post("/{ingredient_id}/receive")
def receive_stock_endpoint(
    ingredient_id: int,
    body: StockReceiveRequest,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-39: Bếp trưởng nhập kho nguyên liệu mới về."""
    try:
        return InventoryService.receive_stock(
            db,
            ingredient_id,
            body.qty,
            note=body.note,
            by_user_id=current_user.id,
        )
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))



@ingredients_router.post("/{ingredient_id}/adjust")
def adjust_stock_endpoint(
    ingredient_id: int,
    body: StockAdjustRequest,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-40: Bếp trưởng điều chỉnh tồn kho thủ công kèm lý do."""
    try:
        return InventoryService.adjust_stock(
            db,
            ingredient_id,
            body.new_stock_qty,
            body.reason,
            by_user_id=current_user.id,
        )
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))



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




stocktakes_router = APIRouter(prefix="/api/stocktakes", tags=["Stocktake"])


@stocktakes_router.get("")
def list_stocktakes_endpoint(
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-44: Bếp trưởng xem danh sách các phiên kiểm kê."""
    return InventoryService.list_stocktakes(db)


@stocktakes_router.get("/{stocktake_id}")
def get_stocktake_endpoint(
    stocktake_id: int,
    _current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-44: Xem chi tiết bảng chênh lệch của một phiên kiểm kê."""
    try:
        return InventoryService.get_stocktake(db, stocktake_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@stocktakes_router.post("", status_code=status.HTTP_201_CREATED)
def create_stocktake_endpoint(
    body: StocktakeCreateRequest,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-44: Lưu phiên kiểm kê và tính chênh lệch (tồn hệ thống vs thực tế)."""
    try:
        return InventoryService.run_stocktake(
            db,
            body.lines,
            by_user_id=current_user.id,
        )
    except InvalidInventoryError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@stocktakes_router.put("/{stocktake_id}/sync")
def sync_stocktake_endpoint(
    stocktake_id: int,
    current_user: User = Depends(require_head_chef),
    db: sqlite3.Connection = Depends(get_db),
):
    """PB-45: Đồng bộ tồn kho theo số thực tế của phiên kiểm kê (chỉ chạy 1 lần)."""
    try:
        return InventoryService.sync_stocktake(
            db,
            stocktake_id,
            by_user_id=current_user.id,
        )
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except InventoryConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
