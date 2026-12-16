import React, { useState, useRef, useEffect } from 'react';

const TYPE_META = {
  order_new: { label: 'Order mới', badge: 'bg-amber-100 text-amber-900 border-amber-300' },
  order_updated: { label: 'Cập nhật order', badge: 'bg-sky-100 text-sky-900 border-sky-300' },
  item_new: { label: 'Món mới về trạm', badge: 'bg-indigo-100 text-indigo-900 border-indigo-300' },
  item_ready: { label: 'Món sẵn sàng', badge: 'bg-emerald-100 text-emerald-900 border-emerald-300' },
  item_overdue: { label: 'Quá giờ nấu', badge: 'bg-rose-100 text-rose-900 border-rose-300' },
  item_cancel_rejected: { label: 'Từ chối huỷ', badge: 'bg-rose-100 text-rose-900 border-rose-300' },
  low_stock: { label: 'Tồn kho thấp', badge: 'bg-orange-100 text-orange-900 border-orange-300' },
  menu_changed: { label: 'Đổi thực đơn', badge: 'bg-stone-100 text-stone-800 border-stone-300' },
};

function formatPayload(rawPayload) {
  if (!rawPayload) return 'Có thông báo mới';
  try {
    const obj = typeof rawPayload === 'string' ? JSON.parse(rawPayload) : rawPayload;
    if (obj.message) return obj.message;
    const parts = [];
    if (obj.table_no) parts.push(obj.table_no);
    if (obj.dish_name) parts.push(obj.dish_name);
    if (obj.name) parts.push(obj.name);
    if (obj.quantity) parts.push(`×${obj.quantity}`);
    if (obj.action === 'sold_out') parts.push('(Hết hàng)');
    if (obj.action === 'reopened') parts.push('(Mở bán lại)');
    return parts.length > 0 ? parts.join(' • ') : String(rawPayload);
  } catch {
    return String(rawPayload);
  }
}

/**
 * Chuông thông báo dùng chung (PB-04 / PB-05 / MH-02).
 * Responsive: trên mobile (<640px) mở cố định căn đều 2 mép màn hình để không bao giờ bị cắt lề.
 */
export default function NotificationBell({ notifications = [], onMarkRead, onMarkAllRead }) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef(null);

  const unreadCount = notifications.filter((n) => !n.read_at).length;
  const buttonAriaLabel =
    unreadCount > 0 ? `Thông báo (${unreadCount} chưa đọc)` : 'Thông báo';

  useEffect(() => {
    function handleOutsideClick(e) {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setOpen(false);
      }
    }
    if (open) {
      document.addEventListener('mousedown', handleOutsideClick);
    }
    return () => document.removeEventListener('mousedown', handleOutsideClick);
  }, [open]);

  return (
    <div className="relative" ref={containerRef}>
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-label={buttonAriaLabel}
        aria-expanded={open}
        className="relative min-h-[44px] min-w-[44px] px-3 rounded-xl bg-white border border-stone-200 hover:border-amber-400 hover:bg-amber-50/50 flex items-center justify-center gap-2 text-stone-800 shadow-2xs transition cursor-pointer"
      >
        <span className="text-lg" aria-hidden="true">🔔</span>
        <span className="hidden sm:inline text-xs font-semibold">Thông báo</span>
        {unreadCount > 0 && (
          <span
            aria-hidden="true"
            className="inline-flex items-center justify-center min-w-[22px] h-[22px] px-1.5 rounded-full bg-rose-600 text-white text-xs font-bold tabular-nums"
          >
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        )}
      </button>

      {open && (
        <div className="fixed inset-x-3 top-16 sm:absolute sm:inset-x-auto sm:right-0 sm:top-full sm:mt-2 w-auto sm:w-96 rounded-2xl bg-white border border-stone-200 shadow-2xl z-50 overflow-hidden">
          <div className="px-4 py-3 bg-stone-50 border-b border-stone-200 flex items-center justify-between gap-2">
            <span className="text-sm font-bold text-stone-900">
              Thông báo ({unreadCount} chưa đọc)
            </span>
            <div className="flex items-center gap-1">
              {unreadCount > 0 && onMarkAllRead && (
                <button
                  type="button"
                  onClick={onMarkAllRead}
                  className="text-xs font-bold text-amber-700 hover:text-amber-900 px-2 py-1.5 rounded-lg hover:bg-amber-100 cursor-pointer"
                >
                  Đọc tất cả
                </button>
              )}
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="text-xs font-semibold text-stone-500 hover:text-stone-900 px-2.5 py-1.5 rounded-lg hover:bg-stone-200/70 cursor-pointer"
              >
                Đóng
              </button>
            </div>
          </div>

          <div className="max-h-80 overflow-y-auto divide-y divide-stone-100">
            {notifications.length === 0 ? (
              <div className="p-6 text-center text-sm text-stone-500">
                Chưa có thông báo mới nào.
              </div>
            ) : (
              notifications.map((item) => {
                const meta = TYPE_META[item.type] || {
                  label: item.type,
                  badge: 'bg-stone-100 text-stone-800 border-stone-300',
                };
                const isUnread = !item.read_at;

                return (
                  <div
                    key={item.id}
                    className={`p-3.5 transition ${isUnread ? 'bg-amber-50/60' : 'bg-white opacity-75'}`}
                  >
                    <div className="flex items-center justify-between gap-2 mb-1.5">
                      <span className={`text-[11px] font-bold px-2 py-0.5 rounded-md border ${meta.badge}`}>
                        {meta.label}
                      </span>
                      {isUnread && onMarkRead && (
                        <button
                          type="button"
                          onClick={() => onMarkRead(item.id)}
                          className="text-xs font-bold text-amber-700 hover:text-amber-900 px-2.5 py-1 rounded-lg hover:bg-amber-100 cursor-pointer"
                        >
                          Đã đọc
                        </button>
                      )}
                    </div>
                    <p className="text-sm text-stone-800 leading-snug font-medium">
                      {formatPayload(item.payload)}
                    </p>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
