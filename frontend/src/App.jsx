import React, { useEffect, useState } from 'react';
import AppLayout from './components/AppLayout';
import DishCard from './components/DishCard';
import ConfirmModal from './components/ConfirmModal';
import { ROLE_NAV_ITEMS } from './constants/navigation';
import {
  getHealth,
  getMenuItems,
  getNotifications,
  getStations,
  getTables,
  getUsers,
  logout,
  markNotificationRead,
} from './services/api';

const FALLBACK_USER = {
  id: 6,
  username: 'waiter_01',
  full_name: 'Phạm Minh Tuấn (Phục Vụ)',
  role: 'waiter',
  station_id: null,
  station_name: null,
};

export default function App() {
  const [backendHealthy, setBackendHealthy] = useState(false);
  const [users, setUsers] = useState([]);
  const [stations, setStations] = useState([]);
  const [tables, setTables] = useState([]);
  const [menuItems, setMenuItems] = useState([]);
  const [notifications, setNotifications] = useState([]);

  const [currentUser, setCurrentUser] = useState(FALLBACK_USER);
  const [activePage, setActivePage] = useState(ROLE_NAV_ITEMS.waiter[0].id);

  const [confirmAction, setConfirmAction] = useState(null);
  const [statusMessage, setStatusMessage] = useState('');

  // Nạp dữ liệu nền tảng (PB-03) từ Backend
  useEffect(() => {
    getHealth()
      .then((h) => setBackendHealthy(h?.status === 'healthy'))
      .catch(() => setBackendHealthy(false));

    getUsers()
      .then((list) => {
        if (Array.isArray(list) && list.length > 0) {
          setUsers(list);
          const defaultWaiter = list.find((u) => u.role === 'waiter') || list[0];
          setCurrentUser(defaultWaiter);
          setActivePage(ROLE_NAV_ITEMS[defaultWaiter.role][0].id);
        }
      })
      .catch(() => {});

    getStations().then(setStations).catch(() => {});
    getTables().then(setTables).catch(() => {});
    getMenuItems().then(setMenuItems).catch(() => {});
  }, []);

  // Nạp thông báo theo vai trò/trạm hiện tại (PB-04 / PB-05)
  useEffect(() => {
    if (!currentUser) return;
    getNotifications({
      role: currentUser.role,
      stationId: currentUser.station_id,
    }).then(setNotifications);
  }, [currentUser]);

  function handleSwitchDemoUser(username) {
    const found = users.find((u) => u.username === username);
    if (!found) return;
    setCurrentUser(found);
    const firstTab = ROLE_NAV_ITEMS[found.role]?.[0]?.id || '';
    setActivePage(firstTab);
    setStatusMessage('');
  }

  async function handleMarkNotificationRead(id) {
    await markNotificationRead(id);
    setNotifications((prev) =>
      prev.map((n) => (n.id === id ? { ...n, read_at: new Date().toISOString() } : n))
    );
  }

  async function handleLogout() {
    await logout();
    setStatusMessage('Đã xác nhận đăng xuất (sẽ quay về màn hình Đăng nhập khi ghép API PB-06/PB-07).');
  }

  return (
    <AppLayout
      currentUser={currentUser}
      activePage={activePage}
      onSelectPage={setActivePage}
      notifications={notifications}
      onMarkNotificationRead={handleMarkNotificationRead}
      onLogout={handleLogout}
      backendHealthy={backendHealthy}
      demoUsers={users}
      onSwitchDemoUser={handleSwitchDemoUser}
    >
      {statusMessage && (
        <div className="mb-5 rounded-xl bg-amber-50 border border-amber-300 px-4 py-3 text-sm text-amber-950 flex items-center justify-between gap-3 shadow-2xs">
          <span className="font-medium">{statusMessage}</span>
          <button
            type="button"
            onClick={() => setStatusMessage('')}
            className="text-xs font-bold px-2.5 py-1 rounded-lg bg-amber-100 hover:bg-amber-200 text-amber-900 shrink-0 cursor-pointer"
          >
            Đóng
          </button>
        </div>
      )}

      {/* Waiter: Thực đơn gọi món */}
      {activePage === 'waiter_order' && (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs">
            <div>
              <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
                Thực Đơn Gọi Món
              </h2>
              <p className="text-sm text-stone-600 mt-0.5 tabular-nums">
                {tables.length} bàn đang phục vụ • {menuItems.length} món ăn và đồ uống
              </p>
            </div>
            <span className="inline-flex items-center gap-1.5 text-xs font-bold px-3 py-1.5 rounded-xl bg-amber-50 text-amber-800 border border-amber-200">
              Chọn món để tạo đơn cho bàn
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {menuItems.map((item) => (
              <DishCard
                key={item.id}
                mode="menu"
                dishName={item.name}
                stationLabel={`${item.default_station_id} • ${item.station_name}`}
                price={item.price}
                isSoldOut={item.is_sold_out}
                onSelect={() =>
                  setStatusMessage(`Đã chọn món "${item.name}" — chức năng giỏ hàng & gửi đơn sẽ hoàn thiện tiếp.`)
                }
              />
            ))}
          </div>
        </div>
      )}

      {/* Waiter: Món sẵn sàng cần bưng */}
      {activePage === 'waiter_ready' && (
        <div className="space-y-5">
          <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Món Sẵn Sàng Cần Bưng
            </h2>
            <p className="text-sm text-stone-600 mt-0.5">
              Theo dõi các món bếp vừa hoàn thành để nhanh chóng mang ra phục vụ khách tại bàn.
            </p>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <DishCard
              mode="ticket"
              tableNo="Bàn 01"
              stationLabel="Trạm Nướng (ST01)"
              dishName="Chân gà nướng muối ớt (Đĩa 6 chiếc)"
              quantity={2}
              note="Nướng kỹ, thêm muối ớt xanh"
              status="ready"
              elapsedText="Xong cách đây 1 phút"
            >
              <button
                type="button"
                onClick={() =>
                  setConfirmAction({
                    title: 'Xác nhận đã bưng món ra bàn',
                    message: 'Xác nhận đã mang "Chân gà nướng muối ớt (×2)" ra Bàn 01?',
                    confirmText: 'Đã bưng ra bàn',
                    variant: 'success',
                    onDone: 'Đã đánh dấu món hoàn tất phục vụ cho Bàn 01.',
                  })
                }
                className="min-h-[48px] flex-1 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-sm shadow-xs cursor-pointer"
              >
                Đã bưng ra bàn
              </button>
            </DishCard>
          </div>
        </div>
      )}

      {/* Bếp trưởng: Đơn gọi món chờ duyệt */}
      {activePage === 'chef_pending' && (
        <div className="space-y-5">
          <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Đơn Gọi Món Chờ Duyệt
            </h2>
            <p className="text-sm text-stone-600 mt-0.5">
              Kiểm tra danh sách món từ nhân viên phục vụ và xác nhận để hệ thống tự động tách về từng trạm bếp.
            </p>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <DishCard
              mode="ticket"
              tableNo="Bàn 03"
              stationLabel="Đơn tổng chờ duyệt"
              dishName="Bò xào cần tỏi"
              quantity={1}
              note="Ít dầu, nhiều tỏi"
              status="awaiting_confirm"
              elapsedText="Vừa gửi bởi Phạm Minh Tuấn"
            >
              <button
                type="button"
                onClick={() =>
                  setConfirmAction({
                    title: 'Xác nhận duyệt đơn gọi món',
                    message: 'Xác nhận đơn Bàn 03 và tách các món xuống trạm chế biến?',
                    confirmText: 'Xác nhận tách trạm',
                    variant: 'primary',
                    onDone: 'Đã duyệt đơn Bàn 03 và đẩy món về trạm chế biến.',
                  })
                }
                className="min-h-[48px] flex-1 rounded-xl bg-amber-500 hover:bg-amber-400 text-stone-950 font-bold text-sm shadow-xs cursor-pointer"
              >
                Xác nhận tách trạm
              </button>
            </DishCard>
          </div>
        </div>
      )}

      {/* Bếp trưởng: Sơ đồ trạm bếp */}
      {activePage === 'chef_board' && (
        <div className="space-y-5">
          <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Sơ Đồ Theo Dõi Các Trạm Bếp
            </h2>
            <p className="text-sm text-stone-600 mt-0.5">
              Tổng quan {stations.length} trạm chế biến hiện có trong khu bếp để theo dõi tải và điều phối món.
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {stations.map((st) => (
              <div
                key={st.id}
                className="rounded-2xl bg-white border border-stone-200 p-5 shadow-2xs flex flex-col justify-between gap-3"
              >
                <div>
                  <div className="flex items-center justify-between gap-2 mb-2">
                    <span className="text-xs font-mono font-bold px-2.5 py-1 rounded-lg bg-amber-100 text-amber-900 border border-amber-200">
                      {st.id}
                    </span>
                    <span className="text-xs font-semibold text-emerald-700 bg-emerald-50 px-2 py-0.5 rounded-full border border-emerald-200">
                      Đang mở
                    </span>
                  </div>
                  <h3 className="text-base font-bold text-stone-900">{st.name}</h3>
                  <p className="text-xs sm:text-sm text-stone-600 mt-1.5 leading-relaxed">
                    {st.description}
                  </p>
                </div>
                <div className="pt-3 border-t border-stone-100 text-xs font-medium text-stone-500">
                  Sẵn sàng nhận vé món
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Đầu bếp trạm: Bảng chế biến KDS */}
      {activePage === 'cook_kds' && (
        <div className="space-y-5">
          <div className="bg-white rounded-2xl border border-stone-200 p-4 sm:p-5 shadow-2xs">
            <h2 className="text-lg sm:text-xl font-extrabold text-stone-900">
              Màn Hình Bếp — {currentUser.station_name || currentUser.station_id}
            </h2>
            <p className="text-sm text-stone-600 mt-0.5">
              Các món được xếp theo thứ tự gửi từ sớm đến muộn (vào trước làm trước).
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <DishCard
              mode="ticket"
              tableNo="Bàn 02"
              stationLabel={currentUser.station_id || 'ST01'}
              dishName="Dải lợn nướng than hoa"
              quantity={1}
              status="pending"
              elapsedText="Chờ 2 phút"
            >
              <button
                type="button"
                onClick={() => setStatusMessage('Đã bấm Nhận món "Dải lợn nướng than hoa" cho Bàn 02.')}
                className="min-h-[48px] flex-1 rounded-xl bg-sky-600 hover:bg-sky-700 text-white font-bold text-sm shadow-xs cursor-pointer"
              >
                Nhận món
              </button>
            </DishCard>

            <DishCard
              mode="ticket"
              tableNo="Bàn 04"
              stationLabel={currentUser.station_id || 'ST01'}
              dishName="Chân gà nướng muối ớt (Đĩa 6 chiếc)"
              quantity={2}
              note="Làm cháy cạnh"
              status="cooking"
              elapsedText="Đang nấu 04:15 / 10:00"
            >
              <button
                type="button"
                onClick={() => setStatusMessage('Đã báo Hoàn thành món "Chân gà nướng muối ớt" cho Bàn 04.')}
                className="min-h-[48px] flex-1 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-sm shadow-xs cursor-pointer"
              >
                Hoàn thành
              </button>
            </DishCard>
          </div>
        </div>
      )}

      <ConfirmModal
        open={Boolean(confirmAction)}
        title={confirmAction?.title}
        message={confirmAction?.message}
        confirmText={confirmAction?.confirmText}
        variant={confirmAction?.variant || 'primary'}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          const doneMsg = confirmAction?.onDone || 'Đã xác nhận thao tác.';
          setConfirmAction(null);
          setStatusMessage(doneMsg);
        }}
      />
    </AppLayout>
  );
}
