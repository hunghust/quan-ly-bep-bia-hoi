"""Mô-đun điều khiển xác thực và phân quyền theo vai trò (PB-06).

Đáp ứng:
- Tài liệu Phân tích Thiết kế Phiên bản 6 (UC01 kịch bản 1.1; Phần V mục 1; Phần VI mục 2).
- Quy tắc nghiệp vụ R10, NFR-02:
  + Mật khẩu lưu và kiểm tra bằng bcrypt, không lưu thô, không trả password_hash ra API.
  + Lỗi sai tên đăng nhập hoặc mật khẩu trả về thông báo chung, không lộ tài khoản tồn tại.
  + Tài khoản bị vô hiệu hóa (active = 0) bị từ chối kèm thông báo tạm khóa.
  + Phiên làm việc dùng token ký HMAC-SHA256 có hạn dùng (exp) và hỗ trợ thu hồi khi đăng xuất (PB-08).
  + Cung cấp dependency phân quyền `get_current_user` & `require_roles(...)` trả HTTP 401 / 403.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Optional, Set, Union

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from database import get_db


VALID_ROLES: Set[str] = {"waiter", "head_chef", "line_cook"}

ROLE_HOME_SCREENS: Dict[str, str] = {
    "waiter": "MH-W1",
    "head_chef": "MH-B1",
    "line_cook": "MH-K1",
}

DEFAULT_TOKEN_TTL_SECONDS: int = 8 * 60 * 60  # 8 giờ làm việc / ca
_AUTH_SECRET: str = os.environ.get(
    "KITCHEN_AUTH_SECRET",
    "quan-ly-bep-bia-hoi-nhom-13-dev-secret-key",
)

# Hash bcrypt giả lập để giữ thời gian phản hồi đồng đều khi username không tồn tại
_DUMMY_BCRYPT_HASH: bytes = b"$2b$12$MeGOyFbI.ClRQaDfQ/blAulXYVhufjq8ofLcQnLk3KtQcIlcWRmzK"

# Kho lưu jti token đã thu hồi (hỗ trợ PB-08 Đăng xuất mà không đổi schema CSDL)
_REVOKED_LOCK = threading.Lock()
_REVOKED_JTIS: Dict[str, int] = {}

_bearer_scheme = HTTPBearer(auto_error=False)


class InvalidCredentialsError(PermissionError):
    """Ném ra khi sai tên đăng nhập hoặc mật khẩu (thông báo chung, không lộ tài khoản)."""


class AccountDisabledError(PermissionError):
    """Ném ra khi tài khoản đang bị vô hiệu hóa (active = 0)."""


class InvalidTokenError(PermissionError):
    """Ném ra khi token thiếu, sai chữ ký, đã hết hạn hoặc đã bị thu hồi."""


class InsufficientPermissionError(PermissionError):
    """Ném ra khi người dùng không đủ quyền vai trò để truy cập tài nguyên."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def _prune_revoked_locked(now: int) -> None:
    expired = [jti for jti, exp in _REVOKED_JTIS.items() if exp <= now]
    for jti in expired:
        _REVOKED_JTIS.pop(jti, None)


def _is_jti_revoked(jti: str, now: int) -> bool:
    with _REVOKED_LOCK:
        _prune_revoked_locked(now)
        return jti in _REVOKED_JTIS


def _revoke_jti(jti: str, exp: int) -> None:
    now = int(time.time())
    with _REVOKED_LOCK:
        _prune_revoked_locked(now)
        if exp > now:
            _REVOKED_JTIS[jti] = exp


def clear_revoked_tokens() -> None:
    """Xóa danh sách token thu hồi trong bộ nhớ (phục vụ cô lập unit test)."""
    with _REVOKED_LOCK:
        _REVOKED_JTIS.clear()


@dataclass
class User:
    """Thực thể nhân viên trong bảng \"User\" (Phần V, mục 1)."""

    id: int
    username: str
    password_hash: str
    full_name: str
    role: str
    station_id: Optional[str]
    active: int = 1
    station_name: Optional[str] = None
    created_at: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "User":
        """Khởi tạo User từ một bản ghi sqlite3.Row."""
        keys = row.keys()
        return cls(
            id=row["id"],
            username=row["username"],
            password_hash=row["password_hash"],
            full_name=row["full_name"],
            role=row["role"],
            station_id=row["station_id"],
            active=row["active"],
            station_name=row["station_name"] if "station_name" in keys else None,
            created_at=row["created_at"] if "created_at" in keys else None,
        )

    @classmethod
    def get_by_id(cls, conn: sqlite3.Connection, user_id: int) -> Optional["User"]:
        """Tìm nhân viên theo ID (kèm tên trạm nếu có)."""
        row = conn.execute(
            """
            SELECT u.id, u.username, u.password_hash, u.full_name, u.role,
                   u.station_id, u.active, u.created_at, s.name AS station_name
            FROM "User" u
            LEFT JOIN Station s ON u.station_id = s.id
            WHERE u.id = ?;
            """,
            (user_id,),
        ).fetchone()
        return cls.from_row(row) if row is not None else None

    @classmethod
    def get_by_username(cls, conn: sqlite3.Connection, username: str) -> Optional["User"]:
        """Tìm nhân viên theo username (kèm tên trạm nếu có)."""
        row = conn.execute(
            """
            SELECT u.id, u.username, u.password_hash, u.full_name, u.role,
                   u.station_id, u.active, u.created_at, s.name AS station_name
            FROM "User" u
            LEFT JOIN Station s ON u.station_id = s.id
            WHERE u.username = ?;
            """,
            (username,),
        ).fetchone()
        return cls.from_row(row) if row is not None else None

    def authenticate(self, password: str) -> bool:
        """Kiểm tra mật khẩu thô với password_hash bcrypt trong CSDL."""
        if not password or not self.password_hash:
            return False
        try:
            return bcrypt.checkpw(
                password.encode("utf-8"),
                self.password_hash.encode("utf-8"),
            )
        except ValueError:
            return False

    def has_permission(self, allowed_roles: Union[str, Iterable[str]]) -> bool:
        """Kiểm tra tài khoản đang kích hoạt và thuộc một trong các vai trò cho phép."""
        if self.active != 1:
            return False
        if isinstance(allowed_roles, str):
            return self.role == allowed_roles
        return self.role in set(allowed_roles)

    hasPermission = has_permission

    def to_dict(self) -> Dict[str, Any]:
        """Chuyển thông tin nhân viên thành dict an toàn (không chứa password_hash)."""
        return {
            "id": self.id,
            "username": self.username,
            "full_name": self.full_name,
            "role": self.role,
            "station_id": self.station_id,
            "station_name": self.station_name,
            "active": bool(self.active),
            "home_screen": ROLE_HOME_SCREENS.get(self.role),
        }


class AuthController:
    """Lớp điều khiển AuthController (mẫu BCE) xử lý đăng nhập, token và phân quyền."""

    @staticmethod
    def hash_password(password: str) -> str:
        """Băm mật khẩu bằng bcrypt (dùng khi tạo tài khoản mới hoặc kiểm thử)."""
        if not password:
            raise ValueError("Mật khẩu không được để trống.")
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    @staticmethod
    def create_access_token(
        user: User,
        *,
        expires_in: int = DEFAULT_TOKEN_TTL_SECONDS,
        secret: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Tạo token phiên làm việc ký HMAC-SHA256 có hạn dùng (exp)."""
        if expires_in <= 0:
            raise ValueError("Thời hạn token (expires_in) phải lớn hơn 0.")
        signing_key = (secret or _AUTH_SECRET).encode("utf-8")
        now = int(time.time())
        exp = now + expires_in

        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "sub": str(user.id),
            "username": user.username,
            "role": user.role,
            "station_id": user.station_id,
            "jti": secrets.token_hex(16),
            "iat": now,
            "exp": exp,
        }

        header_b64 = _b64url_encode(
            json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        payload_b64 = _b64url_encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        signature = hmac.new(signing_key, signing_input, hashlib.sha256).digest()
        token = f"{header_b64}.{payload_b64}.{_b64url_encode(signature)}"
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "expires_at": exp,
        }

    @staticmethod
    def decode_token(token: str, *, secret: Optional[str] = None) -> Dict[str, Any]:
        """Giải mã và kiểm tra chữ ký, hạn dùng và trạng thái thu hồi của token."""
        if not token or not isinstance(token, str):
            raise InvalidTokenError("Thiếu token xác thực.")

        parts = token.strip().split(".")
        if len(parts) != 3 or any(not p for p in parts):
            raise InvalidTokenError("Token không đúng định dạng.")

        header_b64, payload_b64, signature_b64 = parts
        signing_key = (secret or _AUTH_SECRET).encode("utf-8")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(signing_key, signing_input, hashlib.sha256).digest()

        try:
            actual_sig = _b64url_decode(signature_b64)
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception as exc:
            raise InvalidTokenError("Token không hợp lệ.") from exc

        if not hmac.compare_digest(actual_sig, expected_sig):
            raise InvalidTokenError("Chữ ký token không hợp lệ.")

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise InvalidTokenError("Thuật toán token không hợp lệ.")

        if not isinstance(payload, dict):
            raise InvalidTokenError("Nội dung token không hợp lệ.")

        now = int(time.time())
        exp = payload.get("exp")
        if not isinstance(exp, int) or now >= exp:
            raise InvalidTokenError("Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.")

        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti:
            raise InvalidTokenError("Token thiếu mã định danh phiên (jti).")

        if _is_jti_revoked(jti, now):
            raise InvalidTokenError("Phiên đăng nhập đã kết thúc.")

        return payload

    @classmethod
    def login(
        cls,
        conn: sqlite3.Connection,
        username: str,
        password: str,
        *,
        expires_in: int = DEFAULT_TOKEN_TTL_SECONDS,
    ) -> Dict[str, Any]:
        """Kịch bản 1.1: Xác thực nhân viên, kiểm tra active và cấp token theo vai trò."""
        cleaned_username = username.strip() if isinstance(username, str) else ""
        if not cleaned_username or not isinstance(password, str) or not password:
            raise InvalidCredentialsError("Tên đăng nhập hoặc mật khẩu không đúng.")

        user = User.get_by_username(conn, cleaned_username)
        if user is None:
            # Chạy bcrypt giả để không lộ thông tin tài khoản tồn tại qua thời gian phản hồi
            bcrypt.checkpw(password.encode("utf-8"), _DUMMY_BCRYPT_HASH)
            raise InvalidCredentialsError("Tên đăng nhập hoặc mật khẩu không đúng.")

        if not user.authenticate(password):
            raise InvalidCredentialsError("Tên đăng nhập hoặc mật khẩu không đúng.")

        if user.active != 1:
            raise AccountDisabledError("Tài khoản đã bị tạm khoá, vui lòng liên hệ quản lý.")

        token_info = cls.create_access_token(user, expires_in=expires_in)
        return {
            **token_info,
            "user": user.to_dict(),
            "home_screen": ROLE_HOME_SCREENS.get(user.role),
        }

    @classmethod
    def verify_user_from_token(
        cls,
        conn: sqlite3.Connection,
        token: str,
        *,
        secret: Optional[str] = None,
    ) -> User:
        """Giải mã token và nạp lại User đang hoạt động từ CSDL."""
        payload = cls.decode_token(token, secret=secret)
        try:
            user_id = int(payload.get("sub", ""))
        except (TypeError, ValueError) as exc:
            raise InvalidTokenError("Token chứa mã người dùng không hợp lệ.") from exc

        user = User.get_by_id(conn, user_id)
        if user is None:
            raise InvalidTokenError("Tài khoản của phiên đăng nhập không còn tồn tại.")
        if user.active != 1:
            raise AccountDisabledError("Tài khoản đã bị tạm khoá.")
        return user

    @classmethod
    def logout(cls, token: str, *, secret: Optional[str] = None) -> bool:
        """Thu hồi token hiện tại (nền tảng cho kịch bản 1.2 / PB-08)."""
        payload = cls.decode_token(token, secret=secret)
        _revoke_jti(payload["jti"], payload["exp"])
        return True


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: sqlite3.Connection = Depends(get_db),
) -> User:
    """FastAPI Dependency xác thực Bearer token và trả về User hiện tại."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để tiếp tục.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return AuthController.verify_user_from_token(db, credentials.credentials)
    except AccountDisabledError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_roles(*allowed_roles: str) -> Callable[..., User]:
    """Tạo FastAPI Dependency kiểm tra vai trò; sai quyền trả HTTP 403 (NFR-02, R10)."""
    invalid = set(allowed_roles) - VALID_ROLES
    if invalid:
        raise ValueError(f"Vai trò không hợp lệ trong require_roles: {sorted(invalid)}")

    def _role_checker(current_user: User = Depends(get_current_user)) -> User:
        if not current_user.has_permission(allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền thực hiện chức năng này.",
            )
        return current_user

    return _role_checker


require_waiter = require_roles("waiter")
require_head_chef = require_roles("head_chef")
require_line_cook = require_roles("line_cook")


class LoginRequest(BaseModel):
    """Dữ liệu đầu vào khi đăng nhập."""

    username: str = Field(..., min_length=1, description="Tên đăng nhập nhân viên")
    password: str = Field(..., min_length=1, description="Mật khẩu nhân viên")


router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/login")
def login_endpoint(body: LoginRequest, db: sqlite3.Connection = Depends(get_db)):
    """API đăng nhập (UC01 - Kịch bản 1.1, PB-06)."""
    try:
        return AuthController.login(db, body.username, body.password)
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except AccountDisabledError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


@router.get("/me")
def get_me_endpoint(current_user: User = Depends(get_current_user)):
    """API lấy thông tin phiên làm việc hiện tại của nhân viên đã đăng nhập."""
    return current_user.to_dict()


@router.post("/logout")
def logout_endpoint(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    _current_user: User = Depends(get_current_user),
):
    """API đăng xuất, thu hồi phiên làm việc hiện tại (UC01 - Kịch bản 1.2, PB-08)."""
    AuthController.logout(credentials.credentials)
    return {"message": "Đã đăng xuất thành công."}
