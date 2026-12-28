"""Tác vụ nền cảnh báo món đang nấu quá thời gian quy định (PB-34 - OverdueScheduler).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (Phần III UC05 kịch bản 5.4; Phần VI mục 2).
- Quy tắc nghiệp vụ R07, R11, A5, NFR-03:
  + Quét định kỳ các `OrderItem` đang `cooking` quá `OVERDUE_MINUTES` (mặc định 10 phút,
    cấu hình được qua biến môi trường `OVERDUE_MINUTES` và `OVERDUE_SCAN_INTERVAL_SECONDS`).
  + Đánh dấu `overdue_alerted = 1` và gửi thông báo `item_overdue` tới cả đầu bếp trạm
    (`line_cook` của đúng trạm) lẫn Bếp trưởng (`head_chef`).
  + Đảm bảo mỗi món chỉ cảnh báo đúng một lần cho mỗi lượt nấu (cập nhật nguyên tử
    `WHERE status = 'cooking' AND overdue_alerted = 0`). Khi món làm lại (R04),
    `OrderItem.reopen_for_rework` tự reset `overdue_alerted = 0`.
"""

import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from database import get_connection
from notification_service import NotificationService


logger = logging.getLogger(__name__)


def _read_positive_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
        return value if value > 0 else default
    except ValueError:
        logger.warning("Giá trị env %s='%s' không hợp lệ; dùng mặc định %s.", name, raw, default)
        return default


# Hằng số cấu hình (A5, PB-34): có thể ghi đè qua biến môi trường khi demo / kiểm thử
OVERDUE_MINUTES: float = _read_positive_float_env("OVERDUE_MINUTES", 10.0)
OVERDUE_SCAN_INTERVAL_SECONDS: float = _read_positive_float_env(
    "OVERDUE_SCAN_INTERVAL_SECONDS", 15.0
)


def parse_sqlite_utc(raw_value: Optional[str]) -> Optional[datetime]:
    """Chuyển chuỗi timestamp SQLite (`YYYY-MM-DD HH:MM:SS` hoặc ISO) về datetime UTC."""
    if not raw_value:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_threshold_label(threshold_minutes: float) -> str:
    if float(threshold_minutes).is_integer():
        return f"{int(threshold_minutes)} phút"
    seconds = round(threshold_minutes * 60)
    if threshold_minutes < 1:
        return f"{seconds} giây"
    return f"{threshold_minutes:.1f} phút"


class OverdueScheduler:
    """Bộ lập lịch quét món đang nấu quá hạn và gửi cảnh báo `item_overdue` (PB-34, R07)."""

    def __init__(
        self,
        *,
        threshold_minutes: Optional[float] = None,
        scan_interval_seconds: Optional[float] = None,
        connection_factory: Callable[[], sqlite3.Connection] = get_connection,
    ) -> None:
        self.threshold_minutes = (
            float(threshold_minutes)
            if threshold_minutes is not None
            else OVERDUE_MINUTES
        )
        self.scan_interval_seconds = (
            float(scan_interval_seconds)
            if scan_interval_seconds is not None
            else OVERDUE_SCAN_INTERVAL_SECONDS
        )
        self._connection_factory = connection_factory
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None

    @classmethod
    def scan_overdue_items(
        cls,
        conn: sqlite3.Connection,
        *,
        threshold_minutes: Optional[float] = None,
        now_utc: Optional[datetime] = None,
        commit: bool = True,
    ) -> List[Dict[str, Any]]:
        """Quét và cảnh báo một lần các món `cooking` vượt quá `threshold_minutes` (R07, R11)."""
        limit_minutes = (
            float(threshold_minutes)
            if threshold_minutes is not None
            else OVERDUE_MINUTES
        )
        if limit_minutes <= 0:
            raise ValueError("Ngưỡng thời gian cảnh báo quá giờ phải lớn hơn 0 phút.")

        current_utc = now_utc or datetime.now(timezone.utc)
        if current_utc.tzinfo is None:
            current_utc = current_utc.replace(tzinfo=timezone.utc)
        else:
            current_utc = current_utc.astimezone(timezone.utc)

        limit_seconds = limit_minutes * 60.0
        rows = conn.execute(
            """
            SELECT oi.id,
                   oi.order_id,
                   oi.menu_item_id,
                   oi.quantity,
                   oi.station_id,
                   oi.started_at,
                   o.order_code,
                   o.table_no,
                   m.name AS dish_name,
                   s.name AS station_name
            FROM OrderItem oi
            JOIN "Order" o ON o.id = oi.order_id
            JOIN MenuItem m ON m.id = oi.menu_item_id
            LEFT JOIN Station s ON s.id = oi.station_id
            WHERE oi.status = 'cooking'
              AND oi.overdue_alerted = 0
              AND oi.started_at IS NOT NULL
            ORDER BY oi.started_at ASC, oi.id ASC;
            """
        ).fetchall()

        alerted_items: List[Dict[str, Any]] = []
        threshold_label = _format_threshold_label(limit_minutes)

        for row in rows:
            started_dt = parse_sqlite_utc(row["started_at"])
            if started_dt is None:
                continue

            elapsed_seconds = (current_utc - started_dt).total_seconds()
            if elapsed_seconds < limit_seconds:
                continue

            # R07: Cập nhật nguyên tử có điều kiện để tuyệt đối không gửi trùng thông báo
            cur = conn.execute(
                """
                UPDATE OrderItem
                SET overdue_alerted = 1
                WHERE id = ? AND status = 'cooking' AND overdue_alerted = 0;
                """,
                (row["id"],),
            )
            if cur.rowcount != 1:
                continue

            order_code = row["order_code"] or f"ORD-{row['order_id']:03d}"
            elapsed_minutes = round(elapsed_seconds / 60.0, 1)
            elapsed_display = (
                f"{int(elapsed_seconds // 60)} phút"
                if elapsed_seconds >= 60
                else f"{int(elapsed_seconds)} giây"
            )
            station_id = row["station_id"]
            station_label = row["station_name"] or station_id or "Chưa gán trạm"

            payload = {
                "order_id": row["order_id"],
                "order_code": order_code,
                "table_no": row["table_no"],
                "order_item_id": row["id"],
                "menu_item_id": row["menu_item_id"],
                "dish_name": row["dish_name"],
                "quantity": row["quantity"],
                "station_id": station_id,
                "station_name": row["station_name"],
                "started_at": row["started_at"],
                "elapsed_minutes": elapsed_minutes,
                "threshold_minutes": limit_minutes,
                "message": (
                    f"Quá giờ ({threshold_label}): {row['dish_name']} (×{row['quantity']}) "
                    f"• {row['table_no']} ({order_code}) tại {station_label} đã nấu {elapsed_display}."
                ),
            }

            if station_id:
                NotificationService.notify(
                    conn,
                    {"role": "line_cook", "station_id": station_id},
                    "item_overdue",
                    payload,
                    commit=False,
                )
            NotificationService.notify(
                conn,
                "head_chef",
                "item_overdue",
                payload,
                commit=False,
            )
            alerted_items.append(payload)

        if commit and alerted_items:
            conn.commit()

        return alerted_items

    def run_once(self) -> List[Dict[str, Any]]:
        """Mở kết nối SQLite riêng, chạy một lượt quét quá giờ và đóng kết nối an toàn."""
        conn = self._connection_factory()
        try:
            return self.scan_overdue_items(
                conn,
                threshold_minutes=self.threshold_minutes,
                commit=True,
            )
        finally:
            conn.close()

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                alerted = await asyncio.to_thread(self.run_once)
                if alerted:
                    logger.info(
                        "[OverdueScheduler] Đã phát cảnh báo quá giờ cho %d món.",
                        len(alerted),
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[OverdueScheduler] Lỗi khi quét món quá giờ; sẽ thử lại ở chu kỳ sau.")

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.scan_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        """Khởi động tác vụ nền quét quá giờ (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="overdue-scheduler")
        logger.info(
            "[OverdueScheduler] Đã khởi động (ngưỡng=%.2f phút, chu kỳ=%.1f giây).",
            self.threshold_minutes,
            self.scan_interval_seconds,
        )

    async def stop(self) -> None:
        """Dừng gọn tác vụ nền khi FastAPI shutdown."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._stop_event = None
        logger.info("[OverdueScheduler] Đã dừng tác vụ nền.")


overdue_scheduler = OverdueScheduler()

