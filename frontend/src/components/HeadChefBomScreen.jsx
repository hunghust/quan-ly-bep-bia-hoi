import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  getBomOverview,
  getDishBom,
  getIngredients,
  saveDishBom,
} from '../services/api';
import { parseServerTimestamp } from '../utils/time';

function formatDateTimeVi(value) {
  const date = parseServerTimestamp(value);
  if (!date) return 'Chưa có mốc lưu';
  return date.toLocaleString('vi-VN', {
    hour: '2-digit',
    minute: '2-digit',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  });
}

let nextDraftKey = 1;
function makeDraftLine(ingredientId = '', qty = '') {
  nextDraftKey += 1;
  return {
    key: `bom-row-${nextDraftKey}`,
    ingredient_id: ingredientId ? String(ingredientId) : '',
    qty_per_serving: qty !== '' && qty !== null && qty !== undefined ? String(qty) : '',
  };
}

/**
 * Màn hình Bếp trưởng MH-B6: Khai báo & cập nhật công thức định mức BOM (PB-33).
 * - Chọn món ăn, thêm/xoá nhiều dòng nguyên liệu kèm định lượng cho 1 suất.
 * - Cảnh báo tức thì nếu một nguyên liệu bị thêm trùng hai lần trong cùng công thức.
 * - Lưu công thức vào CSDL kèm mốc thời gian cập nhật (`updated_at`).
 */
export default function HeadChefBomScreen({
  onStatusMessage,
  onSelectPage,
  onAuthExpired,
}) {
  const [overview, setOverview] = useState([]);
  const [ingredients, setIngredients] = useState([]);
  const [selectedDishId, setSelectedDishId] = useState(null);
  const [dishBom, setDishBom] = useState(null);
  const [draftLines, setDraftLines] = useState([]);
  const [dishSearch, setDishSearch] = useState('');

  const [loadingInit, setLoadingInit] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [saving, setSaving] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [successNote, setSuccessNote] = useState('');

  const ingredientById = useMemo(() => {
    const map = new Map();
    for (const ing of ingredients) {
      map.set(String(ing.id), ing);
    }
    return map;
  }, [ingredients]);

  const loadDishDetail = useCallback(
    async (menuItemId, isActive = () => true) => {
      if (!menuItemId) return;
      setLoadingDetail(true);
      setErrorMessage('');
      setSuccessNote('');
      try {
        const detail = await getDishBom(menuItemId);
        if (!isActive()) return;
        setDishBom(detail);
        setDraftLines(
          (detail.lines || []).map((ln) => makeDraftLine(ln.ingredient_id, ln.qty_per_serving))
        );
      } catch (err) {
        if (!isActive()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải công thức BOM của món này.');
      } finally {
        if (isActive()) setLoadingDetail(false);
      }
    },
    [onAuthExpired]
  );

  const loadInitial = useCallback(
    async (isActive = () => true) => {
      try {
        const [ovRows, ingRows] = await Promise.all([getBomOverview(), getIngredients()]);
        if (!isActive()) return;
        const safeOv = Array.isArray(ovRows) ? ovRows : [];
        const safeIng = Array.isArray(ingRows) ? ingRows : [];
        setOverview(safeOv);
        setIngredients(safeIng);

        const defaultDish =
          safeOv.find((d) => !d.has_bom) || safeOv[0] || null;
        if (defaultDish) {
          setSelectedDishId(defaultDish.menu_item_id);
          await loadDishDetail(defaultDish.menu_item_id, isActive);
        }
      } catch (err) {
        if (!isActive()) return;
        if (err?.status === 401) {
          onAuthExpired?.();
          return;
        }
        setErrorMessage(err?.message || 'Không thể tải dữ liệu BOM và nguyên liệu.');
      } finally {
        if (isActive()) setLoadingInit(false);
      }
    },
    [loadDishDetail, onAuthExpired]
  );

  useEffect(() => {
    let active = true;
    async function init() {
      await loadInitial(() => active);
    }
    init();
    return () => {
      active = false;
    };
  }, [loadInitial]);

  const filteredDishes = useMemo(() => {
    const q = dishSearch.trim().toLowerCase();
    if (!q) return overview;
    return overview.filter(
      (d) =>
        d.dish_name.toLowerCase().includes(q) ||
        (d.default_station_id || '').toLowerCase().includes(q)
    );
  }, [overview, dishSearch]);

  // Phát hiện nguyên liệu bị chọn trùng 2 lần trở lên ngay trên giao diện (PB-33)
  const duplicateIngredientIds = useMemo(() => {
    const counts = new Map();
    for (const row of draftLines) {
      if (!row.ingredient_id) continue;
      counts.set(row.ingredient_id, (counts.get(row.ingredient_id) || 0) + 1);
    }
    const dups = new Set();
    for (const [ingId, cnt] of counts.entries()) {
      if (cnt > 1) dups.add(ingId);
    }
    return dups;
  }, [draftLines]);

  const duplicateNames = useMemo(
    () =>
      Array.from(duplicateIngredientIds).map(
        (id) => ingredientById.get(id)?.name || `#${id}`
      ),
    [duplicateIngredientIds, ingredientById]
  );

  const bomStats = useMemo(() => {
    const declared = overview.filter((d) => d.has_bom).length;
    return { total: overview.length, declared, missing: overview.length - declared };
  }, [overview]);

  function handleSelectDish(menuItemId) {
    if (menuItemId === selectedDishId) return;
    setSelectedDishId(menuItemId);
    loadDishDetail(menuItemId);
  }

  function handleAddLine() {
    setErrorMessage('');
    setSuccessNote('');
    setDraftLines((prev) => [...prev, makeDraftLine('', '1')]);
  }

  function handleChangeLine(key, field, value) {
    setErrorMessage('');
    setSuccessNote('');
    setDraftLines((prev) =>
      prev.map((row) => (row.key === key ? { ...row, [field]: value } : row))
    );
  }

  function handleRemoveLine(key) {
    setErrorMessage('');
    setSuccessNote('');
    setDraftLines((prev) => prev.filter((row) => row.key !== key));
  }

  function handleResetDraft() {
    setErrorMessage('');
    setSuccessNote('');
    setDraftLines(
      (dishBom?.lines || []).map((ln) => makeDraftLine(ln.ingredient_id, ln.qty_per_serving))
    );
  }

  async function handleSaveBom() {
    if (!selectedDishId) return;
    setErrorMessage('');
    setSuccessNote('');

    if (duplicateIngredientIds.size > 0) {
      setErrorMessage(
        `Nguyên liệu bị thêm trùng trong cùng công thức: ${duplicateNames.join(', ')}. Vui lòng xoá hoặc đổi sang nguyên liệu khác.`
      );
      return;
    }

    const payloadLines = [];
    for (let i = 0; i < draftLines.length; i += 1) {
      const row = draftLines[i];
      if (!row.ingredient_id) {
        setErrorMessage(`Dòng #${i + 1} chưa chọn nguyên liệu.`);
        return;
      }
      const qty = Number(row.qty_per_serving);
      if (!Number.isFinite(qty) || qty <= 0) {
        setErrorMessage(`Định lượng tại dòng #${i + 1} phải lớn hơn 0.`);
        return;
      }
      payloadLines.push({
        ingredient_id: Number(row.ingredient_id),
        qty_per_serving: qty,
      });
    }

    setSaving(true);
    try {
      const saved = await saveDishBom(selectedDishId, payloadLines);
      setDishBom(saved);
      setDraftLines(
        (saved.lines || []).map((ln) => makeDraftLine(ln.ingredient_id, ln.qty_per_serving))
      );
      const updatedOverview = await getBomOverview();
      if (Array.isArray(updatedOverview)) {
        setOverview(updatedOverview);
      }
      const msg = `Đã lưu công thức BOM cho món "${saved.dish_name}" (${saved.ingredient_count} nguyên liệu).`;
      setSuccessNote(msg);
      onStatusMessage?.(msg);
    } catch (err) {
      if (err?.status === 401) {
        onAuthExpired?.();
        return;
      }
      setErrorMessage(err?.message || 'Không thể lưu công thức BOM.');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Khai Báo Công Thức BOM (MH-B6)
            </h2>
            <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-900 border border-emerald-300 tabular-nums">
              {bomStats.declared}/{bomStats.total} món có BOM
            </span>
            {bomStats.missing > 0 && (
              <span className="text-xs font-extrabold px-2.5 py-1 rounded-full bg-amber-100 text-amber-900 border border-amber-300 tabular-nums">
                {bomStats.missing} chưa khai báo
              </span>
            )}
          </div>
          <p className="text-sm text-stone-600 mt-0.5">
            Thiết lập định lượng nguyên liệu tiêu hao cho 1 suất ăn của từng món. Mỗi nguyên liệu chỉ xuất hiện một lần trong cùng công thức.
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

      {loadingInit ? (
        <div className="rounded-2xl bg-white border border-stone-200 p-8 text-center text-sm text-stone-500">
          Đang tải danh sách món và nguyên liệu...
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Cột chọn món */}
          <aside className="lg:col-span-5 xl:col-span-4 bg-white rounded-2xl border border-stone-200 p-4 shadow-2xs space-y-3">
            <h3 className="text-sm font-extrabold text-stone-900">Chọn món ăn</h3>
            <input
              type="search"
              value={dishSearch}
              onChange={(e) => setDishSearch(e.target.value)}
              placeholder="Tìm món ăn hoặc mã trạm..."
              aria-label="Tìm món ăn để khai báo BOM"
              className="w-full min-h-[40px] px-3 rounded-xl border border-stone-300 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
            />

            <div className="space-y-2 max-h-[58vh] overflow-y-auto pr-1">
              {filteredDishes.map((dish) => {
                const isSelected = dish.menu_item_id === selectedDishId;
                return (
                  <button
                    key={dish.menu_item_id}
                    type="button"
                    onClick={() => handleSelectDish(dish.menu_item_id)}
                    className={`w-full text-left rounded-xl border p-3 transition cursor-pointer space-y-1 ${
                      isSelected
                        ? 'border-amber-500 bg-amber-50 ring-2 ring-amber-400/30'
                        : 'border-stone-200 bg-white hover:border-amber-300 hover:bg-stone-50'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-sm font-bold text-stone-900 leading-snug">
                        {dish.dish_name}
                      </span>
                      <span
                        className={`shrink-0 text-[11px] font-bold px-2 py-0.5 rounded border ${
                          dish.has_bom
                            ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                            : 'bg-amber-50 text-amber-800 border-amber-200'
                        }`}
                      >
                        {dish.has_bom ? `${dish.ingredient_count} NL` : 'Chưa có'}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-1 text-[11px] text-stone-500">
                      <span>{dish.default_station_id}</span>
                      <span>{dish.updated_at ? `Lưu: ${formatDateTimeVi(dish.updated_at)}` : 'Chưa lưu BOM'}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Cột chỉnh sửa công thức */}
          <section className="lg:col-span-7 xl:col-span-8 bg-white rounded-2xl border-2 border-stone-200 p-4 sm:p-5 shadow-xs space-y-4">
            {!selectedDishId ? (
              <div className="py-10 text-center text-sm text-stone-500">
                Chọn một món ăn ở danh sách bên cạnh để bắt đầu khai báo định mức BOM.
              </div>
            ) : loadingDetail ? (
              <div className="py-10 text-center text-sm text-stone-500">
                Đang tải công thức BOM...
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-stone-200">
                  <div>
                    <h3 className="text-base sm:text-lg font-extrabold text-stone-900">
                      {dishBom?.dish_name}
                    </h3>
                    <p className="text-xs text-stone-600 mt-0.5">
                      Trạm mặc định: <strong>{dishBom?.default_station_id}</strong>
                      {dishBom?.station_name ? ` (${dishBom.station_name})` : ''}
                      {' • '}
                      Cập nhật gần nhất:{' '}
                      <strong className="tabular-nums">
                        {formatDateTimeVi(dishBom?.updated_at)}
                      </strong>
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={handleAddLine}
                    className="min-h-[40px] px-3.5 rounded-xl bg-amber-100 hover:bg-amber-200 text-amber-950 font-bold text-xs sm:text-sm border border-amber-300 cursor-pointer"
                  >
                    + Thêm nguyên liệu
                  </button>
                </div>

                {duplicateIngredientIds.size > 0 && (
                  <div
                    role="alert"
                    className="rounded-xl bg-rose-50 border-2 border-rose-300 px-4 py-3 text-xs sm:text-sm text-rose-900 font-bold"
                  >
                    ⚠️ Cảnh báo trùng nguyên liệu: {duplicateNames.join(', ')} đang bị thêm nhiều lần trong cùng công thức. Hãy gộp định lượng hoặc xoá dòng trùng trước khi lưu!
                  </div>
                )}

                {errorMessage && (
                  <div
                    role="alert"
                    className="rounded-xl bg-rose-50 border border-rose-300 px-4 py-3 text-xs sm:text-sm text-rose-900 font-semibold"
                  >
                    {errorMessage}
                  </div>
                )}

                {successNote && (
                  <div
                    role="status"
                    className="rounded-xl bg-emerald-50 border border-emerald-300 px-4 py-3 text-xs sm:text-sm text-emerald-900 font-semibold"
                  >
                    ✅ {successNote}
                  </div>
                )}

                <div className="rounded-xl bg-sky-50 border border-sky-200 px-3.5 py-2.5 text-xs text-sky-950">
                  <strong>Lưu ý (PB-41):</strong> Mọi thay đổi thêm/sửa/xoá định lượng BOM chỉ áp dụng cho các lần trừ kho tự động tiếp theo — không làm thay đổi lịch sử biến động kho đã ghi nhận trước đó.
                </div>

                {draftLines.length === 0 ? (
                  <div className="rounded-xl bg-stone-50 border border-dashed border-stone-300 p-6 text-center space-y-2">
                    <p className="text-sm font-bold text-stone-700">
                      Món này chưa có dòng nguyên liệu nào trong công thức BOM
                    </p>
                    <p className="text-xs text-stone-500">
                      Bấm <strong>+ Thêm nguyên liệu</strong> để khai báo định lượng cho 1 suất ăn.
                    </p>
                  </div>
                ) : (
                  <div className="space-y-3">
                    {draftLines.map((row, index) => {
                      const ing = ingredientById.get(row.ingredient_id);
                      const isDup = row.ingredient_id && duplicateIngredientIds.has(row.ingredient_id);

                      return (
                        <div
                          key={row.key}
                          className={`rounded-xl border p-3.5 flex flex-col sm:flex-row sm:items-end gap-3 transition ${
                            isDup
                              ? 'border-rose-400 bg-rose-50/70'
                              : 'border-stone-200 bg-stone-50/70'
                          }`}
                        >
                          <div className="flex-1 min-w-0">
                            <label
                              htmlFor={`${row.key}-ing`}
                              className="block text-xs font-bold text-stone-700 mb-1"
                            >
                              Nguyên liệu #{index + 1}
                              {isDup && (
                                <span className="ml-2 text-rose-700">(Bị trùng!)</span>
                              )}
                            </label>
                            <select
                              id={`${row.key}-ing`}
                              value={row.ingredient_id}
                              onChange={(e) =>
                                handleChangeLine(row.key, 'ingredient_id', e.target.value)
                              }
                              className={`w-full min-h-[42px] px-3 rounded-xl border text-sm bg-white focus:outline-none focus:ring-2 ${
                                isDup
                                  ? 'border-rose-400 focus:ring-rose-400'
                                  : 'border-stone-300 focus:ring-amber-400'
                              }`}
                            >
                              <option value="">-- Chọn nguyên liệu --</option>
                              {ingredients.map((item) => (
                                <option key={item.id} value={String(item.id)}>
                                  {item.name} ({item.unit})
                                </option>
                              ))}
                            </select>
                          </div>

                          <div className="w-full sm:w-44">
                            <label
                              htmlFor={`${row.key}-qty`}
                              className="block text-xs font-bold text-stone-700 mb-1"
                            >
                              Định lượng / 1 suất {ing ? `(${ing.unit})` : ''}
                            </label>
                            <input
                              id={`${row.key}-qty`}
                              type="number"
                              min="0.0001"
                              step="any"
                              value={row.qty_per_serving}
                              onChange={(e) =>
                                handleChangeLine(row.key, 'qty_per_serving', e.target.value)
                              }
                              className="w-full min-h-[42px] px-3 rounded-xl border border-stone-300 bg-white text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-amber-400"
                            />
                          </div>

                          <button
                            type="button"
                            onClick={() => handleRemoveLine(row.key)}
                            className="min-h-[42px] px-3 rounded-xl border border-rose-200 bg-white hover:bg-rose-50 text-xs font-bold text-rose-700 cursor-pointer shrink-0"
                          >
                            Xoá dòng
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )}

                <div className="pt-3 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-2.5">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={handleResetDraft}
                    className="min-h-[46px] px-4 rounded-xl border border-stone-300 bg-white hover:bg-stone-100 text-sm font-semibold text-stone-700 cursor-pointer disabled:opacity-50"
                  >
                    Hoàn tác thay đổi
                  </button>
                  <button
                    type="button"
                    disabled={saving || duplicateIngredientIds.size > 0}
                    onClick={handleSaveBom}
                    className="min-h-[46px] px-6 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:bg-stone-200 disabled:text-stone-500 text-stone-950 font-extrabold text-sm shadow-xs cursor-pointer disabled:cursor-not-allowed"
                  >
                    {saving ? 'Đang lưu...' : 'Lưu công thức BOM'}
                  </button>
                </div>
              </>
            )}
          </section>
        </div>
      )}
    </div>
  );
}

