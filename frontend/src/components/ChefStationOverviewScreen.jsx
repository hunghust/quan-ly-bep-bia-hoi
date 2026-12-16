import React, { useCallback, useEffect, useState } from 'react';
import { getStationItems } from '../services/api';
import { formatOrderClock, getCookingCountdownInfo } from '../utils/time';

const BOARD_POLL_MS = 2500;

const STATUS_PILL_STYLES = {
  pending: {
    label: 'Chờ làm',
    badgeClass: 'bg-amber-100 text-amber-900 border-amber-300',
    cardClass: 'border-amber-200 bg-amber-50/40',
  },
  cooking: {
    label: 'Đang nấu',
    badgeClass: 'bg-sky-100 text-sky-900 border-sky-300',
    cardClass: 'border-sky-300 bg-sky-50/50',
  },
  ready: {
    label: 'Sẵn sàng',
    badgeClass: 'bg-emerald-100 text-emerald-900 border-emerald-300',
    cardClass: 'border-emerald-300 bg-emerald-50/50',
  },
};

/**
 * Màn hình Bếp trưởng: Sơ đồ theo dõi tiến độ các trạm bếp theo thời gian thực (PB-16 / MH-B2).
 * Polling `GET /api/stations/{id}/items` cho từng trạm để Bếp trưởng thấy ngay món đổi trạng thái.
 */
export default function ChefStationOverviewScreen({ stations = [], onAuthExpired }) {
  const [itemsByStation, setItemsByStation] = useState({});
  const [refreshing, setRefreshing] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const loadAllStations = useCallback(
    async ({ manual = false } = {}) => {
      if (!stations.length) return;
      if (manual) setRefreshing(true);
      try {
        const results = await Promise.all(
          stations.map(async (st) => [st.id, await getStationItems(st.id)])
        );
        setItemsByStation(Object.fromEntries(results));
      } catch (err) {
        if (err?.status === 401) {
          onAuthExpired?.();
        }
      } finally {
        setRefreshing(false);
      }
    },
    [stations, onAuthExpired]
  );

  useEffect(() => {
    let active = true;
    async function poll() {
      if (!active) return;
      await loadAllStations();
    }
    poll();
    const timerId = window.setInterval(poll, BOARD_POLL_MS);
    return () => {
      active = false;
      window.clearInterval(timerId);
    };
  }, [loadAllStations]);

  useEffect(() => {
    const tickId = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(tickId);
  }, []);

  return (
    <div className="space-y-5">
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
            Sơ Đồ Theo Dõi Các Trạm Bếp (MH-B2)
          </h2>
          <p className="text-sm text-stone-600 mt-0.5">
            Theo dõi trực tiếp các món đang chờ chế biến, đang nấu và sẵn sàng tại {stations.length} trạm.
          </p>
        </div>

        <button
          type="button"
          disabled={refreshing}
          onClick={() => loadAllStations({ manual: true })}
          className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 self-start sm:self-auto cursor-pointer disabled:opacity-50"
        >
          {refreshing ? 'Đang cập nhật...' : 'Làm mới ngay'}
        </button>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4 items-start">
        {stations.map((st) => {
          const stationItems = itemsByStation[st.id] || [];
          const pendingCount = stationItems.filter((i) => i.status === 'pending').length;
          const cookingCount = stationItems.filter((i) => i.status === 'cooking').length;
          const readyCount = stationItems.filter((i) => i.status === 'ready').length;

          return (
            <section
              key={st.id}
              className="rounded-2xl bg-white border border-stone-200 p-4 shadow-2xs space-y-3.5"
            >
              <div className="space-y-1.5 pb-3 border-b border-stone-200">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-amber-100 text-amber-900 border border-amber-200">
                    {st.id}
                  </span>
                  <span className="text-xs font-bold text-stone-700 bg-stone-100 px-2.5 py-0.5 rounded-full border border-stone-200 tabular-nums">
                    {stationItems.length} món đang mở
                  </span>
                </div>
                <h3 className="text-base font-extrabold text-stone-900">{st.name}</h3>
                <div className="flex flex-wrap gap-1.5 text-[11px] font-bold tabular-nums pt-1">
                  <span className="px-2 py-0.5 rounded-md bg-amber-50 text-amber-900 border border-amber-200">
                    Chờ: {pendingCount}
                  </span>
                  <span className="px-2 py-0.5 rounded-md bg-sky-50 text-sky-900 border border-sky-200">
                    Nấu: {cookingCount}
                  </span>
                  <span className="px-2 py-0.5 rounded-md bg-emerald-50 text-emerald-900 border border-emerald-200">
                    Xong: {readyCount}
                  </span>
                </div>
              </div>

              {stationItems.length === 0 ? (
                <p className="py-5 text-center text-xs text-stone-500 bg-stone-50 rounded-xl border border-dashed border-stone-200">
                  Trạm đang trống — sẵn sàng nhận món
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {stationItems.map((item) => {
                    const meta = STATUS_PILL_STYLES[item.status] || STATUS_PILL_STYLES.pending;
                    const isCooking = item.status === 'cooking';
                    const countdown = isCooking
                      ? getCookingCountdownInfo(item.started_at, nowTick)
                      : null;
                    const isOverdue =
                      isCooking && (Boolean(item.overdue_alerted) || countdown?.isOverdue);

                    return (
                      <li
                        key={item.id}
                        className={`rounded-xl border p-3 space-y-1.5 ${
                          isOverdue ? 'border-rose-500 bg-rose-50/60' : meta.cardClass
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="px-2 py-0.5 rounded-md bg-stone-900 text-amber-300 text-xs font-extrabold">
                            {item.table_no}
                          </span>
                          <span
                            className={`text-[11px] font-bold px-2 py-0.5 rounded-md border ${
                              isOverdue
                                ? 'bg-rose-100 text-rose-900 border-rose-300'
                                : meta.badgeClass
                            }`}
                          >
                            {isOverdue ? 'Quá giờ' : meta.label}
                          </span>
                        </div>

                        <div className="flex items-baseline justify-between gap-2">
                          <span className="text-sm font-bold text-stone-900 leading-snug">
                            {item.dish_name}
                          </span>
                          <span className="text-xs font-extrabold text-amber-800 shrink-0 tabular-nums">
                            ×{item.quantity}
                          </span>
                        </div>

                        {item.note && (
                          <p className="text-xs text-amber-950 bg-white/80 border border-amber-200 rounded-md px-2 py-1">
                            Ghi chú: {item.note}
                          </p>
                        )}

                        <p
                          className={`text-[11px] font-medium tabular-nums ${
                            isOverdue ? 'text-rose-700 font-bold' : 'text-stone-600'
                          }`}
                        >
                          {isCooking
                            ? countdown?.label
                            : item.status === 'ready'
                              ? `Xong lúc ${formatOrderClock(item.ready_at || item.created_at)}`
                              : `Gửi lúc ${formatOrderClock(item.created_at)}`}
                        </p>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}

