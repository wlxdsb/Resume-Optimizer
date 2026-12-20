# -*- coding: utf-8 -*-
"""认证蓝图：注册、登录、登出、个人中心。"""
from flask import (Blueprint, flash, g, redirect, render_template, request,
                   session, url_for)

from core import security
from core.utils import BusinessError, ValidationError, client_ip
from services import auth_service

bp = Blueprint("auth", __name__)


def _redirect_logged_in():
    if g.user and g.user["role"] == "admin":
        return redirect(url_for("admin.dashboard"))
    return redirect(url_for("main.dashboard"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return _redirect_logged_in()
    if request.method == "GET":
        return render_template("auth/register.html", values={}, error=None, field=None)

    form = request.form
    username = form.get("username", "")
    email = form.get("email", "")
    password = form.get("password", "")
    confirm = form.get("confirm_password", "")
    nickname = form.get("nickname", "")
    values = {"username": username, "email": email, "nickname": nickname}
    try:
        uid = auth_service.register(username, email, password, confirm, nickname, client_ip())
    except ValidationError as exc:
        return render_template("auth/register.html", values=values, error=exc.message,
                               field=exc.field), 200
    except BusinessError as exc:
        return render_template("auth/register.html", values=values, error=exc.message,
                               field=None), 200
    session.clear()
    session["uid"] = uid
    flash("注册成功，欢迎使用", "success")
    return redirect(url_for("main.dashboard"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return _redirect_logged_in()
    next_raw = request.values.get("next", "")
    next_url = security.safe_next(next_raw)
    if request.method == "GET":
        return render_template("auth/login.html", account="", next_url=next_url or "",
                               error=None, field=None)

    form = request.form
    account = form.get("account", "").strip()
    password = form.get("password", "")
    if not (1 <= len(account) <= 100) or not (1 <= len(password) <= 64):
        return render_template("auth/login.html", account=account, next_url=next_url or "",
                               error="请输入账号和密码", field=None), 200
    code, row = auth_service.authenticate(account, password, client_ip())
    if code == "ok":
        session.clear()
        session["uid"] = row["id"]
        flash("登录成功", "success")
        if next_url:
            return redirect(next_url)
        if row["role"] == "admin":
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("main.dashboard"))
    if code == "disabled":
        error = "账号已被禁用，请联系管理员"
    else:
        error = "账号或密码错误"
    return render_template("auth/login.html", account=account, next_url=next_url or "",
                           error=error, field=None), 200


@bp.route("/logout", methods=["POST"])
@security.login_required
def logout():
    try:
        auth_service.logout(g.user, client_ip())
    except Exception:
        pass
    session.clear()
    flash("已退出登录", "info")
    return redirect(url_for("auth.login"))


@bp.route("/profile", methods=["GET", "POST"])
@security.login_required
def profile():
    uid = g.user["id"]
    user_row = auth_service.get_user(uid)
    if request.method == "GET":
        return render_template("auth/profile.html", user=user_row, active_action=None,
                               values={}, error=None, field=None, password_error=None)

    action = request.form.get("action", "profile")
    if action == "password":
        old_password = request.form.get("old_password", "")
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        try:
            auth_service.change_password(uid, old_password, new_password, confirm, client_ip())
        except (ValidationError, BusinessError) as exc:
            return render_template("auth/profile.html", user=user_row, active_action="password",
                                   values={}, error=exc.message,
                                   field=getattr(exc, "field", None), password_error=exc.message), 200
        flash("密码修改成功", "success")
        return redirect(url_for("auth.profile"))

    # 基本资料
    nickname = request.form.get("nickname", "")
    email = request.form.get("email", "")
    job_intention = request.form.get("job_intention", "")
    values = {"nickname": nickname, "email": email, "job_intention": job_intention}
    try:
        auth_service.update_profile(uid, nickname, email, job_intention, client_ip())
    except ValidationError as exc:
        return render_template("auth/profile.html", user=user_row, active_action="profile",
                               values=values, error=exc.message, field=exc.field,
                               password_error=None), 200
    except BusinessError as exc:
        return render_template("auth/profile.html", user=user_row, active_action="profile",
                               values=values, error=exc.message, field=None,
                               password_error=None), 200
    flash("资料已更新", "success")
    return redirect(url_for("auth.profile"))
