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

export const DEFAULT_COOKING_LIMIT_SECONDS = 10 * 60;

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

function formatMmSs(totalSeconds) {
  const abs = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(abs / 60);
  const secs = abs % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

export function getCookingCountdownInfo(
  startedAt,
  nowMs = Date.now(),
  limitSeconds = DEFAULT_COOKING_LIMIT_SECONDS
) {
  const started = parseServerTimestamp(startedAt);
  if (!started) {
    return {
      elapsedSec: 0,
      remainingSec: limitSeconds,
      isOverdue: false,
      label: `Đang nấu • Còn ${formatMmSs(limitSeconds)} / 10:00`,
    };
  }

  const elapsedSec = Math.max(0, Math.floor((nowMs - started.getTime()) / 1000));
  const remainingSec = limitSeconds - elapsedSec;
  if (remainingSec >= 0) {
    return {
      elapsedSec,
      remainingSec,
      isOverdue: false,
      label: `Đang nấu • Còn ${formatMmSs(remainingSec)} / 10:00`,
    };
  }

  return {
    elapsedSec,
    remainingSec,
    isOverdue: true,
    label: `Quá giờ +${formatMmSs(-remainingSec)} (hạn 10:00)`,
  };
}

