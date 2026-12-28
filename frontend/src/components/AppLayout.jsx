import React, { useState } from 'react';
import NotificationBell from './NotificationBell';
import ConfirmModal from './ConfirmModal';
import { ROLE_LABELS, ROLE_NAV_ITEMS } from '../constants/navigation';

/**
 * Khung giao diện chung theo vai trò (PB-05 / MH-02) - Tông Sáng ấm áp thân thiện nhà hàng.
 * - Chỉ hiển thị menu điều hướng thuộc vai trò hiện tại.
 * - Responsive chuẩn từ Mobile (375px), Tablet (768px) đến Desktop (1280px+), không tràn khung.
 */
export default function AppLayout({
  currentUser,
  activePage,
  onSelectPage,
  notifications = [],
  onMarkNotificationRead,
  onMarkAllNotificationRead,
  onLogout,
  backendHealthy = false,
  demoUsers = [],
  onSwitchDemoUser,
  children,
}) {
  const [logoutModalOpen, setLogoutModalOpen] = useState(false);

  const navItems = ROLE_NAV_ITEMS[currentUser?.role] || [];
  const roleLabel = ROLE_LABELS[currentUser?.role] || currentUser?.role;

  return (
    <div className="min-h-screen bg-stone-50 text-stone-900 flex flex-col overflow-x-hidden">
      {/* Header: chỉ sticky từ Tablet trở lên (sm:sticky) để Mobile có không gian xem món rộng rãi */}
      <header className="bg-white/95 border-b border-stone-200 shadow-2xs sm:sticky sm:top-0 z-40 backdrop-blur">
        <div className="max-w-7xl mx-auto px-3 sm:px-6 py-2.5 sm:py-3 flex flex-wrap items-center justify-between gap-2.5">
          {/* Thương hiệu & thông tin nhân viên */}
          <div className="flex items-center gap-2.5 sm:gap-3 min-w-0 flex-1">
            <div className="h-10 w-10 shrink-0 rounded-xl bg-amber-100 border border-amber-200 flex items-center justify-center text-2xl">
              🍻
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-base sm:text-lg font-extrabold text-stone-900 leading-tight truncate">
                  Bếp Bia Hơi Hà Nội
                </h1>
                <span
                  title={backendHealthy ? 'Máy chủ sẵn sàng' : 'Mất kết nối máy chủ'}
                  className={`inline-flex items-center gap-1.5 text-[11px] font-semibold px-1.5 sm:px-2 py-0.5 rounded-full border shrink-0 ${
                    backendHealthy
                      ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                      : 'bg-rose-50 text-rose-700 border-rose-200'
                  }`}
                >
                  <span
                    className={`h-2 w-2 rounded-full ${
                      backendHealthy ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'
                    }`}
                  />
                  <span className="hidden sm:inline">
                    {backendHealthy ? 'Sẵn sàng' : 'Ngoại tuyến'}
                  </span>
                </span>
              </div>
              <p className="text-xs text-stone-600 truncate mt-0.5">
                <span className="font-semibold text-stone-800">{currentUser?.full_name}</span>
                {' • '}
                <span className="font-semibold text-amber-700">{roleLabel}</span>
                {currentUser?.station_name ? ` (${currentUser.station_name})` : ''}
              </p>
            </div>
          </div>

          {/* Cụm phải: luôn giữ sát lề phải */}
          <div className="flex items-center gap-2 shrink-0 ml-auto">
            <NotificationBell
              notifications={notifications}
              onMarkRead={onMarkNotificationRead}
              onMarkAllRead={onMarkAllNotificationRead}
            />

            <button
              type="button"
              onClick={() => setLogoutModalOpen(true)}
              className="min-h-[44px] px-3.5 sm:px-4 rounded-xl bg-rose-50 hover:bg-rose-100 border border-rose-200 text-rose-700 font-bold text-xs sm:text-sm transition cursor-pointer whitespace-nowrap"
            >
              Đăng xuất
            </button>
          </div>
        </div>

        {/* Thanh điều hướng theo vai trò + Chuyển vai trò thử nghiệm */}
        <div className="border-t border-stone-200/80 bg-amber-50/45">
          <div className="max-w-7xl mx-auto px-3 sm:px-6 py-2 flex flex-col md:flex-row md:items-center md:justify-between gap-2">
            <nav
              className="flex flex-wrap xl:flex-nowrap items-center gap-1.5 sm:gap-2 overflow-x-auto pb-0.5 xl:pb-0"
              aria-label="Điều hướng theo vai trò"
            >
              {navItems.map((item) => {
                const isActive = activePage === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => onSelectPage(item.id)}
                    className={`min-h-[42px] px-3 xl:px-3.5 py-1.5 rounded-xl font-bold text-xs sm:text-sm flex items-center gap-1.5 transition cursor-pointer whitespace-nowrap shrink-0 ${
                      isActive
                        ? 'bg-amber-500 text-stone-950 shadow-xs'
                        : 'bg-white text-stone-700 hover:bg-amber-100/70 border border-stone-200'
                    }`}
                  >
                    <span aria-hidden="true">{item.icon}</span>
                    <span>{item.label}</span>
                    <span
                      className={`hidden 2xl:inline-flex text-[11px] font-mono px-1.5 py-0.5 rounded ${
                        isActive ? 'bg-stone-950/10 text-stone-900' : 'bg-stone-100 text-stone-700'
                      }`}
                    >
                      {item.screenCode}
                    </span>
                  </button>
                );
              })}
            </nav>

            {demoUsers.length > 0 && onSwitchDemoUser && (
              <div className="flex items-center gap-2 text-xs min-w-0 w-full md:w-auto">
                <label
                  htmlFor="demo-user-select"
                  className="text-stone-600 font-medium whitespace-nowrap shrink-0"
                >
                  Đổi vai trò:
                </label>
                <select
                  id="demo-user-select"
                  value={currentUser?.username || ''}
                  onChange={(e) => onSwitchDemoUser(e.target.value)}
                  className="min-h-[40px] w-full md:w-56 lg:w-64 max-w-full min-w-0 truncate px-3 rounded-xl bg-white border border-stone-300 text-stone-800 text-xs font-semibold shadow-2xs cursor-pointer"
                >
                  {demoUsers.map((u) => (
                    <option key={u.id} value={u.username}>
                      {u.full_name}
                      {u.station_id ? ` (${u.station_id})` : ''}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Nội dung trang */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-3 sm:px-6 py-5 sm:py-6">
        {children}
      </main>

      <footer className="border-t border-stone-200 bg-white py-3.5 text-center text-xs text-stone-500">
        Hệ thống Quản lý Bếp Nhà hàng Bia Hơi • Nhóm 13
      </footer>

      <ConfirmModal
        open={logoutModalOpen}
        title="Xác nhận đăng xuất"
        message={`Bạn có chắc muốn đăng xuất khỏi tài khoản "${currentUser?.full_name}"?`}
        confirmText="Đăng xuất"
        cancelText="Ở lại"
        variant="danger"
        onCancel={() => setLogoutModalOpen(false)}
        onConfirm={() => {
          setLogoutModalOpen(false);
          onLogout?.();
        }}
      />
    </div>
  );
}
