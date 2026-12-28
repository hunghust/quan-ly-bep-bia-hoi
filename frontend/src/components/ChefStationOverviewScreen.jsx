import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import { getStationsBoard, getStoredToken, reassignOrderItems } from '../services/api';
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

function buildBoardSignature(stationMap) {
  return Object.entries(stationMap)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([stId, list]) =>
      `${stId}:${(list || [])
        .map((i) => `${i.id}-${i.status}-${i.station_id}-${i.started_at || ''}-${i.overdue_alerted}`)
        .join(',')}`
    )
    .join('|');
}

function groupStationItemsByTable(stationItems) {
  const groups = [];
  const indexByTable = new Map();

  for (const item of stationItems) {
    const tableKey = item.table_no || 'Chưa rõ bàn';
    if (!indexByTable.has(tableKey)) {
      indexByTable.set(tableKey, groups.length);
      groups.push({ tableNo: tableKey, items: [] });
    }
    groups[indexByTable.get(tableKey)].items.push(item);
  }
  return groups;
}

/**
 * Màn hình Bếp trưởng: Sơ đồ món theo trạm (MH-B2 — PB-16, PB-23, PB-25).
 * - Mỗi trạm một cột, thẻ món nhóm theo từng bàn (PB-23).
 * - Đồng bộ màu trạng thái (`pending`, `cooking` xanh dương + đếm ngược, `ready` xanh lá).
 * - Chọn món và trạm đích tạm trên sơ đồ, chỉ áp dụng khi bấm `Xác nhận điều chỉnh` (PB-25).
 */
export default function ChefStationOverviewScreen({
  stations = [],
  onStatusMessage,
  onAuthExpired,
}) {
  const [itemsByStation, setItemsByStation] = useState({});
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [nowTick, setNowTick] = useState(() => Date.now());

  // Hàng đợi điều chuyển tạm trên giao diện: { [itemId]: targetStationId }
  const [pendingMoves, setPendingMoves] = useState({});
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submittingMoves, setSubmittingMoves] = useState(false);
  const [rejectedReport, setRejectedReport] = useState([]);

  const stationNameById = useMemo(() => {
    const map = new Map();
    for (const st of stations) {
      map.set(st.id, st.name);
    }
    return map;
  }, [stations]);

  const itemLookup = useMemo(() => {
    const map = new Map();
    for (const stItems of Object.values(itemsByStation)) {
      for (const item of stItems || []) {
        map.set(item.id, item);
      }
    }
    return map;
  }, [itemsByStation]);

  const overdueItemsAll = useMemo(() => {
    const list = [];
    for (const stItems of Object.values(itemsByStation)) {
      for (const item of stItems || []) {
        if (item.status !== 'cooking') continue;
        const countdown = getCookingCountdownInfo(item.started_at, nowTick);
        if (Boolean(item.overdue_alerted) || countdown.isOverdue) {
          list.push(item);
        }
      }
    }
    return list;
  }, [itemsByStation, nowTick]);

  const loadAllStations = useCallback(
    async ({ manual = false, isCancelled = () => false } = {}) => {
      if (!stations.length || !getStoredToken()) return;
      if (manual) setRefreshing(true);
      try {
        const nextMap = await getStationsBoard();
        if (isCancelled() || !getStoredToken() || !nextMap || typeof nextMap !== 'object') return;
        setItemsByStation((prev) =>
          buildBoardSignature(prev) === buildBoardSignature(nextMap) ? prev : nextMap
        );
        setErrorMessage('');
      } catch (err) {
        if (isCancelled()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (manual) {
          setErrorMessage(err?.message || 'Không thể tải sơ đồ các trạm bếp.');
        }
      } finally {
        if (!isCancelled()) {
          setRefreshing(false);
        }
      }
    },
    [stations.length, onAuthExpired]
  );

  // Polling tuần tự 2.5s (R11) bằng 1 request gộp toàn bộ trạm
  useEffect(() => {
    let cancelled = false;
    let timerId = null;

    async function poll() {
      if (cancelled || !getStoredToken()) return;
      await loadAllStations({ isCancelled: () => cancelled });
      if (!cancelled && getStoredToken()) {
        timerId = window.setTimeout(poll, BOARD_POLL_MS);
      }
    }

    poll();
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [loadAllStations]);

  useEffect(() => {
    const tickId = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(tickId);
  }, []);

  const plannedMoves = useMemo(() => {
    return Object.entries(pendingMoves)
      .map(([rawId, targetStationId]) => {
        const itemId = Number(rawId);
        const item = itemLookup.get(itemId);
        if (!item || !targetStationId || targetStationId === item.station_id) {
          return null;
        }
        return {
          item_id: itemId,
          table_no: item.table_no,
          dish_name: item.dish_name,
          quantity: item.quantity,
          current_status: item.status,
          from_station_id: item.station_id,
          station_id: targetStationId,
        };
      })
      .filter(Boolean);
  }, [pendingMoves, itemLookup]);

  function handleSelectTargetStation(item, targetStationId) {
    setRejectedReport([]);
    setErrorMessage('');
    setPendingMoves((prev) => {
      const next = { ...prev };
      if (!targetStationId || targetStationId === item.station_id) {
        delete next[item.id];
      } else {
        next[item.id] = targetStationId;
      }
      return next;
    });
  }

  function handleClearDraftMove(itemId) {
    setPendingMoves((prev) => {
      const next = { ...prev };
      delete next[itemId];
      return next;
    });
  }

  async function handleConfirmReassign() {
    if (plannedMoves.length === 0) return;
    setSubmittingMoves(true);
    setErrorMessage('');

    try {
      const payload = plannedMoves.map((m) => ({
        item_id: m.item_id,
        station_id: m.station_id,
      }));
      const result = await reassignOrderItems(payload);
      const reassigned = result?.reassigned || [];
      const rejected = result?.rejected || [];

      setPendingMoves({});
      setConfirmOpen(false);
      setRejectedReport(rejected);
      await loadAllStations();

      if (reassigned.length > 0 && rejected.length === 0) {
        onStatusMessage?.(
          `Đã điều chuyển thành công ${reassigned.length} món sang trạm mới.`
        );
      } else if (reassigned.length > 0 && rejected.length > 0) {
        onStatusMessage?.(
          `Đã điều chuyển ${reassigned.length} món; có ${rejected.length} món bị từ chối (xem chi tiết lý do bên dưới).`
        );
      } else if (rejected.length > 0) {
        setErrorMessage(
          `Không thể điều chuyển ${rejected.length} món đã chọn (chỉ món 'Chờ làm' mới được chuyển trạm).`
        );
      }
    } catch (err) {
      setConfirmOpen(false);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể thực hiện điều chuyển món giữa các trạm.');
    } finally {
      setSubmittingMoves(false);
    }
  }

  return (
    <div className="space-y-5">
      {/* Đầu trang */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
            Sơ Đồ Theo Dõi & Điều Phối Trạm Bếp (MH-B2)
          </h2>
          <p className="text-sm text-stone-600 mt-0.5">
            Các món được nhóm theo từng bàn trên mỗi trạm. Chọn trạm đích cho món đang chờ và bấm{' '}
            <strong>Xác nhận điều chỉnh</strong> để cân bằng tải.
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

      {/* Thanh kế hoạch điều chuyển tạm trước khi bấm Xác nhận điều chỉnh (PB-25) */}
      {plannedMoves.length > 0 && (
        <div className="rounded-2xl bg-indigo-50 border-2 border-indigo-300 p-4 shadow-xs flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div className="space-y-2 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-indigo-600 text-white tabular-nums">
                {plannedMoves.length} món chờ điều chỉnh
              </span>
              <span className="text-xs sm:text-sm font-semibold text-indigo-950">
                Thay đổi chưa có hiệu lực cho tới khi bạn bấm &quot;Xác nhận điều chỉnh&quot;.
              </span>
            </div>

            <div className="flex flex-wrap gap-2">
              {plannedMoves.map((move) => (
                <span
                  key={move.item_id}
                  className="inline-flex items-center gap-1.5 text-xs font-bold px-2.5 py-1 rounded-lg bg-white border border-indigo-200 text-stone-800"
                >
                  <span>
                    {move.table_no} • {move.dish_name}: {move.from_station_id} → {move.station_id}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleClearDraftMove(move.item_id)}
                    aria-label={`Bỏ chọn chuyển ${move.dish_name}`}
                    className="text-rose-600 hover:text-rose-800 font-extrabold px-1 cursor-pointer"
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              disabled={submittingMoves}
              onClick={() => setPendingMoves({})}
              className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer"
            >
              Huỷ chọn
            </button>
            <button
              type="button"
              disabled={submittingMoves}
              onClick={() => setConfirmOpen(true)}
              className="min-h-[44px] px-5 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-xs sm:text-sm shadow-xs cursor-pointer"
            >
              Xác nhận điều chỉnh ({plannedMoves.length})
            </button>
          </div>
        </div>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-semibold"
        >
          {errorMessage}
        </div>
      )}

      {/* Bảng báo chi tiết các món bị từ chối khi điều chuyển (PB-25 / R01) */}
      {rejectedReport.length > 0 && (
        <div
          role="alert"
          className="rounded-2xl bg-rose-50 border-2 border-rose-300 p-4 space-y-2.5 shadow-2xs"
        >
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-extrabold text-rose-900">
              Các món không thể điều chuyển ({rejectedReport.length}):
            </h3>
            <button
              type="button"
              onClick={() => setRejectedReport([])}
              className="text-xs font-bold px-2.5 py-1 rounded-lg bg-rose-100 hover:bg-rose-200 text-rose-900 cursor-pointer"
            >
              Đóng cảnh báo
            </button>
          </div>
          <ul className="space-y-1.5 text-xs sm:text-sm text-rose-950">
            {rejectedReport.map((entry, idx) => (
              <li
                key={`${entry.item_id}-${idx}`}
                className="rounded-lg bg-white border border-rose-200 px-3 py-2 flex flex-col sm:flex-row sm:items-center justify-between gap-1"
              >
                <span className="font-bold">
                  {entry.table_no ? `${entry.table_no} — ` : ''}
                  {entry.dish_name || `Món #${entry.item_id}`}
                </span>
                <span className="text-rose-800">{entry.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Cảnh báo tổng hợp món đang nấu quá 10 phút trên toàn bếp (PB-35 / R07) */}
      {overdueItemsAll.length > 0 && (
        <div
          role="alert"
          className="rounded-2xl bg-rose-50 border-2 border-rose-500 p-4 text-sm text-rose-950 shadow-xs space-y-1.5"
        >
          <p className="font-extrabold text-rose-900">
            ⚠ Cảnh báo quá giờ: Có {overdueItemsAll.length} món đang nấu vượt quá 10 phút!
          </p>
          <div className="flex flex-wrap gap-2">
            {overdueItemsAll.map((it) => (
              <span
                key={it.id}
                className="text-xs font-bold px-2.5 py-1 rounded-lg bg-white border border-rose-300 text-rose-900"
              >
                {it.station_id} • {it.table_no} — {it.dish_name} (×{it.quantity})
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Lưới 4 cột theo trạm, nhóm theo bàn bên trong từng cột (PB-23) */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4 items-start">
        {stations.map((st) => {
          const stationItems = itemsByStation[st.id] || [];
          const pendingCount = stationItems.filter((i) => i.status === 'pending').length;
          const cookingCount = stationItems.filter((i) => i.status === 'cooking').length;
          const readyCount = stationItems.filter((i) => i.status === 'ready').length;
          const overdueCount = stationItems.filter((i) => {
            if (i.status !== 'cooking') return false;
            return Boolean(i.overdue_alerted) || getCookingCountdownInfo(i.started_at, nowTick).isOverdue;
          }).length;
          const tableGroups = groupStationItemsByTable(stationItems);
          const otherStations = stations.filter((other) => other.id !== st.id);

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
                  {overdueCount > 0 && (
                    <span className="px-2 py-0.5 rounded-md bg-rose-600 text-white border border-rose-700 animate-pulse">
                      Quá giờ: {overdueCount}
                    </span>
                  )}
                </div>
              </div>

              {tableGroups.length === 0 ? (
                <p className="py-5 text-center text-xs text-stone-500 bg-stone-50 rounded-xl border border-dashed border-stone-200">
                  Trạm đang trống — sẵn sàng nhận món
                </p>
              ) : (
                <div className="space-y-3">
                  {tableGroups.map((group) => (
                    <div
                      key={`${st.id}-${group.tableNo}`}
                      className="rounded-xl border border-stone-200 bg-stone-50/70 p-2.5 space-y-2"
                    >
                      {/* Tiêu đề nhóm theo bàn */}
                      <div className="flex items-center justify-between gap-2 px-1">
                        <span className="px-2.5 py-0.5 rounded-lg bg-stone-900 text-amber-300 text-xs font-extrabold">
                          {group.tableNo}
                        </span>
                        <span className="text-[11px] font-bold text-stone-600 tabular-nums">
                          {group.items.length} món tại trạm
                        </span>
                      </div>

                      <ul className="space-y-2">
                        {group.items.map((item) => {
                          const meta = STATUS_PILL_STYLES[item.status] || STATUS_PILL_STYLES.pending;
                          const isCooking = item.status === 'cooking';
                          const isPending = item.status === 'pending';
                          const countdown = isCooking
                            ? getCookingCountdownInfo(item.started_at, nowTick)
                            : null;
                          const isOverdue =
                            isCooking && (Boolean(item.overdue_alerted) || countdown?.isOverdue);
                          const queuedTarget = pendingMoves[item.id] || '';
                          const isQueuedToMove = Boolean(queuedTarget && queuedTarget !== item.station_id);

                          return (
                            <li
                              key={item.id}
                              className={`rounded-xl border p-2.5 space-y-1.5 transition ${
                                isQueuedToMove
                                  ? 'border-indigo-500 bg-indigo-50/60 ring-1 ring-indigo-300'
                                  : isOverdue
                                    ? 'border-rose-600 bg-rose-50/70 ring-2 ring-rose-400/50'
                                    : meta.cardClass
                              }`}
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-[11px] font-mono font-bold text-stone-500">
                                  {item.order_code || `ORD-${String(item.order_id).padStart(3, '0')}`}
                                </span>
                                <span
                                  className={`text-[11px] font-bold px-2 py-0.5 rounded-md border ${
                                    isOverdue
                                      ? 'bg-rose-600 text-white border-rose-700 animate-pulse'
                                      : meta.badgeClass
                                  }`}
                                >
                                  {isOverdue ? '⚠ Quá giờ' : meta.label}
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
                                <p className="text-xs text-amber-950 bg-white/90 border border-amber-200 rounded-md px-2 py-1">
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

                              {/* Bộ chọn trạm đích điều chuyển (chỉ mở cho món pending theo R01) */}
                              {otherStations.length > 0 && (
                                <div className="pt-1.5 border-t border-stone-200/70">
                                  {isPending ? (
                                    <select
                                      id={`reassign-select-${item.id}`}
                                      name={`reassign-${item.id}`}
                                      aria-label={`Chọn trạm đích cho ${item.dish_name} (${group.tableNo})`}
                                      value={queuedTarget}
                                      onChange={(e) => handleSelectTargetStation(item, e.target.value)}
                                      className={`w-full min-h-[38px] px-2.5 py-1 rounded-lg border text-xs font-semibold cursor-pointer focus:outline-none focus:ring-2 focus:ring-amber-400 ${
                                        isQueuedToMove
                                          ? 'border-indigo-400 bg-white text-indigo-900'
                                          : 'border-stone-300 bg-white text-stone-700'
                                      }`}
                                    >
                                      <option value="">Giữ tại {st.id}</option>
                                      {otherStations.map((target) => (
                                        <option key={target.id} value={target.id}>
                                          Chuyển → {target.id} ({target.name})
                                        </option>
                                      ))}
                                    </select>
                                  ) : (
                                    <p className="text-[11px] text-stone-500 italic">
                                      {isQueuedToMove
                                        ? `Đang chờ chuyển → ${queuedTarget} (món đã đổi trạng thái)`
                                        : 'Không thể chuyển trạm vì đã nhận/hoàn thành'}
                                    </p>
                                  )}
                                </div>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  ))}
                </div>
              )}
            </section>
          );
        })}
      </div>

      {/* Modal xác nhận trước khi áp dụng điều chuyển (PB-25) */}
      <ConfirmModal
        open={confirmOpen}
        title="Xác nhận điều chỉnh trạm chế biến"
        message={`Áp dụng chuyển ${plannedMoves.length} món sau sang trạm mới?`}
        confirmText="Xác nhận điều chỉnh"
        cancelText="Quay lại"
        variant="primary"
        loading={submittingMoves}
        onCancel={() => !submittingMoves && setConfirmOpen(false)}
        onConfirm={handleConfirmReassign}
      >
        <div className="rounded-xl bg-stone-50 border border-stone-200 divide-y divide-stone-200 max-h-60 overflow-y-auto">
          {plannedMoves.map((move) => (
            <div key={move.item_id} className="px-3.5 py-2.5 text-xs sm:text-sm space-y-0.5">
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-bold text-stone-900">
                  {move.table_no} — {move.dish_name}
                </span>
                <span className="font-extrabold text-amber-800 shrink-0 tabular-nums">
                  ×{move.quantity}
                </span>
              </div>
              <p className="text-xs font-semibold text-indigo-800">
                {move.from_station_id} → {move.station_id} (
                {stationNameById.get(move.station_id) || move.station_id})
              </p>
            </div>
          ))}
        </div>
      </ConfirmModal>
    </div>
  );
}
