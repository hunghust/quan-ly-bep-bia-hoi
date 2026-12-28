import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import {
  createMenuItem,
  getAdminMenuItems,
  setMenuItemActive,
  setMenuItemSoldOut,
  updateMenuItem,
} from '../services/api';

/**
 * Màn hình Bếp trưởng: Quản lý thực đơn (PB-20, PB-37 / MH-B4 - UC02 kịch bản 2.1, 2.2, 2.3).
 * Cho phép thêm món mới, sửa thông tin món, chọn trạm mặc định, báo hết/mở bán lại và ẩn/khôi phục món.
 */
export default function HeadChefMenuScreen({
  stations = [],
  onMenuMutated,
  onStatusMessage,
  onAuthExpired,
}) {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState('');

  const [stationFilter, setStationFilter] = useState('ALL');
  const [visibilityFilter, setVisibilityFilter] = useState('ACTIVE');
  const [searchQuery, setSearchQuery] = useState('');

  // State modal thêm/sửa món
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingItem, setEditingItem] = useState(null);
  const [formName, setFormName] = useState('');
  const [formStationId, setFormStationId] = useState('');
  const [formPrice, setFormPrice] = useState('0');
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);

  // State modal xác nhận ẩn/hiện món
  const [toggleTarget, setToggleTarget] = useState(null);
  const [toggling, setToggling] = useState(false);

  // State modal xác nhận hết hàng / mở bán lại (PB-37)
  const [soldOutTarget, setSoldOutTarget] = useState(null);
  const [togglingSoldOut, setTogglingSoldOut] = useState(false);

  const loadMenu = useCallback(
    async (isCancelled = () => false) => {
      try {
        const rows = await getAdminMenuItems();
        if (!isCancelled() && Array.isArray(rows)) {
          setItems(rows);
        }
        if (!isCancelled()) {
          setErrorMessage('');
        }
      } catch (err) {
        if (isCancelled()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải danh sách thực đơn.');
      } finally {
        if (!isCancelled()) {
          setLoading(false);
        }
      }
    },
    [onAuthExpired]
  );

  useEffect(() => {
    let cancelled = false;
    async function initMenu() {
      await loadMenu(() => cancelled);
    }
    initMenu();
    return () => {
      cancelled = true;
    };
  }, [loadMenu]);

  const counts = useMemo(() => {
    const activeCount = items.filter((i) => i.active).length;
    const soldOutCount = items.filter((i) => i.active && i.is_sold_out).length;
    return {
      total: items.length,
      active: activeCount,
      soldOut: soldOutCount,
      inactive: items.length - activeCount,
    };
  }, [items]);

  const filteredItems = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return items.filter((item) => {
      if (visibilityFilter === 'ACTIVE' && !item.active) return false;
      if (visibilityFilter === 'SOLD_OUT' && !(item.active && item.is_sold_out)) return false;
      if (visibilityFilter === 'INACTIVE' && item.active) return false;
      if (stationFilter !== 'ALL' && item.default_station_id !== stationFilter) return false;
      if (query && !item.name.toLowerCase().includes(query)) return false;
      return true;
    });
  }, [items, visibilityFilter, stationFilter, searchQuery]);

  function openCreateModal() {
    setEditingItem(null);
    setFormName('');
    setFormStationId(stations[0]?.id || 'ST01');
    setFormPrice('0');
    setFormError('');
    setEditorOpen(true);
  }

  function openEditModal(item) {
    setEditingItem(item);
    setFormName(item.name || '');
    setFormStationId(item.default_station_id || stations[0]?.id || 'ST01');
    setFormPrice(String(item.price ?? 0));
    setFormError('');
    setEditorOpen(true);
  }

  async function handleSaveForm(e) {
    e.preventDefault();
    const cleanedName = formName.trim();
    if (!cleanedName) {
      setFormError('Tên món không được để trống.');
      return;
    }
    if (!formStationId) {
      setFormError('Vui lòng chọn trạm chế biến mặc định.');
      return;
    }

    const parsedPrice = formPrice === '' ? 0 : Number(formPrice);
    if (!Number.isInteger(parsedPrice) || parsedPrice < 0) {
      setFormError('Giá tham khảo phải là số nguyên không âm.');
      return;
    }

    setSaving(true);
    setFormError('');
    try {
      const payload = {
        name: cleanedName,
        default_station_id: formStationId,
        price: parsedPrice,
      };

      const saved = editingItem
        ? await updateMenuItem(editingItem.id, payload)
        : await createMenuItem(payload);

      setEditorOpen(false);
      await loadMenu();
      onMenuMutated?.();
      onStatusMessage?.(
        editingItem
          ? `Đã cập nhật món "${saved.name}" (trạm mặc định ${saved.default_station_id}).`
          : `Đã thêm món mới "${saved.name}" vào thực đơn (trạm ${saved.default_station_id}).`
      );
    } catch (err) {
      if (err?.status === 401) {
        setEditorOpen(false);
        onAuthExpired?.();
        return;
      }
      setFormError(err?.message || 'Không thể lưu thông tin món ăn.');
    } finally {
      setSaving(false);
    }
  }

  async function handleConfirmToggleActive() {
    if (!toggleTarget) return;
    setToggling(true);
    setErrorMessage('');

    const nextActive = !toggleTarget.active;
    try {
      const updated = await setMenuItemActive(toggleTarget.id, nextActive);
      setToggleTarget(null);
      await loadMenu();
      onMenuMutated?.();
      onStatusMessage?.(
        nextActive
          ? `Đã khôi phục món "${updated.name}" vào thực đơn phục vụ.`
          : `Đã ẩn món "${updated.name}" khỏi thực đơn gọi món.`
      );
    } catch (err) {
      setToggleTarget(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể cập nhật trạng thái hiển thị món.');
    } finally {
      setToggling(false);
    }
  }

  async function handleConfirmToggleSoldOut() {
    if (!soldOutTarget) return;
    setTogglingSoldOut(true);
    setErrorMessage('');

    const nextSoldOut = !soldOutTarget.is_sold_out;
    try {
      const updated = await setMenuItemSoldOut(soldOutTarget.id, nextSoldOut);
      setSoldOutTarget(null);
      await loadMenu();
      onMenuMutated?.();
      onStatusMessage?.(
        nextSoldOut
          ? `Đã báo Hết hàng món "${updated.name}" — màn hình Waiter sẽ khóa chọn trong 5 giây (R03).`
          : `Đã Mở bán lại món "${updated.name}" — Waiter có thể gọi món trở lại.`
      );
    } catch (err) {
      setSoldOutTarget(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể cập nhật tình trạng bán của món.');
    } finally {
      setTogglingSoldOut(false);
    }
  }

  return (
    <div className="space-y-5">
      {/* Đầu trang & Nút thêm món */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Quản Lý Thực Đơn (MH-B4)
              </h2>
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-amber-100 text-amber-900 border border-amber-300 tabular-nums">
                {counts.active} đang bán • {counts.inactive} đã ẩn
              </span>
              {counts.soldOut > 0 && (
                <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-rose-100 text-rose-900 border border-rose-300 tabular-nums">
                  {counts.soldOut} hết hàng
                </span>
              )}
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Thêm mới, chỉnh sửa thông tin, báo hết hàng / mở lại món hoặc ẩn các món tạm ngưng khỏi thực đơn Waiter.
            </p>
          </div>

          <button
            type="button"
            onClick={openCreateModal}
            className="min-h-[48px] px-5 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs self-start sm:self-auto cursor-pointer whitespace-nowrap"
          >
            + Thêm món mới
          </button>
        </div>

        {/* Tìm kiếm & Bộ lọc */}
        <div className="flex flex-col md:flex-row gap-3">
          <div className="flex-1">
            <input
              id="chef-menu-search"
              name="chefMenuSearch"
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Tìm tên món ăn, đồ uống..."
              aria-label="Tìm tên món trong thực đơn quản lý"
              className="w-full min-h-[44px] px-3.5 py-2 rounded-xl border border-stone-300 text-sm text-stone-900 placeholder:text-stone-400 focus:outline-none focus:ring-2 focus:ring-amber-400"
            />
          </div>

          <div className="flex flex-wrap gap-2">
            {[
              { id: 'ACTIVE', label: `Đang hiện (${counts.active})` },
              { id: 'SOLD_OUT', label: `Hết hàng (${counts.soldOut})` },
              { id: 'INACTIVE', label: `Đã ẩn (${counts.inactive})` },
              { id: 'ALL', label: `Tất cả (${counts.total})` },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setVisibilityFilter(tab.id)}
                className={`min-h-[44px] px-3.5 py-2 rounded-xl text-xs sm:text-sm font-bold transition cursor-pointer tabular-nums ${
                  visibilityFilter === tab.id
                    ? 'bg-stone-900 text-amber-300 shadow-xs'
                    : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2 overflow-x-auto pb-1">
          <button
            type="button"
            onClick={() => setStationFilter('ALL')}
            className={`min-h-[38px] px-3.5 py-1.5 rounded-xl text-xs font-bold whitespace-nowrap transition cursor-pointer ${
              stationFilter === 'ALL'
                ? 'bg-amber-500 text-stone-950 shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            Mọi trạm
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

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-medium"
        >
          {errorMessage}
        </div>
      )}

      {loading ? (
        <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-sm text-stone-500">
          Đang tải thực đơn nhà hàng...
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 text-center space-y-2">
          <p className="text-base font-bold text-stone-800">Không có món nào khớp bộ lọc</p>
          <p className="text-sm text-stone-500">
            Thử đổi bộ lọc trạm/trạng thái hoặc bấm "+ Thêm món mới" để tạo món.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filteredItems.map((item) => (
            <article
              key={item.id}
              className={`rounded-2xl border p-4 sm:p-5 flex flex-col justify-between gap-4 transition ${
                !item.active
                  ? 'bg-stone-100 border-stone-300 opacity-85'
                  : item.is_sold_out
                    ? 'bg-rose-50/40 border-rose-300 shadow-2xs'
                    : 'bg-white border-stone-200 shadow-2xs'
              }`}
            >
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-bold px-2.5 py-1 rounded-lg bg-amber-50 text-amber-900 border border-amber-200">
                    {item.default_station_id} • {item.station_name}
                  </span>
                  <div className="flex items-center gap-1.5">
                    {!item.active && (
                      <span className="text-xs font-bold px-2.5 py-1 rounded-lg bg-stone-200 text-stone-700 border border-stone-300">
                        Đã ẩn
                      </span>
                    )}
                    {item.is_sold_out && (
                      <span className="text-xs font-bold px-2.5 py-1 rounded-lg bg-rose-50 text-rose-700 border border-rose-200">
                        Hết hàng
                      </span>
                    )}
                  </div>
                </div>

                <h3 className="text-base font-extrabold text-stone-900 leading-snug">
                  {item.name}
                </h3>

                <p className="text-sm font-bold text-amber-800 tabular-nums">
                  {item.price > 0
                    ? `${Number(item.price).toLocaleString('vi-VN')} đ`
                    : 'Không áp giá / Tùy chọn (A4)'}
                </p>
              </div>

              <div className="pt-3 border-t border-stone-200 space-y-2">
                {item.active && (
                  <button
                    type="button"
                    onClick={() => setSoldOutTarget(item)}
                    className={`min-h-[44px] w-full rounded-xl font-extrabold text-sm cursor-pointer transition ${
                      item.is_sold_out
                        ? 'bg-emerald-600 hover:bg-emerald-700 text-white shadow-xs'
                        : 'bg-amber-100 hover:bg-amber-200 border border-amber-300 text-amber-950'
                    }`}
                  >
                    {item.is_sold_out ? '✓ Mở lại món' : 'Hết hàng'}
                  </button>
                )}

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => openEditModal(item)}
                    className="min-h-[44px] flex-1 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-stone-800 font-bold text-sm cursor-pointer"
                  >
                    Sửa món
                  </button>
                  <button
                    type="button"
                    onClick={() => setToggleTarget(item)}
                    className={`min-h-[44px] flex-1 rounded-xl font-bold text-sm cursor-pointer ${
                      item.active
                        ? 'bg-rose-50 hover:bg-rose-100 border border-rose-200 text-rose-700'
                        : 'bg-emerald-600 hover:bg-emerald-700 text-white'
                    }`}
                  >
                    {item.active ? 'Ẩn món' : 'Hiện lại món'}
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}

      {/* Modal Thêm / Sửa món ăn (PB-20) */}
      {editorOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="menu-editor-title"
        >
          <form
            onSubmit={handleSaveForm}
            className="w-full max-w-md rounded-2xl bg-white border border-stone-200 shadow-2xl overflow-hidden"
          >
            <div className="px-6 pt-6 pb-4 space-y-4">
              <h3 id="menu-editor-title" className="text-lg font-extrabold text-stone-900">
                {editingItem ? 'Chỉnh sửa thông tin món' : 'Thêm món mới vào thực đơn'}
              </h3>

              {formError && (
                <div
                  role="alert"
                  className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
                >
                  {formError}
                </div>
              )}

              <div>
                <label
                  htmlFor="menu-form-name"
                  className="block text-xs font-bold uppercase tracking-wide text-stone-700 mb-1"
                >
                  Tên món ăn / đồ uống *
                </label>
                <input
                  id="menu-form-name"
                  name="dishName"
                  type="text"
                  value={formName}
                  onChange={(e) => setFormName(e.target.value)}
                  placeholder="Ví dụ: Cá chỉ vàng nướng than hoa"
                  required
                  className="w-full min-h-[44px] px-3.5 py-2 rounded-xl border border-stone-300 text-sm text-stone-900 focus:outline-none focus:ring-2 focus:ring-amber-400"
                />
              </div>

              <div>
                <label
                  htmlFor="menu-form-station"
                  className="block text-xs font-bold uppercase tracking-wide text-stone-700 mb-1"
                >
                  Trạm chế biến mặc định *
                </label>
                <select
                  id="menu-form-station"
                  name="defaultStationId"
                  value={formStationId}
                  onChange={(e) => setFormStationId(e.target.value)}
                  required
                  className="w-full min-h-[44px] px-3.5 py-2 rounded-xl border border-stone-300 bg-white text-sm font-semibold text-stone-900 focus:outline-none focus:ring-2 focus:ring-amber-400 cursor-pointer"
                >
                  {stations.map((st) => (
                    <option key={st.id} value={st.id}>
                      {st.id} • {st.name}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label
                  htmlFor="menu-form-price"
                  className="block text-xs font-bold uppercase tracking-wide text-stone-700 mb-1"
                >
                  Đơn giá tham khảo (VNĐ — không bắt buộc)
                </label>
                <input
                  id="menu-form-price"
                  name="price"
                  type="number"
                  min={0}
                  step={1000}
                  value={formPrice}
                  onChange={(e) => setFormPrice(e.target.value)}
                  className="w-full min-h-[44px] px-3.5 py-2 rounded-xl border border-stone-300 text-sm text-stone-900 tabular-nums focus:outline-none focus:ring-2 focus:ring-amber-400"
                />
              </div>
            </div>

            <div className="px-6 py-4 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-3">
              <button
                type="button"
                disabled={saving}
                onClick={() => setEditorOpen(false)}
                className="min-h-[48px] px-5 rounded-xl border border-stone-300 bg-white text-stone-700 font-semibold text-sm hover:bg-stone-100 cursor-pointer disabled:opacity-50"
              >
                Huỷ bỏ
              </button>
              <button
                type="submit"
                disabled={saving}
                className="min-h-[48px] px-6 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {saving ? 'Đang lưu...' : 'Lưu'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Modal xác nhận Ẩn / Khôi phục món */}
      <ConfirmModal
        open={Boolean(toggleTarget)}
        title={toggleTarget?.active ? 'Xác nhận ẩn món' : 'Xác nhận hiện lại món'}
        message={
          toggleTarget?.active
            ? `Ẩn món "${toggleTarget?.name}" khỏi danh sách gọi món của nhân viên phục vụ?`
            : `Khôi phục món "${toggleTarget?.name}" để nhân viên phục vụ có thể gọi món trở lại?`
        }
        confirmText={toggleTarget?.active ? 'Ẩn món' : 'Hiện lại món'}
        cancelText="Huỷ bỏ"
        variant={toggleTarget?.active ? 'danger' : 'success'}
        loading={toggling}
        onCancel={() => !toggling && setToggleTarget(null)}
        onConfirm={handleConfirmToggleActive}
      />

      {/* Modal xác nhận Báo hết hàng / Mở lại món (PB-37 / R03) */}
      <ConfirmModal
        open={Boolean(soldOutTarget)}
        title={soldOutTarget?.is_sold_out ? 'Xác nhận mở bán lại món' : 'Xác nhận báo hết hàng'}
        message={
          soldOutTarget?.is_sold_out
            ? `Mở bán lại món "${soldOutTarget?.name}" để nhân viên phục vụ có thể chọn lại ngay?`
            : `Đánh dấu "${soldOutTarget?.name}" đã hết hàng? Waiter sẽ bị khóa chọn món này, còn các order đã xác nhận trước đó không bị ảnh hưởng (R03).`
        }
        confirmText={soldOutTarget?.is_sold_out ? 'Mở lại món' : 'Báo hết hàng'}
        cancelText="Huỷ bỏ"
        variant={soldOutTarget?.is_sold_out ? 'success' : 'danger'}
        loading={togglingSoldOut}
        onCancel={() => !togglingSoldOut && setSoldOutTarget(null)}
        onConfirm={handleConfirmToggleSoldOut}
      />
    </div>
  );
}
