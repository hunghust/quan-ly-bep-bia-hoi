import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import { confirmOrder, getPendingOrders } from '../services/api';
import { formatElapsedSince, formatOrderClock } from '../utils/time';

const ORDERS_POLL_MS = 2500;

/**
 * Màn hình Bếp trưởng: Order tổng chờ xác nhận (PB-12 / MH-B1 - UC03 3.1, UC04 4.1).
 * Tự động cập nhật danh sách order `awaiting_confirm` mỗi 2.5s (R11)
 * và gọi `PUT /api/orders/{id}/confirm` để tách món theo trạm mặc định (PB-13 / R02).
 */
export default function HeadChefPendingScreen({
  menuItems = [],
  stations = [],
  onStatusMessage,
  onSelectPage,
  onAuthExpired,
}) {
  const [orders, setOrders] = useState([]);
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [selectedOrder, setSelectedOrder] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const menuById = useMemo(() => {
    const map = new Map();
    for (const item of menuItems) {
      map.set(item.id, item);
    }
    return map;
  }, [menuItems]);

  const stationNameById = useMemo(() => {
    const map = new Map();
    for (const st of stations) {
      map.set(st.id, st.name);
    }
    return map;
  }, [stations]);

  const loadPendingOrders = useCallback(async ({ manual = false } = {}) => {
    if (manual) setRefreshing(true);
    try {
      const data = await getPendingOrders();
      if (Array.isArray(data)) {
        setOrders(data);
      }
      setErrorMessage('');
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      if (manual) {
        setErrorMessage(err?.message || 'Không thể tải danh sách order chờ xác nhận.');
      }
    } finally {
      setLoadingInitial(false);
      setRefreshing(false);
    }
  }, [onAuthExpired]);

  useEffect(() => {
    let active = true;
    async function poll() {
      if (!active) return;
      await loadPendingOrders();
      if (active) setNowTick(Date.now());
    }

    poll();
    const timerId = window.setInterval(poll, ORDERS_POLL_MS);
    return () => {
      active = false;
      window.clearInterval(timerId);
    };
  }, [loadPendingOrders]);

  function describeOrderStations(order) {
    if (!order?.items?.length) return [];
    const seen = new Set();
    const labels = [];
    for (const item of order.items) {
      const menu = menuById.get(item.menu_item_id);
      const stId = item.station_id || menu?.default_station_id;
      if (!stId || seen.has(stId)) continue;
      seen.add(stId);
      const stName = item.station_name || stationNameById.get(stId) || stId;
      labels.push(`${stId} (${stName})`);
    }
    return labels;
  }

  async function handleConfirmDispatch() {
    if (!selectedOrder) return;
    setConfirming(true);
    setErrorMessage('');

    try {
      const result = await confirmOrder(selectedOrder.id);
      const orderCode = result?.order_code || selectedOrder.order_code || `#${selectedOrder.id}`;
      const tableNo = result?.table_no || selectedOrder.table_no;
      const dispatchedCount = result?.items?.length || selectedOrder.items?.length || 0;

      const stationSet = Array.from(
        new Set((result?.items || []).map((i) => i.station_id).filter(Boolean))
      );
      const stationSummary = stationSet.length > 0 ? stationSet.join(', ') : 'các trạm bếp';

      setOrders((prev) => prev.filter((o) => o.id !== selectedOrder.id));
      setSelectedOrder(null);

      if (result?.already_confirmed) {
        onStatusMessage?.(
          `Đơn ${orderCode} (${tableNo}) đã được xác nhận tách trạm trước đó — không tạo món trùng.`
        );
      } else {
        onStatusMessage?.(
          `Đã xác nhận đơn ${orderCode} (${tableNo}) và tách ${dispatchedCount} món xuống: ${stationSummary}.`
        );
      }

      loadPendingOrders();
    } catch (err) {
      setSelectedOrder(null);
      setErrorMessage(err?.message || 'Không thể xác nhận tách trạm cho đơn hàng này.');
    } finally {
      setConfirming(false);
    }
  }

  return (
    <div className="space-y-5">
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Đơn Gọi Món Chờ Duyệt (MH-B1)
            </h2>
            <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-amber-100 text-amber-900 border border-amber-300 tabular-nums">
              {orders.length} đơn đang chờ
            </span>
          </div>
          <p className="text-sm text-stone-600 mt-0.5">
            Kiểm tra món, số lượng, ghi chú từ nhân viên phục vụ và bấm xác nhận để tách món xuống đúng trạm chế biến.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={refreshing}
            onClick={() => loadPendingOrders({ manual: true })}
            className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer disabled:opacity-50"
          >
            {refreshing ? 'Đang làm mới...' : 'Làm mới ngay'}
          </button>
          {onSelectPage && (
            <>
              <button
                type="button"
                onClick={() => onSelectPage('chef_updates')}
                className="min-h-[44px] px-4 rounded-xl border border-sky-300 bg-sky-50 hover:bg-sky-100 text-xs sm:text-sm font-bold text-sky-900 cursor-pointer"
              >
                Yêu cầu cập nhật →
              </button>
              <button
                type="button"
                onClick={() => onSelectPage('chef_board')}
                className="min-h-[44px] px-4 rounded-xl border border-amber-300 bg-amber-50 hover:bg-amber-100 text-xs sm:text-sm font-bold text-amber-900 cursor-pointer"
              >
                Xem sơ đồ trạm →
              </button>
            </>
          )}
        </div>
      </div>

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
          Đang tải danh sách đơn chờ xác nhận...
        </div>
      ) : orders.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center space-y-2">
          <p className="text-base font-bold text-stone-800">
            Hiện chưa có đơn gọi món nào đang chờ duyệt
          </p>
          <p className="text-sm text-stone-500">
            Màn hình tự động cập nhật liên tục trong vòng 5 giây khi Waiter gửi order mới.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 items-stretch">
          {orders.map((order) => {
            const totalPortions = (order.items || []).reduce(
              (sum, it) => sum + Number(it.quantity || 0),
              0
            );
            return (
              <article
                key={order.id}
                className="rounded-2xl border-2 border-amber-300 bg-white p-4 sm:p-5 shadow-xs flex flex-col justify-between gap-4"
              >
                <div className="space-y-3">
                  {/* Đầu thẻ đơn: Bàn, Mã đơn, Giờ gửi */}
                  <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-stone-200">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="px-3 py-1 rounded-xl bg-stone-900 text-amber-300 font-extrabold text-sm sm:text-base">
                          {order.table_no}
                        </span>
                        <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200">
                          {order.order_code || `ORD-${String(order.id).padStart(3, '0')}`}
                        </span>
                      </div>
                      <p className="text-xs text-stone-600">
                        Phục vụ:{' '}
                        <span className="font-semibold text-stone-800">
                          {order.waiter_name || 'Nhân viên phục vụ'}
                        </span>
                      </p>
                    </div>

                    <div className="text-right space-y-1">
                      <span className="inline-block text-xs font-bold px-2.5 py-1 rounded-lg bg-amber-100 text-amber-900 border border-amber-300">
                        Chờ xác nhận
                      </span>
                      <p className="text-xs font-medium text-stone-600 tabular-nums">
                        ⏱ {formatOrderClock(order.created_at)} • {formatElapsedSince(order.created_at, nowTick)}
                      </p>
                    </div>
                  </div>

                  {/* Danh sách món trong đơn */}
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wide text-stone-500">
                      <span>Chi tiết các món ({order.items?.length || 0} dòng)</span>
                      <span className="tabular-nums">Tổng {totalPortions} suất</span>
                    </div>

                    <ul className="space-y-2">
                      {(order.items || []).map((item) => {
                        const menu = menuById.get(item.menu_item_id);
                        const targetStationId = item.station_id || menu?.default_station_id;
                        const targetStationName =
                          item.station_name ||
                          (targetStationId ? stationNameById.get(targetStationId) : '') ||
                          '';

                        return (
                          <li
                            key={item.id}
                            className="rounded-xl bg-stone-50 border border-stone-200 px-3 py-2.5 space-y-1"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <span className="text-sm font-bold text-stone-900 leading-snug">
                                {item.dish_name}
                              </span>
                              <span className="shrink-0 text-sm font-extrabold text-amber-800 bg-amber-100 border border-amber-200 px-2.5 py-0.5 rounded-lg tabular-nums">
                                ×{item.quantity}
                              </span>
                            </div>

                            <div className="flex flex-wrap items-center gap-2 text-xs">
                              {targetStationId && (
                                <span className="font-semibold text-indigo-800 bg-indigo-50 border border-indigo-200 px-2 py-0.5 rounded-md">
                                  → {targetStationId}
                                  {targetStationName ? ` (${targetStationName})` : ''}
                                </span>
                              )}
                            </div>

                            {item.note && (
                              <p className="text-xs text-amber-950 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5 mt-1">
                                <span className="font-bold">Ghi chú:</span> {item.note}
                              </p>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                </div>

                <div className="pt-2 border-t border-stone-200">
                  <button
                    type="button"
                    disabled={confirming}
                    onClick={() => setSelectedOrder(order)}
                    className="min-h-[48px] w-full rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs transition cursor-pointer disabled:opacity-50"
                  >
                    Xác nhận tách trạm
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <ConfirmModal
        open={Boolean(selectedOrder)}
        title={`Xác nhận tách trạm — ${selectedOrder?.table_no || ''}`}
        message={
          selectedOrder
            ? `Xác nhận đơn ${
                selectedOrder.order_code || `#${selectedOrder.id}`
              } (${selectedOrder.items?.length || 0} dòng món) và đẩy ngay về các trạm chế biến?`
            : ''
        }
        confirmText="Xác nhận tách trạm"
        cancelText="Xem lại"
        variant="primary"
        loading={confirming}
        onCancel={() => !confirming && setSelectedOrder(null)}
        onConfirm={handleConfirmDispatch}
      >
        {selectedOrder && (
          <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 text-xs sm:text-sm space-y-1.5">
            <p className="font-bold text-stone-800">Các trạm sẽ nhận món:</p>
            <div className="flex flex-wrap gap-1.5">
              {describeOrderStations(selectedOrder).map((label) => (
                <span
                  key={label}
                  className="text-xs font-semibold px-2.5 py-1 rounded-lg bg-amber-100 text-amber-900 border border-amber-200"
                >
                  {label}
                </span>
              ))}
            </div>
          </div>
        )}
      </ConfirmModal>
    </div>
  );
}

