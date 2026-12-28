import React, { useCallback, useEffect, useMemo, useState } from 'react';
import ConfirmModal from './ConfirmModal';
import {
  createStocktake,
  getIngredients,
  getStocktake,
  getStocktakes,
  syncStocktake,
} from '../services/api';
import { parseServerTimestamp } from '../utils/time';

function formatQty(value) {
  const num = Number(value ?? 0);
  if (!Number.isFinite(num)) return '0';
  return num.toLocaleString('vi-VN', { maximumFractionDigits: 4 });
}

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

function diffBadgeClass(diff) {
  if (Math.abs(diff) <= 1e-9) return 'bg-stone-100 text-stone-600 border-stone-200';
  return diff > 0
    ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
    : 'bg-rose-50 text-rose-800 border-rose-200';
}

function formatDiff(diff) {
  if (Math.abs(diff) <= 1e-9) return '0 (Khớp)';
  return `${diff > 0 ? '+' : ''}${formatQty(diff)}`;
}

/**
 * Màn hình Bếp trưởng MH-B7: Kiểm kê cuối ngày & Đồng bộ tồn kho (PB-44, PB-45).
 * - Tab 1: Nhập số đếm thực tế, bấm 'Tính toán chênh lệch' và 'Lưu phiên kiểm kê'.
 * - Tab 2: Lịch sử phiên kiểm kê, xem chi tiết bảng chênh lệch và bấm 'Đồng bộ tồn kho' (chỉ 1 lần).
 */
export default function HeadChefStocktakeScreen({
  onStatusMessage,
  onSelectPage,
  onAuthExpired,
}) {
  const [activeTab, setActiveTab] = useState('new');
  const [ingredients, setIngredients] = useState([]);
  const [countedMap, setCountedMap] = useState({});
  const [previewDiffRows, setPreviewDiffRows] = useState(null);

  const [stocktakes, setStocktakes] = useState([]);
  const [selectedStocktakeId, setSelectedStocktakeId] = useState(null);
  const [selectedDetail, setSelectedDetail] = useState(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [loadingInit, setLoadingInit] = useState(true);
  const [saving, setSaving] = useState(false);
  const [syncConfirmTarget, setSyncConfirmTarget] = useState(null);
  const [syncing, setSyncing] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');

  const loadDetail = useCallback(
    async (stocktakeId, isActive = () => true) => {
      if (!stocktakeId) return;
      setLoadingDetail(true);
      try {
        const detail = await getStocktake(stocktakeId);
        if (isActive()) setSelectedDetail(detail);
      } catch (err) {
        if (!isActive()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải chi tiết phiên kiểm kê.');
      } finally {
        if (isActive()) setLoadingDetail(false);
      }
    },
    [onAuthExpired]
  );

  const refreshAll = useCallback(
    async (isActive = () => true, { resetInputs = true } = {}) => {
      try {
        const [ingRows, stRows] = await Promise.all([getIngredients(), getStocktakes()]);
        if (!isActive()) return;
        const safeIng = Array.isArray(ingRows) ? ingRows : [];
        const safeSt = Array.isArray(stRows) ? stRows : [];
        setIngredients(safeIng);
        setStocktakes(safeSt);

        if (resetInputs) {
          const initialCounts = {};
          for (const ing of safeIng) {
            initialCounts[ing.id] = String(ing.stock_qty ?? 0);
          }
          setCountedMap(initialCounts);
          setPreviewDiffRows(null);
        }
        setErrorMessage('');
      } catch (err) {
        if (!isActive()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải dữ liệu kiểm kê kho.');
      } finally {
        if (isActive()) setLoadingInit(false);
      }
    },
    [onAuthExpired]
  );

  useEffect(() => {
    let active = true;
    async function init() {
      await refreshAll(() => active, { resetInputs: true });
    }
    init();
    return () => {
      active = false;
    };
  }, [refreshAll]);

  const unsyncedCount = useMemo(
    () => stocktakes.filter((s) => !s.synced).length,
    [stocktakes]
  );

  const previewSummary = useMemo(() => {
    if (!previewDiffRows) return null;
    const discrepancies = previewDiffRows.filter((r) => Math.abs(r.diff) > 1e-9);
    const shortages = discrepancies.filter((r) => r.diff < 0).length;
    const surpluses = discrepancies.filter((r) => r.diff > 0).length;
    return {
      total: previewDiffRows.length,
      discrepancies: discrepancies.length,
      shortages,
      surpluses,
    };
  }, [previewDiffRows]);

  function handleChangeCounted(ingredientId, value) {
    setErrorMessage('');
    setCountedMap((prev) => ({ ...prev, [ingredientId]: value }));
    setPreviewDiffRows(null);
  }

  function handleResetToSystem() {
    const next = {};
    for (const ing of ingredients) {
      next[ing.id] = String(ing.stock_qty ?? 0);
    }
    setCountedMap(next);
    setPreviewDiffRows(null);
    setErrorMessage('');
  }

  function buildValidatedRows() {
    const rows = [];
    for (const ing of ingredients) {
      const raw = countedMap[ing.id];
      if (raw === '' || raw === undefined || raw === null) {
        setErrorMessage(`Vui lòng nhập số đếm thực tế cho nguyên liệu "${ing.name}".`);
        return null;
      }
      const counted = Number(raw);
      if (!Number.isFinite(counted) || counted < 0) {
        setErrorMessage(`Số đếm thực tế của "${ing.name}" phải là số không âm (>= 0).`);
        return null;
      }
      const systemQty = Number(ing.stock_qty ?? 0);
      const diff = Number((counted - systemQty).toFixed(4));
      rows.push({
        ingredient_id: ing.id,
        ingredient_name: ing.name,
        unit: ing.unit,
        system_qty: systemQty,
        counted_qty: Number(counted.toFixed(4)),
        diff,
      });
    }
    return rows;
  }

  function handleCalculateDiff() {
    setErrorMessage('');
    const rows = buildValidatedRows();
    if (!rows) return;
    setPreviewDiffRows(rows);
  }

  async function handleSaveStocktake() {
    setErrorMessage('');
    const rows = buildValidatedRows();
    if (!rows) return;

    setSaving(true);
    try {
      const payloadLines = rows.map((r) => ({
        ingredient_id: r.ingredient_id,
        counted_qty: r.counted_qty,
      }));
      const saved = await createStocktake(payloadLines);
      await refreshAll(() => true, { resetInputs: true });
      setSelectedStocktakeId(saved.id);
      setSelectedDetail(saved);
      setActiveTab('history');
      onStatusMessage?.(
        `Đã lưu phiên kiểm kê ${saved.code} (${saved.discrepancy_count} mục chênh lệch). Kiểm tra và bấm "Đồng bộ tồn kho" khi sẵn sàng.`
      );
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể lưu phiên kiểm kê.');
    } finally {
      setSaving(false);
    }
  }

  function handleSelectHistoryItem(stId) {
    setSelectedStocktakeId(stId);
    loadDetail(stId);
  }

  async function handleConfirmSync() {
    if (!syncConfirmTarget) return;
    setSyncing(true);
    setErrorMessage('');

    try {
      const res = await syncStocktake(syncConfirmTarget.id);
      setSyncConfirmTarget(null);
      setSelectedDetail(res);
      await refreshAll(() => true, { resetInputs: true });
      onStatusMessage?.(
        `Đã đồng bộ tồn kho theo phiên ${res.code} (${res.synced_movements_count} biến động stocktake được ghi nhận).`
      );
    } catch (err) {
      setSyncConfirmTarget(null);
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể đồng bộ tồn kho theo phiên kiểm kê.');
      if (selectedStocktakeId) loadDetail(selectedStocktakeId);
    } finally {
      setSyncing(false);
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
                Kiểm Kê &amp; Đồng Bộ Hàng Tồn (MH-B7)
              </h2>
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-indigo-100 text-indigo-900 border border-indigo-300 tabular-nums">
                {stocktakes.length} phiên đã lưu
              </span>
              {unsyncedCount > 0 && (
                <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-amber-100 text-amber-900 border border-amber-300 tabular-nums">
                  {unsyncedCount} chưa đồng bộ
                </span>
              )}
            </div>
            <p className="text-sm text-stone-600 mt-0.5">
              Nhập số đếm thực tế cuối ngày để tính hao hụt/chênh lệch, lưu phiên kiểm kê và đồng bộ tồn kho một lần (R06, R08).
            </p>
          </div>

          {onSelectPage && (
            <button
              type="button"
              onClick={() => onSelectPage('chef_ingredients')}
              className="min-h-[44px] px-4 rounded-xl border border-stone-300 bg-stone-50 hover:bg-stone-100 text-xs sm:text-sm font-bold text-stone-700 cursor-pointer self-start sm:self-auto"
            >
              ← Danh mục nguyên liệu
            </button>
          )}
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('new')}
            className={`min-h-[42px] px-4 rounded-xl text-sm font-bold transition cursor-pointer ${
              activeTab === 'new'
                ? 'bg-amber-500 text-stone-950 shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            🧮 Tạo phiên kiểm kê mới
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveTab('history');
              if (!selectedStocktakeId && stocktakes.length > 0) {
                handleSelectHistoryItem(stocktakes[0].id);
              }
            }}
            className={`min-h-[42px] px-4 rounded-xl text-sm font-bold transition cursor-pointer flex items-center gap-2 ${
              activeTab === 'history'
                ? 'bg-stone-900 text-amber-300 shadow-xs'
                : 'bg-stone-100 text-stone-700 hover:bg-stone-200'
            }`}
          >
            <span>📋 Lịch sử phiên kiểm kê</span>
            <span
              className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                activeTab === 'history' ? 'bg-white/20 text-amber-200' : 'bg-white text-stone-800'
              }`}
            >
              {stocktakes.length}
            </span>
          </button>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-sm text-rose-900 font-semibold"
        >
          {errorMessage}
        </div>
      )}

      {loadingInit ? (
        <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-sm text-stone-500">
          Đang tải danh sách nguyên liệu và lịch sử kiểm kê...
        </div>
      ) : activeTab === 'new' ? (
        <div className="space-y-5">
          {/* Bảng nhập số đếm thực tế */}
          <div className="bg-white rounded-2xl border border-stone-200 shadow-2xs overflow-hidden">
            <div className="px-4 sm:px-5 py-3.5 bg-stone-50 border-b border-stone-200 flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm sm:text-base font-extrabold text-stone-900">
                Nhập số đếm thực tế ({ingredients.length} nguyên liệu)
              </h3>
              <button
                type="button"
                onClick={handleResetToSystem}
                className="min-h-[38px] px-3 rounded-lg border border-stone-300 bg-white hover:bg-stone-100 text-xs font-bold text-stone-700 cursor-pointer"
              >
                Đặt lại theo tồn hệ thống
              </button>
            </div>

            {ingredients.length === 0 ? (
              <p className="p-6 text-center text-sm text-stone-500">Chưa có nguyên liệu nào trong kho.</p>
            ) : (
              <>
                <div className="hidden md:block overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="bg-stone-50/70 border-b border-stone-200 text-xs uppercase tracking-wide text-stone-600">
                        <th className="py-3 px-4 font-extrabold">Nguyên liệu</th>
                        <th className="py-3 px-4 font-extrabold">Đơn vị</th>
                        <th className="py-3 px-4 font-extrabold text-right">Tồn hệ thống</th>
                        <th className="py-3 px-4 font-extrabold text-right w-52">Số đếm thực tế</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-stone-100 text-sm">
                      {ingredients.map((ing) => (
                        <tr key={ing.id} className="hover:bg-amber-50/25">
                          <td className="py-3 px-4 font-bold text-stone-900">{ing.name}</td>
                          <td className="py-3 px-4 text-stone-600">{ing.unit}</td>
                          <td className="py-3 px-4 text-right font-bold text-stone-800 tabular-nums">
                            {formatQty(ing.stock_qty)}
                          </td>
                          <td className="py-2.5 px-4 text-right">
                            <input
                              id={`stocktake-input-${ing.id}`}
                              name={`counted-${ing.id}`}
                              type="number"
                              min="0"
                              step="any"
                              value={countedMap[ing.id] ?? ''}
                              onChange={(e) => handleChangeCounted(ing.id, e.target.value)}
                              aria-label={`Số thực tế cho ${ing.name}`}
                              className="w-36 min-h-[40px] px-3 rounded-xl border border-stone-300 text-right text-sm font-bold tabular-nums focus:outline-none focus:ring-2 focus:ring-amber-400"
                            />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* Mobile cards */}
                <div className="divide-y divide-stone-100 md:hidden">
                  {ingredients.map((ing) => (
                    <div key={`m-${ing.id}`} className="p-4 flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-bold text-stone-900 truncate">{ing.name}</p>
                        <p className="text-xs text-stone-600 tabular-nums">
                          Hệ thống: <strong>{formatQty(ing.stock_qty)}</strong> {ing.unit}
                        </p>
                      </div>
                      <input
                        id={`stocktake-mobile-input-${ing.id}`}
                        name={`counted-mobile-${ing.id}`}
                        type="number"
                        min="0"
                        step="any"
                        value={countedMap[ing.id] ?? ''}
                        onChange={(e) => handleChangeCounted(ing.id, e.target.value)}
                        aria-label={`Số thực tế cho ${ing.name}`}
                        className="w-28 min-h-[42px] px-3 rounded-xl border border-stone-300 text-right text-sm font-bold tabular-nums shrink-0 focus:outline-none focus:ring-2 focus:ring-amber-400"
                      />
                    </div>
                  ))}
                </div>
              </>
            )}

            <div className="px-4 sm:px-5 py-4 bg-stone-50 border-t border-stone-200 flex flex-col sm:flex-row sm:justify-end gap-2.5">
              <button
                type="button"
                onClick={handleCalculateDiff}
                className="min-h-[46px] px-5 rounded-xl border border-indigo-300 bg-indigo-50 hover:bg-indigo-100 text-indigo-950 font-extrabold text-sm cursor-pointer"
              >
                Tính toán chênh lệch
              </button>
              <button
                type="button"
                disabled={saving || ingredients.length === 0}
                onClick={handleSaveStocktake}
                className="min-h-[46px] px-6 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-extrabold text-sm shadow-xs cursor-pointer disabled:opacity-50"
              >
                {saving ? 'Đang lưu...' : 'Lưu phiên kiểm kê'}
              </button>
            </div>
          </div>

          {/* Bảng xem trước chênh lệch (PB-44) */}
          {previewDiffRows && previewSummary && (
            <section
              aria-live="polite"
              className="bg-white rounded-2xl border-2 border-indigo-300 p-4 sm:p-5 shadow-xs space-y-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm sm:text-base font-extrabold text-stone-900">
                  Bảng chênh lệch kiểm kê (xem trước trước khi lưu)
                </h3>
                <div className="flex flex-wrap gap-2 text-xs font-bold tabular-nums">
                  <span className="px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200">
                    Tổng: {previewSummary.total}
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-rose-50 text-rose-800 border border-rose-200">
                    Hao hụt: {previewSummary.shortages}
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-800 border border-emerald-200">
                    Dư: {previewSummary.surpluses}
                  </span>
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-sm">
                  <thead>
                    <tr className="bg-stone-50 border-b border-stone-200 text-xs uppercase text-stone-600">
                      <th className="py-2.5 px-3 font-extrabold">Nguyên liệu</th>
                      <th className="py-2.5 px-3 font-extrabold text-right">Tồn hệ thống</th>
                      <th className="py-2.5 px-3 font-extrabold text-right">Thực tế</th>
                      <th className="py-2.5 px-3 font-extrabold text-right">Chênh lệch</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-100">
                    {previewDiffRows.map((r) => (
                      <tr key={`prev-${r.ingredient_id}`}>
                        <td className="py-2.5 px-3 font-bold text-stone-900">
                          {r.ingredient_name}{' '}
                          <span className="text-xs font-normal text-stone-500">({r.unit})</span>
                        </td>
                        <td className="py-2.5 px-3 text-right tabular-nums text-stone-700">
                          {formatQty(r.system_qty)}
                        </td>
                        <td className="py-2.5 px-3 text-right tabular-nums font-bold text-stone-900">
                          {formatQty(r.counted_qty)}
                        </td>
                        <td className="py-2.5 px-3 text-right whitespace-nowrap">
                          <span
                            className={`inline-block whitespace-nowrap text-xs font-extrabold px-2 py-0.5 rounded border tabular-nums ${diffBadgeClass(
                              r.diff
                            )}`}
                          >
                            {formatDiff(r.diff)}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      ) : stocktakes.length === 0 ? (
        <div className="rounded-2xl bg-white border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500">
          Chưa có phiên kiểm kê nào được lưu. Chuyển sang tab &quot;Tạo phiên kiểm kê mới&quot; để bắt đầu.
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Danh sách phiên kiểm kê */}
          <aside className="lg:col-span-5 xl:col-span-4 bg-white rounded-2xl border border-stone-200 p-4 shadow-2xs space-y-2.5">
            <h3 className="text-sm font-extrabold text-stone-900">Danh sách phiên đã lưu</h3>
            <div className="space-y-2 max-h-[60vh] overflow-y-auto pr-1">
              {stocktakes.map((st) => {
                const isSelected = st.id === selectedStocktakeId;
                return (
                  <button
                    key={st.id}
                    type="button"
                    onClick={() => handleSelectHistoryItem(st.id)}
                    className={`w-full text-left rounded-xl border p-3 transition cursor-pointer space-y-1 ${
                      isSelected
                        ? 'border-amber-500 bg-amber-50 ring-2 ring-amber-400/30'
                        : 'border-stone-200 bg-white hover:border-amber-300 hover:bg-stone-50'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-extrabold text-stone-900 font-mono">
                        {st.code}
                      </span>
                      <span
                        className={`text-[11px] font-bold px-2 py-0.5 rounded border ${
                          st.synced
                            ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                            : 'bg-amber-100 text-amber-900 border-amber-300'
                        }`}
                      >
                        {st.synced ? 'Đã đồng bộ' : 'Chưa đồng bộ'}
                      </span>
                    </div>
                    <p className="text-xs text-stone-600 tabular-nums">
                      {formatDateTimeVi(st.date)} • {st.by_user_name || 'Bếp trưởng'}
                    </p>
                    <p className="text-xs font-semibold text-stone-700 tabular-nums">
                      {st.line_count} nguyên liệu • {st.discrepancy_count} mục chênh lệch
                    </p>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Chi tiết phiên & nút Đồng bộ (PB-45) */}
          <section className="lg:col-span-7 xl:col-span-8 bg-white rounded-2xl border-2 border-stone-200 p-4 sm:p-5 shadow-xs space-y-4">
            {loadingDetail ? (
              <p className="py-10 text-center text-sm text-stone-500">Đang tải chi tiết phiên...</p>
            ) : !selectedDetail ? (
              <p className="py-10 text-center text-sm text-stone-500">
                Chọn một phiên kiểm kê bên trái để xem bảng chênh lệch.
              </p>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-stone-200">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-base sm:text-lg font-extrabold text-stone-900 font-mono">
                        Phiên {selectedDetail.code}
                      </h3>
                      <span
                        className={`text-xs font-bold px-2.5 py-0.5 rounded border ${
                          selectedDetail.synced
                            ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                            : 'bg-amber-100 text-amber-900 border-amber-300'
                        }`}
                      >
                        {selectedDetail.synced ? 'Đã đồng bộ tồn kho' : 'Chưa đồng bộ'}
                      </span>
                    </div>
                    <p className="text-xs text-stone-600 mt-0.5 tabular-nums">
                      Thời gian: {formatDateTimeVi(selectedDetail.date)} • Người kiểm kê:{' '}
                      <strong>{selectedDetail.by_user_name || 'Bếp trưởng'}</strong>
                    </p>
                  </div>

                  <button
                    type="button"
                    disabled={selectedDetail.synced || syncing}
                    onClick={() => setSyncConfirmTarget(selectedDetail)}
                    className={`min-h-[44px] px-5 rounded-xl font-extrabold text-sm shadow-xs transition ${
                      selectedDetail.synced
                        ? 'bg-stone-200 text-stone-500 cursor-not-allowed'
                        : 'bg-emerald-600 hover:bg-emerald-700 text-white cursor-pointer'
                    }`}
                  >
                    {selectedDetail.synced ? '✓ Đã đồng bộ' : 'Đồng bộ tồn kho'}
                  </button>
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-sm">
                    <thead>
                      <tr className="bg-stone-50 border-b border-stone-200 text-xs uppercase text-stone-600">
                        <th className="py-2.5 px-3 font-extrabold">Nguyên liệu</th>
                        <th className="py-2.5 px-3 font-extrabold text-right">Tồn hệ thống</th>
                        <th className="py-2.5 px-3 font-extrabold text-right">Thực tế</th>
                        <th className="py-2.5 px-3 font-extrabold text-right">Chênh lệch</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-stone-100">
                      {(selectedDetail.lines || []).map((ln) => (
                        <tr key={ln.id}>
                          <td className="py-2.5 px-3 font-bold text-stone-900">
                            {ln.ingredient_name}{' '}
                            <span className="text-xs font-normal text-stone-500">({ln.unit})</span>
                          </td>
                          <td className="py-2.5 px-3 text-right tabular-nums text-stone-700">
                            {formatQty(ln.system_qty)}
                          </td>
                          <td className="py-2.5 px-3 text-right tabular-nums font-bold text-stone-900">
                            {formatQty(ln.counted_qty)}
                          </td>
                          <td className="py-2.5 px-3 text-right whitespace-nowrap">
                            <span
                              className={`inline-block whitespace-nowrap text-xs font-extrabold px-2 py-0.5 rounded border tabular-nums ${diffBadgeClass(
                                ln.diff
                              )}`}
                            >
                              {formatDiff(ln.diff)}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </section>
        </div>
      )}

      <ConfirmModal
        open={Boolean(syncConfirmTarget)}
        title={`Xác nhận đồng bộ tồn kho — ${syncConfirmTarget?.code || ''}`}
        message={
          syncConfirmTarget
            ? `Cập nhật tồn kho khớp với số thực tế của phiên ${syncConfirmTarget.code} (${syncConfirmTarget.discrepancy_count} mục chênh lệch) và ghi lịch sử biến động "stocktake" (R08)? Thao tác này chỉ thực hiện được một lần duy nhất.`
            : ''
        }
        confirmText="Đồng bộ ngay"
        cancelText="Xem lại"
        variant="success"
        loading={syncing}
        onCancel={() => !syncing && setSyncConfirmTarget(null)}
        onConfirm={handleConfirmSync}
      />
    </div>
  );
}

