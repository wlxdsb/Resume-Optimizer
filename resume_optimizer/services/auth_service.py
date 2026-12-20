# -*- coding: utf-8 -*-
"""
认证与用户资料服务。不依赖 Flask 请求上下文。
"""
import re
import sqlite3

from core import db, security
from core.utils import BusinessError, ValidationError, now_str

_USERNAME_RE = re.compile(r"[A-Za-z0-9_\u4e00-\u9fa5]{3,20}")
_EMAIL_RE = re.compile(r"^[^@\s]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def validate_username(u):
    u = (u or "").strip()
    if not _USERNAME_RE.fullmatch(u):
        raise ValidationError("用户名需为 3~20 位字母、数字、下划线或中文", "username")
    return u


def validate_email(e):
    e = (e or "").strip()
    if len(e) > 254 or not _EMAIL_RE.match(e):
        raise ValidationError("邮箱格式不正确", "email")
    return e


def validate_password(p):
    p = p or ""
    if (not (8 <= len(p) <= 32) or any(ch.isspace() for ch in p)
            or not re.search(r"[A-Za-z]", p) or not re.search(r"\d", p)):
        raise ValidationError("密码需为 8~32 位且同时包含字母和数字", "password")


def validate_nickname(nickname):
    nickname = (nickname or "").strip()
    if len(nickname) > 30:
        raise ValidationError("昵称不能超过 30 字", "nickname")
    return nickname


def register(username, email, password, confirm, nickname=None, ip=None):
    username = validate_username(username)
    email = validate_email(email)
    validate_password(password)
    if password != (confirm or ""):
        raise ValidationError("两次输入的密码不一致", "confirm_password")
    nickname = validate_nickname(nickname)
    pw_hash = security.hash_password(password)
    now = now_str()
    try:
        with db.tx(immediate=True) as conn:
            if conn.execute("SELECT 1 FROM user WHERE username=?", (username,)).fetchone():
                raise BusinessError("用户名已被注册")
            if conn.execute("SELECT 1 FROM user WHERE email=?", (email,)).fetchone():
                raise BusinessError("邮箱已被注册")
            cur = conn.execute(
                "INSERT INTO user(username,email,password_hash,nickname,role,status,created_at) "
                "VALUES (?,?,?,?, 'user', 1, ?)",
                (username, email, pw_hash, nickname or None, now),
            )
            uid = cur.lastrowid
            security.log_operation(conn, {"id": uid, "username": username, "role": "user"},
                                   "register", "user", uid, "新用户注册", ip)
            return uid
    except sqlite3.IntegrityError:
        raise BusinessError("用户名或邮箱已被注册")


def get_user(user_id):
    return db.query_one(
        "SELECT id,username,email,nickname,role,status,job_intention,created_at,last_login_at "
        "FROM user WHERE id=?", (user_id,)
    )


def authenticate(account, password, ip=None):
    """返回 (code, row)，code ∈ {ok, invalid, disabled}。"""
    account = (account or "").strip()
    row = db.query_one("SELECT * FROM user WHERE username=? OR email=?", (account, account))
    if row is None:
        security.dummy_verify(password or "")
        with db.tx() as conn:
            security.log_operation(conn, {"id": None, "username": account[:50], "role": None},
                                   "login_failed", None, None, "账号不存在", ip)
        return "invalid", None
    if not security.verify_password(row["password_hash"], password or ""):
        with db.tx() as conn:
            security.log_operation(conn, row, "login_failed", "user", row["id"], "密码错误", ip)
        return "invalid", row
    if row["status"] == 0:
        with db.tx() as conn:
            security.log_operation(conn, row, "login_failed", "user", row["id"], "账号已禁用", ip)
        return "disabled", row
    now = now_str()
    with db.tx() as conn:
        conn.execute("UPDATE user SET last_login_at=? WHERE id=?", (now, row["id"]))
        security.log_operation(conn, row, "login", "user", row["id"], "登录成功", ip)
    return "ok", row


def update_profile(user_id, nickname, email, job_intention, ip=None):
    nickname = validate_nickname(nickname)
    email = validate_email(email)
    job_intention = (job_intention or "").strip()
    if len(job_intention) > 100:
        raise ValidationError("求职意向不能超过 100 字", "job_intention")
    old = get_user(user_id)
    if old is None:
        raise BusinessError("用户不存在")
    other = db.query_one("SELECT id FROM user WHERE email=? AND id<>?", (email, user_id))
    if other:
        raise ValidationError("邮箱已被注册", "email")
    changed = []
    for field, old_val, new_val in (("nickname", old["nickname"], nickname or None),
                                    ("email", old["email"], email),
                                    ("job_intention", old["job_intention"], job_intention or None)):
        if (old_val or "") != (new_val or ""):
            changed.append(field)
    with db.tx() as conn:
        conn.execute(
            "UPDATE user SET nickname=?, email=?, job_intention=? WHERE id=?",
            (nickname or None, email, job_intention or None, user_id),
        )
        detail = "修改字段: " + ", ".join(changed) if changed else "未变更字段"
        security.log_operation(conn, {"id": user_id, "username": old["username"], "role": old["role"]},
                               "profile_update", "user", user_id, detail, ip)


def change_password(user_id, old_password, new_password, confirm, ip=None):
    row = db.query_one("SELECT * FROM user WHERE id=?", (user_id,))
    if row is None:
        raise BusinessError("用户不存在")
    if not security.verify_password(row["password_hash"], old_password or ""):
        raise BusinessError("当前密码不正确")
    validate_password(new_password)
    if new_password != (confirm or ""):
        raise ValidationError("两次输入的密码不一致", "confirm_password")
    if new_password == (old_password or ""):
        raise BusinessError("新密码不能与当前密码相同")
    new_hash = security.hash_password(new_password)
    with db.tx() as conn:
        conn.execute("UPDATE user SET password_hash=? WHERE id=?", (new_hash, user_id))
        security.log_operation(conn, row, "password_change", "user", user_id, "修改登录密码", ip)
    return new_hash


def logout(user, ip=None):
    with db.tx() as conn:
        security.log_operation(conn, user, "logout", "user", user["id"], "", ip)


def get_display_name(row):
    try:
        keys = row.keys()
    except Exception:
        keys = []
    nickname = row["nickname"] if "nickname" in keys else None
    username = row["username"] if "username" in keys else ""
    return nickname or username or ""
