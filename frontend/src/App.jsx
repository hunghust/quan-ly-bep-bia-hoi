import React, { useCallback, useEffect, useRef, useState } from 'react';
import AppLayout from './components/AppLayout';
import LoginScreen from './components/LoginScreen';
import WaiterOrderScreen from './components/WaiterOrderScreen';
import WaiterReadyScreen from './components/WaiterReadyScreen';
import HeadChefPendingScreen from './components/HeadChefPendingScreen';
import HeadChefUpdatesScreen from './components/HeadChefUpdatesScreen';
import ChefStationOverviewScreen from './components/ChefStationOverviewScreen';
import HeadChefMenuScreen from './components/HeadChefMenuScreen';
import HeadChefIngredientsScreen from './components/HeadChefIngredientsScreen';
import HeadChefBomScreen from './components/HeadChefBomScreen';
import HeadChefStocktakeScreen from './components/HeadChefStocktakeScreen';
import LineCookKdsScreen from './components/LineCookKdsScreen';
import {
  getDefaultPageForRole,
  getHashForPage,
  getPageByHash,
} from './constants/navigation';
import {
  clearSession,
  getHealth,
  getMe,
  getMenuItems,
  getNotifications,
  getStations,
  getStoredToken,
  getTables,
  logout,
  markAllNotificationsRead,
  markNotificationRead,
} from './services/api';

const POLL_INTERVAL_MS = 2500;

export default function App() {
  const [backendHealthy, setBackendHealthy] = useState(false);
  const [authChecking, setAuthChecking] = useState(() => Boolean(getStoredToken()));
  const [currentUser, setCurrentUser] = useState(null);
  const [activePage, setActivePage] = useState('');

  const [stations, setStations] = useState([]);
  const [tables, setTables] = useState([]);
  const [menuItems, setMenuItems] = useState([]);
  const [notifications, setNotifications] = useState([]);

  const [statusMessage, setStatusMessage] = useState('');
  const lastMenuNotifIdRef = useRef(null);

  const refreshMenuItems = useCallback(() => {
    getMenuItems().then(setMenuItems).catch(() => {});
  }, []);

  const forceToLogin = useCallback((clearLocal = true) => {
    if (clearLocal) clearSession();
    setCurrentUser(null);
    setActivePage('');
    setNotifications([]);
    setStatusMessage('');
    lastMenuNotifIdRef.current = null;
    if (window.location.hash !== '#/login') {
      window.history.replaceState(null, '', '#/login');
    }
  }, []);

  // Kiểm tra kết nối máy chủ & khôi phục phiên đăng nhập hợp lệ qua GET /api/auth/me (PB-07)
  useEffect(() => {
    getHealth()
      .then((h) => setBackendHealthy(h?.status === 'healthy'))
      .catch(() => setBackendHealthy(false));

    const token = getStoredToken();
    if (!token) {
      if (window.location.hash !== '#/login') {
        window.history.replaceState(null, '', '#/login');
      }
      return;
    }

    getMe()
      .then((user) => {
        setCurrentUser(user);
        const restoredPage =
          getPageByHash(user.role, window.location.hash) || getDefaultPageForRole(user.role);
        setActivePage(restoredPage);
        const targetHash = getHashForPage(user.role, restoredPage);
        if (window.location.hash !== targetHash) {
          window.history.replaceState(null, '', targetHash);
        }
      })
      .catch(() => {
        forceToLogin(true);
      })
      .finally(() => {
        setAuthChecking(false);
      });
  }, [forceToLogin]);

  // Chặn bấm nút Back / đổi hash / BFCache quay lại trang cần đăng nhập sau khi đăng xuất (PB-08, R10)
  useEffect(() => {
    function enforceRouteGuard() {
      const hasToken = Boolean(getStoredToken());
      if (!hasToken || !currentUser) {
        forceToLogin(!hasToken);
        return;
      }
      const matchedPage = getPageByHash(currentUser.role, window.location.hash);
      if (matchedPage) {
        setActivePage(matchedPage);
      } else {
        const defaultPage = getDefaultPageForRole(currentUser.role);
        setActivePage(defaultPage);
        window.history.replaceState(null, '', getHashForPage(currentUser.role, defaultPage));
      }
    }

    function handlePageShow(event) {
      if (event.persisted || !getStoredToken()) {
        enforceRouteGuard();
      }
    }

    function handleStorage(event) {
      if (event.key === 'kbh_auth_token' && !event.newValue) {
        forceToLogin(false);
      }
    }

    window.addEventListener('hashchange', enforceRouteGuard);
    window.addEventListener('popstate', enforceRouteGuard);
    window.addEventListener('pageshow', handlePageShow);
    window.addEventListener('storage', handleStorage);
    return () => {
      window.removeEventListener('hashchange', enforceRouteGuard);
      window.removeEventListener('popstate', enforceRouteGuard);
      window.removeEventListener('pageshow', handlePageShow);
      window.removeEventListener('storage', handleStorage);
    };
  }, [currentUser, forceToLogin]);

  // Nạp danh mục nền tảng sau khi đăng nhập thành công
  useEffect(() => {
    if (!currentUser) return;
    getStations().then(setStations).catch(() => {});
    getTables().then(setTables).catch(() => {});
    refreshMenuItems();
  }, [currentUser, refreshMenuItems]);

  // Polling thông báo thật mỗi 2.5 giây theo chu kỳ tuần tự (PB-04, R11) & đồng bộ menu (R03)
  useEffect(() => {
    if (!currentUser) return undefined;
    let cancelled = false;
    let timerId = null;

    async function fetchLatestNotifications() {
      if (cancelled || !getStoredToken()) return;
      try {
        const rows = await getNotifications({
          role: currentUser.role,
          stationId: currentUser.station_id,
          userId: currentUser.id,
        });
        if (!cancelled && Array.isArray(rows) && getStoredToken()) {
          setNotifications((prev) => {
            if (
              prev.length === rows.length &&
              prev.every((p, idx) => p.id === rows[idx].id && p.read_at === rows[idx].read_at)
            ) {
              return prev;
            }
            return rows;
          });
          const maxMenuNotifId = rows
            .filter((n) => n.type === 'menu_changed')
            .reduce((maxId, n) => Math.max(maxId, n.id), 0);
          if (lastMenuNotifIdRef.current === null) {
            lastMenuNotifIdRef.current = maxMenuNotifId;
          } else if (maxMenuNotifId > lastMenuNotifIdRef.current) {
            lastMenuNotifIdRef.current = maxMenuNotifId;
            refreshMenuItems();
          }
        }
      } catch {
        // Bỏ qua lỗi mạng tạm thời; lần polling tiếp theo tự kết nối lại (NFR-07)
      } finally {
        if (!cancelled && getStoredToken()) {
          timerId = window.setTimeout(fetchLatestNotifications, POLL_INTERVAL_MS);
        }
      }
    }

    fetchLatestNotifications();
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [currentUser, refreshMenuItems]);

  function handleLoginSuccess(loginResponse) {
    const user = loginResponse?.user;
    if (!user) return;
    setCurrentUser(user);
    setBackendHealthy(true);
    const homePage = getDefaultPageForRole(user.role);
    setActivePage(homePage);
    setStatusMessage('');
    window.history.replaceState(null, '', getHashForPage(user.role, homePage));
  }

  function handleSelectPage(pageId) {
    if (!currentUser) return;
    setActivePage(pageId);
    setStatusMessage('');
    const nextHash = getHashForPage(currentUser.role, pageId);
    if (window.location.hash !== nextHash) {
      window.location.hash = nextHash;
    }
  }

  function handleLogout() {
    logout();
    forceToLogin(false);
  }

  async function handleMarkNotificationRead(id) {
    if (!currentUser) return;
    try {
      const updated = await markNotificationRead(id, {
        role: currentUser.role,
        stationId: currentUser.station_id,
        userId: currentUser.id,
      });
      setNotifications((prev) =>
        prev.map((n) =>
          n.id === id ? { ...n, read_at: updated?.read_at || new Date().toISOString() } : n
        )
      );
    } catch {
      // Giữ nguyên nếu có lỗi tạm thời
    }
  }

  async function handleMarkAllNotificationsRead() {
    if (!currentUser) return;
    try {
      await markAllNotificationsRead({
        role: currentUser.role,
        stationId: currentUser.station_id,
        userId: currentUser.id,
      });
      const now = new Date().toISOString();
      setNotifications((prev) => prev.map((n) => (n.read_at ? n : { ...n, read_at: now })));
    } catch {
      // Giữ nguyên nếu có lỗi tạm thời
    }
  }

  if (authChecking) {
    return (
      <div className="min-h-screen bg-stone-50 text-stone-700 flex items-center justify-center p-6">
        <div className="text-center space-y-2">
          <div className="text-3xl animate-pulse">🍻</div>
          <p className="text-sm font-semibold">Đang kiểm tra phiên đăng nhập...</p>
        </div>
      </div>
    );
  }

  if (!currentUser) {
    return <LoginScreen backendHealthy={backendHealthy} onLoginSuccess={handleLoginSuccess} />;
  }

  return (
    <AppLayout
      currentUser={currentUser}
      activePage={activePage}
      onSelectPage={handleSelectPage}
      notifications={notifications}
      onMarkNotificationRead={handleMarkNotificationRead}
      onMarkAllNotificationRead={handleMarkAllNotificationsRead}
      onLogout={handleLogout}
      backendHealthy={backendHealthy}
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

      {/* Waiter: Thực đơn gọi món & giỏ order (PB-11 / MH-W1) */}
      {activePage === 'waiter_order' && (
        <WaiterOrderScreen
          tables={tables}
          stations={stations}
          menuItems={menuItems}
          onRefreshMenu={refreshMenuItems}
          onStatusMessage={setStatusMessage}
        />
      )}

      {/* Waiter: Đơn & Món sẵn sàng cần bưng (PB-18, PB-22 / MH-W2) */}
      {activePage === 'waiter_ready' && (
        <WaiterReadyScreen
          menuItems={menuItems}
          stations={stations}
          notifications={notifications}
          onRefreshMenu={refreshMenuItems}
          onStatusMessage={setStatusMessage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Đơn gọi món chờ duyệt (PB-12 / MH-B1) */}
      {activePage === 'chef_pending' && (
        <HeadChefPendingScreen
          menuItems={menuItems}
          stations={stations}
          onStatusMessage={setStatusMessage}
          onSelectPage={handleSelectPage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Xác nhận cập nhật order (PB-30 / MH-B3) */}
      {activePage === 'chef_updates' && (
        <HeadChefUpdatesScreen
          stations={stations}
          onStatusMessage={setStatusMessage}
          onSelectPage={handleSelectPage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Sơ đồ trạm bếp (PB-16, PB-23, PB-25 / MH-B2) */}
      {activePage === 'chef_board' && (
        <ChefStationOverviewScreen
          stations={stations}
          onStatusMessage={setStatusMessage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Quản lý thực đơn (PB-20 / MH-B4) */}
      {activePage === 'chef_menu' && (
        <HeadChefMenuScreen
          stations={stations}
          onMenuMutated={refreshMenuItems}
          onStatusMessage={setStatusMessage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Danh mục nguyên liệu kho (PB-32 / MH-B5) */}
      {activePage === 'chef_ingredients' && (
        <HeadChefIngredientsScreen
          onStatusMessage={setStatusMessage}
          onSelectPage={handleSelectPage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Khai báo công thức định mức BOM (PB-33 / MH-B6) */}
      {activePage === 'chef_bom' && (
        <HeadChefBomScreen
          onStatusMessage={setStatusMessage}
          onSelectPage={handleSelectPage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Bếp trưởng: Kiểm kê & đồng bộ hàng tồn (PB-44, PB-45 / MH-B7) */}
      {activePage === 'chef_stocktake' && (
        <HeadChefStocktakeScreen
          onStatusMessage={setStatusMessage}
          onSelectPage={handleSelectPage}
          onAuthExpired={forceToLogin}
        />
      )}

      {/* Đầu bếp trạm: Bảng chế biến KDS (PB-15, PB-16, PB-17 / MH-K1) */}
      {activePage === 'cook_kds' && (
        <LineCookKdsScreen
          stationId={currentUser.station_id}
          stationName={currentUser.station_name}
          onStatusMessage={setStatusMessage}
          onAuthExpired={forceToLogin}
        />
      )}
    </AppLayout>
  );
}
