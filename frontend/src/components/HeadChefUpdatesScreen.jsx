import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import { applyOrderUpdate, getOrderUpdates } from '../services/api';
import { formatElapsedSince, formatOrderClock } from '../utils/time';

const UPDATES_POLL_MS = 2500;

const STATUS_META = {
  awaiting_confirm: { label: 'Chờ duyệt', badge: 'bg-stone-100 text-stone-700 border-stone-300' },
  pending: { label: 'Chờ chế biến', badge: 'bg-amber-100 text-amber-900 border-amber-300' },
  cooking: { label: 'Đang nấu', badge: 'bg-sky-100 text-sky-900 border-sky-300' },
  ready: { label: 'Sẵn sàng ra đồ', badge: 'bg-emerald-100 text-emerald-900 border-emerald-300' },
  completed: { label: 'Đã bưng ra bàn', badge: 'bg-teal-100 text-teal-900 border-teal-300' },
  cancelled: { label: 'Đã huỷ', badge: 'bg-rose-100 text-rose-900 border-rose-300' },
};

function computeUpdatesSignature(rows) {
  return rows
    .map((r) => {
      const diff = r.diff || {};
      const cancelSig = (diff.cancelled || [])
        .map((c) => `${c.order_item_id}:${c.current_status || ''}`)
        .join(',');
      const changeSig = (diff.note_changed || [])
        .map((n) => `${n.order_item_id}:${n.current_status || ''}:${n.new_note || ''}:${n.new_quantity || ''}`)
        .join(',');
      return `${r.id}:${r.status}:${r.created_at || ''}:${r.applied_at || ''}:${diff.added?.length || 0}[${cancelSig}][${changeSig}]`;
    })
    .join('|');
}

/**
 * Màn hình Bếp trưởng MH-B3: Xác nhận cập nhật order (PB-30 / Kịch bản 4.3).
 * Hiển thị diff 3 nhóm (Thêm mới / Yêu cầu huỷ / Đổi ghi chú-làm lại), cảnh báo trước món không
 * còn ở `pending` (R01), áp dụng nguyên tử và hiện bảng kết quả chi tiết kể cả món bị từ chối huỷ.
 */
export default function HeadChefUpdatesScreen({
  stations = [],
  onStatusMessage,
  onSelectPage,
  onAuthExpired,
}) {
  const [activeTab, setActiveTab] = useState('pending');
  const [pendingUpdates, setPendingUpdates] = useState([]);
  const [appliedUpdates, setAppliedUpdates] = useState([]);
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [selectedUpdate, setSelectedUpdate] = useState(null);
  const [applying, setApplying] = useState(false);
  const [lastApplySummary, setLastApplySummary] = useState(null);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const stationNameById = useMemo(() => {
    const map = new Map();
    for (const st of stations) {
      map.set(st.id, st.name);
    }
    return map;
  }, [stations]);

  const loadUpdates = useCallback(
    async ({ manual = false, includeApplied = false } = {}) => {
      if (manual) setRefreshing(true);
      try {
        const pendingRows = await getOrderUpdates({ status: 'pending' });
        if (Array.isArray(pendingRows)) {
          setPendingUpdates((prev) =>
            computeUpdatesSignature(prev) === computeUpdatesSignature(pendingRows)
              ? prev
              : pendingRows
          );
        }

        if (includeApplied) {
          const appliedRows = await getOrderUpdates({ status: 'applied' });
          if (Array.isArray(appliedRows)) {
            const newestFirst = [...appliedRows].reverse();
            setAppliedUpdates((prev) =>
              computeUpdatesSignature(prev) === computeUpdatesSignature(newestFirst)
                ? prev
                : newestFirst
            );
          }
        }
        setErrorMessage('');
      } catch (err) {
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (manual) {
          setErrorMessage(err?.message || 'Không thể tải danh sách yêu cầu cập nhật đơn.');
        }
      } finally {
        setLoadingInitial(false);
        setRefreshing(false);
      }
    },
    [onAuthExpired]
  );

  useEffect(() => {
    let cancelled = false;
    let timerId = null;

    async function pollLoop() {
      if (cancelled) return;
      await loadUpdates({ includeApplied: activeTab === 'applied' });
      if (!cancelled) {
        setNowTick(Date.now());
        timerId = window.setTimeout(pollLoop, UPDATES_POLL_MS);
      }
    }

    pollLoop();
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [loadUpdates, activeTab]);

  async function handleConfirmApply() {
    if (!selectedUpdate) return;
    setApplying(true);
    setErrorMessage('');

    try {
      const res = await applyOrderUpdate(selectedUpdate.id);
      const result = res?.result || res?.diff?.result || {};
      const addedCount = result.added_applied?.length || 0;
      const cancelledCount = result.cancelled_applied?.length || 0;
      const rejectedCount = result.cancel_rejected?.length || 0;
      const reworkCount = result.rework_applied?.length || 0;

      setLastApplySummary({
        orderCode: res?.order_code || selectedUpdate.order_code,
        tableNo: res?.table_no || selectedUpdate.table_no,
        alreadyApplied: Boolean(res?.already_applied),
        result,
      });

      setPendingUpdates((prev) => prev.filter((u) => u.id !== selectedUpdate.id));
      setSelectedUpdate(null);

      if (res?.already_applied) {
        onStatusMessage?.(
          `Yêu cầu cập nhật ${res.order_code} (${res.table_no}) đã được áp dụng trước đó (R02).`
        );
      } else {
        onStatusMessage?.(
          `Đã áp dụng cập nhật ${res.order_code} (${res.table_no}): +${addedCount} thêm, ${cancelledCount} huỷ, ${rejectedCount} từ chối huỷ, ${reworkCount} làm lại.`
        );
      }

      loadUpdates({ includeApplied: true });
    } catch (err) {
      setSelectedUpdate(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể áp dụng yêu cầu cập nhật này.');
      loadUpdates({ includeApplied: activeTab === 'applied' });
    } finally {
      setApplying(false);
    }
  }

  function formatStationLabel(stationId) {
    if (!stationId) return 'Chưa xác định';
    const name = stationNameById.get(stationId);
    return name ? `${stationId} (${name})` : stationId;
  }

  function countNonPendingCancels(updateReq) {
    return (updateReq?.diff?.cancelled || []).filter(
      (c) => c.current_status && c.current_status !== 'pending' && c.current_status !== 'cancelled'
    ).length;
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Xác Nhận Cập Nhật Order (MH-B3)
              </h2>
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-sky-100 text-sky-900 border border-sky-300 tabular-nums">
                {pendingUpdates.length} chờ áp dụng
              </span>
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Đối chiếu món thêm mới, yêu cầu huỷ và sửa ghi chú/làm lại trước khi áp dụng xuống các trạm bếp.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={refreshing}
              onClick={() => loadUpdates({ manual: true, includeApplied: true })}
              className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer disabled:opacity-50"
            >
              {refreshing ? 'Đang làm mới...' : 'Làm mới ngay'}
            </button>
            {onSelectPage && (
              <>
                <button
                  type="button"
                  onClick={() => onSelectPage('chef_pending')}
                  className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer"
                >
                  ← Đơn chờ duyệt
                </button>
                <button
                  type="button"
                  onClick={() => onSelectPage('chef_board')}
                  className="min-h-[44px] px-4 rounded-xl border border-amber-300 bg-amber-50 hover:bg-amber-100 text-xs sm:text-sm font-bold text-amber-900 cursor-pointer"
                >
                  Sơ đồ trạm →
                </button>
              </>
            )}
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('pending')}
            className={`min-h-[42px] px-4 rounded-xl text-sm font-bold transition cursor-pointer flex items-center gap-2 ${
              activeTab === 'pending'
                ? 'bg-sky-600 text-white shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            <span>Chờ áp dụng</span>
            <span
              className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                activeTab === 'pending' ? 'bg-white/25 text-white' : 'bg-white text-stone-800'
              }`}
            >
              {pendingUpdates.length}
            </span>
          </button>

          <button
            type="button"
            onClick={() => {
              setActiveTab('applied');
              loadUpdates({ includeApplied: true });
            }}
            className={`min-h-[42px] px-4 rounded-xl text-sm font-bold transition cursor-pointer flex items-center gap-2 ${
              activeTab === 'applied'
                ? 'bg-stone-900 text-amber-300 shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            <span>Lịch sử đã áp dụng</span>
            {appliedUpdates.length > 0 && (
              <span
                className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                  activeTab === 'applied' ? 'bg-white/20 text-amber-200' : 'bg-white text-stone-800'
                }`}
              >
                {appliedUpdates.length}
              </span>
            )}
          </button>
        </div>
      </div>

      {/* Bảng kết quả áp dụng gần nhất (hiển thị chi tiết cả món bị từ chối huỷ) */}
      {lastApplySummary && (
        <section
          aria-live="polite"
          className="rounded-2xl bg-white border-2 border-emerald-400 p-4 sm:p-5 shadow-xs space-y-3"
        >
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 className="text-sm sm:text-base font-extrabold text-stone-900">
                {lastApplySummary.alreadyApplied
                  ? `ℹ️ Yêu cầu ${lastApplySummary.orderCode} (${lastApplySummary.tableNo}) đã áp dụng trước đó (R02)`
                  : `✅ Kết quả áp dụng cập nhật — ${lastApplySummary.tableNo} (${lastApplySummary.orderCode})`}
              </h3>
              <p className="text-xs text-stone-600 mt-0.5">
                Snapshot đơn đã được cập nhật mới nhất; các trạm liên quan đã nhận thông báo.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setLastApplySummary(null)}
              className="text-xs font-bold px-3 py-1.5 rounded-lg bg-stone-100 hover:bg-stone-200 text-stone-700 cursor-pointer"
            >
              Đóng
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs sm:text-sm">
            {lastApplySummary.result?.added_applied?.length > 0 && (
              <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 space-y-1">
                <p className="font-bold text-emerald-900">
                  + Đã thêm mới ({lastApplySummary.result.added_applied.length})
                </p>
                {lastApplySummary.result.added_applied.map((it) => (
                  <p key={it.order_item_id} className="text-emerald-950">
                    • {it.dish_name} ×{it.quantity} → <strong>{it.station_id}</strong> (Chờ chế biến)
                  </p>
                ))}
              </div>
            )}

            {lastApplySummary.result?.cancelled_applied?.length > 0 && (
              <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 space-y-1">
                <p className="font-bold text-stone-800">
                  − Đã huỷ thành công ({lastApplySummary.result.cancelled_applied.length})
                </p>
                {lastApplySummary.result.cancelled_applied.map((it) => (
                  <p key={it.order_item_id} className="text-stone-700">
                    • {it.dish_name} ×{it.quantity} (đã gỡ khỏi {it.station_id})
                  </p>
                ))}
              </div>
            )}

            {lastApplySummary.result?.rework_applied?.length > 0 && (
              <div className="rounded-xl bg-sky-50 border border-sky-200 p-3 space-y-1">
                <p className="font-bold text-sky-900">
                  ↻ Đã mở lại làm lại / cập nhật ({lastApplySummary.result.rework_applied.length})
                </p>
                {lastApplySummary.result.rework_applied.map((it) => (
                  <p key={it.order_item_id} className="text-sky-950">
                    • {it.dish_name} ×{it.quantity} ({STATUS_META[it.previous_status]?.label || it.previous_status} → Chờ chế biến tại {it.station_id})
                  </p>
                ))}
              </div>
            )}

            {lastApplySummary.result?.cancel_rejected?.length > 0 && (
              <div className="rounded-xl bg-rose-50 border-2 border-rose-300 p-3 space-y-1 md:col-span-2">
                <p className="font-extrabold text-rose-900">
                  ⚠️ Từ chối huỷ ({lastApplySummary.result.cancel_rejected.length}) — đã báo lại Phục vụ &amp; Bếp trưởng (R01, R11)
                </p>
                {lastApplySummary.result.cancel_rejected.map((it) => (
                  <p key={it.order_item_id} className="text-rose-950 font-medium">
                    • {it.reason}
                  </p>
                ))}
              </div>
            )}
          </div>
        </section>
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
          Đang tải danh sách yêu cầu cập nhật đơn...
        </div>
      ) : activeTab === 'pending' ? (
        pendingUpdates.length === 0 ? (
          <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center space-y-2">
            <p className="text-base font-bold text-stone-800">
              Hiện chưa có yêu cầu cập nhật order nào đang chờ xử lý
            </p>
            <p className="text-sm text-stone-500">
              Khi Phục vụ thêm/huỷ/sửa món trên đơn đã xác nhận, yêu cầu sẽ tự động xuất hiện tại đây.
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch">
            {pendingUpdates.map((req) => {
              const diff = req.diff || { added: [], cancelled: [], note_changed: [] };
              const added = diff.added || [];
              const cancelled = diff.cancelled || [];
              const noteChanged = diff.note_changed || [];
              const riskyCancelCount = countNonPendingCancels(req);

              return (
                <article
                  key={req.id}
                  className="rounded-2xl border-2 border-sky-300 bg-white p-4 sm:p-5 shadow-xs flex flex-col justify-between gap-4"
                >
                  <div className="space-y-3.5">
                    <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-stone-200">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="px-3 py-1 rounded-xl bg-stone-900 text-amber-300 font-extrabold text-sm">
                            {req.table_no}
                          </span>
                          <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200">
                            {req.order_code}
                          </span>
                        </div>
                        <p className="text-xs text-stone-600">
                          Gửi bởi:{' '}
                          <span className="font-semibold text-stone-800">
                            {req.waiter_name || 'Nhân viên phục vụ'}
                          </span>
                        </p>
                      </div>

                      <div className="text-right space-y-1">
                        <span className="inline-block text-xs font-bold px-2.5 py-1 rounded-lg bg-sky-100 text-sky-900 border border-sky-300">
                          +{added.length} thêm • {cancelled.length} huỷ • {noteChanged.length} sửa
                        </span>
                        <p className="text-xs font-medium text-stone-600 tabular-nums">
                          ⏱ {formatOrderClock(req.created_at)} •{' '}
                          {formatElapsedSince(req.created_at, nowTick)}
                        </p>
                      </div>
                    </div>

                    {/* Nhóm 1: Món thêm mới */}
                    {added.length > 0 && (
                      <section className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 space-y-2">
                        <h3 className="text-xs font-extrabold uppercase tracking-wide text-emerald-900">
                          + Món thêm mới ({added.length})
                        </h3>
                        <ul className="space-y-1.5">
                          {added.map((it, idx) => (
                            <li
                              key={`${req.id}-add-${it.menu_item_id}-${idx}`}
                              className="bg-white rounded-lg border border-emerald-200 px-3 py-2 text-sm space-y-1"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-bold text-stone-900">
                                  {it.dish_name || `Món #${it.menu_item_id}`}
                                </span>
                                <span className="font-extrabold text-emerald-800 tabular-nums">
                                  ×{it.quantity}
                                </span>
                              </div>
                              <p className="text-xs text-emerald-800 font-medium">
                                → {formatStationLabel(it.default_station_id)}
                              </p>
                              {it.note && (
                                <p className="text-xs text-amber-950 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                                  Ghi chú: {it.note}
                                </p>
                              )}
                            </li>
                          ))}
                        </ul>
                      </section>
                    )}

                    {/* Nhóm 2: Yêu cầu huỷ */}
                    {cancelled.length > 0 && (
                      <section className="rounded-xl bg-rose-50 border border-rose-200 p-3 space-y-2">
                        <h3 className="text-xs font-extrabold uppercase tracking-wide text-rose-900">
                          − Yêu cầu huỷ ({cancelled.length})
                        </h3>
                        <ul className="space-y-1.5">
                          {cancelled.map((it) => {
                            const liveStatus = it.current_status || it.status_at_snapshot;
                            const meta = STATUS_META[liveStatus] || STATUS_META.pending;
                            const willReject =
                              liveStatus && liveStatus !== 'pending' && liveStatus !== 'cancelled';

                            return (
                              <li
                                key={`${req.id}-cancel-${it.order_item_id}`}
                                className="bg-white rounded-lg border border-rose-200 px-3 py-2 text-sm space-y-1"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="font-bold text-stone-900">
                                    {it.dish_name} ×{it.quantity}
                                  </span>
                                  <span
                                    className={`text-[11px] font-bold px-2 py-0.5 rounded border ${meta.badge}`}
                                  >
                                    Hiện tại: {meta.label}
                                  </span>
                                </div>
                                {willReject && (
                                  <p className="text-xs font-bold text-rose-700">
                                    ⚠️ Đang &apos;{meta.label}&apos; — sẽ bị từ chối huỷ và báo Phục vụ (R01).
                                  </p>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      </section>
                    )}

                    {/* Nhóm 3: Sửa ghi chú / Số lượng / Làm lại */}
                    {noteChanged.length > 0 && (
                      <section className="rounded-xl bg-sky-50 border border-sky-200 p-3 space-y-2">
                        <h3 className="text-xs font-extrabold uppercase tracking-wide text-sky-900">
                          ↻ Đổi ghi chú / Số lượng / Làm lại ({noteChanged.length})
                        </h3>
                        <ul className="space-y-1.5">
                          {noteChanged.map((it) => {
                            const liveStatus = it.current_status || it.status_at_snapshot;
                            const meta = STATUS_META[liveStatus] || STATUS_META.pending;
                            return (
                              <li
                                key={`${req.id}-chg-${it.order_item_id}`}
                                className="bg-white rounded-lg border border-sky-200 px-3 py-2 text-sm space-y-1"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="font-bold text-stone-900">{it.dish_name}</span>
                                  <span
                                    className={`text-[11px] font-bold px-2 py-0.5 rounded border ${meta.badge}`}
                                  >
                                    Hiện tại: {meta.label}
                                  </span>
                                </div>
                                {it.quantity_changed && (
                                  <p className="text-xs text-stone-700 tabular-nums">
                                    Số lượng: <strong>{it.old_quantity}</strong> →{' '}
                                    <strong className="text-sky-800">{it.new_quantity}</strong>
                                  </p>
                                )}
                                {it.note_changed && (
                                  <p className="text-xs text-stone-700">
                                    Ghi chú:{' '}
                                    <span className="line-through text-stone-500">
                                      {it.old_note || '(trống)'}
                                    </span>{' '}
                                    →{' '}
                                    <strong className="text-sky-900">
                                      {it.new_note || '(xoá trắng)'}
                                    </strong>
                                  </p>
                                )}
                                {it.rework && (
                                  <p className="text-xs font-bold text-sky-800">
                                    Yêu cầu làm lại từ Phục vụ.
                                  </p>
                                )}
                                <p className="text-[11px] text-sky-800">
                                  Áp dụng sẽ đưa món về &apos;Chờ chế biến&apos; và đặt lại mốc giờ tại{' '}
                                  {it.current_station_id || it.station_id} (R04).
                                </p>
                              </li>
                            );
                          })}
                        </ul>
                      </section>
                    )}
                  </div>

                  <div className="pt-2 border-t border-stone-200 space-y-2">
                    {riskyCancelCount > 0 && (
                      <p className="text-xs font-semibold text-rose-700">
                        Lưu ý: Có {riskyCancelCount} món đang chế biến/xong sẽ bị từ chối huỷ tự động theo R01.
                      </p>
                    )}
                    <button
                      type="button"
                      disabled={applying}
                      onClick={() => setSelectedUpdate(req)}
                      className="min-h-[48px] w-full rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs transition cursor-pointer disabled:opacity-50"
                    >
                      Xác nhận áp dụng xuống bếp
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )
      ) : appliedUpdates.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center text-sm text-stone-500">
          Chưa có lịch sử yêu cầu cập nhật nào đã được áp dụng.
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {appliedUpdates.map((req) => {
            const result = req.diff?.result || {};
            return (
              <article
                key={req.id}
                className="rounded-2xl border border-stone-200 bg-white p-4 sm:p-5 shadow-2xs space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-stone-200">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-2.5 py-1 rounded-lg bg-stone-900 text-amber-300 font-extrabold text-xs">
                      {req.table_no}
                    </span>
                    <span className="text-xs font-mono font-bold text-stone-700">
                      {req.order_code}
                    </span>
                  </div>
                  <span className="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-emerald-50 text-emerald-800 border border-emerald-200">
                    Đã áp dụng lúc {formatOrderClock(req.applied_at)}
                  </span>
                </div>

                <div className="flex flex-wrap gap-2 text-xs font-bold">
                  <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-800 border border-emerald-200 tabular-nums">
                    +{result.added_applied?.length || 0} thêm
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200 tabular-nums">
                    −{result.cancelled_applied?.length || 0} đã huỷ
                  </span>
                  {(result.cancel_rejected?.length || 0) > 0 && (
                    <span className="px-2.5 py-1 rounded-lg bg-rose-50 text-rose-800 border border-rose-200 tabular-nums">
                      {result.cancel_rejected.length} từ chối huỷ
                    </span>
                  )}
                  <span className="px-2.5 py-1 rounded-lg bg-sky-50 text-sky-800 border border-sky-200 tabular-nums">
                    ↻{result.rework_applied?.length || 0} làm lại
                  </span>
                </div>

                {(result.cancel_rejected?.length || 0) > 0 && (
                  <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-900 space-y-1">
                    {result.cancel_rejected.map((rej) => (
                      <p key={rej.order_item_id}>• {rej.reason}</p>
                    ))}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      <ConfirmModal
        open={Boolean(selectedUpdate)}
        title={`Áp dụng cập nhật — ${selectedUpdate?.table_no || ''}`}
        message={
          selectedUpdate
            ? `Xác nhận áp dụng yêu cầu cập nhật cho đơn ${selectedUpdate.order_code}: +${
                selectedUpdate.diff?.added?.length || 0
              } thêm, ${selectedUpdate.diff?.cancelled?.length || 0} huỷ, ${
                selectedUpdate.diff?.note_changed?.length || 0
              } sửa/làm lại?`
            : ''
        }
        confirmText="Xác nhận áp dụng"
        cancelText="Xem lại"
        variant="primary"
        loading={applying}
        onCancel={() => !applying && setSelectedUpdate(null)}
        onConfirm={handleConfirmApply}
      >
        {selectedUpdate && countNonPendingCancels(selectedUpdate) > 0 && (
          <div className="rounded-xl bg-rose-50 border border-rose-300 px-3 py-2 text-xs text-rose-900 font-semibold">
            ⚠️ Có {countNonPendingCancels(selectedUpdate)} món yêu cầu huỷ đang ở trạng thái không thể huỷ — hệ thống sẽ giữ nguyên trạng thái và tự động báo lại cho cả Bếp trưởng và Phục vụ (R01, R11).
          </div>
        )}
      </ConfirmModal>
    </div>
  );
}

