import React, { useCallback, useEffect, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import DishCard from './DishCard';
import { changeItemStatus, getReadyItems } from '../services/api';
import { formatElapsedSince, formatOrderClock } from '../utils/time';

const READY_POLL_MS = 2500;

/**
 * Màn hình Waiter: Món sẵn sàng cần bưng ra bàn (PB-18 / MH-W2 phần Sprint 1 - UC05 5.3).
 * Tự động polling danh sách món `ready` thuộc các đơn của Waiter và xác nhận `Đã bưng` (`completed`).
 */
export default function WaiterReadyScreen({ onStatusMessage, onAuthExpired }) {
  const [items, setItems] = useState([]);
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [selectedItem, setSelectedItem] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const loadReadyItems = useCallback(
    async ({ manual = false } = {}) => {
      if (manual) setRefreshing(true);
      try {
        const rows = await getReadyItems();
        if (Array.isArray(rows)) {
          setItems(rows);
        }
        setErrorMessage('');
      } catch (err) {
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (manual) {
          setErrorMessage(err?.message || 'Không thể tải danh sách món sẵn sàng.');
        }
      } finally {
        setLoadingInitial(false);
        setRefreshing(false);
      }
    },
    [onAuthExpired]
  );

  useEffect(() => {
    let active = true;
    async function poll() {
      if (!active) return;
      await loadReadyItems();
      if (active) setNowTick(Date.now());
    }
    poll();
    const timerId = window.setInterval(poll, READY_POLL_MS);
    return () => {
      active = false;
      window.clearInterval(timerId);
    };
  }, [loadReadyItems]);

  async function handleConfirmServed() {
    if (!selectedItem) return;
    setSubmitting(true);
    setErrorMessage('');

    try {
      const updated = await changeItemStatus(selectedItem.id, 'completed');
      setItems((prev) => prev.filter((it) => it.id !== selectedItem.id));
      onStatusMessage?.(
        `Đã xác nhận bưng "${updated.dish_name}" (×${updated.quantity}) ra ${updated.table_no}.`
      );
      setSelectedItem(null);
    } catch (err) {
      setSelectedItem(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể cập nhật trạng thái Đã bưng.');
      loadReadyItems();
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-5">
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Món Sẵn Sàng Cần Bưng (MH-W2)
            </h2>
            <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-900 border border-emerald-300 tabular-nums">
              {items.length} món chờ bưng
            </span>
          </div>
          <p className="text-sm text-stone-600 mt-0.5">
            Danh sách các món bếp vừa báo hoàn thành thuộc đơn của bạn để kịp thời phục vụ khách tại bàn.
          </p>
        </div>

        <button
          type="button"
          disabled={refreshing}
          onClick={() => loadReadyItems({ manual: true })}
          className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 self-start sm:self-auto cursor-pointer disabled:opacity-50"
        >
          {refreshing ? 'Đang làm mới...' : 'Làm mới ngay'}
        </button>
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
          Đang tải danh sách món sẵn sàng...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center space-y-2">
          <p className="text-base font-bold text-stone-800">
            Hiện chưa có món nào sẵn sàng cần bưng
          </p>
          <p className="text-sm text-stone-500">
            Khi đầu bếp trạm bấm Hoàn thành, món sẽ hiện ngay tại đây kèm thông báo trên chuông.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {items.map((item) => {
            const stationTag = item.station_name
              ? `${item.station_name} (${item.station_id})`
              : item.station_id;
            const readySince = formatElapsedSince(item.ready_at || item.created_at, nowTick).replace(
              'Chờ ',
              'Xong cách đây '
            );
            const elapsedText = `${readySince} • Lúc ${formatOrderClock(item.ready_at || item.created_at)}`;

            return (
              <DishCard
                key={item.id}
                mode="ticket"
                tableNo={item.table_no}
                stationLabel={stationTag}
                dishName={item.dish_name}
                quantity={item.quantity}
                note={item.note}
                status="ready"
                elapsedText={elapsedText}
              >
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => setSelectedItem(item)}
                  className="min-h-[48px] flex-1 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white font-bold text-sm shadow-xs cursor-pointer"
                >
                  Đã bưng ra bàn
                </button>
              </DishCard>
            );
          })}
        </div>
      )}

      <ConfirmModal
        open={Boolean(selectedItem)}
        title="Xác nhận đã bưng món ra bàn"
        message={
          selectedItem
            ? `Xác nhận đã mang "${selectedItem.dish_name} (×${selectedItem.quantity})" ra ${selectedItem.table_no}?`
            : ''
        }
        confirmText="Đã bưng ra bàn"
        cancelText="Chưa bưng"
        variant="success"
        loading={submitting}
        onCancel={() => !submitting && setSelectedItem(null)}
        onConfirm={handleConfirmServed}
      />
    </div>
  );
}

