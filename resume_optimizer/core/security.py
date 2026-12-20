# -*- coding: utf-8 -*-
"""
安全能力：主密钥与 HKDF 派生、密码哈希、Fernet 加解密、掩码、CSRF、权限装饰器、
上传校验、操作日志与敏感信息脱敏。
"""
import base64
import functools
import hmac
import io
import logging
import os
import re
import secrets
import zipfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from werkzeug.security import check_password_hash, generate_password_hash

from core import config_manager, db
from core.utils import BusinessError, NotFoundError

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
_master_key = None
_known_secret = ""


def set_root(path):
    global ROOT, _master_key
    ROOT = Path(path)
    _master_key = None


def reset_master_key_cache():
    global _master_key
    _master_key = None


# ── 主密钥与派生 ───────────────────────────────────────────────────────────
def secret_key_path():
    override = os.environ.get("RESUME_OPT_SECRET_KEY_PATH")
    if override:
        return Path(override)
    return ROOT / "secret.key"


def load_master_key():
    global _master_key
    if _master_key is not None:
        return _master_key
    env_key = os.environ.get("RESUME_OPT_SECRET_KEY", "")
    if env_key and len(env_key) >= 32:
        _master_key = env_key.encode("utf-8")
        return _master_key
    path = secret_key_path()
    if path.exists():
        content = path.read_text(encoding="utf-8").strip()
        if content:
            _master_key = content.encode("utf-8")
            return _master_key
    generated = secrets.token_urlsafe(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        logger.info("已生成主密钥文件 secret.key，请妥善保管")
    except OSError as exc:
        logger.warning("写入 secret.key 失败，本次使用内存主密钥：%s", exc)
    _master_key = generated.encode("utf-8")
    return _master_key


def _hkdf(info: bytes) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"resume-optimizer",
        info=info,
    )
    return hkdf.derive(load_master_key())


def derive_session_key() -> str:
    return _hkdf(b"session-secret").hex()


def derive_fernet() -> Fernet:
    key = base64.urlsafe_b64encode(_hkdf(b"config-fernet"))
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    if plain is None:
        plain = ""
    if str(plain).startswith("enc:v1:"):
        return str(plain)
    token = derive_fernet().encrypt(str(plain).encode("utf-8")).decode("ascii")
    return "enc:v1:" + token


def decrypt_secret(stored: str) -> str:
    if not stored:
        return ""
    if not str(stored).startswith("enc:v1:"):
        logger.warning("检测到疑似明文配置，请在后台重新保存")
        return str(stored)
    try:
        token = str(stored)[len("enc:v1:"):]
        return derive_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, Exception) as exc:
        logger.error("配置密文解密失败（主密钥可能已更换）：%s", type(exc).__name__)
        return ""


def mask_secret(value: str) -> str:
    if not value:
        return "未配置"
    s = str(value)
    if len(s) >= 8:
        return s[:3] + "****" + s[-4:]
    if len(s) >= 4:
        return s[:1] + "****" + s[-1:]
    return "****"


# ── 密码哈希 ───────────────────────────────────────────────────────────────
_dummy_hash = None


def hash_password(pw: str) -> str:
    try:
        return generate_password_hash(pw, method="scrypt")
    except Exception:
        return generate_password_hash(pw, method="pbkdf2:sha256")


def verify_password(pw_hash: str, pw: str) -> bool:
    if not pw_hash:
        return False
    try:
        return check_password_hash(pw_hash, pw)
    except Exception:
        return False


def dummy_verify(pw: str = "dummy-password"):
    """对不存在的账号执行一次哈希校验以均衡耗时。"""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("dummy-password-for-timing")
    verify_password(_dummy_hash, pw)


# ── CSRF ──────────────────────────────────────────────────────────────────
class ForbiddenCSRF(Exception):
    pass


def get_csrf_token() -> str:
    from flask import session

    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf():
    from flask import jsonify, request, session

    if request.path.startswith("/api/"):
        token = request.headers.get("X-CSRF-Token", "")
    else:
        token = request.form.get("_csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    session_token = session.get("_csrf_token") or ""
    if not token or not session_token or not hmac.compare_digest(str(token), str(session_token)):
        if request.path.startswith("/api/"):
            return jsonify(error="CSRF 校验失败，请刷新页面重试"), 403
        raise ForbiddenCSRF()
    return None


def safe_next(next_url):
    if not next_url:
        return None
    s = str(next_url)
    if not s.startswith("/") or s.startswith("//"):
        return None
    if "\\" in s:
        return None
    return s


# ── 权限装饰器 ─────────────────────────────────────────────────────────────
def _deny_unauth():
    from flask import jsonify, redirect, request, url_for, flash

    if request.path.startswith("/api/"):
        return jsonify(error="未登录"), 401
    if request.method == "GET":
        flash("请先登录", "warning")
        next_url = request.full_path.rstrip("?")
        return redirect(url_for("auth.login", next=next_url))
    return redirect(url_for("auth.login"))


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        from flask import g, request

        if getattr(g, "user", None) is None:
            return _deny_unauth()
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        from flask import abort, g, request

        if getattr(g, "user", None) is None:
            return _deny_unauth()
        if g.user["role"] != "admin":
            try:
                with db.tx() as conn:
                    log_operation(conn, g.user, "admin_access_denied", "route", None,
                                  request.path, client_ip_placeholder())
            except Exception:
                logger.warning("写入越权访问日志失败", exc_info=True)
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def client_ip_placeholder():
    from core.utils import client_ip

    try:
        return client_ip()
    except Exception:
        return ""


# ── 上传校验 ───────────────────────────────────────────────────────────────
ALLOWED_UPLOAD_EXT = {".txt", ".docx", ".pdf"}


def check_upload_ext(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_UPLOAD_EXT:
        raise BusinessError("仅支持 txt / docx / pdf 格式")
    return ext


def check_upload_magic(ext, data: bytes):
    ext = (ext or "").lower()
    if ext == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise BusinessError("文件内容与格式不符或已损坏")
    elif ext == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            raise BusinessError("文件内容与格式不符或已损坏")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" not in zf.namelist():
                    raise BusinessError("文件内容与格式不符或已损坏")
        except BusinessError:
            raise
        except Exception:
            raise BusinessError("文件内容与格式不符或已损坏")
    elif ext == ".txt":
        if len(data) == 0 or b"\x00" in data:
            raise BusinessError("文件内容与格式不符或已损坏")


def validate_file_size(data: bytes):
    if data is None or len(data) == 0:
        raise BusinessError("文件为空")
    max_mb = config_manager.get("limit.max_upload_mb")
    if len(data) > max_mb * 1024 * 1024:
        raise BusinessError(f"文件超过大小限制（最大 {max_mb}MB）")


# ── 脱敏与操作日志 ─────────────────────────────────────────────────────────
_RE_SK = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
_RE_KV = re.compile(r"(?i)(api[_-]?key|password|passwd|authorization|token)([\"'\s]*[:=]\s*[\"']?)([^\s\"',}]+)")
_RE_BEARER = re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]+")


def strip_sensitive(text: str) -> str:
    if not text:
        return text or ""
    s = str(text)
    s = _RE_BEARER.sub("Bearer ****", s)
    s = _RE_SK.sub("sk-****", s)
    s = _RE_KV.sub(r"\1\2****", s)
    if _known_secret and len(_known_secret) >= 8 and _known_secret in s:
        s = s.replace(_known_secret, "sk-****")
    return s


def set_known_secret(value: str):
    global _known_secret
    _known_secret = value or ""


def log_operation(conn, user, action, target_type=None, target_id=None, detail=None, ip=None):
    uid = username = role = None
    if user is not None:
        try:
            uid = user["id"]
            username = user["username"]
            role = user["role"]
        except Exception:
            uid = user.get("id")
            username = user.get("username")
            role = user.get("role")
    clean_detail = strip_sensitive(detail or "")
    if len(clean_detail) > 500:
        clean_detail = clean_detail[:500]
    conn.execute(
        "INSERT INTO operation_log(user_id, username, role, action, target_type, target_id, detail, ip, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,datetime('now','localtime'))",
        (uid, username, role, action, target_type, target_id, clean_detail, ip),
    )


def assert_owner(row, user_id):
    if row is None or row["user_id"] != user_id:
        raise NotFoundError()
    return row
