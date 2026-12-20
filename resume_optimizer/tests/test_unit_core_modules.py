# -*- coding: utf-8 -*-
"""单元测试（补充）：core 层各模块内部函数逻辑。

覆盖：utils / db / security / config_manager / logging_setup / task_runner /
seed / llm_client / result_validator / structure_parser / resume_parser。
"""
import io
import json
import logging
import time

import pytest
from flask import session as flask_session
from werkzeug.security import generate_password_hash

from core import (config_manager, db, llm_client, logging_setup, resume_parser,
                  result_validator, security, seed, structure_parser, task_runner)
from core.utils import (BusinessError, NotFoundError, ValidationError, clamp,
                        client_ip, content_disposition, epoch, export_filename,
                        like_escape, now_str, paginate, parse_time,
                        sanitize_filename, truncate_text)
from tests.conftest import create_resume, create_user, make_result, result_text


# ══════════════════════════════════════════════════════════════════════════
# utils
# ══════════════════════════════════════════════════════════════════════════
def test_utils_exception_types_and_category():
    err = BusinessError("msg", "warning")
    assert err.message == "msg" and err.category == "warning" and str(err) == "msg"
    assert BusinessError("msg", "unknown").category == "error"
    nf = NotFoundError()
    assert nf.message == "记录不存在" and nf.category == "error"
    nf2 = NotFoundError("自定义")
    assert nf2.message == "自定义"
    ve = ValidationError("校验失败", "title")
    assert ve.field == "title" and ve.category == "error"


def test_utils_time_helpers():
    assert parse_time(None) is None
    assert parse_time("") is None
    assert parse_time("2026-12-19 08:09:10") is not None
    assert parse_time("2026-12-19") is None
    assert parse_time("2026-13-40 99:99:99") is None
    assert epoch("2026-12-19 08:09:10") == parse_time("2026-12-19 08:09:10").timestamp()
    assert epoch("bad") is None
    s = now_str()
    assert len(s) == 19 and parse_time(s) is not None


def test_utils_like_escape_and_truncate_and_clamp():
    assert like_escape(None) == "%%"
    assert like_escape("  a%b_c\\d  ") == "%a\\%b\\_c\\\\d%"
    long_q = "x" * 120
    assert like_escape(long_q) == "%" + "x" * 100 + "%"
    assert truncate_text(None, 5) == ("", False)
    assert truncate_text("abcdef", -1) == ("abcdef", False)
    assert truncate_text("abcdef", None) == ("abcdef", False)
    assert truncate_text("abcdef", 0) == ("", True)
    assert truncate_text("abc", 3) == ("abc", False)
    assert clamp("5", 0, 10) == 5
    assert clamp("abc", 2, 10) == 2
    assert clamp(None, -3, 3) == -3
    assert clamp(10, 0, 3) == 3


def test_utils_paginate_boundaries():
    info = paginate("x", 0, 10)
    assert info == {
        "page": 1, "pages": 1, "total": 0, "per_page": 10,
        "has_prev": False, "has_next": False, "prev_num": None,
        "next_num": None, "window": [1],
    }
    info = paginate(0, 100, 10)
    assert info["page"] == 1 and info["pages"] == 10 and info["next_num"] == 2
    info = paginate(5, 100, 10)
    assert info["window"] == [3, 4, 5, 6, 7]
    assert info["has_prev"] and info["has_next"] and info["prev_num"] == 4
    info = paginate(10, 100, 10)
    assert info["page"] == 10 and not info["has_next"] and info["next_num"] is None
    # per_page 为 0 时 pages 固定 1，避免除零
    assert paginate(3, 20, 0)["pages"] == 1
    assert paginate(-5, -3, 10)["total"] == 0
    assert paginate(1, None, 10)["total"] == 0


def test_utils_filenames_and_safe_next_and_client_ip(app):
    assert sanitize_filename("a\\b/c:d*e?f\"g<h>i|j\x00k") == "abcdefghijk"
    assert sanitize_filename("   .隐藏.  ") == "隐藏"
    assert sanitize_filename("x" * 80, max_len=10) == "x" * 10
    assert sanitize_filename(None, fallback="简历") == "简历"
    assert export_filename("标题", 3, ".pdf", "20261219") == "标题_v3_20261219.pdf"
    assert export_filename("", 1, "docx", "20260101") == "简历_v1_20260101.docx"
    cd = content_disposition("我的简历_v2_20261219.docx")
    assert cd == ('attachment; filename="resume_v2_20261219.docx"; '
                  "filename*=UTF-8''%E6%88%91%E7%9A%84%E7%AE%80%E5%8E%86_v2_20261219.docx")
    cd2 = content_disposition("export.pdf")
    assert cd2.startswith('attachment; filename="resume.pdf"')
    assert content_disposition("noext").startswith('attachment; filename="resume.bin"')
    assert content_disposition(None).startswith('attachment; filename="resume.docx"')

    from core.utils import safe_next as utils_safe_next
    assert utils_safe_next("") is None
    assert utils_safe_next("/a?b=1") == "/a?b=1"
    assert utils_safe_next("//evil.com") is None
    assert utils_safe_next("http://evil.com") is None
    assert utils_safe_next("/a\\b") is None
    assert utils_safe_next("relative") is None

    with app.test_request_context("/", headers={"X-Forwarded-For": " 1.2.3.4 , 5.6.7.8"}):
        assert client_ip() == "1.2.3.4"
    with app.test_request_context("/", headers={"X-Forwarded-For": ""}, environ_overrides={"REMOTE_ADDR": "9.9.9.9"}):
        assert client_ip() == "9.9.9.9"
    with app.test_request_context("/", environ_overrides={"REMOTE_ADDR": ""}):
        assert client_ip() == ""


# ══════════════════════════════════════════════════════════════════════════
# db
# ══════════════════════════════════════════════════════════════════════════
def test_db_configure_tx_commit_rollback(tmp_path):
    path = tmp_path / "sub" / "unit.db"
    db.configure(path)
    try:
        db.init_db()
        conn = db.get_conn()
        assert db.get_conn() is conn
        assert conn.row_factory is __import__("sqlite3").Row
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        # init_db 可重复执行
        db.init_db()

        with db.tx() as c:
            c.execute("INSERT INTO user(username,email,password_hash,role,status,created_at) "
                      "VALUES ('u1','u1@x.com','h','user',1,?)", (now_str(),))
        assert db.query_one("SELECT username FROM user WHERE username='u1'")["username"] == "u1"
        assert len(db.query_all("SELECT id FROM user")) == 1

        with pytest.raises(RuntimeError):
            with db.tx(immediate=True) as c:
                c.execute("INSERT INTO user(username,email,password_hash,role,status,created_at) "
                          "VALUES ('u2','u2@x.com','h','user',1,?)", (now_str(),))
                raise RuntimeError("rollback")
        assert db.query_one("SELECT COUNT(*) AS c FROM user")["c"] == 1

        cur = db.execute("UPDATE user SET nickname=? WHERE username=?", ("昵称", "u1"))
        assert cur.rowcount == 1
        db.close_thread_conn()
        assert db.get_conn() is not conn
    finally:
        db.close_thread_conn()


# ══════════════════════════════════════════════════════════════════════════
# security
# ══════════════════════════════════════════════════════════════════════════
def test_security_master_key_generation_env_and_path(tmp_path, monkeypatch):
    monkeypatch.delenv("RESUME_OPT_SECRET_KEY", raising=False)
    monkeypatch.delenv("RESUME_OPT_SECRET_KEY_PATH", raising=False)
    sub = tmp_path / "keydir"
    security.set_root(sub)
    security.reset_master_key_cache()
    assert security.secret_key_path() == sub / "secret.key"
    key = security.load_master_key()
    assert isinstance(key, bytes) and len(key) >= 32
    assert (sub / "secret.key").exists()
    assert (sub / "secret.key").read_text(encoding="utf-8").strip().encode("utf-8") == key
    # 缓存命中
    assert security.load_master_key() == key
    # 已有文件时读取文件
    security.reset_master_key_cache()
    assert security.load_master_key() == key

    # 环境变量（长度 >= 32）优先
    env_key = "E" * 32
    monkeypatch.setenv("RESUME_OPT_SECRET_KEY", env_key)
    security.reset_master_key_cache()
    assert security.load_master_key() == env_key.encode("utf-8")
    assert security.derive_session_key() == security._hkdf(b"session-secret").hex()
    # 环境变量不足 32 位时回退到文件
    monkeypatch.setenv("RESUME_OPT_SECRET_KEY", "short")
    security.reset_master_key_cache()
    assert security.load_master_key() == key

    # 自定义密钥路径
    custom = tmp_path / "custom.key"
    custom.write_text("C" * 40, encoding="utf-8")
    monkeypatch.delenv("RESUME_OPT_SECRET_KEY", raising=False)
    monkeypatch.setenv("RESUME_OPT_SECRET_KEY_PATH", str(custom))
    security.reset_master_key_cache()
    assert security.secret_key_path() == custom
    assert security.load_master_key() == b"C" * 40
    # 生成/派生密钥稳定
    security.reset_master_key_cache()
    assert security.derive_session_key() == security.derive_session_key()


def test_security_encrypt_decrypt_and_mask_edges(tmp_path, monkeypatch):
    monkeypatch.delenv("RESUME_OPT_SECRET_KEY", raising=False)
    security.set_root(tmp_path)
    security.reset_master_key_cache()
    token = security.encrypt_secret("secret-value")
    assert token.startswith("enc:v1:")
    assert security.encrypt_secret(token) == token
    assert security.encrypt_secret(None).startswith("enc:v1:")
    assert security.decrypt_secret(None) == ""
    assert security.decrypt_secret("") == ""
    assert security.decrypt_secret("plain-text") == "plain-text"
    assert security.decrypt_secret("enc:v1:not-a-token") == ""
    assert security.mask_secret("12345678") == "123****5678"
    assert security.mask_secret("1234567") == "1****7"
    assert security.mask_secret("abcd") == "a****d"
    assert security.mask_secret("abc") == "****"
    assert security.mask_secret(None) == "未配置"


def test_security_password_hash_verify_dummy(app):
    h = security.hash_password("Passw0rd1")
    assert h != "Passw0rd1"
    assert security.verify_password(h, "Passw0rd1")
    assert not security.verify_password(h, "bad")
    assert not security.verify_password("", "x")
    assert not security.verify_password(None, "x")
    assert not security.verify_password("not-a-hash", "x")
    security._dummy_hash = None
    security.dummy_verify("anything")
    assert security._dummy_hash is not None


def test_security_csrf_flow(app):
    with app.test_request_context("/login"):
        t1 = security.get_csrf_token()
        assert t1 and security.get_csrf_token() == t1
        flask_session["_csrf_token"] = "tok123"

    with app.test_request_context("/submit", method="POST", data={"_csrf_token": "tok123"}):
        flask_session["_csrf_token"] = "tok123"
        assert security.validate_csrf() is None
    with app.test_request_context("/submit", method="POST", headers={"X-CSRF-Token": "tok123"}):
        flask_session["_csrf_token"] = "tok123"
        assert security.validate_csrf() is None
    with app.test_request_context("/submit", method="POST", data={"_csrf_token": "bad"}):
        flask_session["_csrf_token"] = "tok123"
        with pytest.raises(security.ForbiddenCSRF):
            security.validate_csrf()
    with app.test_request_context("/api/x", method="POST", headers={"X-CSRF-Token": "tok123"}):
        flask_session["_csrf_token"] = "tok123"
        assert security.validate_csrf() is None
    with app.test_request_context("/api/x", method="POST", headers={"X-CSRF-Token": "bad"}):
        flask_session["_csrf_token"] = "tok123"
        resp = security.validate_csrf()
        assert isinstance(resp, tuple) and resp[1] == 403
        assert resp[0].get_json()["error"] == "CSRF 校验失败，请刷新页面重试"
    with app.test_request_context("/submit", method="POST", data={"_csrf_token": "tok"}):
        with pytest.raises(security.ForbiddenCSRF):
            security.validate_csrf()


def test_security_safe_next_and_upload_checks_and_size(app):
    assert security.safe_next(None) is None
    assert security.safe_next("/ok") == "/ok"
    assert security.safe_next("/ok?a=1") == "/ok?a=1"
    assert security.safe_next("//evil") is None
    assert security.safe_next("/a\\b") is None
    assert security.safe_next("relative") is None

    assert security.check_upload_ext("a.TXT") == ".txt"
    with pytest.raises(BusinessError):
        security.check_upload_ext("a.exe")
    with pytest.raises(BusinessError):
        security.check_upload_ext("noext")
    with pytest.raises(BusinessError):
        security.check_upload_ext(None)

    # magic
    security.check_upload_magic(".pdf", b"%PDF-1.7")
    with pytest.raises(BusinessError):
        security.check_upload_magic(".pdf", b"")
    with pytest.raises(BusinessError):
        security.check_upload_magic(".docx", b"notzip")
    with pytest.raises(BusinessError):
        security.check_upload_magic(".docx", b"PK\x03\x04broken")
    security.check_upload_magic(".txt", b"hello")
    with pytest.raises(BusinessError):
        security.check_upload_magic(".txt", b"")
    # 未列出的扩展名不校验内容，直接通过
    security.check_upload_magic(".bin", b"\x00")

    with pytest.raises(BusinessError) as ei:
        security.validate_file_size(None)
    assert "文件为空" in ei.value.message
    with pytest.raises(BusinessError):
        security.validate_file_size(b"")
    security.validate_file_size(b"x" * (5 * 1024 * 1024))
    with pytest.raises(BusinessError) as ei:
        security.validate_file_size(b"x" * (5 * 1024 * 1024 + 1))
    assert "5MB" in ei.value.message


def test_security_redaction_and_log_operation(app):
    s = security.strip_sensitive(
        "api_key=abc123456 password: 秘密 Bearer token.abc sk-1234567890"
    )
    assert "abc123456" not in s and "秘密" not in s and "token.abc" not in s
    assert "sk-****" in s and "Bearer ****" in s
    assert security.strip_sensitive("") == ""
    assert security.strip_sensitive(None) == ""
    security.set_known_secret("super-known-secret-999")
    assert security.strip_sensitive("value=super-known-secret-999") == "value=sk-****"
    security.set_known_secret("")

    uid = create_user(app, "loguser")
    with db.tx() as conn:
        security.log_operation(conn, {"id": uid, "username": "loguser", "role": "user"},
                               "test_action", "user", uid, "x" * 600, "127.0.0.1")
        security.log_operation(conn, None, "anon_action", detail="a" * 400)
    row = db.query_one("SELECT * FROM operation_log WHERE action='test_action' ORDER BY id DESC LIMIT 1")
    assert len(row["detail"]) == 500 and row["ip"] == "127.0.0.1" and row["username"] == "loguser"
    anon = db.query_one("SELECT * FROM operation_log WHERE action='anon_action' ORDER BY id DESC LIMIT 1")
    assert anon["user_id"] is None and anon["role"] is None and len(anon["detail"]) == 400

    rid, _ = create_resume(app, uid)
    row = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert security.assert_owner(row, uid) is row
    with pytest.raises(NotFoundError):
        security.assert_owner(row, uid + 1)
    with pytest.raises(NotFoundError):
        security.assert_owner(None, uid)


def test_security_route_guards(app, client):
    # 未登录：页面 302 带 next，API 401 JSON
    r = client.get("/resumes?x=1")
    assert r.status_code == 302
    assert "/login" in r.headers["Location"] and "next=" in r.headers["Location"]
    with client.session_transaction() as sess:
        sess["_csrf_token"] = "csrf1"
    r = client.post("/resumes/new", data={"_csrf_token": "csrf1"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert "next=" not in r.headers["Location"]
    r = client.get("/api/analysis/1/status")
    assert r.status_code == 401 and r.get_json()["error"] == "未登录"

    # 普通用户访问后台：403 且写越权审计日志
    uid = create_user(app, "guarduser")
    with client.session_transaction() as sess:
        sess["uid"] = uid
        sess["_csrf_token"] = "t"
    r = client.get("/admin")
    assert r.status_code == 403
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_access_denied' ORDER BY id DESC LIMIT 1")
    assert log is not None and log["user_id"] == uid


# ══════════════════════════════════════════════════════════════════════════
# config_manager
# ══════════════════════════════════════════════════════════════════════════
def test_config_coerce_all_keys():
    cm = config_manager
    assert cm._coerce("llm.base_url", " https://api.example.com/v1 ") == "https://api.example.com/v1"
    for bad in ("ftp://x", "https://", "https://x/" + "a" * 200, "not-url"):
        with pytest.raises(ValueError):
            cm._coerce("llm.base_url", bad)
    assert cm._coerce("llm.api_key", "  sk-12345678  ") == "sk-12345678"
    assert cm._coerce("llm.api_key", "   ") == ""
    for bad in ("short", "sk 12345678", "enc:v1:abcdefgh", "x" * 257):
        with pytest.raises(ValueError):
            cm._coerce("llm.api_key", bad)
    assert cm._coerce("llm.model", " m ").strip() == "m"
    with pytest.raises(ValueError):
        cm._coerce("llm.model", "")
    with pytest.raises(ValueError):
        cm._coerce("llm.model", "m" * 65)

    assert cm._coerce("llm.temperature", "0") == 0.0
    assert cm._coerce("llm.temperature", "1") == 1.0
    assert cm._coerce("llm.temperature", "0.35") == 0.35
    for bad in ("abc", "1.1", "-0.1", None, "nan", "inf"):
        with pytest.raises(ValueError):
            cm._coerce("llm.temperature", bad)

    ranges = {
        "llm.timeout": (10, 600), "llm.task_timeout": (30, 1800),
        "llm.max_resume_chars": (1000, 30000), "task.max_workers": (1, 10),
        "task.max_retry": (0, 10), "limit.max_upload_mb": (1, 50),
        "limit.max_concurrent_per_user": (1, 10),
    }
    for key, (lo, hi) in ranges.items():
        assert cm._coerce(key, str(lo)) == lo
        assert cm._coerce(key, " %d " % hi) == hi
        for bad in (str(lo - 1), str(hi + 1), "1.5", "abc", True, None):
            with pytest.raises(ValueError):
                cm._coerce(key, bad)

    assert cm._coerce("seed.demo_resume", True) is True
    assert cm._coerce("seed.demo_resume", "TRUE") is True
    assert cm._coerce("seed.demo_resume", "1") is True
    assert cm._coerce("seed.demo_resume", "false") is False
    assert cm._coerce("seed.demo_resume", "0") is False
    with pytest.raises(ValueError):
        cm._coerce("seed.demo_resume", "yes")
    assert cm._coerce("seed.admin_username", " abc ") == "abc"
    with pytest.raises(ValueError):
        cm._coerce("seed.admin_username", "ab")
    with pytest.raises(ValueError):
        cm._coerce("seed.admin_username", "a" * 21)
    assert cm._coerce("seed.admin_password", "abc12345") == "abc12345"
    for bad in ("abcdefgh", "12345678", "abc1234", "a" * 30 + "123"):
        with pytest.raises(ValueError):
            cm._coerce("seed.admin_password", bad)
    assert cm._coerce("unknown.key", "raw") == "raw"


def test_config_sources_and_flat_file(app, tmp_path, monkeypatch):
    cm = config_manager
    cm.set_root(tmp_path)
    cm.invalidate()
    # 无 config.json 时的种子/默认来源
    all_cfg = cm.get_all()
    assert all_cfg["task.max_workers"]["source"] == cm.SOURCE_SEED
    assert all_cfg["task.max_workers"]["is_default"] is True
    assert all_cfg["llm.api_key"]["source"] == cm.SOURCE_ENV
    assert all_cfg["llm.api_key"]["raw_value"] == ""
    assert all_cfg["llm.api_key"]["is_secret"] is True
    assert "****" in all_cfg["llm.api_key"]["value"]

    # 嵌套 + 扁平键同时存在时嵌套优先；扁平键补齐
    cfg = tmp_path / "custom.json"
    cfg.write_text(json.dumps({
        "llm": {"model": "nested-model"},
        "base_url": "https://flat.example.com",
        "task": {"max_workers": "5"},
        "limit": {"max_upload_mb": 999},
    }), encoding="utf-8")
    cm.set_config_file(cfg)
    assert cm.get("llm.model") == "nested-model"
    assert cm.get("llm.base_url") == "https://flat.example.com"
    assert cm.get("task.max_workers") == 5
    assert cm.get("task.max_workers") == 5
    assert cm.get_all()["task.max_workers"]["source"] == cm.SOURCE_FILE
    # 非法文件值回退到种子默认
    assert cm.get("limit.max_upload_mb") == 5
    assert cm.get_all()["limit.max_upload_mb"]["source"] == cm.SOURCE_SEED

    # 非法 JSON / 非对象 / 缺文件
    bad = tmp_path / "bad.json"
    bad.write_text("{bad json", encoding="utf-8")
    cm.set_config_file(bad)
    assert cm.get("llm.base_url") == "https://api.deepseek.com"
    arr = tmp_path / "arr.json"
    arr.write_text("[1,2]", encoding="utf-8")
    cm.set_config_file(arr)
    assert cm.get("llm.base_url") == "https://api.deepseek.com"
    cm.set_config_file(tmp_path / "missing.json")
    assert cm.get("llm.base_url") == "https://api.deepseek.com"

    # 环境变量路径与非法环境变量回退
    cm.set_root(tmp_path)
    monkeypatch.setenv("RESUME_OPT_CONFIG_FILE", str(cfg))
    assert cm.config_file_path() == cfg
    monkeypatch.setenv("RESUME_OPT_LLM_TEMPERATURE", "9")
    cm.invalidate()
    assert cm.get("llm.temperature") == 0.4
    assert cm.get_all()["llm.temperature"]["source"] == cm.SOURCE_SEED
    monkeypatch.setenv("RESUME_OPT_LLM_TEMPERATURE", "0.7")
    cm.invalidate()
    assert cm.get("llm.temperature") == 0.7
    assert cm.get_all()["llm.temperature"]["source"] == cm.SOURCE_ENV

    # 后台覆盖最高优先级，且非法值回退
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO system_config(config_key,config_value,is_secret,updated_by,updated_at) "
            "VALUES ('llm.temperature','0.2',0,1,datetime('now')) "
            "ON CONFLICT(config_key) DO UPDATE SET config_value='0.2', updated_by=1"
        )
    cm.invalidate()
    assert cm.get("llm.temperature") == 0.2
    assert cm.get_all()["llm.temperature"]["source"] == cm.SOURCE_ADMIN
    with db.tx() as conn:
        conn.execute("UPDATE system_config SET config_value='bad' WHERE config_key='llm.temperature'")
    cm.invalidate()
    assert cm.get("llm.temperature") == 0.7
    assert cm.get_all()["llm.temperature"]["source"] == cm.SOURCE_ENV

    snap = cm.get_llm_snapshot()
    assert set(snap) == {"base_url", "api_key", "model", "temperature", "timeout",
                         "task_timeout", "max_resume_chars"}
    assert cm.env_name("llm.base_url") == "RESUME_OPT_LLM_BASE_URL"
    cm.set_root(tmp_path)


def test_config_decode_row_plaintext_and_bad_cipher(app):
    row = {"config_value": "plain-secret", "is_secret": 1}
    assert config_manager._decode_row("llm.api_key", row) == "plain-secret"
    row2 = {"config_value": None, "is_secret": 1}
    assert config_manager._decode_row("llm.api_key", row2) is None
    row3 = {"config_value": "enc:v1:bad", "is_secret": 1}
    assert config_manager._decode_row("llm.api_key", row3) == ""
    row4 = {"config_value": "v", "is_secret": 0}
    assert config_manager._decode_row("llm.model", row4) == "v"


# ══════════════════════════════════════════════════════════════════════════
# logging_setup
# ══════════════════════════════════════════════════════════════════════════
def test_logging_filter_and_formatter_and_init(tmp_path):
    f = logging_setup.SensitiveFilter()
    rec = logging.LogRecord("x", logging.INFO, __file__, 1,
                            "password=abc123 api_key=sk-1234567890 Bearer abc.def %s", ("extra",), None)
    assert f.filter(rec) is True
    msg = rec.getMessage()
    assert "abc123" not in msg and "sk-1234567890" not in msg and "abc.def" not in msg
    assert "****" in msg

    fmt = logging_setup.SanitizingFormatter("%(message)s")
    rec2 = logging.LogRecord("x", logging.ERROR, __file__, 1,
                             "password=topsecret api_key=xyz123456", (), None)
    out = fmt.format(rec2)
    assert "topsecret" not in out and "xyz123456" not in out

    log_dir = tmp_path / "logs"
    logging_setup.init_logging(log_dir)
    root = logging.getLogger()
    try:
        logging.getLogger("unit.test").info("hello password=secretpass")
        logging.getLogger("unit.test").error("boom api_key=sk-abcdefgh1234")
        for h in root.handlers:
            h.flush()
        app_log = (log_dir / "app.log").read_text(encoding="utf-8")
        err_log = (log_dir / "error.log").read_text(encoding="utf-8")
        assert "hello" in app_log and "secretpass" not in app_log
        assert "boom" in err_log and "sk-abcdefgh1234" not in err_log
        assert (log_dir / "app.log").exists() and (log_dir / "error.log").exists()
        assert logging_setup._initialized is True
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass


# ══════════════════════════════════════════════════════════════════════════
# task_runner
# ══════════════════════════════════════════════════════════════════════════
def test_task_runner_expire_and_recover_filters(app):
    uid = create_user(app, "runneruser")
    rid, vid = create_resume(app, uid)
    now = now_str()
    rows = {}
    for name, status, started, deleted in [
        ("old", "processing", "2020-01-01 00:00:00", 0),
        ("recent", "processing", now, 0),
        ("nostart", "processing", None, 0),
        ("pending", "pending", None, 0),
        ("deleted", "processing", "2020-01-01 00:00:00", 1),
    ]:
        cur = db.execute(
            "INSERT INTO analysis(user_id,resume_id,version_id,target_job,status,started_at,is_deleted,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (uid, rid, vid, name, status, started, deleted, now),
        )
        rows[name] = cur.lastrowid
    assert task_runner.expire_timed_out() >= 1
    assert db.query_one("SELECT status,error_msg FROM analysis WHERE id=?", (rows["old"],))["status"] == "failed"
    assert db.query_one("SELECT error_msg FROM analysis WHERE id=?", (rows["old"],))["error_msg"] == "分析超时，请重试"
    for name in ("recent", "nostart", "pending"):
        assert db.query_one("SELECT status FROM analysis WHERE id=?", (rows[name],))["status"] == \
            ("pending" if name == "pending" else "processing")
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (rows["deleted"],))["status"] == "processing"

    # recover 只处理 pending / processing
    ok = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,status,created_at) "
        "VALUES (?,?,?,?, 'success', ?)", (uid, rid, vid, "ok", now)).lastrowid
    assert task_runner.recover_stale_tasks() >= 2
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (rows["pending"],))["status"] == "failed"
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (rows["recent"],))["status"] == "failed"
    assert db.query_one("SELECT error_msg FROM analysis WHERE id=?", (rows["recent"],))["error_msg"] == \
        "服务重启，任务中断，请重试"
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (ok,))["status"] == "success"
    assert task_runner.recover_stale_tasks() == 0


def test_task_runner_lifecycle(app):
    calls = []
    r = task_runner.TaskRunner(2, lambda aid: calls.append(aid))
    assert r.submit(1) is False
    r.start()
    r.start()  # 幂等
    assert r.submit(7) is True
    deadline = time.time() + 3
    while not calls and time.time() < deadline:
        time.sleep(0.01)
    assert calls == [7]
    r.shutdown()
    assert r.submit(8) is False

    # _wrapped 捕获任务函数异常
    def boom(aid):
        raise RuntimeError("x")
    r2 = task_runner.TaskRunner(1, boom)
    r2.start()
    assert r2.submit(1) is True
    time.sleep(0.05)
    r2.shutdown()

    # 模块级 runner 管理
    task_runner.shutdown()
    assert task_runner.runner is None
    assert task_runner.submit(1) is False
    runner = task_runner.init_runner(1, lambda aid: calls.append(("m", aid)))
    assert task_runner.runner is runner
    runner.start()
    assert task_runner.submit(9) is True
    deadline = time.time() + 3
    while ("m", 9) not in calls and time.time() < deadline:
        time.sleep(0.01)
    assert ("m", 9) in calls
    task_runner.shutdown()
    assert task_runner.runner is None


# ══════════════════════════════════════════════════════════════════════════
# seed
# ══════════════════════════════════════════════════════════════════════════
def test_seed_idempotent_and_demo(app):
    assert seed._bool_text(True) == "true" and seed._bool_text(False) == "false"
    assert db.query_one("SELECT COUNT(*) AS c FROM user WHERE username='admin'")["c"] == 1
    assert db.query_one("SELECT COUNT(*) AS c FROM job_template WHERE owner_user_id IS NULL")["c"] == 6
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_template")["c"] == 2
    p = db.query_one("SELECT * FROM prompt_template WHERE name=? AND version=1", (seed.DEFAULT_PROMPT_NAME,))
    assert p is not None and p["is_active"] == 1 and p["content"] == seed.DEFAULT_PROMPT_CONTENT
    cfg = db.query_one("SELECT COUNT(*) AS c FROM system_config WHERE config_key IN ('llm.api_key','seed.admin_password')")["c"]
    assert cfg == 0
    before = {t: db.query_one(f"SELECT COUNT(*) AS c FROM {t}")["c"]
              for t in ("user", "job_template", "resume_template", "prompt_template", "system_config")}
    summary = seed.run(config_manager)
    assert summary["admin_created"] is False
    after = {t: db.query_one(f"SELECT COUNT(*) AS c FROM {t}")["c"] for t in before}
    assert before == after
    assert len(seed._load_demo_content()) >= 20

    # 演示数据幂等
    seed.ensure_demo_data()
    seed.ensure_demo_data()
    demo = db.query_one("SELECT * FROM user WHERE username='demo'")
    assert demo is not None
    rid = db.query_one("SELECT id FROM resume WHERE user_id=? AND is_deleted=0", (demo["id"],))
    assert rid is not None
    versions = db.query_all("SELECT * FROM resume_version WHERE resume_id=?", (rid["id"],))
    assert len(versions) == 1 and versions[0]["version_no"] == 1
    r = db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid["id"],))
    assert r["current_version_id"] == versions[0]["id"]


def test_seed_creates_admin_and_demo_on_fresh_db(tmp_path, monkeypatch):
    config_manager.set_root(tmp_path)
    config_manager.invalidate()
    db.configure(tmp_path / "fresh.db")
    db.init_db()
    try:
        monkeypatch.setenv("RESUME_OPT_SEED_DEMO_RESUME", "true")
        config_manager.invalidate()
        summary = seed.run(config_manager)
        assert summary["admin_created"] is True and summary["admin_username"] == "admin"
        assert db.query_one("SELECT role FROM user WHERE username='admin'")["role"] == "admin"
        assert db.query_one("SELECT COUNT(*) AS c FROM user WHERE username='demo'")["c"] == 1
        # 二次执行不重复创建
        summary2 = seed.run(config_manager)
        assert summary2["admin_created"] is False
        assert db.query_one("SELECT COUNT(*) AS c FROM user WHERE username='demo'")["c"] == 1
    finally:
        db.close_thread_conn()
        config_manager.set_root(tmp_path)
        config_manager.invalidate()


# ══════════════════════════════════════════════════════════════════════════
# llm_client
# ══════════════════════════════════════════════════════════════════════════
class _Resp:
    def __init__(self, status=200, payload=None, text="", json_exc=None, text_exc=None):
        self.status_code = status
        self._payload = payload
        self.text = text
        self._json_exc = json_exc
        self._text_exc = text_exc

    def json(self):
        if self._json_exc:
            raise self._json_exc
        return self._payload

    @property
    def real_text(self):
        return self.text


def test_llm_client_request_shape_and_response(monkeypatch):
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _Resp(200, {"choices": [{"message": {"content": "hi"}}], "model": ""})

    monkeypatch.setattr(llm_client.requests, "post", fake_post)
    resp = llm_client.chat(
        [{"role": "user", "content": "hello"}],
        base_url="https://api.test/v1/", api_key="sk-key-12345678", model="m1",
        temperature=0.2, timeout=30,
    )
    assert captured["url"] == "https://api.test/v1/chat/completions"
    assert captured["headers"] == {"Authorization": "Bearer sk-key-12345678",
                                   "Content-Type": "application/json"}
    assert captured["json"] == {"model": "m1", "messages": [{"role": "user", "content": "hello"}],
                                "temperature": 0.2}
    assert captured["timeout"] == (10, 30)
    assert captured["allow_redirects"] is False
    assert resp.content == "hi" and resp.model == "m1"  # 空 model 回退请求模型

    # 响应带 model 时优先使用响应 model
    monkeypatch.setattr(llm_client.requests, "post",
                        lambda *a, **k: _Resp(200, {"choices": [{"message": {"content": "x"}}],
                                                    "model": "real-model"}))
    assert llm_client.chat([], base_url="https://a", api_key="k", model="m").model == "real-model"

    # base_url None
    captured.clear()
    monkeypatch.setattr(llm_client.requests, "post", fake_post)
    llm_client.chat([], base_url=None, api_key="k", model="m")
    assert captured["url"] == "/chat/completions"


def test_llm_client_all_error_branches(monkeypatch):
    def call_with(resp=None, exc=None):
        def fake_post(*a, **k):
            if exc is not None:
                raise exc
            return resp
        monkeypatch.setattr(llm_client.requests, "post", fake_post)
        return llm_client.chat([{"role": "user", "content": "x"}], base_url="https://x",
                               api_key="sk-topsecret-123456", model="m")

    ok = _Resp(200, {"choices": [{"message": {"content": "ok"}}], "model": "m"})
    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(302, text="redirect"))
    assert ei.value.category == llm_client.CATEGORY_BAD_REQUEST and not ei.value.retryable
    assert ei.value.user_message == llm_client.MSG_REJECTED

    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(418, text="teapot"))
    assert ei.value.category == llm_client.CATEGORY_BAD_REQUEST

    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(401, text="sk-topsecret-123456"))
    assert ei.value.category == llm_client.CATEGORY_AUTH
    assert "sk-topsecret-123456" not in ei.value.detail and "sk-****" in ei.value.detail

    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(429, text="slow"))
    assert ei.value.category == llm_client.CATEGORY_RATE_LIMIT and not ei.value.retryable

    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(503, text="down"))
    assert ei.value.category == llm_client.CATEGORY_UPSTREAM and ei.value.retryable

    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=_Resp(200, json_exc=ValueError("no json")))
    assert ei.value.category == llm_client.CATEGORY_BAD_RESPONSE

    for payload in ({"choices": []}, {"choices": [{}]}, [], {"choices": [{"message": {"content": "  "}}]},
                    {"choices": [{"message": {"content": 123}}]}):
        with pytest.raises(llm_client.LLMError) as ei:
            call_with(resp=_Resp(200, payload))
        assert ei.value.category == llm_client.CATEGORY_BAD_RESPONSE

    # LLMError detail 脱敏且截断 500
    e = llm_client.LLMError("x", "msg", detail="password=abc " + "z" * 600)
    assert len(e.detail) <= 500 and "abc" not in e.detail

    # _detail_from_response 异常属性
    class BadResp:
        status_code = 500
        @property
        def text(self):
            raise RuntimeError("boom")
    with pytest.raises(llm_client.LLMError) as ei:
        call_with(resp=BadResp())
    assert ei.value.detail.startswith("status=500")

    # 读取超时 / 连接错误
    for exc, cat in ((llm_client.requests.exceptions.ReadTimeout("t"), llm_client.CATEGORY_TIMEOUT),
                     (llm_client.requests.exceptions.ConnectionError("c"), llm_client.CATEGORY_NETWORK)):
        with pytest.raises(llm_client.LLMError) as ei:
            call_with(exc=exc)
        assert ei.value.category == cat and ei.value.retryable


# ══════════════════════════════════════════════════════════════════════════
# result_validator
# ══════════════════════════════════════════════════════════════════════════
def test_validator_parse_number_and_score():
    assert result_validator._parse_number(5) == (True, 5)
    assert result_validator._parse_number(5.5) == (True, 5.5)
    assert result_validator._parse_number(" 得分 88分 ") == (True, 88.0)
    assert result_validator._parse_number("-5.5") == (True, -5.5)
    for bad in (True, False, None, "abc", [], {}):
        assert result_validator._parse_number(bad) == (False, None)
    w = []
    assert result_validator._to_score(120, w, "x") == (100, True)
    assert "越界" in w[0]
    w2 = []
    assert result_validator._to_score(-3, w2, "x") == (0, True)
    assert result_validator._to_score("abc", w2, "x") == (None, False)


def test_validator_repair_details_and_truncation():
    data = make_result()
    data["summary"] = "评" * 250
    data["dimensions"] = [
        "not-dict",
        {"name": "岗位匹配度", "score": 80, "comment": "ok"},
        {"name": "岗位匹配度", "score": 90, "comment": "dup"},
        {"name": "经历表述", "score": "bad", "comment": ""},
        {"name": "技能呈现", "score": 70, "comment": 123},
    ]
    data["suggestions"] = [
        {"problem": "p" * 250, "advice": "a" * 600},
        {"problem": "", "advice": "x"},
        {"problem": "p2", "advice": " "},
        "not-dict",
        {"problem": "p3", "advice": "a3"},
        {"problem": "p4", "advice": "a4"},
        {"problem": "p5", "advice": "a5"},
        {"problem": "p6", "advice": "a6"},
        {"problem": "p7", "advice": "a7"},
        {"problem": "p8", "advice": "a8"},
    ]
    data["rewrites"] = [
        {"original": "a", "rewritten": "a"},
        {"original": "b", "rewritten": "b2"},
        {"original": "c", "rewritten": "c2"},
        {"original": "", "rewritten": "x"},
        {"original": "d", "rewritten": "d2"},
        {"original": "e", "rewritten": "e2"},
    ]
    res = result_validator.validate(json.dumps(data, ensure_ascii=False))
    assert res.ok
    assert len(res.data["summary"]) == 200
    dims = {d["name"]: d for d in res.data["dimensions"]}
    assert len(res.data["dimensions"]) == 4
    assert dims["岗位匹配度"]["score"] == 80
    assert dims["经历表述"]["score"] == 0 and dims["经历表述"]["comment"] == "未评价"
    assert dims["技能呈现"]["comment"] == "未评价"
    assert dims["结构规范"]["score"] == 0 and dims["结构规范"]["comment"] == "未评价"
    assert len(res.data["suggestions"]) == 6
    assert len(res.data["suggestions"][0]["problem"]) == 200
    assert len(res.data["suggestions"][0]["advice"]) == 500
    assert len(res.data["rewrites"]) == 3
    assert [r["original"] for r in res.data["rewrites"]] == ["b", "c", "d"]
    joined = " ".join(res.warnings)
    for frag in ("超过 200", "忽略非对象维度项", "重复维度已忽略", "补 0", "未评价",
                 "缺失维度已补全", "suggestions.problem", "suggestions.advice",
                 "超过 6 条", "rewritten==original", "超过 3 条"):
        assert frag in joined, frag


def test_validator_input_errors():
    for raw, frag in [
        (None, "响应内容为空"), ("   ", "响应内容为空"), (123, "响应内容为空"),
        ("no braces", "未找到 JSON 对象"), ("{bad}", "JSON 解析失败"),
        ("[1,2]", "未找到 JSON 对象"),
    ]:
        r = result_validator.validate(raw)
        assert not r.ok and any(frag in e for e in r.errors), (raw, r.errors)
    assert result_validator.validate("{}{}").ok is False
    assert result_validator.validate('{"score": 1, "summary": "s"').ok is False
    # 缺失各字段
    r = result_validator.validate("{}")
    assert not r.ok
    joined = " ".join(r.errors)
    for frag in ("score", "summary", "dimensions", "suggestions", "rewrites"):
        assert frag in joined
    # 非数组
    r = result_validator.validate(json.dumps({"score": 1, "summary": "s", "dimensions": {},
                                              "suggestions": "x", "rewrites": 1}, ensure_ascii=False))
    assert not r.ok and len(r.errors) == 3
    # 有效条数不足
    r = result_validator.validate(json.dumps(make_result(suggestions=[{"problem": "a", "advice": "b"}]),
                                             ensure_ascii=False))
    assert not r.ok and any("不足 3 条" in e for e in r.errors)
    r = result_validator.validate(json.dumps(make_result(rewrites=[]), ensure_ascii=False))
    assert not r.ok and any("不足 2 条" in e for e in r.errors)
    msg = result_validator.build_correction_message(None)
    assert "上一次输出未通过格式校验" in msg
    assert "a；b" in result_validator.build_correction_message(["a", "b"])


# ══════════════════════════════════════════════════════════════════════════
# structure_parser
# ══════════════════════════════════════════════════════════════════════════
def test_structure_parser_internals():
    sp = structure_parser
    assert sp._clean_heading("  ## 教育背景： ") == "教育背景"
    assert sp._clean_heading("【项目经历】") == "项目经历"
    assert sp._clean_heading("（一）自我评价") == "自我评价"
    assert sp._clean_heading("1. 专业技能") == "专业技能"
    assert sp._clean_heading("二、工作经历") == "工作经历"
    assert sp._match_heading("") is None
    assert sp._match_heading("这是一个超过二十个字符长度的标题文本内容用于测试") is None
    assert sp._match_heading("教育背景。") is None
    assert sp._match_heading("随便一行") is None
    hit = sp._match_heading("一、项目经验")
    assert hit == ("project", "项目经验")
    assert sp.cleared_title("【教育经历】", "教育经历", "教育背景") == "教育经历"
    assert sp.cleared_title("###", "x", "标准标题") == "标准标题"

    c = sp._extract_contact("姓名：王小明\n电话：138-0000-0000 邮箱：w@example.com\n求职意向：后端开发工程师")
    assert c == {"name": "王小明", "phone": "138-0000-0000", "email": "w@example.com",
                 "job_intention": "后端开发工程师"}
    c2 = sp._extract_contact("张三\n手机 13912345678\n意向岗位：测试")
    assert c2["name"] == "张三" and c2["phone"] == "13912345678" and c2["job_intention"] == "测试"
    c3 = sp._extract_contact("Alice Wang\nHello")
    assert c3["name"] == "Alice Wang" and c3["phone"] == "" and c3["email"] == ""
    c4 = sp._extract_contact("这是一段很长很长很长的第一行文本，不应该作为姓名。")
    assert c4["name"] == ""


def test_structure_parser_sections_merge_and_basic():
    sp = structure_parser
    assert sp.parse_structure(None) is None
    assert sp.parse_structure("   ") is None
    # 仅联系信息，无区块
    only_contact = sp.parse_structure("姓名：李四\n电话：13800001111")
    assert only_contact is not None and only_contact["sections"] == []
    assert only_contact["contact"]["name"] == "李四"
    # 无联系信息也无区块 -> None
    assert sp.parse_structure("一行普通内容") is None
    # 基本信息标题不进入 sections，但内容可被联系信息提取
    data = sp.parse_structure("教育背景\n某大学 本科\n\n基本信息\n姓名：赵六\n电话：13600002222")
    keys = [s["key"] for s in data["sections"]]
    assert keys == ["education"]
    assert data["contact"]["name"] == "赵六" and data["contact"]["phone"] == "13600002222"
    # 空区块被过滤，同名合并
    data2 = sp.parse_structure("技能\n\n项目经历\nA\n\n专业技能：\nPython\n\n# 项目经验\nB")
    # 标题带冒号不能匹配（cleaned 后去掉了尾部冒号 -> 可匹配）
    proj = [s for s in data2["sections"] if s["key"] == "project"]
    assert len(proj) == 1 and proj[0]["lines"] == ["A", "B"]


# ══════════════════════════════════════════════════════════════════════════
# resume_parser
# ══════════════════════════════════════════════════════════════════════════
def test_resume_parser_filepath_and_post_process(tmp_path):
    rp = resume_parser
    assert rp._post_process("a\r\nb\rc\n\n\n\nd  ") == "a\nb\nc\n\nd"
    assert rp._post_process(None) == ""
    content = "这是一份用于测试文件路径解析的简历内容，长度足够。" * 2
    p = tmp_path / "resume.txt"
    p.write_text(content, encoding="utf-8")
    assert rp.parse_resume(filepath=p) == content
    # raw 优先于 filepath
    assert "覆盖内容" in rp.parse_resume(filepath=p, ext=".txt",
                                         raw=("覆盖内容" * 10).encode("utf-8"))
    with pytest.raises(rp.ResumeParseError) as ei:
        rp.parse_resume(ext=".txt")
    assert "缺少简历文件" in ei.value.message
    with pytest.raises(rp.ResumeParseError):
        rp.parse_resume()
    with pytest.raises(rp.ResumeParseError) as ei:
        rp.parse_resume(filepath=tmp_path / "missing.txt")
    assert "读取失败" in ei.value.message
    with pytest.raises(rp.ResumeParseError):
        rp.parse_resume(filepath=p, ext=".md", raw=b"x" * 50)
    # 20 字边界、超长
    assert len(rp.parse_resume(ext=".txt", raw=("字" * 20).encode())) == 20
    with pytest.raises(rp.ResumeParseError):
        rp.parse_resume(ext=".txt", raw=("字" * 19).encode())
    with pytest.raises(rp.ResumeParseError) as ei:
        rp.parse_resume(ext=".txt", raw=("字" * 20001).encode())
    assert "20000" in ei.value.message
    # 无效字节序列
    with pytest.raises(rp.ResumeParseError) as ei:
        rp._read_txt_bytes(b"\xff\xfe\xff\xfe\xff")
    assert "编码无法识别" in ei.value.message


def test_resume_parser_docx_empty_content():
    from docx import Document
    doc = Document()
    # 仅空段落和空表格单元格 -> 最终文本过短报错
    doc.add_paragraph("   ")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = ""
    table.cell(0, 1).text = "   "
    buf = io.BytesIO()
    doc.save(buf)
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".docx", raw=buf.getvalue())
