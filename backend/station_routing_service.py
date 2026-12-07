"""Mô-đun dịch vụ điều phối món xuống các trạm bếp (PB-13).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (UC04 kịch bản 4.1; Phần V mục 1 & 2; Phần VI mục 2 & 3.1).
- Quy tắc nghiệp vụ R02, R11, NFR-03, NFR-06:
  + Tách từng `OrderItem` đang `awaiting_confirm` về `default_station_id` của `MenuItem`.
  + Mọi chuyển trạng thái đi qua `OrderItem.confirm_dispatch(...)` (PB-14) để tự ghi `ItemStatusLog`.
  + Phát thông báo `item_new` tới từng trạm bếp (`line_cook` + `station_id`) qua `NotificationService`.
"""

import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional

from notification_service import NotificationService
from order_item import OrderItem


class StationRoutingError(ValueError):
    """Ném ra khi không thể điều phối món xuống trạm bếp (ví dụ thiếu trạm mặc định)."""


class StationRoutingService:
    """Lớp điều khiển StationRoutingService (mẫu BCE) tách đơn xuống các trạm bếp."""

    @staticmethod
    def dispatch_items_to_stations(
        conn: sqlite3.Connection,
        order_id: int,
        *,
        by_user_id: Optional[int] = None,
        commit: bool = True,
    ) -> List[Dict[str, Any]]:
        """Kịch bản 4.1: Gán trạm mặc định, chuyển `awaiting_confirm -> pending` và báo trạm."""
        order_row = conn.execute(
            'SELECT id, order_code, table_no FROM "Order" WHERE id = ?;',
            (order_id,),
        ).fetchone()
        if order_row is None:
            raise StationRoutingError(f"Không tìm thấy đơn hàng #{order_id} để tách trạm.")

        rows = conn.execute(
            """
            SELECT oi.id AS item_id, oi.quantity, oi.note, oi.status,
                   m.id AS menu_item_id, m.name AS menu_item_name, m.default_station_id
            FROM OrderItem oi
            JOIN MenuItem m ON oi.menu_item_id = m.id
            WHERE oi.order_id = ?
            ORDER BY oi.id ASC;
            """,
            (order_id,),
        ).fetchall()

        dispatched: List[Dict[str, Any]] = []
        grouped_by_station: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        for r in rows:
            # R02: Chỉ tách các món còn `awaiting_confirm`, không bao giờ tách lại món đã `pending`+
            if r["status"] != "awaiting_confirm":
                continue

            station_id = r["default_station_id"]
            if not station_id:
                raise StationRoutingError(
                    f"Món '{r['menu_item_name']}' chưa cấu hình trạm mặc định."
                )

            item = OrderItem.get_by_id(conn, r["item_id"])
            item.confirm_dispatch(
                conn,
                station_id,
                by_user_id=by_user_id,
                commit=False,
            )

            entry = {
                "order_item_id": item.id,
                "menu_item_id": r["menu_item_id"],
                "menu_item_name": r["menu_item_name"],
                "quantity": item.quantity,
                "note": item.note,
                "station_id": station_id,
                "status": item.status,
            }
            dispatched.append(entry)
            grouped_by_station[station_id].append(entry)

        # Phát 1 thông báo `item_new` cho mỗi trạm có món mới
        for station_id, station_items in grouped_by_station.items():
            NotificationService.notify(
                conn,
                {"role": "line_cook", "station_id": station_id},
                "item_new",
                {
                    "order_id": order_row["id"],
                    "order_code": order_row["order_code"],
                    "table_no": order_row["table_no"],
                    "station_id": station_id,
                    "item_count": len(station_items),
                    "items": [
                        {
                            "order_item_id": x["order_item_id"],
                            "name": x["menu_item_name"],
                            "quantity": x["quantity"],
                            "note": x["note"],
                        }
                        for x in station_items
                    ],
                },
                commit=False,
            )

        if commit:
            conn.commit()
        return dispatched

    dispatchItemsToStations = dispatch_items_to_stations
