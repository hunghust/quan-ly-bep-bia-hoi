import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import DishCard from './DishCard';
import {
  changeItemStatus,
  getMyOrders,
  getOrderUpdates,
  getReadyItems,
  updateOrder,
} from '../services/api';
import { formatElapsedSince, formatOrderClock } from '../utils/time';

const POLL_INTERVAL_MS = 2500;

const ITEM_STATUS_META = {
  awaiting_confirm: {
    label: 'Chờ bếp trưởng duyệt',
    badgeClass: 'bg-stone-100 text-stone-700 border-stone-300',
  },
  pending: {
    label: 'Chờ chế biến',
    badgeClass: 'bg-amber-100 text-amber-900 border-amber-300',
  },
  cooking: {
    label: 'Đang nấu',
    badgeClass: 'bg-sky-100 text-sky-900 border-sky-300',
  },
  ready: {
    label: 'Sẵn sàng ra đồ',
    badgeClass: 'bg-emerald-100 text-emerald-900 border-emerald-300',
  },
  completed: {
    label: 'Đã bưng ra bàn',
    badgeClass: 'bg-teal-100 text-teal-900 border-teal-300',
  },
  cancelled: {
    label: 'Đã huỷ',
    badgeClass: 'bg-rose-100 text-rose-900 border-rose-300',
  },
};

function computeOrdersSignature(orders) {
  return orders
    .map((o) => {
      const itemsSig = (o.items || [])
        .map((it) => `${it.id}:${it.quantity}:${it.status}:${it.station_id || ''}:${it.note || ''}`)
        .join(',');
      return `${o.id}:${o.status}:${o.updated_at || ''}[${itemsSig}]`;
    })
    .join('|');
}

function computeReadySignature(items) {
  return items
    .map((it) => `${it.id}:${it.quantity}:${it.status}:${it.station_id || ''}:${it.ready_at || ''}`)
    .join('|');
}

function computePendingUpdatesSignature(updates) {
  return updates
    .map((u) => `${u.id}:${u.order_id}:${u.status}:${u.created_at || ''}:${u.proposed_items?.length || 0}`)
    .join('|');
}

function getNotifMessage(notif) {
  if (!notif) return '';
  if (notif.data?.message) return notif.data.message;
  try {
    const parsed = typeof notif.payload === 'string' ? JSON.parse(notif.payload) : notif.payload;
    return parsed?.message || parsed?.reason || String(notif.payload);
  } catch {
    return String(notif.payload || 'Yêu cầu huỷ món bị từ chối.');
  }
}

/**
 * Màn hình Waiter MH-W2 đầy đủ (PB-18 + PB-22):
 * - Tab 1: Món sẵn sàng cần bưng ra bàn (`ready` -> `completed`).
 * - Tab 2: Theo dõi toàn bộ đơn của tôi kèm trạng thái từng món & gửi cập nhật (A2 / 3.2).
 */
export default function WaiterReadyScreen({
  menuItems = [],
  stations = [],
  notifications = [],
  onRefreshMenu,
  onStatusMessage,
  onAuthExpired,
}) {
  const [activeTab, setActiveTab] = useState('ready');
  const [readyItems, setReadyItems] = useState([]);
  const [myOrders, setMyOrders] = useState([]);
  const [pendingUpdates, setPendingUpdates] = useState([]);
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [selectedReadyItem, setSelectedReadyItem] = useState(null);
  const [submittingServe, setSubmittingServe] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());

  // State cho hộp thoại chỉnh sửa / cập nhật đơn (PB-22)
  const [editingOrder, setEditingOrder] = useState(null);
  const [draftItems, setDraftItems] = useState([]);
  const [addSearch, setAddSearch] = useState('');
  const [addStationFilter, setAddStationFilter] = useState('ALL');
  const [editorError, setEditorError] = useState('');
  const [soldOutConflictIds, setSoldOutConflictIds] = useState([]);
  const [submittingUpdate, setSubmittingUpdate] = useState(false);

  const menuById = useMemo(() => {
    const map = new Map();
    for (const item of menuItems) {
      map.set(item.id, item);
    }
    return map;
  }, [menuItems]);

  const pendingUpdateByOrderId = useMemo(() => {
    const map = new Map();
    for (const req of pendingUpdates) {
      map.set(req.order_id, req);
    }
    return map;
  }, [pendingUpdates]);

  const sortedOrders = useMemo(() => {
    return [...myOrders].sort((a, b) => {
      if (a.status !== b.status) {
        return a.status === 'awaiting_confirm' ? -1 : 1;
      }
      return b.id - a.id;
    });
  }, [myOrders]);

  const unreadCancelRejections = useMemo(
    () =>
      notifications
        .filter((n) => n.type === 'item_cancel_rejected' && !n.read_at)
        .slice(0, 3),
    [notifications]
  );

  const filteredAddMenu = useMemo(() => {
    const q = addSearch.trim().toLowerCase();
    return menuItems.filter((item) => {
      if (addStationFilter !== 'ALL' && item.default_station_id !== addStationFilter) {
        return false;
      }
      if (q && !item.name.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [menuItems, addSearch, addStationFilter]);

  const loadAll = useCallback(
    async ({ manual = false } = {}) => {
      if (manual) setRefreshing(true);
      try {
        const readyRows = await getReadyItems();
        if (Array.isArray(readyRows)) {
          setReadyItems((prev) =>
            computeReadySignature(prev) === computeReadySignature(readyRows) ? prev : readyRows
          );
        }

        const orderRows = await getMyOrders();
        if (Array.isArray(orderRows)) {
          setMyOrders((prev) =>
            computeOrdersSignature(prev) === computeOrdersSignature(orderRows) ? prev : orderRows
          );
        }

        const updateRows = await getOrderUpdates({ status: 'pending' });
        if (Array.isArray(updateRows)) {
          setPendingUpdates((prev) =>
            computePendingUpdatesSignature(prev) === computePendingUpdatesSignature(updateRows)
              ? prev
              : updateRows
          );
        }

        setErrorMessage('');
      } catch (err) {
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        if (manual) {
          setErrorMessage(err?.message || 'Không thể tải dữ liệu đơn hàng và món sẵn sàng.');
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
      await loadAll();
      if (!cancelled) {
        setNowTick(Date.now());
        timerId = window.setTimeout(pollLoop, POLL_INTERVAL_MS);
      }
    }

    pollLoop();
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [loadAll]);

  async function handleConfirmServed() {
    if (!selectedReadyItem) return;
    setSubmittingServe(true);
    setErrorMessage('');

    try {
      const updated = await changeItemStatus(selectedReadyItem.id, 'completed');
      setReadyItems((prev) => prev.filter((it) => it.id !== selectedReadyItem.id));
      onStatusMessage?.(
        `Đã xác nhận bưng "${updated.dish_name}" (×${updated.quantity}) ra ${updated.table_no}.`
      );
      setSelectedReadyItem(null);
      loadAll();
    } catch (err) {
      setSelectedReadyItem(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể cập nhật trạng thái Đã bưng.');
      loadAll();
    } finally {
      setSubmittingServe(false);
    }
  }

  function openOrderEditor(order) {
    const existingReq = pendingUpdateByOrderId.get(order.id);
    const liveItemById = new Map((order.items || []).map((it) => [it.id, it]));
    let seedDraft = [];

    if (order.status === 'confirmed' && existingReq && Array.isArray(existingReq.proposed_items)) {
      const seenLiveIds = new Set();
      seedDraft = existingReq.proposed_items.map((entry, idx) => {
        if (entry.order_item_id != null) {
          seenLiveIds.add(entry.order_item_id);
          const live = liveItemById.get(entry.order_item_id);
          const menu = menuById.get(entry.menu_item_id);
          return {
            key: `existing-${entry.order_item_id}`,
            order_item_id: entry.order_item_id,
            menu_item_id: entry.menu_item_id,
            dish_name: live?.dish_name || menu?.name || `Món #${entry.menu_item_id}`,
            station_id: live?.station_id || menu?.default_station_id || '',
            current_status: live?.status || 'pending',
            quantity: Number(entry.quantity || 1),
            note: entry.note || '',
            cancel: Boolean(entry.cancel),
            rework: Boolean(entry.rework),
          };
        }
        const menu = menuById.get(entry.menu_item_id);
        return {
          key: `new-${entry.menu_item_id}-${idx}`,
          order_item_id: null,
          menu_item_id: entry.menu_item_id,
          dish_name: menu?.name || `Món #${entry.menu_item_id}`,
          station_id: menu?.default_station_id || '',
          current_status: null,
          quantity: Number(entry.quantity || 1),
          note: entry.note || '',
          cancel: false,
          rework: false,
        };
      });

      // Bổ sung bất kỳ dòng món còn hiệu lực nào chưa nằm trong proposed_items dưới dạng đã đánh dấu huỷ
      for (const live of order.items || []) {
        if (live.status === 'cancelled' || seenLiveIds.has(live.id)) continue;
        seedDraft.push({
          key: `existing-${live.id}`,
          order_item_id: live.id,
          menu_item_id: live.menu_item_id,
          dish_name: live.dish_name,
          station_id: live.station_id || '',
          current_status: live.status,
          quantity: Number(live.quantity || 1),
          note: live.note || '',
          cancel: true,
          rework: false,
        });
      }
    } else {
      seedDraft = (order.items || [])
        .filter((it) => it.status !== 'cancelled')
        .map((it) => ({
          key: `existing-${it.id}`,
          order_item_id: it.id,
          menu_item_id: it.menu_item_id,
          dish_name: it.dish_name,
          station_id: it.station_id || '',
          current_status: it.status,
          quantity: Number(it.quantity || 1),
          note: it.note || '',
          cancel: false,
          rework: false,
        }));
    }

    setEditingOrder(order);
    setDraftItems(seedDraft);
    setAddSearch('');
    setAddStationFilter('ALL');
    setEditorError('');
    setSoldOutConflictIds([]);
  }

  function closeOrderEditor() {
    if (submittingUpdate) return;
    setEditingOrder(null);
    setDraftItems([]);
    setEditorError('');
    setSoldOutConflictIds([]);
  }

  function handleDraftQty(key, delta) {
    setEditorError('');
    setDraftItems((prev) =>
      prev.map((row) =>
        row.key === key
          ? { ...row, quantity: Math.max(1, Number(row.quantity || 1) + delta) }
          : row
      )
    );
  }

  function handleDraftNote(key, note) {
    setEditorError('');
    setDraftItems((prev) => prev.map((row) => (row.key === key ? { ...row, note } : row)));
  }

  function handleToggleCancel(key) {
    setEditorError('');
    setDraftItems((prev) =>
      prev.map((row) =>
        row.key === key
          ? { ...row, cancel: !row.cancel, rework: !row.cancel ? false : row.rework }
          : row
      )
    );
  }

  function handleToggleRework(key) {
    setEditorError('');
    setDraftItems((prev) =>
      prev.map((row) =>
        row.key === key
          ? { ...row, rework: !row.rework, cancel: !row.rework ? false : row.cancel }
          : row
      )
    );
  }

  function handleRemoveNewDraft(key, menuItemId) {
    setEditorError('');
    setSoldOutConflictIds((prev) => prev.filter((id) => id !== menuItemId));
    setDraftItems((prev) => prev.filter((row) => row.key !== key));
  }

  function handleAddMenuDish(menuItem) {
    if (menuItem.is_sold_out) return;
    setEditorError('');
    setSoldOutConflictIds((prev) => prev.filter((id) => id !== menuItem.id));

    setDraftItems((prev) => {
      const existingAdded = prev.find(
        (r) => r.order_item_id === null && r.menu_item_id === menuItem.id
      );
      if (existingAdded) {
        return prev.map((r) =>
          r.key === existingAdded.key ? { ...r, quantity: r.quantity + 1 } : r
        );
      }
      return [
        ...prev,
        {
          key: `new-${menuItem.id}-${Date.now()}`,
          order_item_id: null,
          menu_item_id: menuItem.id,
          dish_name: menuItem.name,
          station_id: menuItem.default_station_id || '',
          current_status: null,
          quantity: 1,
          note: '',
          cancel: false,
          rework: false,
        },
      ];
    });
  }

  async function handleSubmitOrderUpdate() {
    if (!editingOrder) return;
    setEditorError('');

    const activeCount = draftItems.filter((r) => !r.cancel).length;
    if (editingOrder.status === 'awaiting_confirm' && activeCount === 0) {
      setEditorError('Đơn chờ duyệt phải giữ lại ít nhất 1 món còn hiệu lực.');
      return;
    }

    const newSoldOut = draftItems.filter(
      (r) =>
        r.order_item_id === null &&
        !r.cancel &&
        (soldOutConflictIds.includes(r.menu_item_id) || menuById.get(r.menu_item_id)?.is_sold_out)
    );
    if (newSoldOut.length > 0) {
      setEditorError(
        'Có món thêm mới đang hết hàng. Vui lòng xoá các món đánh dấu đỏ trước khi gửi (R03).'
      );
      return;
    }

    const payloadItems = draftItems.map((r) => ({
      order_item_id: r.order_item_id,
      menu_item_id: r.menu_item_id,
      quantity: Number(r.quantity),
      note: r.note.trim() || null,
      cancel: Boolean(r.cancel),
      rework: Boolean(r.rework),
    }));

    setSubmittingUpdate(true);
    try {
      const res = await updateOrder(editingOrder.id, payloadItems);
      const orderCode = editingOrder.order_code || `ORD-${String(editingOrder.id).padStart(3, '0')}`;
      if (res?.mode === 'overwritten') {
        onStatusMessage?.(
          `Đã cập nhật ghi đè đơn chờ duyệt ${orderCode} (${editingOrder.table_no}) thành công.`
        );
      } else {
        const diff = res?.update_request?.diff || {};
        const addedCount = diff.added?.length || 0;
        const cancelledCount = diff.cancelled?.length || 0;
        const changedCount = diff.note_changed?.length || 0;
        onStatusMessage?.(
          `Đã gửi yêu cầu cập nhật ${orderCode} (${editingOrder.table_no}) tới Bếp trưởng: +${addedCount} thêm, ${cancelledCount} huỷ, ${changedCount} sửa/làm lại.`
        );
      }

      setEditingOrder(null);
      setDraftItems([]);
      setSoldOutConflictIds([]);
      await loadAll();
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      const soldIds = err?.data?.sold_out_item_ids;
      if (err?.status === 400 && Array.isArray(soldIds) && soldIds.length > 0) {
        setSoldOutConflictIds(soldIds);
        onRefreshMenu?.();
      }
      setEditorError(err?.message || 'Không thể gửi cập nhật đơn lúc này.');
    } finally {
      setSubmittingUpdate(false);
    }
  }

  const editingPendingReq = editingOrder ? pendingUpdateByOrderId.get(editingOrder.id) : null;

  return (
    <div className="space-y-5">
      {/* Header & chuyển tab MH-W2 */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Đơn &amp; Món Cần Bưng (MH-W2)
              </h2>
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-900 border border-emerald-300 tabular-nums">
                {readyItems.length} chờ bưng
              </span>
              {pendingUpdates.length > 0 && (
                <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-sky-100 text-sky-900 border border-sky-300 tabular-nums">
                  {pendingUpdates.length} cập nhật chờ duyệt
                </span>
              )}
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Bưng món bếp báo xong và theo dõi trạng thái, thêm/huỷ/sửa ghi chú cho các đơn của bạn.
            </p>
          </div>

          <button
            type="button"
            disabled={refreshing}
            onClick={() => loadAll({ manual: true })}
            className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 self-start sm:self-auto cursor-pointer disabled:opacity-50"
          >
            {refreshing ? 'Đang làm mới...' : 'Làm mới ngay'}
          </button>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('ready')}
            className={`min-h-[44px] px-4 rounded-xl text-sm font-bold transition cursor-pointer flex items-center gap-2 ${
              activeTab === 'ready'
                ? 'bg-emerald-600 text-white shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            <span>🍽️ Món sẵn sàng cần bưng</span>
            <span
              className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                activeTab === 'ready' ? 'bg-white/25 text-white' : 'bg-white text-stone-800'
              }`}
            >
              {readyItems.length}
            </span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('orders')}
            className={`min-h-[44px] px-4 rounded-xl text-sm font-bold transition cursor-pointer flex items-center gap-2 ${
              activeTab === 'orders'
                ? 'bg-amber-500 text-stone-950 shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            <span>📋 Đơn của tôi &amp; Cập nhật</span>
            <span
              className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                activeTab === 'orders' ? 'bg-stone-900/15 text-stone-950' : 'bg-white text-stone-800'
              }`}
            >
              {myOrders.length}
            </span>
          </button>
        </div>
      </div>

      {/* Cảnh báo nổi bật khi Bếp trưởng từ chối huỷ món (R01, R11) */}
      {unreadCancelRejections.length > 0 && (
        <div
          role="alert"
          className="rounded-2xl bg-rose-50 border-2 border-rose-300 px-4 py-3.5 text-sm text-rose-950 space-y-1.5"
        >
          <p className="font-extrabold">
            ⚠️ Có {unreadCancelRejections.length} thông báo từ chối huỷ món chưa đọc (xem chuông để đánh dấu đã đọc):
          </p>
          <ul className="list-disc list-inside space-y-1 text-xs sm:text-sm">
            {unreadCancelRejections.map((notif) => (
              <li key={notif.id} className="font-medium">
                {getNotifMessage(notif)}
              </li>
            ))}
          </ul>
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
          Đang tải danh sách đơn và món sẵn sàng...
        </div>
      ) : activeTab === 'ready' ? (
        readyItems.length === 0 ? (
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
            {readyItems.map((item) => {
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
                    disabled={submittingServe}
                    onClick={() => setSelectedReadyItem(item)}
                    className="min-h-[48px] flex-1 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white font-bold text-sm shadow-xs cursor-pointer"
                  >
                    Đã bưng ra bàn
                  </button>
                </DishCard>
              );
            })}
          </div>
        )
      ) : sortedOrders.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 sm:p-10 text-center space-y-2">
          <p className="text-base font-bold text-stone-800">Bạn chưa gửi đơn gọi món nào</p>
          <p className="text-sm text-stone-500">
            Sang mục Tạo order (MH-W1) để tạo đơn mới cho khách.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch">
          {sortedOrders.map((order) => {
            const pendingReq = pendingUpdateByOrderId.get(order.id);
            const isAwaiting = order.status === 'awaiting_confirm';
            const totalItems = (order.items || []).filter((it) => it.status !== 'cancelled').length;

            return (
              <article
                key={order.id}
                className={`rounded-2xl border-2 bg-white p-4 sm:p-5 shadow-xs flex flex-col justify-between gap-4 ${
                  pendingReq
                    ? 'border-sky-400'
                    : isAwaiting
                    ? 'border-amber-300'
                    : 'border-stone-200'
                }`}
              >
                <div className="space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-stone-200">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="px-3 py-1 rounded-xl bg-stone-900 text-amber-300 font-extrabold text-sm">
                          {order.table_no}
                        </span>
                        <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200">
                          {order.order_code || `ORD-${String(order.id).padStart(3, '0')}`}
                        </span>
                      </div>
                      <p className="text-xs text-stone-600 tabular-nums">
                        ⏱ Tạo lúc {formatOrderClock(order.created_at)} •{' '}
                        {formatElapsedSince(order.created_at, nowTick)} • {totalItems} dòng đang hiệu lực
                      </p>
                    </div>

                    <div className="flex flex-col items-end gap-1.5">
                      <span
                        className={`text-xs font-bold px-2.5 py-1 rounded-lg border ${
                          isAwaiting
                            ? 'bg-amber-100 text-amber-900 border-amber-300'
                            : 'bg-emerald-50 text-emerald-800 border-emerald-200'
                        }`}
                      >
                        {isAwaiting ? 'Chờ bếp trưởng duyệt' : 'Đã xác nhận'}
                      </span>
                      {pendingReq && (
                        <span className="text-[11px] font-bold px-2.5 py-0.5 rounded-full bg-sky-100 text-sky-900 border border-sky-300">
                          🔄 Chờ duyệt cập nhật
                        </span>
                      )}
                    </div>
                  </div>

                  {pendingReq && (
                    <div className="rounded-xl bg-sky-50 border border-sky-200 px-3 py-2 text-xs text-sky-950 font-medium">
                      Đang chờ Bếp trưởng áp dụng:{' '}
                      <strong className="text-emerald-800">
                        +{pendingReq.diff?.added?.length || 0} thêm
                      </strong>
                      {' • '}
                      <strong className="text-rose-700">
                        {pendingReq.diff?.cancelled?.length || 0} huỷ
                      </strong>
                      {' • '}
                      <strong className="text-sky-800">
                        {pendingReq.diff?.note_changed?.length || 0} sửa/làm lại
                      </strong>
                    </div>
                  )}

                  <ul className="space-y-2">
                    {(order.items || []).map((item) => {
                      const meta = ITEM_STATUS_META[item.status] || ITEM_STATUS_META.pending;
                      const isCancelled = item.status === 'cancelled';

                      return (
                        <li
                          key={item.id}
                          className={`rounded-xl border px-3 py-2.5 space-y-1 ${
                            isCancelled
                              ? 'bg-rose-50/40 border-rose-200 opacity-75'
                              : 'bg-stone-50 border-stone-200'
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span
                              className={`text-sm font-bold leading-snug ${
                                isCancelled ? 'line-through text-stone-500' : 'text-stone-900'
                              }`}
                            >
                              {item.dish_name}{' '}
                              <span className="text-amber-800 font-extrabold tabular-nums">
                                ×{item.quantity}
                              </span>
                            </span>
                            <div className="flex flex-wrap items-center gap-1.5">
                              {item.station_id && (
                                <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-white border border-stone-200 text-stone-700">
                                  {item.station_id}
                                </span>
                              )}
                              <span
                                className={`text-[11px] font-bold px-2 py-0.5 rounded-md border ${meta.badgeClass}`}
                              >
                                {meta.label}
                              </span>
                            </div>
                          </div>

                          {item.note && (
                            <p className="text-xs text-amber-950 bg-amber-50 border border-amber-200 rounded-lg px-2 py-1">
                              <span className="font-bold">Ghi chú:</span> {item.note}
                            </p>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </div>

                <div className="pt-2 border-t border-stone-200">
                  <button
                    type="button"
                    onClick={() => openOrderEditor(order)}
                    className="min-h-[46px] w-full rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs transition cursor-pointer"
                  >
                    {pendingReq ? 'Sửa tiếp yêu cầu cập nhật' : 'Cập nhật đơn (Thêm / Huỷ / Sửa)'}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* Modal xác nhận đã bưng (PB-18) */}
      <ConfirmModal
        open={Boolean(selectedReadyItem)}
        title="Xác nhận đã bưng món ra bàn"
        message={
          selectedReadyItem
            ? `Xác nhận đã mang "${selectedReadyItem.dish_name} (×${selectedReadyItem.quantity})" ra ${selectedReadyItem.table_no}?`
            : ''
        }
        confirmText="Đã bưng ra bàn"
        cancelText="Chưa bưng"
        variant="success"
        loading={submittingServe}
        onCancel={() => !submittingServe && setSelectedReadyItem(null)}
        onConfirm={handleConfirmServed}
      />

      {/* Modal cập nhật đơn hàng đầy đủ (PB-22) */}
      {editingOrder && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/55 backdrop-blur-xs p-2 sm:p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="order-update-modal-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) closeOrderEditor();
          }}
        >
          <div className="w-full max-w-3xl max-h-[92vh] rounded-2xl bg-white border border-stone-200 shadow-2xl flex flex-col overflow-hidden">
            {/* Đầu modal */}
            <div className="px-4 sm:px-6 py-4 bg-stone-50 border-b border-stone-200 flex items-start justify-between gap-3">
              <div>
                <h3
                  id="order-update-modal-title"
                  className="text-base sm:text-lg font-extrabold text-stone-900"
                >
                  Cập nhật đơn — {editingOrder.table_no} (
                  {editingOrder.order_code || `ORD-${String(editingOrder.id).padStart(3, '0')}`})
                </h3>
                <p className="text-xs sm:text-sm text-stone-600 mt-0.5">
                  {editingOrder.status === 'awaiting_confirm'
                    ? 'Đơn chưa duyệt: lưu sẽ ghi đè trực tiếp bản đang chờ (A2).'
                    : 'Đơn đã xác nhận: thay đổi sẽ gửi yêu cầu chờ Bếp trưởng duyệt — bếp chưa bị ảnh hưởng (3.2).'}
                </p>
              </div>
              <button
                type="button"
                disabled={submittingUpdate}
                onClick={closeOrderEditor}
                className="min-h-[38px] px-3 rounded-lg text-xs font-bold text-stone-600 hover:bg-stone-200 cursor-pointer shrink-0 disabled:opacity-50"
              >
                Đóng
              </button>
            </div>

            {/* Thân modal cuộn */}
            <div className="p-4 sm:p-6 overflow-y-auto space-y-5 flex-1">
              {editingPendingReq && (
                <div className="rounded-xl bg-sky-50 border border-sky-200 px-3.5 py-2.5 text-xs sm:text-sm text-sky-950 font-medium">
                  Đang chỉnh sửa tiếp trên yêu cầu cập nhật chưa được Bếp trưởng áp dụng (bản lưu mới sẽ thay thế bản chờ).
                </div>
              )}

              {editorError && (
                <div
                  role="alert"
                  className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
                >
                  {editorError}
                </div>
              )}

              {/* Danh sách món trong đơn */}
              <div className="space-y-3">
                <h4 className="text-xs font-extrabold uppercase tracking-wide text-stone-500">
                  Các món trong đơn ({draftItems.length} dòng)
                </h4>

                {draftItems.map((row) => {
                  const isNew = row.order_item_id === null;
                  const meta = row.current_status
                    ? ITEM_STATUS_META[row.current_status] || ITEM_STATUS_META.pending
                    : null;
                  const isNonPendingCancel =
                    row.cancel && row.current_status && row.current_status !== 'pending';
                  const canRework =
                    editingOrder.status === 'confirmed' &&
                    !isNew &&
                    ['cooking', 'ready', 'completed'].includes(row.current_status);
                  const isSoldOutConflict =
                    isNew &&
                    (soldOutConflictIds.includes(row.menu_item_id) ||
                      menuById.get(row.menu_item_id)?.is_sold_out);

                  return (
                    <div
                      key={row.key}
                      className={`rounded-xl border p-3.5 space-y-2.5 transition ${
                        isSoldOutConflict
                          ? 'border-rose-400 bg-rose-50/70'
                          : row.cancel
                          ? 'border-rose-300 bg-rose-50/40'
                          : isNew
                          ? 'border-emerald-300 bg-emerald-50/40'
                          : row.rework
                          ? 'border-sky-400 bg-sky-50/40'
                          : 'border-stone-200 bg-stone-50/60'
                      }`}
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="space-y-1 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span
                              className={`text-sm font-bold ${
                                row.cancel ? 'line-through text-stone-500' : 'text-stone-900'
                              }`}
                            >
                              {row.dish_name}
                            </span>
                            {isNew ? (
                              <span className="text-[11px] font-bold px-2 py-0.5 rounded bg-emerald-600 text-white">
                                Món thêm mới
                              </span>
                            ) : (
                              meta && (
                                <span
                                  className={`text-[11px] font-bold px-2 py-0.5 rounded border ${meta.badgeClass}`}
                                >
                                  {meta.label}
                                </span>
                              )
                            )}
                            {row.station_id && (
                              <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-white border border-stone-200 text-stone-700">
                                {row.station_id}
                              </span>
                            )}
                          </div>
                          {isSoldOutConflict && (
                            <p className="text-xs font-bold text-rose-700">
                              Món vừa hết hàng — vui lòng xoá khỏi danh sách thêm mới (R03).
                            </p>
                          )}
                          {isNonPendingCancel && (
                            <p className="text-xs font-semibold text-rose-700">
                              Lưu ý: Món đang &apos;{meta?.label}&apos; — Bếp trưởng sẽ từ chối huỷ khi duyệt (R01).
                            </p>
                          )}
                          {row.rework && !row.cancel && (
                            <p className="text-xs font-semibold text-sky-800">
                              Sẽ đưa món về &apos;Chờ chế biến&apos; và đặt lại mốc giờ nấu (R04).
                            </p>
                          )}
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {isNew ? (
                            <button
                              type="button"
                              onClick={() => handleRemoveNewDraft(row.key, row.menu_item_id)}
                              className="min-h-[34px] px-2.5 rounded-lg text-xs font-bold text-rose-700 bg-rose-50 border border-rose-200 hover:bg-rose-100 cursor-pointer"
                            >
                              Xoá
                            </button>
                          ) : (
                            <>
                              {canRework && (
                                <button
                                  type="button"
                                  onClick={() => handleToggleRework(row.key)}
                                  className={`min-h-[34px] px-2.5 rounded-lg text-xs font-bold border cursor-pointer ${
                                    row.rework
                                      ? 'bg-sky-600 text-white border-sky-600'
                                      : 'bg-white text-sky-800 border-sky-300 hover:bg-sky-50'
                                  }`}
                                >
                                  {row.rework ? 'Bỏ làm lại' : 'Làm lại'}
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => handleToggleCancel(row.key)}
                                className={`min-h-[34px] px-2.5 rounded-lg text-xs font-bold border cursor-pointer ${
                                  row.cancel
                                    ? 'bg-stone-700 text-white border-stone-700'
                                    : 'bg-white text-rose-700 border-rose-300 hover:bg-rose-50'
                                }`}
                              >
                                {row.cancel ? 'Hoàn tác huỷ' : 'Yêu cầu huỷ'}
                              </button>
                            </>
                          )}
                        </div>
                      </div>

                      {!row.cancel && (
                        <div className="flex flex-col sm:flex-row sm:items-center gap-2.5">
                          <div className="inline-flex items-center rounded-xl border border-stone-300 bg-white overflow-hidden self-start">
                            <button
                              type="button"
                              onClick={() => handleDraftQty(row.key, -1)}
                              aria-label={`Giảm số lượng ${row.dish_name}`}
                              className="min-w-[38px] min-h-[38px] font-bold text-stone-700 hover:bg-stone-100 cursor-pointer"
                            >
                              −
                            </button>
                            <span className="px-3 text-sm font-extrabold text-stone-900 tabular-nums">
                              {row.quantity}
                            </span>
                            <button
                              type="button"
                              onClick={() => handleDraftQty(row.key, 1)}
                              aria-label={`Tăng số lượng ${row.dish_name}`}
                              className="min-w-[38px] min-h-[38px] font-bold text-stone-700 hover:bg-stone-100 cursor-pointer"
                            >
                              +
                            </button>
                          </div>

                          <input
                            type="text"
                            value={row.note}
                            maxLength={200}
                            onChange={(e) => handleDraftNote(row.key, e.target.value)}
                            placeholder="Ghi chú chế biến (để trống nếu muốn xoá ghi chú)..."
                            aria-label={`Ghi chú cho ${row.dish_name}`}
                            className="flex-1 min-h-[38px] px-3 rounded-lg border border-stone-300 bg-white text-xs sm:text-sm text-stone-900 placeholder:text-stone-400 focus:outline-none focus:ring-2 focus:ring-amber-400"
                          />
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              {/* Khung thêm món mới từ thực đơn */}
              <div className="pt-4 border-t border-stone-200 space-y-3">
                <h4 className="text-xs font-extrabold uppercase tracking-wide text-stone-500">
                  Thêm món mới vào đơn
                </h4>

                <div className="flex flex-col sm:flex-row gap-2.5">
                  <input
                    type="search"
                    value={addSearch}
                    onChange={(e) => setAddSearch(e.target.value)}
                    placeholder="Tìm món cần thêm..."
                    aria-label="Tìm món cần thêm vào đơn"
                    className="flex-1 min-h-[40px] px-3 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
                  />
                  <select
                    value={addStationFilter}
                    onChange={(e) => setAddStationFilter(e.target.value)}
                    aria-label="Lọc món theo trạm"
                    className="min-h-[40px] px-3 rounded-xl border border-stone-300 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-amber-400"
                  >
                    <option value="ALL">Tất cả trạm</option>
                    {stations.map((st) => (
                      <option key={st.id} value={st.id}>
                        {st.id} • {st.name}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-56 overflow-y-auto pr-1">
                  {filteredAddMenu.map((item) => {
                    const soldOut = Boolean(item.is_sold_out);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        disabled={soldOut}
                        onClick={() => handleAddMenuDish(item)}
                        className={`text-left px-3 py-2.5 rounded-xl border flex items-center justify-between gap-2 transition ${
                          soldOut
                            ? 'bg-stone-100 border-stone-200 text-stone-400 cursor-not-allowed opacity-75'
                            : 'bg-white border-stone-200 hover:border-amber-400 hover:bg-amber-50/50 cursor-pointer'
                        }`}
                      >
                        <div className="min-w-0">
                          <p className="text-xs sm:text-sm font-bold text-stone-900 truncate">
                            {item.name}
                          </p>
                          <p className="text-[11px] text-stone-500">
                            {item.default_station_id} •{' '}
                            {Number(item.price || 0).toLocaleString('vi-VN')} đ
                          </p>
                        </div>
                        <span
                          className={`shrink-0 text-[11px] font-bold px-2 py-1 rounded-lg ${
                            soldOut
                              ? 'bg-rose-100 text-rose-700'
                              : 'bg-amber-100 text-amber-900'
                          }`}
                        >
                          {soldOut ? 'Hết hàng' : '+ Thêm'}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            {/* Chân modal */}
            <div className="px-4 sm:px-6 py-3.5 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-2.5">
              <button
                type="button"
                disabled={submittingUpdate}
                onClick={closeOrderEditor}
                className="min-h-[46px] px-5 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-sm font-semibold text-stone-700 cursor-pointer disabled:opacity-50"
              >
                Huỷ bỏ
              </button>
              <button
                type="button"
                disabled={submittingUpdate}
                onClick={handleSubmitOrderUpdate}
                className="min-h-[46px] px-6 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {submittingUpdate
                  ? 'Đang gửi...'
                  : editingOrder.status === 'awaiting_confirm'
                  ? 'Lưu ghi đè đơn chờ duyệt'
                  : 'Gửi yêu cầu cập nhật'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
