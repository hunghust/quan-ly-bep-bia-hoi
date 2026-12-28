import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import {
  adjustIngredientStock,
  createIngredient,
  deleteIngredient,
  getIngredientMovements,
  getIngredients,
  receiveIngredientStock,
  updateIngredient,
} from '../services/api';
import { parseServerTimestamp } from '../utils/time';

const EMPTY_FORM = {
  id: null,
  name: '',
  unit: '',
  min_threshold: '0',
  stock_qty: '0',
};

const MOVEMENT_META = {
  import: { label: 'Nhập kho', badge: 'bg-emerald-50 text-emerald-800 border-emerald-200' },
  consume: { label: 'Tiêu hao BOM', badge: 'bg-amber-50 text-amber-900 border-amber-200' },
  adjust: { label: 'Điều chỉnh', badge: 'bg-sky-50 text-sky-900 border-sky-200' },
  stocktake: { label: 'Kiểm kê', badge: 'bg-indigo-50 text-indigo-900 border-indigo-200' },
};

function formatDateTimeVi(value) {
  const date = parseServerTimestamp(value);
  if (!date) return '—';
  return date.toLocaleString('vi-VN', {
    hour: '2-digit',
    minute: '2-digit',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  });
}

function formatQty(value) {
  const num = Number(value ?? 0);
  if (!Number.isFinite(num)) return '0';
  return num.toLocaleString('vi-VN', { maximumFractionDigits: 4 });
}

/**
 * Màn hình Bếp trưởng MH-B5: Quản lý danh mục nguyên liệu kho (PB-32, PB-39, PB-40).
 * - Thêm mới nguyên liệu (kèm tồn ban đầu, tự ghi StockMovement 'import' nếu > 0).
 * - Nhập kho (receiveStock), Điều chỉnh tồn kèm lý do (adjustStock) và xem lịch sử StockMovement (R06, R08).
 * - Chặn xoá nguyên liệu đang dùng trong BOM hoặc đã có lịch sử kho (409 Conflict).
 */
export default function HeadChefIngredientsScreen({
  onStatusMessage,
  onSelectPage,
  onAuthExpired,
}) {
  const [ingredients, setIngredients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [stockFilter, setStockFilter] = useState('ALL');
  const [errorMessage, setErrorMessage] = useState('');

  // Form modal state
  const [formOpen, setFormOpen] = useState(false);
  const [formData, setFormData] = useState(EMPTY_FORM);
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);

  // Delete modal state
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [deleting, setDeleting] = useState(false);

  // Stock Receive modal state (PB-39)
  const [receiveTarget, setReceiveTarget] = useState(null);
  const [receiveQty, setReceiveQty] = useState('');
  const [receiveNote, setReceiveNote] = useState('');
  const [receiveError, setReceiveError] = useState('');
  const [receiving, setReceiving] = useState(false);

  // Stock Adjust modal state (PB-40)
  const [adjustTarget, setAdjustTarget] = useState(null);
  const [adjustNewQty, setAdjustNewQty] = useState('');
  const [adjustReason, setAdjustReason] = useState('');
  const [adjustError, setAdjustError] = useState('');
  const [adjusting, setAdjusting] = useState(false);

  // Stock Movement History modal state (R08)
  const [historyTarget, setHistoryTarget] = useState(null);
  const [historyRows, setHistoryRows] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState('');

  const loadIngredients = useCallback(
    async (isActive = () => true) => {
      try {
        const rows = await getIngredients();
        if (isActive() && Array.isArray(rows)) {
          setIngredients(rows);
        }
        if (isActive()) setErrorMessage('');
      } catch (err) {
        if (!isActive()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải danh mục nguyên liệu.');
      } finally {
        if (isActive()) setLoading(false);
      }
    },
    [onAuthExpired]
  );

  useEffect(() => {
    let active = true;
    async function init() {
      await loadIngredients(() => active);
    }
    init();
    return () => {
      active = false;
    };
  }, [loadIngredients]);

  const filteredIngredients = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return ingredients.filter((it) => {
      if (stockFilter === 'LOW' && !it.is_low_stock) return false;
      if (q && !it.name.toLowerCase().includes(q) && !it.unit.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [ingredients, searchQuery, stockFilter]);

  const lowStockItems = useMemo(
    () => ingredients.filter((it) => it.is_low_stock),
    [ingredients]
  );

  const stats = useMemo(() => {
    return {
      total: ingredients.length,
      lowStock: lowStockItems.length,
      negativeStock: ingredients.filter((it) => Number(it.stock_qty) < 0).length,
      linkedBom: ingredients.filter((it) => it.bom_dish_count > 0).length,
    };
  }, [ingredients, lowStockItems.length]);

  function openCreateModal() {
    setFormData(EMPTY_FORM);
    setFormError('');
    setFormOpen(true);
  }

  function openEditModal(item) {
    setFormData({
      id: item.id,
      name: item.name,
      unit: item.unit,
      min_threshold: String(item.min_threshold ?? 0),
      stock_qty: String(item.stock_qty ?? 0),
    });
    setFormError('');
    setFormOpen(true);
  }

  function closeFormModal() {
    if (saving) return;
    setFormOpen(false);
    setFormError('');
  }

  async function handleSaveForm(e) {
    e.preventDefault();
    setFormError('');

    const trimmedName = formData.name.trim();
    const trimmedUnit = formData.unit.trim();
    const minThreshold = Number(formData.min_threshold);
    const stockQty = Number(formData.stock_qty);

    if (!trimmedName) {
      setFormError('Vui lòng nhập tên nguyên liệu.');
      return;
    }
    if (!trimmedUnit) {
      setFormError('Vui lòng nhập đơn vị tính (vd: Kg, Lít, Bìa, Chiếc).');
      return;
    }
    if (!Number.isFinite(minThreshold) || minThreshold < 0) {
      setFormError('Ngưỡng tồn tối thiểu phải là số không âm.');
      return;
    }
    if (formData.id === null && (!Number.isFinite(stockQty) || stockQty < 0)) {
      setFormError('Số tồn ban đầu phải là số không âm.');
      return;
    }

    setSaving(true);
    try {
      if (formData.id === null) {
        const created = await createIngredient({
          name: trimmedName,
          unit: trimmedUnit,
          min_threshold: minThreshold,
          stock_qty: stockQty,
        });
        onStatusMessage?.(
          `Đã thêm nguyên liệu "${created.name}" (${created.unit}) với tồn ban đầu ${formatQty(created.stock_qty)}.`
        );
      } else {
        const updated = await updateIngredient(formData.id, {
          name: trimmedName,
          unit: trimmedUnit,
          min_threshold: minThreshold,
        });
        onStatusMessage?.(`Đã cập nhật nguyên liệu "${updated.name}".`);
      }

      setFormOpen(false);
      await loadIngredients();
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setFormError(err?.message || 'Không thể lưu thông tin nguyên liệu.');
    } finally {
      setSaving(false);
    }
  }

  async function handleConfirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    setErrorMessage('');

    try {
      await deleteIngredient(deleteTarget.id);
      onStatusMessage?.(`Đã xoá nguyên liệu "${deleteTarget.name}" khỏi danh mục kho.`);
      setDeleteTarget(null);
      await loadIngredients();
    } catch (err) {
      setDeleteTarget(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể xoá nguyên liệu này.');
    } finally {
      setDeleting(false);
    }
  }

  function openReceiveModal(item) {
    setReceiveTarget(item);
    setReceiveQty('');
    setReceiveNote('');
    setReceiveError('');
  }

  async function handleSubmitReceive(e) {
    e.preventDefault();
    if (!receiveTarget) return;
    setReceiveError('');

    const qty = Number(receiveQty);
    if (!Number.isFinite(qty) || qty <= 0) {
      setReceiveError('Số lượng nhập kho phải lớn hơn 0.');
      return;
    }

    setReceiving(true);
    try {
      const res = await receiveIngredientStock(receiveTarget.id, {
        qty,
        note: receiveNote.trim() || null,
      });
      const resetNote = res?.low_alert_reset
        ? ' • Đã đạt ngưỡng, đặt lại cảnh báo tồn thấp (R06).'
        : '';
      onStatusMessage?.(
        `Đã nhập +${formatQty(qty)} ${receiveTarget.unit} "${receiveTarget.name}" (tồn mới: ${formatQty(res?.new_stock_qty)} ${receiveTarget.unit})${resetNote}`
      );
      setReceiveTarget(null);
      await loadIngredients();
    } catch (err) {
      if (err?.status === 401) {
        setReceiveTarget(null);
        onAuthExpired?.();
        return;
      }
      setReceiveError(err?.message || 'Không thể thực hiện nhập kho.');
    } finally {
      setReceiving(false);
    }
  }

  function openAdjustModal(item) {
    setAdjustTarget(item);
    setAdjustNewQty(String(item.stock_qty ?? 0));
    setAdjustReason('');
    setAdjustError('');
  }

  async function handleSubmitAdjust(e) {
    e.preventDefault();
    if (!adjustTarget) return;
    setAdjustError('');

    const nextQty = Number(adjustNewQty);
    if (!Number.isFinite(nextQty) || nextQty < 0) {
      setAdjustError('Số tồn kho sau điều chỉnh phải là số không âm.');
      return;
    }
    if (!adjustReason.trim()) {
      setAdjustError('Bắt buộc nhập lý do điều chỉnh tồn kho.');
      return;
    }
    if (Number(nextQty.toFixed(4)) === Number(Number(adjustTarget.stock_qty).toFixed(4))) {
      setAdjustError('Số tồn mới trùng với tồn hiện tại; không có thay đổi để lưu.');
      return;
    }

    setAdjusting(true);
    try {
      const res = await adjustIngredientStock(adjustTarget.id, {
        new_stock_qty: nextQty,
        reason: adjustReason.trim(),
      });
      const delta = Number(res?.movement?.qty_delta ?? 0);
      const deltaStr = `${delta > 0 ? '+' : ''}${formatQty(delta)}`;
      const resetNote = res?.low_alert_reset
        ? ' • Đã đạt ngưỡng, đặt lại cảnh báo tồn thấp (R06).'
        : '';
      onStatusMessage?.(
        `Đã điều chỉnh "${adjustTarget.name}" (${deltaStr} ${adjustTarget.unit}) → tồn mới: ${formatQty(res?.new_stock_qty)} ${adjustTarget.unit}${resetNote}`
      );
      setAdjustTarget(null);
      await loadIngredients();
    } catch (err) {
      if (err?.status === 401) {
        setAdjustTarget(null);
        onAuthExpired?.();
        return;
      }
      setAdjustError(err?.message || 'Không thể điều chỉnh tồn kho.');
    } finally {
      setAdjusting(false);
    }
  }

  async function openHistoryModal(item) {
    setHistoryTarget(item);
    setHistoryRows([]);
    setHistoryError('');
    setHistoryLoading(true);
    try {
      const rows = await getIngredientMovements(item.id, 50);
      setHistoryRows(Array.isArray(rows) ? rows : []);
    } catch (err) {
      if (err?.status === 401) {
        setHistoryTarget(null);
        onAuthExpired?.();
        return;
      }
      setHistoryError(err?.message || 'Không thể tải lịch sử biến động kho.');
    } finally {
      setHistoryLoading(false);
    }
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Danh Mục Nguyên Liệu (MH-B5)
              </h2>
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-amber-100 text-amber-900 border border-amber-300 tabular-nums">
                {stats.total} nguyên liệu
              </span>
              {stats.lowStock > 0 && (
                <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-rose-100 text-rose-900 border border-rose-300 tabular-nums">
                  {stats.lowStock} sắp dưới ngưỡng
                </span>
              )}
              <span className="text-xs font-bold px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200 tabular-nums">
                {stats.linkedBom} gắn BOM
              </span>
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Quản lý danh mục, nhập kho, điều chỉnh tồn kèm lý do và theo dõi lịch sử biến động (R06, R08).
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {onSelectPage && (
              <>
                <button
                  type="button"
                  onClick={() => onSelectPage('chef_bom')}
                  className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer"
                >
                  Định mức BOM →
                </button>
                <button
                  type="button"
                  onClick={() => onSelectPage('chef_stocktake')}
                  className="min-h-[44px] px-4 rounded-xl border border-indigo-300 bg-indigo-50 hover:bg-indigo-100 text-xs sm:text-sm font-bold text-indigo-900 cursor-pointer"
                >
                  Kiểm kê kho →
                </button>
              </>
            )}
            <button
              type="button"
              onClick={openCreateModal}
              className="min-h-[44px] px-4 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-xs sm:text-sm shadow-xs cursor-pointer"
            >
              + Thêm nguyên liệu
            </button>
          </div>
        </div>

        <div className="flex flex-col sm:flex-row gap-3">
          <input
            id="ingredient-search"
            name="ingredientSearch"
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Tìm nguyên liệu theo tên hoặc đơn vị..."
            aria-label="Tìm nguyên liệu"
            className="flex-1 min-h-[42px] px-3.5 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
          />
          <div className="flex flex-wrap gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setStockFilter('ALL')}
              className={`min-h-[42px] px-3.5 rounded-xl text-xs sm:text-sm font-bold cursor-pointer tabular-nums ${
                stockFilter === 'ALL'
                  ? 'bg-stone-900 text-amber-300 shadow-xs'
                  : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
              }`}
            >
              Tất cả ({stats.total})
            </button>
            <button
              type="button"
              onClick={() => setStockFilter('LOW')}
              className={`min-h-[42px] px-3.5 rounded-xl text-xs sm:text-sm font-bold cursor-pointer tabular-nums border ${
                stockFilter === 'LOW'
                  ? 'bg-rose-600 text-white border-rose-700 shadow-xs'
                  : stats.lowStock > 0
                    ? 'bg-rose-50 text-rose-800 border-rose-300 hover:bg-rose-100'
                    : 'bg-stone-100 text-stone-600 border-stone-200 hover:bg-stone-200'
              }`}
            >
              Sắp hết ({stats.lowStock})
            </button>
            <button
              type="button"
              onClick={() => loadIngredients()}
              className="min-h-[42px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-50 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer shrink-0"
            >
              Làm mới
            </button>
          </div>
        </div>
      </div>

      {/* Khu vực Nguyên liệu sắp hết / Âm kho (PB-43 / R05 / R06) */}
      {lowStockItems.length > 0 && (
        <section
          aria-live="polite"
          className="rounded-2xl bg-rose-50 border-2 border-rose-300 p-4 sm:p-5 shadow-2xs space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm sm:text-base font-extrabold text-rose-900">
                ⚠ Nguyên liệu sắp hết cần nhập thêm ({lowStockItems.length})
              </h3>
              <p className="text-xs text-rose-800">
                {stats.negativeStock > 0
                  ? `Có ${stats.negativeStock} nguyên liệu đang bị âm kho (R05). `
                  : ''}
                Bấm &quot;Nhập kho ngay&quot; để bổ sung và tự đặt lại cảnh báo khi đạt ngưỡng (R06).
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2.5">
            {lowStockItems.map((it) => {
              const isNegative = Number(it.stock_qty) < 0;
              return (
                <div
                  key={`low-${it.id}`}
                  className={`rounded-xl bg-white border p-3 flex items-center justify-between gap-2 ${
                    isNegative ? 'border-rose-500 ring-1 ring-rose-300' : 'border-rose-200'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-bold text-stone-900 truncate">
                        {it.name}
                      </span>
                      <span
                        className={`text-[10px] font-extrabold px-1.5 py-0.5 rounded border ${
                          isNegative
                            ? 'bg-rose-600 text-white border-rose-700'
                            : 'bg-rose-100 text-rose-800 border-rose-200'
                        }`}
                      >
                        {isNegative ? 'Âm kho' : 'Sắp hết'}
                      </span>
                    </div>
                    <p className="text-xs text-stone-600 tabular-nums mt-0.5">
                      Còn{' '}
                      <strong className={isNegative ? 'text-rose-700' : 'text-amber-800'}>
                        {formatQty(it.stock_qty)}
                      </strong>{' '}
                      / ngưỡng {formatQty(it.min_threshold)} {it.unit}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => openReceiveModal(it)}
                    className="min-h-[36px] px-3 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-extrabold shrink-0 cursor-pointer"
                  >
                    Nhập kho ngay
                  </button>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-semibold flex items-start justify-between gap-3"
        >
          <span>{errorMessage}</span>
          <button
            type="button"
            onClick={() => setErrorMessage('')}
            className="text-xs font-bold px-2.5 py-1 rounded-lg bg-rose-100 hover:bg-rose-200 text-rose-900 shrink-0 cursor-pointer"
          >
            Đóng
          </button>
        </div>
      )}

      {loading ? (
        <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-sm text-stone-500">
          Đang tải danh mục nguyên liệu...
        </div>
      ) : filteredIngredients.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500">
          Không tìm thấy nguyên liệu phù hợp.
        </div>
      ) : (
        <>
          {/* Bảng Desktop / Tablet lớn */}
          <div className="hidden md:block bg-white rounded-2xl border border-stone-200 shadow-2xs overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-stone-50 border-b border-stone-200 text-xs uppercase tracking-wide text-stone-600">
                  <th className="py-3 px-4 font-extrabold">Nguyên liệu</th>
                  <th className="py-3 px-4 font-extrabold">Đơn vị</th>
                  <th className="py-3 px-4 font-extrabold text-right">Tồn hiện tại</th>
                  <th className="py-3 px-4 font-extrabold text-right">Ngưỡng tối thiểu</th>
                  <th className="py-3 px-4 font-extrabold">Liên kết BOM / Kho</th>
                  <th className="py-3 px-4 font-extrabold text-right">Thao tác</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100 text-sm">
                {filteredIngredients.map((item) => {
                  const dishNames = (item.bom_dishes || []).map((d) => d.name).join(', ');
                  return (
                    <tr key={item.id} className="hover:bg-amber-50/30 transition">
                      <td className="py-3 px-4 font-bold text-stone-900">
                        <div className="flex items-center gap-2">
                          <span>{item.name}</span>
                          {Number(item.stock_qty) < 0 ? (
                            <span className="text-[11px] font-extrabold px-2 py-0.5 rounded bg-rose-600 text-white">
                              Âm kho
                            </span>
                          ) : item.is_low_stock ? (
                            <span className="text-[11px] font-bold px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-200">
                              Sắp hết
                            </span>
                          ) : null}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-stone-700 font-medium">{item.unit}</td>
                      <td
                        className={`py-3 px-4 text-right font-extrabold tabular-nums ${
                          item.is_low_stock ? 'text-rose-700' : 'text-stone-900'
                        }`}
                      >
                        {formatQty(item.stock_qty)}
                      </td>
                      <td className="py-3 px-4 text-right text-stone-700 font-semibold tabular-nums">
                        {formatQty(item.min_threshold)}
                      </td>
                      <td className="py-3 px-4 text-xs">
                        <div className="flex flex-wrap gap-1.5" title={dishNames || undefined}>
                          {item.bom_dish_count > 0 ? (
                            <span className="font-bold px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200">
                              BOM: {item.bom_dish_count} món
                            </span>
                          ) : (
                            <span className="font-semibold px-2 py-0.5 rounded bg-stone-100 text-stone-600">
                              Chưa gắn BOM
                            </span>
                          )}
                          {item.movement_count > 0 && (
                            <span className="font-semibold px-2 py-0.5 rounded bg-sky-50 text-sky-800 border border-sky-200">
                              {item.movement_count} giao dịch
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-right whitespace-nowrap space-x-1.5">
                        <button
                          type="button"
                          onClick={() => openReceiveModal(item)}
                          className="min-h-[36px] px-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-xs font-bold text-white cursor-pointer"
                        >
                          Nhập kho
                        </button>
                        <button
                          type="button"
                          onClick={() => openAdjustModal(item)}
                          className="min-h-[36px] px-2.5 rounded-lg border border-sky-300 bg-sky-50 hover:bg-sky-100 text-xs font-bold text-sky-900 cursor-pointer"
                        >
                          Điều chỉnh
                        </button>
                        <button
                          type="button"
                          onClick={() => openHistoryModal(item)}
                          className="min-h-[36px] px-2.5 rounded-lg border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs font-bold text-stone-700 cursor-pointer"
                        >
                          Lịch sử
                        </button>
                        <button
                          type="button"
                          onClick={() => openEditModal(item)}
                          className="min-h-[36px] px-2.5 rounded-lg border border-stone-300 bg-white hover:bg-stone-100 text-xs font-bold text-stone-800 cursor-pointer"
                        >
                          Sửa
                        </button>
                        <button
                          type="button"
                          onClick={() => setDeleteTarget(item)}
                          className="min-h-[36px] px-2.5 rounded-lg border border-rose-200 bg-rose-50 hover:bg-rose-100 text-xs font-bold text-rose-700 cursor-pointer"
                        >
                          Xoá
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Thẻ Mobile */}
          <div className="grid grid-cols-1 gap-3 md:hidden">
            {filteredIngredients.map((item) => (
              <article
                key={item.id}
                className={`rounded-2xl border bg-white p-4 shadow-2xs space-y-3 ${
                  item.is_low_stock ? 'border-rose-300' : 'border-stone-200'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="text-base font-bold text-stone-900">{item.name}</h3>
                    <p className="text-xs text-stone-500">Đơn vị: {item.unit}</p>
                  </div>
                  {Number(item.stock_qty) < 0 ? (
                    <span className="text-[11px] font-extrabold px-2 py-0.5 rounded bg-rose-600 text-white shrink-0">
                      Âm kho
                    </span>
                  ) : item.is_low_stock ? (
                    <span className="text-[11px] font-bold px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-200 shrink-0">
                      Sắp hết
                    </span>
                  ) : null}
                </div>

                <div className="grid grid-cols-2 gap-2 rounded-xl bg-stone-50 border border-stone-200 p-2.5 text-xs">
                  <div>
                    <p className="text-stone-500">Tồn hiện tại</p>
                    <p
                      className={`text-sm font-extrabold tabular-nums ${
                        item.is_low_stock ? 'text-rose-700' : 'text-stone-900'
                      }`}
                    >
                      {formatQty(item.stock_qty)} {item.unit}
                    </p>
                  </div>
                  <div>
                    <p className="text-stone-500">Ngưỡng tối thiểu</p>
                    <p className="text-sm font-bold text-stone-800 tabular-nums">
                      {formatQty(item.min_threshold)} {item.unit}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap gap-1.5 text-xs">
                  {item.bom_dish_count > 0 ? (
                    <span className="font-bold px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200">
                      BOM: {item.bom_dish_count} món
                    </span>
                  ) : (
                    <span className="font-semibold px-2 py-0.5 rounded bg-stone-100 text-stone-600">
                      Chưa gắn BOM
                    </span>
                  )}
                  {item.movement_count > 0 && (
                    <span className="font-semibold px-2 py-0.5 rounded bg-sky-50 text-sky-800 border border-sky-200">
                      {item.movement_count} giao dịch
                    </span>
                  )}
                </div>

                <div className="space-y-2 pt-2 border-t border-stone-100">
                  <div className="grid grid-cols-3 gap-2">
                    <button
                      type="button"
                      onClick={() => openReceiveModal(item)}
                      className="min-h-[42px] rounded-xl bg-emerald-600 hover:bg-emerald-700 text-xs font-bold text-white cursor-pointer"
                    >
                      Nhập kho
                    </button>
                    <button
                      type="button"
                      onClick={() => openAdjustModal(item)}
                      className="min-h-[42px] rounded-xl border border-sky-300 bg-sky-50 hover:bg-sky-100 text-xs font-bold text-sky-900 cursor-pointer"
                    >
                      Điều chỉnh
                    </button>
                    <button
                      type="button"
                      onClick={() => openHistoryModal(item)}
                      className="min-h-[42px] rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs font-bold text-stone-700 cursor-pointer"
                    >
                      Lịch sử
                    </button>
                  </div>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => openEditModal(item)}
                      className="flex-1 min-h-[40px] rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-xs font-bold text-stone-800 cursor-pointer"
                    >
                      Sửa thông tin
                    </button>
                    <button
                      type="button"
                      onClick={() => setDeleteTarget(item)}
                      className="flex-1 min-h-[40px] rounded-xl border border-rose-200 bg-rose-50 hover:bg-rose-100 text-xs font-bold text-rose-700 cursor-pointer"
                    >
                      Xoá
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        </>
      )}

      {/* Modal thêm / sửa nguyên liệu */}
      {formOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-3"
          role="dialog"
          aria-modal="true"
          aria-labelledby="ingredient-form-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) closeFormModal();
          }}
        >
          <form
            onSubmit={handleSaveForm}
            className="w-full max-w-md rounded-2xl bg-white border border-stone-200 shadow-2xl overflow-hidden"
          >
            <div className="px-5 py-4 bg-stone-50 border-b border-stone-200 flex items-center justify-between gap-2">
              <h3 id="ingredient-form-title" className="text-base sm:text-lg font-extrabold text-stone-900">
                {formData.id === null ? 'Thêm nguyên liệu mới' : 'Chỉnh sửa nguyên liệu'}
              </h3>
              <button
                type="button"
                disabled={saving}
                onClick={closeFormModal}
                className="text-xs font-bold px-2.5 py-1.5 rounded-lg text-stone-600 hover:bg-stone-200 cursor-pointer"
              >
                Đóng
              </button>
            </div>

            <div className="p-5 space-y-4">
              {formError && (
                <div
                  role="alert"
                  className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
                >
                  {formError}
                </div>
              )}

              <div>
                <label htmlFor="ing-name" className="block text-xs font-bold text-stone-700 mb-1">
                  Tên nguyên liệu *
                </label>
                <input
                  id="ing-name"
                  type="text"
                  value={formData.name}
                  maxLength={120}
                  onChange={(e) => setFormData((prev) => ({ ...prev, name: e.target.value }))}
                  placeholder="vd: Dải lợn tươi"
                  className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
                />
              </div>

              <div>
                <label htmlFor="ing-unit" className="block text-xs font-bold text-stone-700 mb-1">
                  Đơn vị tính *
                </label>
                <input
                  id="ing-unit"
                  type="text"
                  value={formData.unit}
                  maxLength={30}
                  onChange={(e) => setFormData((prev) => ({ ...prev, unit: e.target.value }))}
                  placeholder="vd: Kg, Lít, Bìa, Chiếc"
                  className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="ing-threshold" className="block text-xs font-bold text-stone-700 mb-1">
                    Ngưỡng tồn tối thiểu
                  </label>
                  <input
                    id="ing-threshold"
                    type="number"
                    min="0"
                    step="any"
                    value={formData.min_threshold}
                    onChange={(e) =>
                      setFormData((prev) => ({ ...prev, min_threshold: e.target.value }))
                    }
                    className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-amber-400"
                  />
                </div>

                <div>
                  <label htmlFor="ing-stock" className="block text-xs font-bold text-stone-700 mb-1">
                    {formData.id === null ? 'Số tồn ban đầu' : 'Tồn hiện tại (chỉ xem)'}
                  </label>
                  <input
                    id="ing-stock"
                    type="number"
                    min="0"
                    step="any"
                    disabled={formData.id !== null}
                    value={formData.stock_qty}
                    onChange={(e) =>
                      setFormData((prev) => ({ ...prev, stock_qty: e.target.value }))
                    }
                    className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm tabular-nums disabled:bg-stone-100 disabled:text-stone-500 focus:outline-none focus:ring-2 focus:ring-amber-400"
                  />
                </div>
              </div>

              <p className="text-xs text-stone-500">
                {formData.id === null
                  ? 'Nếu nhập số tồn ban đầu > 0, hệ thống sẽ tự ghi nhận một dòng biến động kho loại "import" (R08).'
                  : 'Để thay đổi số lượng tồn kho, hãy sử dụng nút "Nhập kho" hoặc "Điều chỉnh" ở danh sách bên ngoài để luôn lưu lịch sử (R08).'}
              </p>
            </div>

            <div className="px-5 py-3.5 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-2.5">
              <button
                type="button"
                disabled={saving}
                onClick={closeFormModal}
                className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-sm font-semibold text-stone-700 cursor-pointer"
              >
                Huỷ bỏ
              </button>
              <button
                type="submit"
                disabled={saving}
                className="min-h-[44px] px-5 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {saving ? 'Đang lưu...' : formData.id === null ? 'Thêm nguyên liệu' : 'Lưu thay đổi'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Modal xác nhận xoá */}
      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Xác nhận xoá nguyên liệu"
        message={
          deleteTarget
            ? deleteTarget.bom_dish_count > 0
              ? `Nguyên liệu "${deleteTarget.name}" hiện đang gắn trong BOM của ${deleteTarget.bom_dish_count} món — bạn vẫn muốn thử xoá để kiểm tra ràng buộc?`
              : `Bạn có chắc chắn muốn xoá nguyên liệu "${deleteTarget.name}" khỏi danh mục kho?`
            : ''
        }
        confirmText="Xoá nguyên liệu"
        cancelText="Huỷ bỏ"
        variant="danger"
        loading={deleting}
        onCancel={() => !deleting && setDeleteTarget(null)}
        onConfirm={handleConfirmDelete}
      />

      {/* Modal Nhập kho nguyên liệu (PB-39) */}
      {receiveTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-3"
          role="dialog"
          aria-modal="true"
          aria-labelledby="receive-stock-title"
          onClick={(e) => {
            if (e.target === e.currentTarget && !receiving) setReceiveTarget(null);
          }}
        >
          <form
            onSubmit={handleSubmitReceive}
            className="w-full max-w-md rounded-2xl bg-white border border-stone-200 shadow-2xl overflow-hidden"
          >
            <div className="px-5 py-4 bg-stone-50 border-b border-stone-200 flex items-center justify-between gap-2">
              <h3 id="receive-stock-title" className="text-base sm:text-lg font-extrabold text-stone-900">
                Nhập kho — {receiveTarget.name}
              </h3>
              <button
                type="button"
                disabled={receiving}
                onClick={() => setReceiveTarget(null)}
                className="text-xs font-bold px-2.5 py-1.5 rounded-lg text-stone-600 hover:bg-stone-200 cursor-pointer"
              >
                Đóng
              </button>
            </div>

            <div className="p-5 space-y-4">
              {receiveError && (
                <div
                  role="alert"
                  className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
                >
                  {receiveError}
                </div>
              )}

              <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 text-xs sm:text-sm flex items-center justify-between">
                <span className="text-stone-600">Tồn hiện tại / Ngưỡng tối thiểu:</span>
                <span className="font-extrabold text-stone-900 tabular-nums">
                  {formatQty(receiveTarget.stock_qty)} / {formatQty(receiveTarget.min_threshold)}{' '}
                  {receiveTarget.unit}
                </span>
              </div>

              <div>
                <label htmlFor="receive-qty" className="block text-xs font-bold text-stone-700 mb-1">
                  Số lượng nhập thêm ({receiveTarget.unit}) *
                </label>
                <input
                  id="receive-qty"
                  name="receiveQty"
                  type="number"
                  min="0.0001"
                  step="any"
                  value={receiveQty}
                  onChange={(e) => setReceiveQty(e.target.value)}
                  placeholder={`vd: 10 (${receiveTarget.unit})`}
                  className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-emerald-500"
                />
              </div>

              <div>
                <label htmlFor="receive-note" className="block text-xs font-bold text-stone-700 mb-1">
                  Ghi chú / Số phiếu nhập (tùy chọn)
                </label>
                <input
                  id="receive-note"
                  name="receiveNote"
                  type="text"
                  maxLength={250}
                  value={receiveNote}
                  onChange={(e) => setReceiveNote(e.target.value)}
                  placeholder="vd: Phiếu giao hàng sáng #102"
                  className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
                />
              </div>

              {Number(receiveQty) > 0 && (
                <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 text-xs sm:text-sm text-emerald-950 space-y-1">
                  <p className="font-bold tabular-nums">
                    Xem trước tồn mới: {formatQty(receiveTarget.stock_qty)} +{' '}
                    {formatQty(receiveQty)} ={' '}
                    {formatQty(Number(receiveTarget.stock_qty) + Number(receiveQty))}{' '}
                    {receiveTarget.unit}
                  </p>
                  {receiveTarget.low_alerted &&
                    Number(receiveTarget.stock_qty) + Number(receiveQty) >=
                      Number(receiveTarget.min_threshold) && (
                      <p className="text-xs font-semibold text-emerald-800">
                        ✓ Tồn sẽ đạt lại ngưỡng — tự động đặt lại cảnh báo tồn thấp (R06).
                      </p>
                    )}
                </div>
              )}
            </div>

            <div className="px-5 py-3.5 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-2.5">
              <button
                type="button"
                disabled={receiving}
                onClick={() => setReceiveTarget(null)}
                className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-sm font-semibold text-stone-700 cursor-pointer"
              >
                Huỷ bỏ
              </button>
              <button
                type="submit"
                disabled={receiving}
                className="min-h-[44px] px-5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {receiving ? 'Đang nhập kho...' : 'Xác nhận nhập kho'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Modal Điều chỉnh tồn kho thủ công (PB-40) */}
      {adjustTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-3"
          role="dialog"
          aria-modal="true"
          aria-labelledby="adjust-stock-title"
          onClick={(e) => {
            if (e.target === e.currentTarget && !adjusting) setAdjustTarget(null);
          }}
        >
          <form
            onSubmit={handleSubmitAdjust}
            className="w-full max-w-md rounded-2xl bg-white border border-stone-200 shadow-2xl overflow-hidden"
          >
            <div className="px-5 py-4 bg-stone-50 border-b border-stone-200 flex items-center justify-between gap-2">
              <h3 id="adjust-stock-title" className="text-base sm:text-lg font-extrabold text-stone-900">
                Điều chỉnh tồn — {adjustTarget.name}
              </h3>
              <button
                type="button"
                disabled={adjusting}
                onClick={() => setAdjustTarget(null)}
                className="text-xs font-bold px-2.5 py-1.5 rounded-lg text-stone-600 hover:bg-stone-200 cursor-pointer"
              >
                Đóng
              </button>
            </div>

            <div className="p-5 space-y-4">
              {adjustError && (
                <div
                  role="alert"
                  className="rounded-xl bg-rose-50 border border-rose-300 px-3.5 py-2.5 text-xs sm:text-sm text-rose-900 font-semibold"
                >
                  {adjustError}
                </div>
              )}

              <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 text-xs sm:text-sm flex items-center justify-between">
                <span className="text-stone-600">Tồn hệ thống hiện tại:</span>
                <span className="font-extrabold text-stone-900 tabular-nums">
                  {formatQty(adjustTarget.stock_qty)} {adjustTarget.unit}
                </span>
              </div>

              <div>
                <label htmlFor="adjust-new-qty" className="block text-xs font-bold text-stone-700 mb-1">
                  Số tồn kho mới ({adjustTarget.unit}) *
                </label>
                <input
                  id="adjust-new-qty"
                  name="adjustNewQty"
                  type="number"
                  min="0"
                  step="any"
                  value={adjustNewQty}
                  onChange={(e) => setAdjustNewQty(e.target.value)}
                  className="w-full min-h-[44px] px-3.5 rounded-xl border border-stone-300 text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-sky-500"
                />
              </div>

              <div>
                <label htmlFor="adjust-reason" className="block text-xs font-bold text-stone-700 mb-1">
                  Lý do điều chỉnh *
                </label>
                <textarea
                  id="adjust-reason"
                  name="adjustReason"
                  rows={2}
                  maxLength={250}
                  value={adjustReason}
                  onChange={(e) => setAdjustReason(e.target.value)}
                  placeholder="vd: Hỏng do bảo quản lạnh / đính chính nhập nhầm số liệu..."
                  className="w-full px-3.5 py-2.5 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-sky-500"
                />
              </div>

              {adjustNewQty !== '' && Number.isFinite(Number(adjustNewQty)) && (
                <div className="rounded-xl bg-sky-50 border border-sky-200 p-3 text-xs sm:text-sm text-sky-950 font-bold tabular-nums">
                  Chênh lệch ghi nhận:{' '}
                  {Number(adjustNewQty) - Number(adjustTarget.stock_qty) > 0 ? '+' : ''}
                  {formatQty(Number(adjustNewQty) - Number(adjustTarget.stock_qty))}{' '}
                  {adjustTarget.unit}
                </div>
              )}
            </div>

            <div className="px-5 py-3.5 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-2.5">
              <button
                type="button"
                disabled={adjusting}
                onClick={() => setAdjustTarget(null)}
                className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-sm font-semibold text-stone-700 cursor-pointer"
              >
                Huỷ bỏ
              </button>
              <button
                type="submit"
                disabled={adjusting}
                className="min-h-[44px] px-5 rounded-xl bg-sky-600 hover:bg-sky-700 text-white font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {adjusting ? 'Đang lưu...' : 'Xác nhận điều chỉnh'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Modal Lịch sử biến động kho StockMovement (R08) */}
      {historyTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-3"
          role="dialog"
          aria-modal="true"
          aria-labelledby="stock-history-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) setHistoryTarget(null);
          }}
        >
          <div className="w-full max-w-2xl max-h-[85vh] rounded-2xl bg-white border border-stone-200 shadow-2xl flex flex-col overflow-hidden">
            <div className="px-5 py-4 bg-stone-50 border-b border-stone-200 flex items-center justify-between gap-2">
              <div>
                <h3 id="stock-history-title" className="text-base sm:text-lg font-extrabold text-stone-900">
                  Lịch sử biến động kho — {historyTarget.name}
                </h3>
                <p className="text-xs text-stone-600">
                  Tồn hiện tại: <strong>{formatQty(historyTarget.stock_qty)} {historyTarget.unit}</strong> • Tối đa 50 giao dịch gần nhất
                </p>
              </div>
              <button
                type="button"
                onClick={() => setHistoryTarget(null)}
                className="text-xs font-bold px-3 py-1.5 rounded-lg bg-stone-200/80 hover:bg-stone-300 text-stone-800 cursor-pointer shrink-0"
              >
                Đóng
              </button>
            </div>

            <div className="p-4 sm:p-5 overflow-y-auto flex-1">
              {historyLoading ? (
                <p className="py-8 text-center text-sm text-stone-500">Đang tải lịch sử...</p>
              ) : historyError ? (
                <div role="alert" className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-semibold">
                  {historyError}
                </div>
              ) : historyRows.length === 0 ? (
                <p className="py-8 text-center text-sm text-stone-500">
                  Nguyên liệu này chưa có phát sinh biến động kho nào.
                </p>
              ) : (
                <div className="space-y-2.5">
                  {historyRows.map((mv) => {
                    const meta = MOVEMENT_META[mv.type] || {
                      label: mv.type,
                      badge: 'bg-stone-100 text-stone-700 border-stone-200',
                    };
                    const isPositive = Number(mv.qty_delta) > 0;
                    return (
                      <div
                        key={mv.id}
                        className="rounded-xl border border-stone-200 bg-stone-50/60 p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs sm:text-sm"
                      >
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className={`text-[11px] font-bold px-2 py-0.5 rounded border ${meta.badge}`}>
                              {meta.label}
                            </span>
                            <span className="text-xs text-stone-500 tabular-nums">
                              {formatDateTimeVi(mv.at)}
                            </span>
                            {mv.by_user_name && (
                              <span className="text-xs font-semibold text-stone-700">
                                • {mv.by_user_name}
                              </span>
                            )}
                          </div>
                          {mv.note && <p className="text-stone-700">{mv.note}</p>}
                        </div>
                        <span
                          className={`text-sm font-extrabold tabular-nums shrink-0 ${
                            isPositive ? 'text-emerald-700' : 'text-rose-700'
                          }`}
                        >
                          {isPositive ? '+' : ''}
                          {formatQty(mv.qty_delta)} {mv.unit}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

