import React from 'react';

const STATUS_BADGES = {
  awaiting_confirm: {
    label: 'Chờ bếp trưởng duyệt',
    cardClass: 'border-stone-300 bg-white',
    badgeClass: 'bg-stone-100 text-stone-700 border-stone-300',
  },
  pending: {
    label: 'Chờ chế biến',
    cardClass: 'border-amber-400 bg-white',
    badgeClass: 'bg-amber-100 text-amber-900 border-amber-300',
  },
  cooking: {
    label: 'Đang nấu',
    cardClass: 'border-sky-500 bg-sky-50/40',
    badgeClass: 'bg-sky-100 text-sky-900 border-sky-300',
  },
  ready: {
    label: 'Sẵn sàng ra đồ',
    cardClass: 'border-emerald-500 bg-emerald-50/40',
    badgeClass: 'bg-emerald-100 text-emerald-900 border-emerald-300',
  },
  completed: {
    label: 'Đã bưng ra bàn',
    cardClass: 'border-teal-500 bg-teal-50/30',
    badgeClass: 'bg-teal-100 text-teal-900 border-teal-300',
  },
  cancelled: {
    label: 'Đã huỷ',
    cardClass: 'border-rose-400 bg-rose-50/40',
    badgeClass: 'bg-rose-100 text-rose-900 border-rose-300',
  },
};

/**
 * Thẻ món ăn dùng chung cho toàn bộ hệ thống (PB-05 / MH-02).
 * - mode="menu": Hiển thị món trong thực đơn (chọn món, làm mờ & khóa khi hết hàng - R03).
 * - mode="ticket": Hiển thị thẻ món theo trạng thái tại Bếp trưởng, KDS trạm và danh sách cần bưng.
 */
export default function DishCard({
  mode = 'menu',
  dishName,
  stationLabel,
  price,
  isSoldOut = false,
  tableNo,
  quantity,
  note,
  status,
  isOverdue = false,
  elapsedText,
  onSelect,
  selectLabel = '+ Thêm vào đơn',
  children,
}) {
  if (mode === 'menu') {
    return (
      <div
        className={`rounded-2xl border p-4 flex flex-col justify-between gap-3.5 transition ${
          isSoldOut
            ? 'bg-stone-100 border-stone-200 opacity-75'
            : 'bg-white border-stone-200 shadow-2xs hover:shadow-md hover:border-amber-400'
        }`}
      >
        <div>
          <div className="flex items-start justify-between gap-2 mb-2.5">
            <span className="text-xs font-semibold px-2.5 py-1 rounded-lg bg-amber-50 text-amber-800 border border-amber-200/80">
              {stationLabel}
            </span>
            {isSoldOut ? (
              <span className="text-xs font-bold px-2.5 py-1 rounded-lg bg-rose-50 text-rose-700 border border-rose-200">
                Hết hàng
              </span>
            ) : (
              <span className="text-xs font-semibold px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200">
                Còn món
              </span>
            )}
          </div>

          <h3 className="text-base font-bold text-stone-900 leading-snug">{dishName}</h3>
          {typeof price === 'number' && price > 0 && (
            <p className="mt-1.5 text-base font-extrabold text-amber-700 tabular-nums">
              {price.toLocaleString('vi-VN')} đ
            </p>
          )}
        </div>

        {onSelect && (
          <button
            type="button"
            disabled={isSoldOut}
            onClick={onSelect}
            className={`min-h-[48px] w-full rounded-xl font-bold text-sm transition ${
              isSoldOut
                ? 'bg-stone-200 text-stone-500 border border-stone-300 cursor-not-allowed'
                : 'bg-amber-500 hover:bg-amber-400 text-stone-950 shadow-xs active:scale-[0.98] cursor-pointer'
            }`}
          >
            {isSoldOut ? 'Tạm ngưng phục vụ' : selectLabel}
          </button>
        )}
      </div>
    );
  }

  const statusMeta = STATUS_BADGES[status] || STATUS_BADGES.pending;

  return (
    <div
      className={`rounded-2xl border-2 p-4 sm:p-5 shadow-xs flex flex-col justify-between gap-3.5 transition ${
        isOverdue ? 'border-rose-600 bg-rose-50/60 ring-2 ring-rose-500/40' : statusMeta.cardClass
      }`}
    >
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {tableNo && (
              <span className="px-3 py-1 rounded-xl bg-stone-900 text-amber-300 font-extrabold text-sm sm:text-base tabular-nums">
                {tableNo}
              </span>
            )}
            {stationLabel && (
              <span className="text-xs font-semibold px-2.5 py-1 rounded-lg bg-stone-100 text-stone-700 border border-stone-200">
                {stationLabel}
              </span>
            )}
          </div>

          <span
            className={`text-xs font-bold px-2.5 py-1 rounded-lg border ${
              isOverdue
                ? 'bg-rose-600 text-white border-rose-700 animate-pulse'
                : statusMeta.badgeClass
            }`}
          >
            {isOverdue ? '⚠ QUÁ GIỜ • ' : ''}
            {statusMeta.label}
          </span>
        </div>

        <div className="flex items-baseline justify-between gap-3">
          <h3 className="text-base sm:text-lg font-bold text-stone-900 leading-snug">{dishName}</h3>
          {quantity != null && (
            <span className="shrink-0 text-base sm:text-lg font-extrabold text-amber-800 bg-amber-100 border border-amber-200 px-3 py-0.5 rounded-xl tabular-nums">
              ×{quantity}
            </span>
          )}
        </div>

        {note && (
          <p className="text-sm text-amber-950 bg-amber-50 border border-amber-200 rounded-xl px-3.5 py-2.5">
            <span className="font-semibold">Ghi chú:</span> {note}
          </p>
        )}

        {elapsedText && (
          <p
            className={`text-xs sm:text-sm font-medium tabular-nums ${
              isOverdue ? 'text-rose-700 font-bold' : 'text-stone-600'
            }`}
          >
            ⏱ {elapsedText}
          </p>
        )}
      </div>

      {children && <div className="pt-2.5 border-t border-stone-200/80 flex flex-wrap gap-2">{children}</div>}
    </div>
  );
}
