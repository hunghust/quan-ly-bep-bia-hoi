"""Dịch vụ điều phối và tách món theo trạm bếp (PB-13 - StationRoutingService).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC04 kịch bản 4.1; Phần V mục 1-2; Phần VI mục 2).
- Quy tắc nghiệp vụ R02, R11, NFR-05, NFR-06:
  + Khi Bếp trưởng xác nhận order tổng, tách từng OrderItem đang `awaiting_confirm`
    về trạm mặc định của MenuItem và chuyển trạng thái sang `pending` qua máy trạng thái `OrderItem`.
  + Tự động ghi nhận lịch sử `ItemStatusLog` cho từng món.
  + Gửi thông báo `item_new` tới đúng các đầu bếp thuộc trạm có món mới (`R11`).
"""

import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional

from notification_service import NotificationService
from order_item import OrderItem


class OrderRoutingError(ValueError):
    """Ném ra khi quá trình tách/điều phối món xuống trạm gặp dữ liệu không hợp lệ."""


class StationRoutingService:
    """Lớp điều khiển StationRoutingService (mẫu BCE) xử lý tách món xuống các trạm."""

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

    # Alias camelCase khớp sơ đồ lớp tài liệu thiết kế (Phần VI mục 2)
    dispatchItemsToStations = dispatch_items_to_stations

