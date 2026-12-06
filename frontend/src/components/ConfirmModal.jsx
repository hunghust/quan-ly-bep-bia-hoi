import React from 'react';

const VARIANT_STYLES = {
  primary: 'bg-amber-500 hover:bg-amber-600 text-stone-950 shadow-sm',
  danger: 'bg-rose-600 hover:bg-rose-700 text-white shadow-sm',
  success: 'bg-emerald-600 hover:bg-emerald-700 text-white shadow-sm',
};

/**
 * Hộp thoại xác nhận dùng chung (PB-05 / MH-02).
 * Thiết kế nút bấm kích thước lớn (>= 48px) hỗ trợ thao tác cảm ứng trên tablet (NFR-04).
 */
export default function ConfirmModal({
  open,
  title = 'Xác nhận thao tác',
  message = 'Bạn có chắc chắn muốn thực hiện hành động này?',
  confirmText = 'Xác nhận',
  cancelText = 'Huỷ bỏ',
  variant = 'primary',
  loading = false,
  onConfirm,
  onCancel,
  children,
}) {
  if (!open) return null;

  const confirmClass = VARIANT_STYLES[variant] || VARIANT_STYLES.primary;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-stone-950/50 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-modal-title"
    >
      <div className="w-full max-w-md rounded-2xl bg-white border border-stone-200 shadow-2xl overflow-hidden">
        <div className="px-6 pt-6 pb-4">
          <h3 id="confirm-modal-title" className="text-lg font-bold text-stone-900">
            {title}
          </h3>
          {message && (
            <p className="mt-2 text-sm sm:text-base text-stone-600 leading-relaxed">
              {message}
            </p>
          )}
          {children && <div className="mt-3">{children}</div>}
        </div>

        <div className="px-6 py-4 bg-stone-50 border-t border-stone-200 flex flex-col-reverse sm:flex-row sm:justify-end gap-3">
          <button
            type="button"
            disabled={loading}
            onClick={onCancel}
            className="min-h-[48px] px-5 py-2.5 rounded-xl border border-stone-300 bg-white text-stone-700 font-semibold text-sm hover:bg-stone-100 active:scale-[0.99] transition disabled:opacity-50 cursor-pointer"
          >
            {cancelText}
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={onConfirm}
            className={`min-h-[48px] px-6 py-2.5 rounded-xl font-bold text-sm active:scale-[0.99] transition disabled:opacity-50 cursor-pointer ${confirmClass}`}
          >
            {loading ? 'Đang xử lý...' : confirmText}
          </button>
        </div>
      </div>
    </div>
  );
}
