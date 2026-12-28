import React, { useCallback, useEffect, useMemo, useState } from 'react';
import DishCard from './DishCard';
import { changeItemStatus, getStationItems, getStoredToken } from '../services/api';
import {
  formatElapsedSince,
  formatOrderClock,
  getCookingCountdownInfo,
} from '../utils/time';

const KDS_POLL_MS = 2500;

function buildKdsSignature(list) {
  return (list || [])
    .map((i) => `${i.id}-${i.status}-${i.station_id}-${i.started_at || ''}-${i.ready_at || ''}-${i.overdue_alerted}`)
    .join('|');
}

/**
 * Màn hình Đầu bếp trạm (KDS) — PB-15, PB-16, PB-17 (MH-K1, UC05 kịch bản 5.1 & 5.2).
 * - Chỉ hiển thị món của trạm được gán, xếp tăng dần theo thời gian gửi (R09 FIFO).
 * - Hỗ trợ bấm "Nhận món" (pending -> cooking) kèm đồng hồ đếm ngược 10:00 (A5).
 * - Hỗ trợ bấm "Hoàn thành" (cooking -> ready) để báo cho Waiter mang ra bàn (R11).
 */
export default function LineCookKdsScreen({
  stationId,
  stationName,
  onStatusMessage,
  onAuthExpired,
}) {
  const [items, setItems] = useState([]);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [updatingItemId, setUpdatingItemId] = useState(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [nowTick, setNowTick] = useState(() => Date.now());

  const loadStationItems = useCallback(
    async ({ manual = false, isCancelled = () => false } = {}) => {
      if (!stationId || !getStoredToken()) {
        if (!isCancelled()) setLoadingInitial(false);
        return;
      }
      if (manual) setRefreshing(true);
      try {
        const rows = await getStationItems(stationId);
        if (isCancelled() || !getStoredToken() || !Array.isArray(rows)) return;
        setItems((prev) =>
          buildKdsSignature(prev) === buildKdsSignature(rows) ? prev : rows
        );
        setErrorMessage('');
      } catch (err) {
        if (isCancelled()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (manual) {
          setErrorMessage(err?.message || 'Không thể tải danh sách món của trạm.');
        }
      } finally {
        if (!isCancelled()) {
          setLoadingInitial(false);
          setRefreshing(false);
        }
      }
    },
    [stationId, onAuthExpired]
  );

  // Polling tuần tự mỗi 2.5 giây (R11) & bỏ qua re-render nếu dữ liệu không đổi
  useEffect(() => {
    let cancelled = false;
    let timerId = null;

    async function poll() {
      if (cancelled || !getStoredToken()) return;
      await loadStationItems({ isCancelled: () => cancelled });
      if (!cancelled && getStoredToken()) {
        timerId = window.setTimeout(poll, KDS_POLL_MS);
      }
    }

    poll();
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [loadStationItems]);

  // Đồng hồ đếm ngược cập nhật từng giây cho các món đang nấu (A5)
  useEffect(() => {
    const tickId = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(tickId);
  }, []);

  const overdueItems = useMemo(() => {
    return items.filter((item) => {
      if (item.status !== 'cooking') return false;
      const countdown = getCookingCountdownInfo(item.started_at, nowTick);
      return Boolean(item.overdue_alerted) || countdown.isOverdue;
    });
  }, [items, nowTick]);

  const counts = useMemo(() => {
    const acc = { pending: 0, cooking: 0, ready: 0, overdue: overdueItems.length };
    for (const item of items) {
      if (acc[item.status] !== undefined) acc[item.status] += 1;
    }
    return acc;
  }, [items, overdueItems.length]);

  const visibleItems = useMemo(() => {
    if (statusFilter === 'ALL') return items;
    if (statusFilter === 'overdue') {
      const overdueIds = new Set(overdueItems.map((it) => it.id));
      return items.filter((item) => overdueIds.has(item.id));
    }
    return items.filter((item) => item.status === statusFilter);
  }, [items, statusFilter, overdueItems]);

  async function handleTransition(item, nextStatus) {
    if (updatingItemId !== null) return;
    setUpdatingItemId(item.id);
    setErrorMessage('');

    try {
      const updated = await changeItemStatus(item.id, nextStatus);
      setItems((prev) => prev.map((it) => (it.id === item.id ? updated : it)));

      if (nextStatus === 'cooking') {
        onStatusMessage?.(
          `Đã nhận nấu "${updated.dish_name}" (×${updated.quantity}) cho ${updated.table_no} — bắt đầu đếm ngược 10:00.`
        );
      } else if (nextStatus === 'ready') {
        onStatusMessage?.(
          `Món "${updated.dish_name}" (${updated.table_no}) đã hoàn thành và báo ngay tới phục vụ.`
        );
      }
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể cập nhật trạng thái món.');
      loadStationItems();
    } finally {
      setUpdatingItemId(null);
    }
  }

  return (
    <div className="space-y-5">
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Màn Hình Bếp — {stationName || stationId || 'Chưa gán trạm'}
              </h2>
              {stationId && (
                <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-amber-100 text-amber-900 border border-amber-300">
                  {stationId}
                </span>
              )}
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Danh sách món xếp theo thứ tự gửi từ sớm đến muộn (vào trước làm trước — FIFO).
            </p>
          </div>

          <button
            type="button"
            disabled={refreshing}
            onClick={() => loadStationItems({ manual: true })}
            className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 self-start sm:self-auto cursor-pointer disabled:opacity-50"
          >
            {refreshing ? 'Đang làm mới...' : 'Làm mới ngay'}
          </button>
        </div>

        {/* Bộ lọc nhanh theo trạng thái tại trạm */}
        <div className="flex flex-wrap items-center gap-2">
          {[
            { id: 'ALL', label: `Tất cả (${items.length})` },
            { id: 'pending', label: `Chờ làm (${counts.pending})` },
            { id: 'cooking', label: `Đang nấu (${counts.cooking})` },
            { id: 'ready', label: `Sẵn sàng (${counts.ready})` },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => setStatusFilter(tab.id)}
              className={`min-h-[40px] px-3.5 py-1.5 rounded-xl text-xs sm:text-sm font-bold transition cursor-pointer tabular-nums ${
                statusFilter === tab.id
                  ? 'bg-stone-900 text-amber-300 shadow-xs'
                  : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
              }`}
            >
              {tab.label}
            </button>
          ))}
          {counts.overdue > 0 && (
            <button
              type="button"
              onClick={() => setStatusFilter('overdue')}
              className={`min-h-[40px] px-3.5 py-1.5 rounded-xl text-xs sm:text-sm font-extrabold transition cursor-pointer tabular-nums border ${
                statusFilter === 'overdue'
                  ? 'bg-rose-600 text-white border-rose-700 shadow-xs'
                  : 'bg-rose-100 text-rose-900 border-rose-300 hover:bg-rose-200 animate-pulse'
              }`}
            >
              ⚠ Quá giờ ({counts.overdue})
            </button>
          )}
        </div>
      </div>

      {/* Cảnh báo nổi bật món đang nấu quá 10 phút (PB-35 / R07) */}
      {overdueItems.length > 0 && (
        <div
          role="alert"
          className="rounded-2xl bg-rose-50 border-2 border-rose-500 px-4 py-3.5 text-sm text-rose-950 shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2"
        >
          <div className="space-y-0.5">
            <p className="font-extrabold text-rose-900">
              ⚠ Có {overdueItems.length} món đang quá 10 phút tại trạm — ưu tiên hoàn thành ngay!
            </p>
            <p className="text-xs sm:text-sm text-rose-900">
              {overdueItems
                .map((it) => `${it.table_no} (${it.dish_name} ×${it.quantity})`)
                .join(' • ')}
            </p>
          </div>
          {statusFilter !== 'overdue' && (
            <button
              type="button"
              onClick={() => setStatusFilter('overdue')}
              className="min-h-[38px] px-3.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-extrabold shrink-0 cursor-pointer self-start sm:self-auto"
            >
              Lọc món quá giờ
            </button>
          )}
        </div>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-medium"
        >
          {errorMessage}
        </div>
      )}

      {loadingInitial ? (
        <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-sm text-stone-500">
          Đang tải danh sách món của trạm {stationId}...
        </div>
      ) : visibleItems.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center space-y-2">
          <p className="text-base font-bold text-stone-800">
            {items.length === 0
              ? 'Hiện chưa có món nào đang chờ tại trạm'
              : 'Không có món nào ở bộ lọc trạng thái này'}
          </p>
          <p className="text-sm text-stone-500">
            Màn hình tự động cập nhật ngay khi Bếp trưởng xác nhận tách đơn mới xuống trạm.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {visibleItems.map((item) => {
            const isCooking = item.status === 'cooking';
            const countdown = isCooking
              ? getCookingCountdownInfo(item.started_at, nowTick)
              : null;
            const isOverdue = isCooking && (Boolean(item.overdue_alerted) || countdown?.isOverdue);

            let elapsedText = '';
            if (item.status === 'pending') {
              elapsedText = `${formatElapsedSince(item.created_at, nowTick)} • Gửi lúc ${formatOrderClock(item.created_at)}`;
            } else if (isCooking) {
              elapsedText = countdown?.label || 'Đang nấu';
            } else if (item.status === 'ready') {
              elapsedText = `Xong lúc ${formatOrderClock(item.ready_at || item.created_at)} • Chờ phục vụ bưng`;
            }

            const busy = updatingItemId === item.id;

            return (
              <DishCard
                key={item.id}
                mode="ticket"
                tableNo={item.table_no}
                stationLabel={item.order_code || `ORD-${String(item.order_id).padStart(3, '0')}`}
                dishName={item.dish_name}
                quantity={item.quantity}
                note={item.note}
                status={item.status}
                isOverdue={isOverdue}
                elapsedText={elapsedText}
              >
                {item.status === 'pending' && (
                  <button
                    type="button"
                    disabled={updatingItemId !== null}
                    onClick={() => handleTransition(item, 'cooking')}
                    className="min-h-[48px] flex-1 rounded-xl bg-sky-600 hover:bg-sky-700 disabled:opacity-50 text-white font-bold text-sm shadow-xs cursor-pointer"
                  >
                    {busy ? 'Đang nhận món...' : 'Nhận món'}
                  </button>
                )}

                {item.status === 'cooking' && (
                  <button
                    type="button"
                    disabled={updatingItemId !== null}
                    onClick={() => handleTransition(item, 'ready')}
                    className="min-h-[48px] flex-1 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white font-bold text-sm shadow-xs cursor-pointer"
                  >
                    {busy ? 'Đang cập nhật...' : 'Hoàn thành'}
                  </button>
                )}

                {item.status === 'ready' && (
                  <div className="w-full min-h-[44px] px-3 py-2 rounded-xl bg-emerald-100/80 border border-emerald-300 text-emerald-900 text-xs sm:text-sm font-bold flex items-center justify-center">
                    ✓ Đã báo phục vụ — chờ bưng ra bàn
                  </div>
                )}
              </DishCard>
            );
          })}
        </div>
      )}
    </div>
  );
}

