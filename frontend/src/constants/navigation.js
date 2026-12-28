export const ROLE_LABELS = {
  waiter: 'Nhân viên phục vụ',
  head_chef: 'Bếp trưởng',
  line_cook: 'Đầu bếp trạm',
};

// Cấu hình menu điều hướng và đường dẫn hash riêng cho từng vai trò (PB-05, PB-07, R10)
export const ROLE_NAV_ITEMS = {
  waiter: [
    { id: 'waiter_order', label: 'Tạo order', screenCode: 'MH-W1', icon: '📝', hash: '#/waiter/order' },
    { id: 'waiter_ready', label: 'Đơn & Món cần bưng', screenCode: 'MH-W2', icon: '🍽️', hash: '#/waiter/ready' },
  ],
  head_chef: [
    { id: 'chef_pending', label: 'Order chờ xác nhận', screenCode: 'MH-B1', icon: '📥', hash: '#/head-chef/pending' },
    { id: 'chef_updates', label: 'Cập nhật order', screenCode: 'MH-B3', icon: '🔄', hash: '#/head-chef/updates' },
    { id: 'chef_board', label: 'Sơ đồ trạm', screenCode: 'MH-B2', icon: '📊', hash: '#/head-chef/board' },
    { id: 'chef_menu', label: 'Thực đơn', screenCode: 'MH-B4', icon: '📋', hash: '#/head-chef/menu' },
    { id: 'chef_ingredients', label: 'Nguyên liệu', screenCode: 'MH-B5', icon: '🧂', hash: '#/head-chef/ingredients' },
    { id: 'chef_bom', label: 'Định mức BOM', screenCode: 'MH-B6', icon: '📖', hash: '#/head-chef/bom' },
    { id: 'chef_stocktake', label: 'Kiểm kê kho', screenCode: 'MH-B7', icon: '🧮', hash: '#/head-chef/stocktake' },
  ],
  line_cook: [
    { id: 'cook_kds', label: 'Màn hình trạm bếp', screenCode: 'MH-K1', icon: '🔥', hash: '#/kitchen' },
  ],
};

export function getDefaultPageForRole(role) {
  return ROLE_NAV_ITEMS[role]?.[0]?.id || '';
}

export function getHashForPage(role, pageId) {
  const found = (ROLE_NAV_ITEMS[role] || []).find((item) => item.id === pageId);
  return found?.hash || '#/login';
}

export function getPageByHash(role, hash) {
  if (!hash) return null;
  const cleanHash = hash.split('?')[0];
  const found = (ROLE_NAV_ITEMS[role] || []).find((item) => item.hash === cleanHash);
  return found ? found.id : null;
}
