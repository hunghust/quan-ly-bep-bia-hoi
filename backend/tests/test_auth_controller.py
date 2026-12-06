"""Unit tests và API handler tests cho AuthController và phân quyền (PB-06).

Bao phủ:
- UC01 (1.1): Đăng nhập thành công theo 3 vai trò (head_chef, line_cook, waiter) với seed bcrypt.
- UC01 (2a): Sai username hoặc sai password trả lỗi 401 chung, không lộ tài khoản tồn tại.
- UC01 (2b): Tài khoản bị vô hiệu hoá (active = 0) trả lỗi 403 tạm khoá khi đúng mật khẩu.
- NFR-02: Token ký HMAC-SHA256 có hạn dùng, kiểm tra giả mạo, hết hạn, thu hồi và khoá giữa phiên.
- R10 & NFR-02: Middleware/dependency `get_current_user` & `require_roles` trả 401/403 đúng chuẩn.
- Đăng ký route `/api/auth/login` và `/api/auth/me` trong FastAPI app.
"""

import sqlite3
import time

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from auth_controller import (
    AccountDisabledError,
    AuthController,
    InvalidCredentialsError,
    InvalidTokenError,
    LoginRequest,
    User,
    clear_revoked_tokens,
    get_current_user,
    get_me_endpoint,
    login_endpoint,
    logout_endpoint,
    require_roles,
)
from database import INIT_SQL_PATH
from main import app


@pytest.fixture
def db_conn(tmp_path):
    """Tạo CSDL SQLite sạch cho mỗi ca kiểm thử từ init_db.sql."""
    clear_revoked_tokens()
    db_file = tmp_path / "test_auth.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    with open(INIT_SQL_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    yield conn
    conn.close()
    clear_revoked_tokens()


@pytest.mark.parametrize(
    "username,expected_role,expected_station,expected_screen",
    [
        ("bep_truong", "head_chef", None, "MH-B1"),
        ("bep_nuong", "line_cook", "ST01", "MH-K1"),
        ("waiter_01", "waiter", None, "MH-W1"),
    ],
)
def test_login_success_seed_accounts_and_home_screens(
    db_conn, username, expected_role, expected_station, expected_screen
):
    """UC01 (1.1): Đăng nhập thành công bằng hash bcrypt mẫu, trả token và đúng màn hình vai trò."""
    result = AuthController.login(db_conn, username, "123456")

    assert result["token_type"] == "bearer"
    assert isinstance(result["access_token"], str) and len(result["access_token"].split(".")) == 3
    assert result["expires_in"] > 0
    assert result["expires_at"] > int(time.time())
    assert result["home_screen"] == expected_screen

    user_info = result["user"]
    assert user_info["username"] == username
    assert user_info["role"] == expected_role
    assert user_info["station_id"] == expected_station
    assert user_info["active"] is True
    assert "password_hash" not in user_info


def test_login_generic_error_prevents_user_enumeration(db_conn):
    """UC01 (2a) & NFR-02: Sai username và sai password trả đúng một thông báo lỗi chung."""
    with pytest.raises(InvalidCredentialsError) as exc_unknown_user:
        AuthController.login(db_conn, "khong_ton_tai", "123456")

    with pytest.raises(InvalidCredentialsError) as exc_wrong_pass:
        AuthController.login(db_conn, "waiter_01", "sai_mat_khau")

    with pytest.raises(InvalidCredentialsError) as exc_empty:
        AuthController.login(db_conn, "   ", "")

    assert str(exc_unknown_user.value) == str(exc_wrong_pass.value)
    assert str(exc_empty.value) == str(exc_wrong_pass.value)


def test_login_disabled_account_behavior(db_conn):
    """UC01 (2b): Tài khoản active=0 từ chối kèm thông báo tạm khoá khi đúng mật khẩu."""
    db_conn.execute('UPDATE "User" SET active = 0 WHERE username = "waiter_02";')
    db_conn.commit()

    # Sai mật khẩu trên tài khoản bị khoá vẫn chỉ báo lỗi chung (không lộ trạng thái)
    with pytest.raises(InvalidCredentialsError):
        AuthController.login(db_conn, "waiter_02", "sai_mat_khau")

    # Đúng mật khẩu trên tài khoản bị khoá báo tạm khoá
    with pytest.raises(AccountDisabledError):
        AuthController.login(db_conn, "waiter_02", "123456")


def test_token_tampering_expiry_revocation_and_deactivation(db_conn):
    """NFR-02: Token bị sửa, hết hạn, thu hồi hoặc tài khoản bị khoá đều bị từ chối."""
    login_res = AuthController.login(db_conn, "bep_truong", "123456")
    token = login_res["access_token"]

    # Token hợp lệ
    verified = AuthController.verify_user_from_token(db_conn, token)
    assert verified.username == "bep_truong"

    # Giả mạo chữ ký
    parts = token.split(".")
    tampered = f"{parts[0]}.{parts[1]}.tampered_sig"
    with pytest.raises(InvalidTokenError):
        AuthController.verify_user_from_token(db_conn, tampered)

    # Token hết hạn (exp trong quá khứ)
    user = User.get_by_username(db_conn, "bep_truong")
    expired_token_info = AuthController.create_access_token(user, expires_in=1)
    # Dịch thời gian payload? Tạo payload giả lập exp quá khứ không qua create_access_token
    # bằng cách chỉnh sửa bằng decode -> kiểm tra monkeypatch time.time
    orig_time = time.time
    try:
        time.time = lambda: orig_time() + 10
        with pytest.raises(InvalidTokenError):
            AuthController.verify_user_from_token(db_conn, expired_token_info["access_token"])
    finally:
        time.time = orig_time

    # Thu hồi token (chuẩn bị cho PB-08 logout)
    AuthController.logout(token)
    with pytest.raises(InvalidTokenError):
        AuthController.verify_user_from_token(db_conn, token)

    # Tài khoản bị khoá sau khi đã đăng nhập -> token mới tạo trước đó cũng bị chặn
    token_w1 = AuthController.login(db_conn, "waiter_01", "123456")["access_token"]
    db_conn.execute('UPDATE "User" SET active = 0 WHERE username = "waiter_01";')
    db_conn.commit()
    with pytest.raises(AccountDisabledError):
        AuthController.verify_user_from_token(db_conn, token_w1)


def test_rbac_dependencies_return_401_and_403(db_conn):
    """R10 & NFR-02: Thiếu/sai token trả 401; sai vai trò trả 403."""
    chef_token = AuthController.login(db_conn, "bep_truong", "123456")["access_token"]
    waiter_token = AuthController.login(db_conn, "waiter_01", "123456")["access_token"]
    cook_token = AuthController.login(db_conn, "bep_nuong", "123456")["access_token"]

    # Thiếu credentials -> 401
    with pytest.raises(HTTPException) as exc_missing:
        get_current_user(credentials=None, db=db_conn)
    assert exc_missing.value.status_code == 401
    assert exc_missing.value.headers == {"WWW-Authenticate": "Bearer"}

    # Sai token -> 401
    with pytest.raises(HTTPException) as exc_bad:
        get_current_user(
            credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="abc.def.ghi"),
            db=db_conn,
        )
    assert exc_bad.value.status_code == 401

    chef_user = get_current_user(
        credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=chef_token),
        db=db_conn,
    )
    waiter_user = get_current_user(
        credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=waiter_token),
        db=db_conn,
    )
    cook_user = get_current_user(
        credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=cook_token),
        db=db_conn,
    )

    only_head_chef = require_roles("head_chef")
    assert only_head_chef(chef_user).username == "bep_truong"

    with pytest.raises(HTTPException) as exc_waiter_forbidden:
        only_head_chef(waiter_user)
    assert exc_waiter_forbidden.value.status_code == 403

    with pytest.raises(HTTPException) as exc_cook_forbidden:
        only_head_chef(cook_user)
    assert exc_cook_forbidden.value.status_code == 403

    chef_or_waiter = require_roles("head_chef", "waiter")
    assert chef_or_waiter(waiter_user).role == "waiter"
    with pytest.raises(HTTPException) as exc_cook_forbidden_2:
        chef_or_waiter(cook_user)
    assert exc_cook_forbidden_2.value.status_code == 403

    with pytest.raises(ValueError):
        require_roles("invalid_role")


def test_fastapi_auth_routes_and_endpoints(db_conn):
    """Kiểm tra route `/api/auth/login`, `/api/auth/me` trong FastAPI app và mã lỗi HTTP."""
    paths = app.openapi()["paths"]
    assert "/api/auth/login" in paths
    assert "/api/auth/me" in paths

    login_res = login_endpoint(LoginRequest(username="bep_nuong", password="123456"), db=db_conn)
    assert login_res["user"]["station_id"] == "ST01"
    assert login_res["home_screen"] == "MH-K1"

    current_user = get_current_user(
        credentials=HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=login_res["access_token"]
        ),
        db=db_conn,
    )
    me_res = get_me_endpoint(current_user=current_user)
    assert me_res["username"] == "bep_nuong"
    assert me_res["station_name"] == "Trạm Nướng"

    with pytest.raises(HTTPException) as exc_401:
        login_endpoint(LoginRequest(username="bep_nuong", password="wrong"), db=db_conn)
    assert exc_401.value.status_code == 401

    db_conn.execute('UPDATE "User" SET active = 0 WHERE username = "bep_nuong";')
    db_conn.commit()
    with pytest.raises(HTTPException) as exc_403:
        login_endpoint(LoginRequest(username="bep_nuong", password="123456"), db=db_conn)
    assert exc_403.value.status_code == 403


def test_logout_endpoint_revokes_token_pb08(db_conn):
    """Kiểm tra PB-08: route `/api/auth/logout` thu hồi token và chặn dùng lại sau đăng xuất."""
    assert "/api/auth/logout" in app.openapi()["paths"]

    login_res = login_endpoint(LoginRequest(username="waiter_01", password="123456"), db=db_conn)
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=login_res["access_token"])

    user = get_current_user(credentials=creds, db=db_conn)
    assert user.username == "waiter_01"

    logout_res = logout_endpoint(credentials=creds, _current_user=user)
    assert logout_res["message"] == "Đã đăng xuất thành công."

    # Sau khi đăng xuất, token cũ phải bị từ chối với HTTP 401
    with pytest.raises(HTTPException) as exc_after_logout:
        get_current_user(credentials=creds, db=db_conn)
    assert exc_after_logout.value.status_code == 401
