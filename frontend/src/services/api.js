/**
 * Tầng dịch vụ API chuẩn hóa theo Hợp đồng API Sprint 1 (docs/API_Contract_Sprint1.md).
 *
 * Cơ chế hoạt động:
 * - Các API đã hoàn thiện trên Backend (Auth, Notifications, Menu, Stations, Tables, Health)
 *   gọi thẳng tới máy chủ FastAPI qua `/api/...`.
 * - Các API Order & KDS đang chờ triển khai ở chặng sau dùng fallback mock tạm thời
 *   khi endpoint trả HTTP 404.
 * - Mọi lỗi nghiệp vụ thật từ Backend (400, 401, 403, 409, 422) đều được giữ nguyên.
 */

const TOKEN_KEY = 'kbh_auth_token';
const USER_KEY = 'kbh_auth_user';
const FORCE_MOCK = import.meta.env.VITE_FORCE_MOCK === 'true';

export class ApiError extends Error {
  constructor(message, status, data = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
  }
}

export function getStoredToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function getStoredUser() {
  try {
    const raw = localStorage.getItem(USER_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function saveSession(token, user) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
}

export function clearSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

async function request(path, options = {}) {
  const token = getStoredToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers,
    });
  } catch {
    throw new ApiError('Không thể kết nối tới máy chủ Backend. Vui lòng kiểm tra server.', 0);
  }

  let data = null;
  const contentType = response.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    data = await response.json();
  }

  if (!response.ok) {
    const message = data?.detail || data?.message || `Lỗi máy chủ (${response.status})`;
    throw new ApiError(message, response.status, data);
  }

  return data;
}

/**
 * Gọi endpoint thật; chỉ fallback sang mockFn nếu endpoint chưa tồn tại trên server (HTTP 404).
 */
async function requestWithMockFallback(path, options, mockFn) {
  if (FORCE_MOCK) {
    return mockFn();
  }
  try {
    return await request(path, options);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404 && typeof mockFn === 'function') {
      return mockFn();
    }
    throw err;
  }
}

// ============================================================================
// Các API Nền tảng (PB-01..PB-03, PB-09)
// ============================================================================
export const getHealth = () => request('/api/health');
export const getStations = () => request('/api/stations');
export const getTables = () => request('/api/tables');
export const getMenuItems = () => request('/api/menu-items');
export const getUsers = () => request('/api/users');

// ============================================================================
// Thông báo thời gian thực qua Polling (PB-04 - NotificationService thật)
// ============================================================================
export function getNotifications({ role, stationId, userId, sinceId, unreadOnly } = {}) {
  const params = new URLSearchParams();
  if (role) params.set('role', role);
  if (stationId) params.set('station_id', stationId);
  if (userId != null) params.set('user_id', String(userId));
  if (sinceId != null) params.set('since_id', String(sinceId));
  if (unreadOnly) params.set('unread_only', 'true');

  return request(`/api/notifications?${params.toString()}`);
}

export function markNotificationRead(notificationId, { role, stationId, userId } = {}) {
  const params = new URLSearchParams();
  if (role) params.set('role', role);
  if (stationId) params.set('station_id', stationId);
  if (userId != null) params.set('user_id', String(userId));
  const qs = params.toString();

  return request(`/api/notifications/${notificationId}/read${qs ? `?${qs}` : ''}`, {
    method: 'PATCH',
  });
}

export function markAllNotificationsRead({ role, stationId, userId } = {}) {
  const params = new URLSearchParams();
  if (role) params.set('role', role);
  if (stationId) params.set('station_id', stationId);
  if (userId != null) params.set('user_id', String(userId));

  return request(`/api/notifications/read-all?${params.toString()}`, {
    method: 'PATCH',
  });
}

// ============================================================================
// Xác thực & Phiên làm việc (PB-06, PB-07, PB-08 - AuthController thật)
// ============================================================================
export async function login(username, password) {
  const res = await request('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });

  const token = res?.access_token || res?.token;
  if (token && res?.user) {
    saveSession(token, res.user);
  }
  return { ...res, token };
}

export function getMe() {
  return request('/api/auth/me');
}

export async function logout() {
  const token = getStoredToken();
  try {
    if (token) {
      await request('/api/auth/logout', { method: 'POST' });
    }
  } catch {
    // Dù token đã hết hạn (401) hoặc mất mạng vẫn dọn sạch phiên cục bộ
  } finally {
    clearSession();
  }
}

// ============================================================================
// Order & Điều phối (PB-10, PB-12, PB-13) & KDS (PB-15..PB-18)
// ============================================================================
export function createOrder(payload) {
  return requestWithMockFallback(
    '/api/orders',
    { method: 'POST', body: JSON.stringify(payload) },
    () => ({
      id: Math.floor(Math.random() * 1000) + 100,
      table_no: payload.table_no,
      status: 'awaiting_confirm',
      created_at: new Date().toISOString(),
      items: payload.items,
      isMock: true,
    })
  );
}

export function getPendingOrders() {
  return requestWithMockFallback('/api/orders?status=awaiting_confirm', {}, () => []);
}

export function confirmOrder(orderId) {
  return requestWithMockFallback(
    `/api/orders/${orderId}/confirm`,
    { method: 'PUT' },
    () => ({ id: orderId, status: 'confirmed', already_confirmed: false, isMock: true })
  );
}

export function getStationItems(stationId) {
  return requestWithMockFallback(`/api/stations/${stationId}/items`, {}, () => []);
}

export function getReadyItems() {
  return requestWithMockFallback('/api/order-items/ready', {}, () => []);
}

export function changeItemStatus(itemId, status) {
  return requestWithMockFallback(
    `/api/order-items/${itemId}/status`,
    { method: 'PUT', body: JSON.stringify({ status }) },
    () => ({ id: itemId, status, isMock: true })
  );
}
