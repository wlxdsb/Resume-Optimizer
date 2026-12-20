# -*- coding: utf-8 -*-
"""
应用工厂与启动入口。
python app.py 启动后监听 http://127.0.0.1:5000
"""
import atexit
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlparse

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.exceptions import HTTPException

from core import (config_manager, db, logging_setup, security, seed,
                  task_runner)
from core.utils import BusinessError, NotFoundError, safe_next
from services import (admin_service, analysis_service, auth_service,
                      resume_service)

BASE_DIR = Path(__file__).resolve().parent


def _safe_back_redirect():
    back = safe_next(request.form.get("back"))
    if back:
        return redirect(back)
    ref = request.referrer
    if ref:
        parsed = urlparse(ref)
        if not parsed.netloc or parsed.netloc == request.host:
            path = parsed.path + (("?" + parsed.query) if parsed.query else "")
            if safe_next(path):
                return redirect(path)
    if getattr(g, "user", None):
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("auth.login"))


def create_app(config_overrides=None):
    overrides = dict(config_overrides or {})
    root = Path(overrides.get("ROOT", BASE_DIR)).resolve()

    # ① 基础路径与数据库
    config_manager.set_root(root)
    if overrides.get("CONFIG_FILE"):
        config_manager.set_config_file(overrides["CONFIG_FILE"])
    security.set_root(root)
    security.reset_master_key_cache()
    db_path = Path(overrides.get("DB_PATH", root / "resume.db"))
    db.configure(db_path)
    upload_dir = Path(overrides.get("UPLOAD_DIR", root / "uploads"))
    upload_dir.mkdir(parents=True, exist_ok=True)
    resume_service.set_upload_dir(upload_dir)
    log_dir = Path(overrides.get("LOG_DIR", root / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)

    # ② 日志
    logging_setup.init_logging(log_dir)
    logger = logging.getLogger("app")

    # ③ 主密钥与会话密钥
    security.load_master_key()
    session_secret = security.derive_session_key()

    app = Flask(__name__, template_folder=str(BASE_DIR / "templates"),
                static_folder=str(BASE_DIR / "static"))
    app.config["SECRET_KEY"] = session_secret
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("RESUME_OPT_COOKIE_SECURE", "").lower() in ("1", "true", "yes")
    app.config["TESTING"] = bool(overrides.get("TESTING", False))
    app.config["PROPAGATE_EXCEPTIONS"] = False

    # ④ 数据库初始化
    db.init_db()

    # ⑤ 种子数据
    seed_summary = seed.run(config_manager)
    config_manager.invalidate()
    security.set_known_secret(config_manager.get("llm.api_key"))

    max_upload_mb = int(config_manager.get("limit.max_upload_mb"))
    # 预留 1MB 给 multipart 边界与表单字段，文件本身大小由 validate_file_size 精确校验
    app.config["MAX_CONTENT_LENGTH"] = max_upload_mb * 1024 * 1024 + 1024 * 1024

    # ⑥ 注册蓝图
    from blueprints import admin as admin_bp
    from blueprints import analysis as analysis_bp
    from blueprints import auth as auth_bp
    from blueprints import export as export_bp
    from blueprints import main as main_bp
    from blueprints import resumes as resumes_bp

    app.register_blueprint(auth_bp.bp)
    app.register_blueprint(main_bp.bp)
    app.register_blueprint(resumes_bp.bp)
    app.register_blueprint(analysis_bp.bp)
    app.register_blueprint(export_bp.bp)
    app.register_blueprint(admin_bp.bp)

    # ⑦ 请求横切管线
    @app.before_request
    def load_user_and_csrf():
        g._start_time = time.perf_counter()
        g.user = None
        uid = session.get("uid")
        if uid is not None:
            try:
                uid = int(uid)
            except (TypeError, ValueError):
                uid = None
        if uid is not None:
            row = db.query_one("SELECT id,username,role,status FROM user WHERE id=?", (uid,))
            if row is None or row["status"] == 0:
                session.clear()
            else:
                g.user = row
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.path.startswith("/api/"):
                resp = security.validate_csrf()
                if resp is not None:
                    return resp
            else:
                try:
                    security.validate_csrf()
                except security.ForbiddenCSRF:
                    abort(403, description="页面已过期，请刷新后重试")

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'"
        )
        try:
            elapsed_ms = (time.perf_counter() - getattr(g, "_start_time", time.perf_counter())) * 1000
            logger.info("%s %s %s %.1fms", request.method, request.path,
                        response.status_code, elapsed_ms)
        except Exception:
            pass
        return response

    SOURCE_LABELS = {
        "upload": "原始上传",
        "paste": "粘贴创建",
        "rewrite": "采纳改写",
        "manual": "手动编辑",
        "restore": "版本恢复",
    }
    STATUS_LABELS = {
        "pending": "排队中",
        "processing": "分析中",
        "success": "已完成",
        "failed": "失败",
    }
    _source_label = lambda s: SOURCE_LABELS.get(s, s or "")
    _status_label = lambda s: STATUS_LABELS.get(s, s or "")
    _action_label = lambda a: admin_service.ACTION_LABELS.get(a, a or "")
    # 供被 import 的宏使用（imported macro 默认不继承模板上下文）
    app.jinja_env.globals.update(
        csrf_token=security.get_csrf_token,
        source_label=_source_label,
        status_label=_status_label,
        action_label=_action_label,
    )

    @app.context_processor
    def inject_globals():
        user = getattr(g, "user", None)
        display_name = auth_service.get_display_name(user) if user else ""
        try:
            token_func = security.get_csrf_token
        except Exception:
            token_func = lambda: ""
        try:
            max_mb = config_manager.get("limit.max_upload_mb")
        except Exception:
            max_mb = 5
        return {
            "current_user": user,
            "display_name": display_name,
            "csrf_token": token_func,
            "source_label": _source_label,
            "status_label": _status_label,
            "action_label": _action_label,
            "max_upload_mb": max_mb,
        }

    # ⑧ 错误处理
    @app.errorhandler(BusinessError)
    def handle_business_error(exc):
        flash(exc.message, exc.category)
        return _safe_back_redirect()

    @app.errorhandler(NotFoundError)
    def handle_not_found_error(exc):
        if request.path.startswith("/api/"):
            return jsonify(error="记录不存在"), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(403)
    def handle_403(exc):
        description = getattr(exc, "description", None)
        if request.path.startswith("/api/"):
            return jsonify(error=description or "无权限访问"), 403
        return render_template("errors/403.html", message=description), 403

    @app.errorhandler(404)
    def handle_404(exc):
        if request.path.startswith("/api/"):
            return jsonify(error="记录不存在"), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(413)
    def handle_413(exc):
        flash(f"文件超过大小限制（最大 {max_upload_mb}MB）", "error")
        return redirect(url_for("resumes.new_resume"))

    @app.errorhandler(Exception)
    def handle_500(exc):
        if isinstance(exc, HTTPException):
            return exc
        logger.exception("未捕获异常: %s %s", request.method, request.path)
        if request.path.startswith("/api/"):
            return jsonify(error="服务暂时不可用"), 500
        return render_template("errors/500.html"), 500

    # ⑨ 启动 TaskRunner（测试模式不启动）
    if not app.config.get("TESTING") and not overrides.get("NO_TASK_RUNNER"):
        recovered = task_runner.recover_stale_tasks()
        runner = task_runner.init_runner(config_manager.get("task.max_workers"),
                                         analysis_service.run_task)
        runner.start()
        atexit.register(task_runner.shutdown)
        logger.info("启动恢复：将 %s 个未完成任务置为失败", recovered)

    max_workers = config_manager.get("task.max_workers")
    logger.info("启动完成：http://127.0.0.1:5000 workers=%s max_upload=%sMB", max_workers, max_upload_mb)
    logger.info("如曾使用原型 config.json，请到服务商控制台重置该 Key；模型 Key 请通过后台加密保存或环境变量注入")
    if seed_summary.get("admin_created"):
        print(f"已创建默认管理员账号 {seed_summary.get('admin_username')}，请首次登录后修改密码")
    app.logger.setLevel(logging.INFO)
    return app


if __name__ == "__main__":
    application = create_app()
    application.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
