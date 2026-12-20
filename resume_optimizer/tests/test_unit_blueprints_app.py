# -*- coding: utf-8 -*-
"""单元测试：blueprints 辅助函数、app 工厂配置与错误处理。"""
from flask import g

import app as app_module
from blueprints import admin as admin_bp
from blueprints import analysis as analysis_bp
from blueprints import auth as auth_bp
from blueprints import resumes as resumes_bp
from core import db
from core.utils import BusinessError
from tests.conftest import create_user


def test_analysis_grade_and_date_helpers():
    grade = analysis_bp._grade_for
    assert grade(85) == "优秀" and grade(100) == "优秀" and grade("88") == "优秀"
    assert grade(84.9) == "良好" and grade(70) == "良好"
    assert grade(69) == "合格" and grade(60) == "合格"
    assert grade(59) == "待提升" and grade(0) == "待提升"
    assert grade(None) == "待提升" and grade("abc") == "待提升"
    assert analysis_bp._valid_date("2026-12-19") is True
    assert analysis_bp._valid_date("2026-12-32") is False
    assert analysis_bp._valid_date("") is False
    assert analysis_bp._valid_date(None) is False


def test_blueprint_redirect_helpers(app):
    # auth._redirect_logged_in
    with app.test_request_context("/register"):
        g.user = {"id": 1, "role": "admin"}
        r = auth_bp._redirect_logged_in()
        assert r.status_code == 302 and r.headers["Location"].endswith("/admin")
        g.user = {"id": 2, "role": "user"}
        r = auth_bp._redirect_logged_in()
        assert r.status_code == 302 and r.headers["Location"].endswith("/")

    # resumes._back_or
    with app.test_request_context("/x", method="POST", data={"back": "/resumes?q=1"}):
        r = resumes_bp._back_or("/default")
        assert r.headers["Location"].endswith("/resumes?q=1")
    with app.test_request_context("/x", method="POST", data={"back": "//evil.com"}):
        assert resumes_bp._back_or("/default").headers["Location"].endswith("/default")
    with app.test_request_context("/x", method="POST", data={}):
        assert resumes_bp._back_or("/default").headers["Location"].endswith("/default")

    # admin._back / _admin_user
    with app.test_request_context("/x", method="POST", data={"back": "/admin/users"}):
        assert admin_bp._back("/admin").headers["Location"].endswith("/admin/users")
    with app.test_request_context("/x", method="POST", data={"back": "http://evil.com"}):
        assert admin_bp._back("/admin").headers["Location"].endswith("/admin")
    with app.test_request_context("/admin"):
        g.user = {"id": 9, "role": "admin"}
        assert admin_bp._admin_user() == {"id": 9, "role": "admin"}


def test_app_safe_back_redirect(app):
    with app.test_request_context("/x", method="POST", data={"back": "/ok?x=1"}):
        r = app_module._safe_back_redirect()
        assert r.status_code == 302 and r.headers["Location"].endswith("/ok?x=1")

    # 同源 referrer 回跳并保留查询参数
    with app.test_request_context("/x", method="POST",
                                  headers={"Referer": "http://localhost/admin/logs?page=2"}):
        r = app_module._safe_back_redirect()
        assert r.headers["Location"].endswith("/admin/logs?page=2")

    # 外部 referrer 忽略：已登录回工作台，未登录回登录页
    with app.test_request_context("/x", method="POST",
                                  headers={"Referer": "http://evil.com/phish"}):
        g.user = {"id": 1, "role": "user"}
        assert app_module._safe_back_redirect().headers["Location"].endswith("/")
    with app.test_request_context("/x", method="POST",
                                  headers={"Referer": "http://evil.com/phish"}):
        g.user = None
        assert app_module._safe_back_redirect().headers["Location"].endswith("/login")
    # 非法 back 被忽略
    with app.test_request_context("/x", method="POST", data={"back": "//evil.com"}):
        g.user = None
        assert app_module._safe_back_redirect().headers["Location"].endswith("/login")


def test_app_factory_config_and_jinja_labels(app):
    assert app.config["TESTING"] is True
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["MAX_CONTENT_LENGTH"] == 5 * 1024 * 1024 + 1024 * 1024
    assert app.config["PROPAGATE_EXCEPTIONS"] is False
    globals_ = app.jinja_env.globals
    assert globals_["source_label"]("upload") == "原始上传"
    assert globals_["source_label"]("rewrite") == "采纳改写"
    assert globals_["source_label"]("unknown") == "unknown"
    assert globals_["source_label"](None) == ""
    assert globals_["status_label"]("pending") == "排队中"
    assert globals_["status_label"]("failed") == "失败"
    assert globals_["status_label"]("other") == "other"
    assert globals_["action_label"]("login") == "登录"
    assert globals_["action_label"]("nope") == "nope"


def test_app_error_handlers_and_security_headers(app, client):
    # 必须在首次请求之前注册临时测试路由
    def raise_business():
        raise BusinessError("业务异常测试", "warning")

    def raise_boom():
        raise RuntimeError("secret-stack-detail")

    def raise_api_boom():
        raise RuntimeError("secret-stack-detail")

    app.add_url_rule("/__test_business", "test_business", raise_business, methods=["POST"])
    app.add_url_rule("/__test_boom", "test_boom", raise_boom)
    app.add_url_rule("/api/__test_boom", "test_api_boom", raise_api_boom)

    uid = create_user(app, "erruser")
    with client.session_transaction() as sess:
        sess["uid"] = uid
        sess["_csrf_token"] = "csrf"

    # 安全响应头
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert r.headers["Referrer-Policy"] == "same-origin"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]

    # 页面 404 / API 404
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "text/html" in r.content_type
    r = client.get("/api/no-such-api")
    assert r.status_code == 404 and r.get_json() == {"error": "记录不存在"}

    r = client.post("/__test_business", data={"_csrf_token": "csrf", "back": "/resumes"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/resumes")

    r = client.get("/__test_boom")
    assert r.status_code == 500 and "text/html" in r.content_type
    assert "secret-stack-detail" not in r.get_data(as_text=True)
    r = client.get("/api/__test_boom")
    assert r.status_code == 500 and r.get_json() == {"error": "服务暂时不可用"}
