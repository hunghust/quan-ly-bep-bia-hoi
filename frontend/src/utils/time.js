/**
 * Tiện ích chuẩn hóa & định dạng mốc thời gian từ SQLite CURRENT_TIMESTAMP (UTC).
 */

export function parseServerTimestamp(value) {
  if (!value) return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;

  const raw = String(value).trim();
  if (!raw) return null;

  // SQLite CURRENT_TIMESTAMP trả định dạng "YYYY-MM-DD HH:MM:SS" theo UTC
  const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$/.test(raw)
    ? `${raw.replace(' ', 'T')}Z`
    : raw;

  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatOrderClock(value) {
  const date = parseServerTimestamp(value);
  if (!date) return '--:--';
  return date.toLocaleTimeString('vi-VN', {
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatElapsedSince(value, nowMs = Date.now()) {
  const date = parseServerTimestamp(value);
  if (!date) return 'Vừa gửi';

  const diffSec = Math.max(0, Math.floor((nowMs - date.getTime()) / 1000));
  if (diffSec < 60) return 'Vừa gửi';

  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `Chờ ${diffMin} phút`;

  const hours = Math.floor(diffMin / 60);
  const mins = diffMin % 60;
  return mins > 0 ? `Chờ ${hours}g ${mins}p` : `Chờ ${hours} giờ`;
}

