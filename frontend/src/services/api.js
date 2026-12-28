/**
 * Tầng dịch vụ API chuẩn hóa theo Hợp đồng API Sprint 1 (docs/API_Contract_Sprint1.md).
 * Mọi endpoint Sprint 1 (Auth, Notifications, Menu, Orders, Kitchen & Serving)
 * đều kết nối trực tiếp tới máy chủ FastAPI qua `/api/...`.
 */

const TOKEN_KEY = 'kbh_auth_token';
const USER_KEY = 'kbh_auth_user';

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

// ============================================================================
// Các API Nền tảng (PB-01..PB-03, PB-09)
// ============================================================================
export const getHealth = () => request('/api/health');
export const getStations = () => request('/api/stations');
export const getTables = () => request('/api/tables');
export const getMenuItems = () => request('/api/menu-items');
export const getAdminMenuItems = () => request('/api/menu-items?include_inactive=true');
export const createMenuItem = (payload) =>
  request('/api/menu-items', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
export const updateMenuItem = (menuItemId, payload) =>
  request(`/api/menu-items/${menuItemId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
export const setMenuItemActive = (menuItemId, active) =>
  request(`/api/menu-items/${menuItemId}/active`, {
    method: 'PATCH',
    body: JSON.stringify({ active: Boolean(active) }),
  });
export const setMenuItemSoldOut = (menuItemId, isSoldOut) =>
  request(`/api/menu-items/${menuItemId}/sold-out`, {
    method: 'PATCH',
    body: JSON.stringify({ is_sold_out: Boolean(isSoldOut) }),
  });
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
  clearSession();
  if (!token) return;
  try {
    await request('/api/auth/logout', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch {
    // Phiên cục bộ đã được dọn sạch; bỏ qua lỗi nếu token đã hết hạn trước đó
  }
}

// ============================================================================
// Order & Điều phối (PB-10, PB-12, PB-13 - OrderController & StationRoutingService thật)
// ============================================================================
export function createOrder(payload) {
  return request('/api/orders', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getPendingOrders() {
  return request('/api/orders?status=awaiting_confirm');
}

export function confirmOrder(orderId) {
  return request(`/api/orders/${orderId}/confirm`, {
    method: 'PUT',
  });
}

// ============================================================================
// Cập nhật Order & Duyệt Diff (PB-21, PB-22, PB-26..PB-30)
// ============================================================================
export function getMyOrders() {
  return request('/api/orders?mine=true');
}

export function updateOrder(orderId, items) {
  return request(`/api/orders/${orderId}`, {
    method: 'PUT',
    body: JSON.stringify({ items }),
  });
}

export function getOrderUpdates({ status, orderId } = {}) {
  const params = new URLSearchParams();
  if (status) params.set('status', status);
  if (orderId != null) params.set('order_id', String(orderId));
  const qs = params.toString();
  return request(`/api/order-updates${qs ? `?${qs}` : ''}`);
}

export function getOrderUpdate(updateId) {
  return request(`/api/order-updates/${updateId}`);
}

export function applyOrderUpdate(updateId) {
  return request(`/api/order-updates/${updateId}/apply`, {
    method: 'PUT',
  });
}

// ============================================================================
// Nguyên liệu kho & Định mức BOM (PB-32, PB-33 - InventoryService thật)
// ============================================================================
export function getIngredients({ search } = {}) {
  const params = new URLSearchParams();
  if (search && search.trim()) params.set('search', search.trim());
  const qs = params.toString();
  return request(`/api/ingredients${qs ? `?${qs}` : ''}`);
}

export function createIngredient(payload) {
  return request('/api/ingredients', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateIngredient(ingredientId, payload) {
  return request(`/api/ingredients/${ingredientId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function deleteIngredient(ingredientId) {
  return request(`/api/ingredients/${ingredientId}`, {
    method: 'DELETE',
  });
}

export function receiveIngredientStock(ingredientId, payload) {
  return request(`/api/ingredients/${ingredientId}/receive`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function adjustIngredientStock(ingredientId, payload) {
  return request(`/api/ingredients/${ingredientId}/adjust`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getIngredientMovements(ingredientId, limit = 50) {
  return request(`/api/ingredients/${ingredientId}/movements?limit=${encodeURIComponent(limit)}`);
}

export function getBomOverview() {
  return request('/api/bom');
}

export function getDishBom(menuItemId) {
  return request(`/api/bom/${menuItemId}`);
}

export function saveDishBom(menuItemId, lines) {
  return request(`/api/bom/${menuItemId}`, {
    method: 'PUT',
    body: JSON.stringify({ lines }),
  });
}

// ============================================================================
// Kiểm kê kho cuối ngày (PB-44, PB-45 - InventoryService thật)
// ============================================================================
export function getStocktakes() {
  return request('/api/stocktakes');
}

export function getStocktake(stocktakeId) {
  return request(`/api/stocktakes/${stocktakeId}`);
}

export function createStocktake(lines) {
  return request('/api/stocktakes', {
    method: 'POST',
    body: JSON.stringify({ lines }),
  });
}

export function syncStocktake(stocktakeId) {
  return request(`/api/stocktakes/${stocktakeId}/sync`, {
    method: 'PUT',
  });
}

// ============================================================================
// Tiến độ chế biến tại trạm & Bưng món (PB-15..PB-18 - KitchenController thật)
// ============================================================================
export function getStationItems(stationId) {
  return request(`/api/stations/${encodeURIComponent(stationId)}/items`);
}

export function getStationsBoard() {
  return request('/api/stations/board');
}

export function getReadyItems() {
  return request('/api/order-items/ready');
}

export function changeItemStatus(itemId, status) {
  return request(`/api/order-items/${itemId}/status`, {
    method: 'PUT',
    body: JSON.stringify({ status }),
  });
}

// ============================================================================
// Điều chuyển món giữa các trạm (PB-24, PB-25 - StationRoutingService thật)
// ============================================================================
export function reassignOrderItems(reassignments) {
  return request('/api/order-items/reassign', {
    method: 'PUT',
    body: JSON.stringify({ reassignments }),
  });
}

export function reassignOrderItem(itemId, stationId) {
  return request(`/api/order-items/${itemId}/reassign`, {
    method: 'PUT',
    body: JSON.stringify({ station_id: stationId }),
  });
}
