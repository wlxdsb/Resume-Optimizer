# -*- coding: utf-8 -*-
"""管理后台蓝图：全部路由要求管理员权限。"""
import json

from flask import (Blueprint, flash, g, jsonify, redirect, render_template,
                   request, url_for)

from core import security
from core.utils import BusinessError, NotFoundError, ValidationError, client_ip, safe_next
from services import admin_service

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _admin_user():
    return g.user


def _back(default_url):
    back = safe_next(request.form.get("back", ""))
    return redirect(back) if back else redirect(default_url)


@bp.route("")
@security.admin_required
def dashboard():
    stats = admin_service.dashboard_stats()
    chart_data = {"days": stats["daily_7d"], "top_jobs": stats["top_jobs"]}
    return render_template("admin/dashboard.html", stats=stats, chart_data=chart_data)


@bp.route("/users")
@security.admin_required
def users():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    page = request.args.get("page", "1")
    rows, page_info = admin_service.list_users(q=q, status=status, page=page)
    return render_template("admin/users.html", rows=rows, page_info=page_info, q=q, status=status)


@bp.route("/users/<int:user_id>")
@security.admin_required
def user_detail(user_id):
    detail = admin_service.get_user_detail(user_id)
    return render_template("admin/user_detail.html", user=detail["user"],
                           resumes=detail["resumes"], analyses=detail["analyses"])


@bp.route("/users/<int:user_id>/toggle", methods=["POST"])
@security.admin_required
def user_toggle(user_id):
    try:
        result = admin_service.toggle_user(_admin_user(), user_id, client_ip())
        word = "启用" if result["status"] == 1 else "禁用"
        flash(f"已{word}用户 {result['username']}", "success")
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
    return _back(url_for("admin.users"))


@bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@security.admin_required
def user_reset_password(user_id):
    username = admin_service.get_username(user_id)
    try:
        temp_pwd = admin_service.reset_password(_admin_user(), user_id, client_ip())
        flash(f"已重置 {username} 的密码，临时密码：{temp_pwd}（仅本次显示，请转告用户尽快修改）", "success")
    except BusinessError as exc:
        flash(exc.message, "error")
    return _back(url_for("admin.users"))


@bp.route("/contents")
@security.admin_required
def contents():
    tab = request.args.get("tab", "resumes")
    if tab not in ("resumes", "analyses"):
        tab = "resumes"
    q = request.args.get("q", "").strip()
    q_user = request.args.get("q_user", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    page = request.args.get("page", "1")
    if tab == "resumes":
        rows, page_info = admin_service.search_resumes(q_user=q_user, q_title=q,
                                                        date_from=date_from,
                                                        date_to=date_to, page=page)
    else:
        rows, page_info = admin_service.search_analyses(q_user=q_user, q_job=q,
                                                         date_from=date_from,
                                                         date_to=date_to, page=page)
    return render_template("admin/contents.html", tab=tab, rows=rows, page_info=page_info,
                           q=q, q_user=q_user, date_from=date_from, date_to=date_to)


@bp.route("/contents/resumes/<int:resume_id>")
@security.admin_required
def content_resume(resume_id):
    data = admin_service.admin_view_resume(resume_id, _admin_user(), client_ip())
    return render_template("admin/resume_view.html", resume=data["resume"],
                           version=data["version"], versions=data["versions"])


@bp.route("/contents/analyses/<int:analysis_id>")
@security.admin_required
def content_analysis(analysis_id):
    data = admin_service.admin_view_analysis(analysis_id, _admin_user(), client_ip())
    return render_template("admin/analysis_view.html", analysis=data["analysis"],
                           data=data["data"])


@bp.route("/contents/resumes/<int:resume_id>/delete", methods=["POST"])
@security.admin_required
def content_resume_delete(resume_id):
    admin_service.admin_delete_resume(resume_id, _admin_user(), client_ip())
    flash("简历已删除", "success")
    return _back(url_for("admin.contents"))


@bp.route("/contents/analyses/<int:analysis_id>/delete", methods=["POST"])
@security.admin_required
def content_analysis_delete(analysis_id):
    admin_service.admin_delete_analysis(analysis_id, _admin_user(), client_ip())
    flash("分析记录已删除", "success")
    return _back(url_for("admin.contents", tab="analyses"))


@bp.route("/job-templates", methods=["GET"])
@security.admin_required
def job_templates():
    q = request.args.get("q", "").strip()
    page = request.args.get("page", "1")
    rows, page_info = admin_service.list_job_templates(q=q, page=page)
    return render_template("admin/job_templates.html", rows=rows, page_info=page_info, q=q)


@bp.route("/job-templates", methods=["POST"])
@security.admin_required
def job_template_create():
    form = request.form
    try:
        admin_service.save_job_template(
            _admin_user(), None,
            title=form.get("title", ""), category=form.get("category", ""),
            jd_text=form.get("jd_text", ""), status=form.get("status", 1),
            sort_order=form.get("sort_order", 0) or 0, ip=client_ip(),
        )
        flash("岗位模板已创建", "success")
    except (ValidationError, BusinessError) as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.job_templates"))


@bp.route("/job-templates/<int:template_id>/update", methods=["POST"])
@security.admin_required
def job_template_update(template_id):
    form = request.form
    try:
        admin_service.save_job_template(
            _admin_user(), template_id,
            title=form.get("title", ""), category=form.get("category", ""),
            jd_text=form.get("jd_text", ""), status=form.get("status", 1),
            sort_order=form.get("sort_order", 0) or 0, ip=client_ip(),
        )
        flash("岗位模板已更新", "success")
    except NotFoundError:
        raise
    except (ValidationError, BusinessError) as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.job_templates"))


@bp.route("/job-templates/<int:template_id>/delete", methods=["POST"])
@security.admin_required
def job_template_delete(template_id):
    try:
        result = admin_service.delete_job_template(_admin_user(), template_id, client_ip())
        if result.get("disabled"):
            flash("该模板已被分析记录引用，已停用而非删除", "warning")
        else:
            flash("岗位模板已删除", "success")
    except NotFoundError:
        raise
    except (BusinessError, ValidationError) as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.job_templates"))


@bp.route("/resume-templates", methods=["GET"])
@security.admin_required
def resume_templates():
    templates = admin_service.list_resume_templates()
    return render_template("admin/resume_templates.html", templates=templates,
                           error=None, error_template_id=None, submitted=None)


@bp.route("/resume-templates/<int:template_id>/update", methods=["POST"])
@security.admin_required
def resume_template_update(template_id):
    form = request.form
    try:
        admin_service.update_resume_template(
            _admin_user(), template_id,
            name=form.get("name"),
            description=form.get("description", ""),
            status=form.get("status", 1),
            sort_order=form.get("sort_order", 0) or 0,
            style_config_json=form.get("style_config_json", ""),
            ip=client_ip(),
        )
        flash("简历模板已更新", "success")
        return redirect(url_for("admin.resume_templates"))
    except NotFoundError:
        raise
    except (ValidationError, BusinessError) as exc:
        templates = admin_service.list_resume_templates()
        return render_template("admin/resume_templates.html", templates=templates,
                               error=exc.message, error_template_id=template_id,
                               submitted=form.to_dict()), 200


@bp.route("/model", methods=["GET"])
@security.admin_required
def model():
    effective = admin_service.get_effective_config()
    return render_template("admin/model.html", effective=effective, errors={},
                           error=None, form_values=None)


@bp.route("/model", methods=["POST"])
@security.admin_required
def model_save():
    form = request.form
    try:
        changed = admin_service.save_model_config(_admin_user(), form, client_ip())
        if changed:
            flash("配置已保存并即时生效", "success")
        else:
            flash("配置未发生变化", "info")
        return redirect(url_for("admin.model"))
    except ValidationError as exc:
        errors = getattr(exc, "errors", {exc.field or "": exc.message})
        effective = admin_service.get_effective_config()
        form_values = {k: v for k, v in form.items() if k != "api_key"}
        return render_template("admin/model.html", effective=effective, errors=errors,
                               error=exc.message, form_values=form_values), 200
    except BusinessError as exc:
        flash(exc.message, "error")
        return redirect(url_for("admin.model"))


@bp.route("/model/test", methods=["POST"])
@bp.route("/model/test-connection", methods=["POST"])
@security.admin_required
def model_test():
    result = admin_service.test_model_connection(_admin_user(), client_ip())
    wants_json = (request.args.get("format") == "json"
                  or request.headers.get("Accept", "").startswith("application/json"))
    if wants_json:
        return jsonify(result), 200
    flash(result["message"], "success" if result["ok"] else "error")
    return redirect(url_for("admin.model"))


@bp.route("/prompts", methods=["GET"])
@security.admin_required
def prompts():
    data = admin_service.list_prompts()
    return render_template("admin/prompts.html", active=data["active"],
                           versions=data["versions"], error=None, content_override=None)


@bp.route("/prompts/<int:prompt_id>")
@security.admin_required
def prompt_detail(prompt_id):
    prompt = admin_service.get_prompt(prompt_id)
    return render_template("admin/prompt_detail.html", prompt=prompt)


@bp.route("/prompts/save", methods=["POST"])
@security.admin_required
def prompt_save():
    content = request.form.get("content", "")
    try:
        result = admin_service.save_prompt_version(_admin_user(), content, client_ip())
        flash(f"已保存为新版本 v{result['version']} 并启用，仅对新任务生效", "success")
        return redirect(url_for("admin.prompts"))
    except ValidationError as exc:
        data = admin_service.list_prompts()
        return render_template("admin/prompts.html", active=data["active"],
                               versions=data["versions"], error=exc.message,
                               content_override=content), 200


@bp.route("/prompts/restore-default", methods=["POST"])
@security.admin_required
def prompt_restore_default():
    try:
        result = admin_service.restore_default_prompt(_admin_user(), client_ip())
        flash(f"已以内置默认内容创建并启用新版本 v{result['version']}", "success")
    except (ValidationError, BusinessError) as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.prompts"))


@bp.route("/prompts/<int:prompt_id>/activate", methods=["POST"])
@security.admin_required
def prompt_activate(prompt_id):
    try:
        old = admin_service.get_prompt(prompt_id)
        result = admin_service.activate_prompt(prompt_id, _admin_user(), client_ip())
        flash(f"已将 v{old['version']} 内容发布为 v{result['version']}", "success")
    except NotFoundError:
        raise
    except (ValidationError, BusinessError) as exc:
        flash(exc.message, "error")
    return redirect(url_for("admin.prompts"))


@bp.route("/logs")
@security.admin_required
def logs():
    username = request.args.get("username", "").strip()
    action = request.args.get("action", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    page = request.args.get("page", "1")
    rows, page_info = admin_service.list_logs(username=username, action=action,
                                               date_from=date_from, date_to=date_to, page=page)
    actions = page_info.get("actions", [])
    return render_template("admin/logs.html", rows=rows, page_info=page_info,
                           actions=actions, action_labels=admin_service.ACTION_LABELS,
                           username=username, action=action,
                           date_from=date_from, date_to=date_to)
