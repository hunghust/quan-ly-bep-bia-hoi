import React, { useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import DishCard from './DishCard';
import { createOrder } from '../services/api';

/**
 * Màn hình Waiter: Tạo order mới (PB-11 / MH-W1 - UC03 Kịch bản 3.1).
 * Hỗ trợ chọn bàn theo khu vực, lọc thực đơn theo trạm/tên món, khóa món hết hàng (R03),
 * chỉnh số lượng + ghi chú từng món, xem lại giỏ trước khi gửi và xử lý lỗi hết hàng giữa chừng.
 */
export default function WaiterOrderScreen({
  tables = [],
  stations = [],
  menuItems = [],
  onRefreshMenu,
  onStatusMessage,
}) {
  const [selectedTable, setSelectedTable] = useState('');
  const [stationFilter, setStationFilter] = useState('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [cart, setCart] = useState([]);
  const [soldOutConflictIds, setSoldOutConflictIds] = useState([]);
  const [formError, setFormError] = useState('');
  const [reviewOpen, setReviewOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const tableGroups = useMemo(() => {
    const groups = new Map();
    for (const table of tables) {
      const area = table.area || 'Khu vực chung';
      if (!groups.has(area)) groups.set(area, []);
      groups.get(area).push(table.table_no);
    }
    return Array.from(groups.entries());
  }, [tables]);

  const menuById = useMemo(() => {
    const map = new Map();
    for (const item of menuItems) {
      map.set(item.id, item);
    }
    return map;
  }, [menuItems]);

  const cartQtyById = useMemo(() => {
    const map = new Map();
    for (const entry of cart) {
      map.set(entry.menu_item_id, entry.quantity);
    }
    return map;
  }, [cart]);

  const filteredMenu = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return menuItems.filter((item) => {
      if (stationFilter !== 'ALL' && item.default_station_id !== stationFilter) {
        return false;
      }
      if (query && !item.name.toLowerCase().includes(query)) {
        return false;
      }
      return true;
    });
  }, [menuItems, stationFilter, searchQuery]);

  const soldOutInCartIds = useMemo(() => {
    const conflictSet = new Set(soldOutConflictIds);
    for (const entry of cart) {
      const latest = menuById.get(entry.menu_item_id);
      if (latest?.is_sold_out) {
        conflictSet.add(entry.menu_item_id);
      }
    }
    return conflictSet;
  }, [cart, menuById, soldOutConflictIds]);

  const totalDishesCount = useMemo(
    () => cart.reduce((sum, entry) => sum + entry.quantity, 0),
    [cart]
  );

  const estimatedTotal = useMemo(
    () =>
      cart.reduce((sum, entry) => {
        const latest = menuById.get(entry.menu_item_id);
        const price = Number(latest?.price ?? entry.price ?? 0);
        return sum + price * entry.quantity;
      }, 0),
    [cart, menuById]
  );

  function handleAddToCart(item) {
    if (item.is_sold_out) return;
    setFormError('');
    setSoldOutConflictIds((prev) => prev.filter((id) => id !== item.id));

    setCart((prev) => {
      const existing = prev.find((c) => c.menu_item_id === item.id);
      if (existing) {
        return prev.map((c) =>
          c.menu_item_id === item.id ? { ...c, quantity: c.quantity + 1 } : c
        );
      }
      return [
        ...prev,
        {
          menu_item_id: item.id,
          name: item.name,
          station_label: `${item.default_station_id} • ${item.station_name || ''}`.trim(),
          price: item.price || 0,
          quantity: 1,
          note: '',
        },
      ];
    });
  }

  function handleUpdateQty(menuItemId, delta) {
    setFormError('');
    setCart((prev) =>
      prev
        .map((c) =>
          c.menu_item_id === menuItemId ? { ...c, quantity: c.quantity + delta } : c
        )
        .filter((c) => c.quantity > 0)
    );
  }

  function handleUpdateNote(menuItemId, note) {
    setCart((prev) =>
      prev.map((c) => (c.menu_item_id === menuItemId ? { ...c, note } : c))
    );
  }

  function handleRemoveItem(menuItemId) {
    setFormError('');
    setSoldOutConflictIds((prev) => prev.filter((id) => id !== menuItemId));
    setCart((prev) => prev.filter((c) => c.menu_item_id !== menuItemId));
  }

  function handleRemoveAllSoldOut() {
    setFormError('');
    setCart((prev) => prev.filter((c) => !soldOutInCartIds.has(c.menu_item_id)));
    setSoldOutConflictIds([]);
  }

  function handleOpenReview() {
    setFormError('');
    if (!selectedTable) {
      setFormError('Vui lòng chọn bàn phục vụ trước khi gửi đơn.');
      return;
    }
    if (cart.length === 0) {
      setFormError('Giỏ gọi món đang trống. Vui lòng chọn ít nhất 1 món.');
      return;
    }
    if (soldOutInCartIds.size > 0) {
      setFormError('Trong giỏ đang có món đã hết hàng. Vui lòng xoá các món được đánh dấu đỏ trước khi gửi.');
      return;
    }
    setReviewOpen(true);
  }

  async function handleConfirmSendOrder() {
    if (!selectedTable || cart.length === 0) return;
    if (soldOutInCartIds.size > 0) {
      setReviewOpen(false);
      setFormError('Trong giỏ đang có món vừa hết hàng. Vui lòng xoá các món được đánh dấu đỏ trước khi gửi (R03).');
      return;
    }

    setSubmitting(true);
    setFormError('');

    try {
      const payload = {
        table_no: selectedTable,
        items: cart.map((entry) => ({
          menu_item_id: entry.menu_item_id,
          quantity: entry.quantity,
          note: entry.note.trim() || null,
        })),
      };

      const created = await createOrder(payload);
      const orderCode = created?.order_code || `#${created?.id || ''}`;
      const dishLines = created?.items?.length || cart.length;

      setReviewOpen(false);
      setCart([]);
      setSoldOutConflictIds([]);
      setSelectedTable('');
      onStatusMessage?.(
        `Đã gửi đơn ${orderCode} cho ${created?.table_no || payload.table_no} (${dishLines} món) tới Bếp trưởng chờ xác nhận.`
      );
    } catch (err) {
      setReviewOpen(false);
      const soldOutIds = err?.data?.sold_out_item_ids;
      if (err?.status === 400 && Array.isArray(soldOutIds) && soldOutIds.length > 0) {
        setSoldOutConflictIds(soldOutIds);
        onRefreshMenu?.();
      }
      setFormError(err?.message || 'Không thể gửi đơn lúc này. Vui lòng thử lại.');
    } finally {
      setSubmitting(false);
    }
  }

  function scrollToCart() {
    const el = document.getElementById('waiter-order-cart');
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  return (
    <div className="space-y-5 pb-20 lg:pb-0">
      {/* Thanh tiêu đề & chọn bàn nhanh */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
            Tạo Order Cho Bàn (MH-W1)
          </h2>
          <p className="text-sm text-stone-600 mt-0.5 tabular-nums">
            {tables.length} bàn phục vụ • {menuItems.filter((m) => !m.is_sold_out).length}/{menuItems.length} món còn hàng
          </p>
        </div>

        <div className="w-full md:w-72">
          <label
            htmlFor="waiter-table-select"
            className="block text-xs font-bold uppercase tracking-wide text-stone-600 mb-1"
          >
            Chọn bàn phục vụ
          </label>
          <select
            id="waiter-table-select"
            value={selectedTable}
            onChange={(e) => {
              setSelectedTable(e.target.value);
              setFormError('');
            }}
            className={`w-full min-h-[44px] px-3.5 py-2 rounded-xl border text-sm font-semibold bg-white focus:outline-none focus:ring-2 focus:ring-amber-400 cursor-pointer ${
              selectedTable
                ? 'border-amber-400 text-stone-900 bg-amber-50/40'
                : 'border-stone-300 text-stone-700'
            }`}
          >
            <option value="">-- Chọn bàn khách ngồi --</option>
            {tableGroups.map(([area, tableNos]) => (
              <optgroup key={area} label={area}>
                {tableNos.map((tableNo) => (
                  <option key={tableNo} value={tableNo}>
                    {tableNo} ({area})
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </div>
      </div>

      {/* Chia 2 cột trên màn hình lớn: Thực đơn bên trái, Giỏ đơn bên phải */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* Cột thực đơn */}
        <section className="lg:col-span-7 xl:col-span-8 space-y-4">
          <div className="bg-white rounded-2xl border border-stone-200 p-3.5 sm:p-4 shadow-2xs space-y-3">
            <div className="flex flex-col sm:flex-row gap-3">
              <div className="relative flex-1">
                <input
                  id="waiter-menu-search"
                  name="menuSearch"
                  type="search"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Tìm nhanh món ăn, đồ uống..."
                  aria-label="Tìm món ăn trong thực đơn"
                  className="w-full min-h-[44px] pl-4 pr-3 py-2 rounded-xl border border-stone-300 text-sm text-stone-900 placeholder:text-stone-400 focus:outline-none focus:ring-2 focus:ring-amber-400"
                />
              </div>
              {onRefreshMenu && (
                <button
                  type="button"
                  onClick={onRefreshMenu}
                  className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-semibold text-stone-700 shrink-0 cursor-pointer"
                >
                  Cập nhật thực đơn
                </button>
              )}
            </div>

            {/* Lọc theo trạm */}
            <div className="flex items-center gap-2 overflow-x-auto pb-1">
              <button
                type="button"
                onClick={() => setStationFilter('ALL')}
                className={`min-h-[38px] px-3.5 py-1.5 rounded-xl text-xs font-bold whitespace-nowrap transition cursor-pointer ${
                  stationFilter === 'ALL'
                    ? 'bg-stone-900 text-amber-300 shadow-xs'
                    : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
                }`}
              >
                Tất cả ({menuItems.length})
              </button>
              {stations.map((st) => (
                <button
                  key={st.id}
                  type="button"
                  onClick={() => setStationFilter(st.id)}
                  className={`min-h-[38px] px-3.5 py-1.5 rounded-xl text-xs font-bold whitespace-nowrap transition cursor-pointer ${
                    stationFilter === st.id
                      ? 'bg-amber-500 text-stone-950 shadow-xs'
                      : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
                  }`}
                >
                  {st.id} • {st.name}
                </button>
              ))}
            </div>
          </div>

          {filteredMenu.length === 0 ? (
            <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-stone-500 text-sm">
              Không tìm thấy món phù hợp với từ khóa hoặc bộ lọc trạm hiện tại.
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              {filteredMenu.map((item) => {
                const inCartQty = cartQtyById.get(item.id) || 0;
                return (
                  <DishCard
                    key={item.id}
                    mode="menu"
                    dishName={item.name}
                    stationLabel={`${item.default_station_id} • ${item.station_name}`}
                    price={item.price}
                    isSoldOut={Boolean(item.is_sold_out)}
                    selectLabel={
                      inCartQty > 0
                        ? `+ Thêm nữa (Trong giỏ: ${inCartQty})`
                        : '+ Thêm vào đơn'
                    }
                    onSelect={() => handleAddToCart(item)}
                  />
                );
              })}
            </div>
          )}
        </section>

        {/* Cột Giỏ order theo bàn */}
        <aside
          id="waiter-order-cart"
          className="lg:col-span-5 xl:col-span-4 bg-white rounded-2xl border-2 border-stone-200 p-4 sm:p-5 shadow-xs space-y-4 lg:sticky lg:top-20"
        >
          <div className="flex items-center justify-between gap-2 pb-3 border-b border-stone-200">
            <div>
              <h3 className="text-base sm:text-lg font-extrabold text-stone-900">
                Giỏ Order {selectedTable ? `— ${selectedTable}` : ''}
              </h3>
              <p className="text-xs text-stone-500 mt-0.5 tabular-nums">
                {cart.length} dòng món • Tổng {totalDishesCount} suất
              </p>
            </div>
            {cart.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  setCart([]);
                  setSoldOutConflictIds([]);
                  setFormError('');
                }}
                className="text-xs font-semibold text-rose-700 hover:bg-rose-50 px-2.5 py-1.5 rounded-lg cursor-pointer"
              >
                Xoá hết
              </button>
            )}
          </div>

          {formError && (
            <div
              role="alert"
              className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 space-y-2"
            >
              <p className="font-semibold">{formError}</p>
              {soldOutInCartIds.size > 0 && (
                <button
                  type="button"
                  onClick={handleRemoveAllSoldOut}
                  className="text-xs font-bold px-2.5 py-1.5 rounded-lg bg-rose-600 text-white hover:bg-rose-700 cursor-pointer"
                >
                  Xoá các món hết hàng khỏi giỏ
                </button>
              )}
            </div>
          )}

          {cart.length === 0 ? (
            <div className="py-8 px-4 text-center rounded-xl bg-stone-50 border border-dashed border-stone-300 text-sm text-stone-500">
              Chưa có món nào trong giỏ. Chạm <strong>+ Thêm vào đơn</strong> ở danh sách thực đơn để bắt đầu.
            </div>
          ) : (
            <div className="space-y-3 max-h-[52vh] overflow-y-auto pr-1">
              {cart.map((entry) => {
                const isConflictSoldOut = soldOutInCartIds.has(entry.menu_item_id);
                return (
                  <div
                    key={entry.menu_item_id}
                    className={`rounded-xl border p-3 space-y-2.5 transition ${
                      isConflictSoldOut
                        ? 'border-rose-400 bg-rose-50/70'
                        : 'border-stone-200 bg-stone-50/60'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <h4 className="text-sm font-bold text-stone-900 leading-snug">
                          {entry.name}
                        </h4>
                        <p className="text-xs text-stone-500 mt-0.5">{entry.station_label}</p>
                        {isConflictSoldOut && (
                          <span className="inline-block mt-1 text-[11px] font-bold px-2 py-0.5 rounded bg-rose-600 text-white">
                            Món vừa hết hàng — cần xoá khỏi đơn (R03)
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={() => handleRemoveItem(entry.menu_item_id)}
                        aria-label={`Xoá ${entry.name} khỏi giỏ`}
                        className="text-xs font-semibold text-stone-500 hover:text-rose-700 px-2 py-1 rounded-lg hover:bg-rose-50 shrink-0 cursor-pointer"
                      >
                        Xoá
                      </button>
                    </div>

                    <div className="flex items-center justify-between gap-3">
                      <div className="inline-flex items-center rounded-xl border border-stone-300 bg-white overflow-hidden">
                        <button
                          type="button"
                          onClick={() => handleUpdateQty(entry.menu_item_id, -1)}
                          aria-label={`Giảm số lượng ${entry.name}`}
                          className="min-w-[40px] min-h-[40px] text-base font-bold text-stone-700 hover:bg-stone-100 cursor-pointer"
                        >
                          −
                        </button>
                        <span className="px-3 text-sm font-extrabold text-stone-900 tabular-nums">
                          {entry.quantity}
                        </span>
                        <button
                          type="button"
                          onClick={() => handleUpdateQty(entry.menu_item_id, 1)}
                          aria-label={`Tăng số lượng ${entry.name}`}
                          className="min-w-[40px] min-h-[40px] text-base font-bold text-stone-700 hover:bg-stone-100 cursor-pointer"
                        >
                          +
                        </button>
                      </div>

                      {entry.price > 0 && (
                        <span className="text-xs font-bold text-amber-800 tabular-nums">
                          {(entry.price * entry.quantity).toLocaleString('vi-VN')} đ
                        </span>
                      )}
                    </div>

                    <input
                      id={`cart-note-${entry.menu_item_id}`}
                      name={`note-${entry.menu_item_id}`}
                      type="text"
                      value={entry.note}
                      maxLength={200}
                      onChange={(e) => handleUpdateNote(entry.menu_item_id, e.target.value)}
                      placeholder="Ghi chú riêng cho bếp (vd: Ít bọt, nướng kỹ)..."
                      aria-label={`Ghi chú cho ${entry.name}`}
                      className="w-full px-3 py-2 rounded-lg border border-stone-300 bg-white text-xs sm:text-sm text-stone-900 placeholder:text-stone-400 focus:outline-none focus:ring-2 focus:ring-amber-400"
                    />
                  </div>
                );
              })}
            </div>
          )}

          <div className="pt-3 border-t border-stone-200 space-y-3">
            {estimatedTotal > 0 && (
              <div className="flex items-center justify-between text-sm">
                <span className="font-medium text-stone-600">Tạm tính tham khảo:</span>
                <span className="text-base font-extrabold text-amber-800 tabular-nums">
                  {estimatedTotal.toLocaleString('vi-VN')} đ
                </span>
              </div>
            )}

            <button
              type="button"
              disabled={cart.length === 0 || submitting}
              onClick={handleOpenReview}
              className="min-h-[48px] w-full rounded-xl bg-amber-500 hover:bg-amber-400 disabled:bg-stone-200 disabled:text-stone-500 text-stone-950 font-extrabold text-sm sm:text-base shadow-xs transition cursor-pointer disabled:cursor-not-allowed"
            >
              Xem lại & Gửi đơn tới Bếp trưởng
            </button>
          </div>
        </aside>
      </div>

      {/* Thanh nhảy nhanh xuống giỏ hàng trên Mobile / Tablet nhỏ */}
      {cart.length > 0 && (
        <div className="fixed inset-x-3 bottom-3 z-40 lg:hidden">
          <button
            type="button"
            onClick={scrollToCart}
            className="w-full min-h-[48px] px-4 py-2.5 rounded-2xl bg-stone-900 text-amber-300 shadow-xl border border-stone-700 flex items-center justify-between gap-2 text-sm font-bold cursor-pointer"
          >
            <span className="min-w-0 truncate tabular-nums">
              {selectedTable || 'Chưa chọn bàn'} • {totalDishesCount} món trong giỏ
            </span>
            <span className="shrink-0 whitespace-nowrap px-2.5 py-1 rounded-lg bg-amber-500 text-stone-950 text-xs font-extrabold">
              Xem giỏ & Gửi ↓
            </span>
          </button>
        </div>
      )}

      {/* Hộp thoại xem lại giỏ trước khi xác nhận gửi (PB-11) */}
      <ConfirmModal
        open={reviewOpen}
        title={`Xác nhận gửi đơn — ${selectedTable}`}
        message="Kiểm tra kỹ bàn, số lượng và ghi chú từng món trước khi chuyển cho Bếp trưởng duyệt:"
        confirmText="Xác nhận gửi đơn"
        cancelText="Chỉnh sửa lại"
        variant="primary"
        loading={submitting}
        onCancel={() => !submitting && setReviewOpen(false)}
        onConfirm={handleConfirmSendOrder}
      >
        <div className="space-y-3">
          {soldOutInCartIds.size > 0 && (
            <div
              role="alert"
              className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
            >
              Có món trong đơn vừa bị báo hết hàng (đánh dấu đỏ bên dưới). Hãy bấm &quot;Chỉnh sửa lại&quot; để xoá khỏi giỏ trước khi gửi (R03).
            </div>
          )}
          <div className="rounded-xl bg-stone-50 border border-stone-200 divide-y divide-stone-200 max-h-60 overflow-y-auto">
            {cart.map((entry) => {
              const isRowSoldOut = soldOutInCartIds.has(entry.menu_item_id);
              return (
                <div
                  key={entry.menu_item_id}
                  className={`px-3.5 py-2.5 text-sm ${isRowSoldOut ? 'bg-rose-50/80' : ''}`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className={`font-bold ${isRowSoldOut ? 'text-rose-800 line-through' : 'text-stone-900'}`}>
                      {entry.name}
                    </span>
                    <span className="font-extrabold text-amber-800 shrink-0 tabular-nums">
                      ×{entry.quantity}
                    </span>
                  </div>
                  {isRowSoldOut && (
                    <p className="text-xs font-bold text-rose-700 mt-0.5">Đã hết hàng (R03)</p>
                  )}
                  {entry.note.trim() && (
                    <p className="text-xs text-amber-900 mt-0.5">Ghi chú: {entry.note.trim()}</p>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </ConfirmModal>
    </div>
  );
}

