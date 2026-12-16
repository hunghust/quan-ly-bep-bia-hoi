import React, { useState } from 'react';
import { login } from '../services/api';

const QUICK_ACCOUNTS = [
  { username: 'waiter_01', label: 'Phục vụ', roleHint: 'waiter_01' },
  { username: 'bep_truong', label: 'Bếp trưởng', roleHint: 'bep_truong' },
  { username: 'bep_nuong', label: 'Đầu bếp Nướng', roleHint: 'bep_nuong' },
];

/**
 * Màn hình đăng nhập (PB-07 / MH-01) — Tông Sáng ấm áp thân thiện nhà hàng.
 * - Gọi API thật POST /api/auth/login (PB-06).
 * - Hiển thị lỗi rõ ràng khi sai mật khẩu (401) hoặc tài khoản bị khoá (403).
 * - Tối ưu thao tác cảm ứng trên mobile và tablet (NFR-04).
 */
export default function LoginScreen({ backendHealthy = false, onLoginSuccess }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    const cleanedUsername = username.trim();
    if (!cleanedUsername || !password) {
      setError('Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.');
      return;
    }

    setError('');
    setSubmitting(true);
    try {
      const res = await login(cleanedUsername, password);
      onLoginSuccess?.(res);
    } catch (err) {
      setError(err?.message || 'Đăng nhập thất bại. Vui lòng thử lại.');
    } finally {
      setSubmitting(false);
    }
  }

  function handleQuickFill(sampleUsername) {
    setUsername(sampleUsername);
    setPassword('123456');
    setError('');
  }

  return (
    <div className="min-h-screen bg-stone-50 text-stone-900 flex flex-col justify-center items-center px-4 py-8">
      <div className="w-full max-w-md space-y-5">
        {/* Khối nhận diện quán */}
        <div className="text-center space-y-2">
          <div className="mx-auto h-16 w-16 rounded-2xl bg-amber-100 border border-amber-200 flex items-center justify-center text-4xl shadow-xs">
            🍻
          </div>
          <h1 className="text-2xl font-extrabold text-stone-900 tracking-tight">
            Bếp Bia Hơi Hà Nội
          </h1>
          <p className="text-sm text-stone-600">
            Hệ thống điều phối bếp & gọi món — Nhóm 13
          </p>
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full border bg-white border-stone-200 text-stone-700">
            <span
              className={`h-2 w-2 rounded-full ${
                backendHealthy ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'
              }`}
            />
            <span>{backendHealthy ? 'Máy chủ sẵn sàng' : 'Chưa kết nối máy chủ'}</span>
          </div>
        </div>

        {/* Thẻ Form đăng nhập */}
        <div className="rounded-2xl bg-white border border-stone-200 shadow-sm p-6 sm:p-7 space-y-5">
          <div>
            <h2 className="text-lg font-bold text-stone-900">Đăng nhập tài khoản</h2>
            <p className="text-xs sm:text-sm text-stone-500 mt-0.5">
              Hệ thống tự động mở đúng màn hình theo vai trò của bạn.
            </p>
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm font-medium text-rose-800 flex items-start gap-2"
            >
              <span aria-hidden="true">⚠️</span>
              <span>{error}</span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            <div className="space-y-1.5">
              <label htmlFor="login-username" className="block text-sm font-semibold text-stone-800">
                Tên đăng nhập
              </label>
              <input
                id="login-username"
                name="username"
                type="text"
                autoComplete="username"
                placeholder="Ví dụ: waiter_01, bep_truong, bep_nuong"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                disabled={submitting}
                className="w-full min-h-[48px] px-4 rounded-xl bg-stone-50 border border-stone-300 text-stone-900 placeholder-stone-400 text-sm sm:text-base focus:outline-none focus:ring-2 focus:ring-amber-400 focus:border-amber-500 focus:bg-white transition"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="login-password" className="block text-sm font-semibold text-stone-800">
                Mật khẩu
              </label>
              <div className="relative flex items-center">
                <input
                  id="login-password"
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  placeholder="Nhập mật khẩu"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  disabled={submitting}
                  className="w-full min-h-[48px] pl-4 pr-20 rounded-xl bg-stone-50 border border-stone-300 text-stone-900 placeholder-stone-400 text-sm sm:text-base focus:outline-none focus:ring-2 focus:ring-amber-400 focus:border-amber-500 focus:bg-white transition"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                  className="absolute right-1.5 min-h-[40px] px-3 rounded-lg text-xs font-bold text-stone-600 hover:text-stone-900 hover:bg-stone-200/70 transition cursor-pointer"
                >
                  {showPassword ? 'Ẩn' : 'Hiện'}
                </button>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full min-h-[50px] rounded-xl bg-amber-500 hover:bg-amber-400 active:scale-[0.99] text-stone-950 font-extrabold text-base shadow-xs transition disabled:opacity-60 cursor-pointer"
            >
              {submitting ? 'Đang đăng nhập...' : 'Đăng nhập'}
            </button>
          </form>

          {/* Điền nhanh tài khoản mẫu để test/demo theo 3 vai trò */}
          <div className="pt-4 border-t border-stone-100 space-y-2.5">
            <p className="text-xs font-medium text-stone-500 text-center">
              Điền nhanh tài khoản thử nghiệm (mật khẩu: <span className="font-mono font-bold text-stone-700">123456</span>):
            </p>
            <div className="grid grid-cols-3 gap-2">
              {QUICK_ACCOUNTS.map((acc) => (
                <button
                  key={acc.username}
                  type="button"
                  onClick={() => handleQuickFill(acc.username)}
                  className="min-h-[44px] px-2 py-1.5 rounded-xl bg-amber-50 hover:bg-amber-100 border border-amber-200 text-amber-900 text-xs font-bold transition cursor-pointer flex flex-col items-center justify-center leading-tight"
                >
                  <span>{acc.label}</span>
                  <span className="text-[11px] font-mono text-amber-700 font-normal mt-0.5">
                    {acc.roleHint}
                  </span>
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

