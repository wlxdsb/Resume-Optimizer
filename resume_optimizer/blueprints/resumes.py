# -*- coding: utf-8 -*-
"""简历与岗位蓝图：列表、新建、详情、编辑、版本查看/恢复、对比、趋势、我的岗位。"""
from flask import (Blueprint, flash, g, redirect, render_template, request,
                   url_for)

from core import security
from core.utils import BusinessError, NotFoundError, ValidationError, client_ip, safe_next
from services import analysis_service, job_service, resume_service, version_service

bp = Blueprint("resumes", __name__)


def _back_or(default_url):
    back = request.form.get("back", "")
    target = safe_next(back)
    if target:
        return redirect(target)
    return redirect(default_url)


@bp.route("/resumes")
@security.login_required
def list_resumes():
    uid = g.user["id"]
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "updated_desc")
    if sort not in ("updated_desc", "updated_asc", "score_desc"):
        sort = "updated_desc"
    page = request.args.get("page", "1")
    rows, page_info = resume_service.list_own(uid, q=q, sort=sort, page=page)
    return render_template("resumes/list.html", rows=rows, page_info=page_info, q=q, sort=sort)


@bp.route("/resumes/new", methods=["GET", "POST"])
@security.login_required
def new_resume():
    uid = g.user["id"]
    if request.method == "GET":
        title = request.args.get("title", "")
        return render_template("resumes/new.html", title=title, resume_text="", error=None, field=None)

    form = request.form
    title = form.get("title", "")
    resume_text = form.get("resume_text", "")
    file = request.files.get("resume_file")
    if file and file.filename:
        data = file.read()
        try:
            rid = resume_service.create_from_upload(uid, file.filename, data, title=title,
                                                    ip=client_ip())
        except BusinessError as exc:
            flash(exc.message, "error")
            return redirect(url_for("resumes.new_resume", title=title) if title else url_for("resumes.new_resume"))
        flash("简历已创建（v1）", "success")
        return redirect(url_for("resumes.detail", resume_id=rid))
    if resume_text.strip():
        try:
            rid = resume_service.create_from_paste(uid, resume_text, title=title, ip=client_ip())
        except BusinessError as exc:
            flash(exc.message, "error")
            return redirect(url_for("resumes.new_resume", title=title) if title else url_for("resumes.new_resume"))
        flash("简历已创建（v1）", "success")
        return redirect(url_for("resumes.detail", resume_id=rid))
    flash("请上传简历文件或粘贴简历内容", "error")
    return redirect(url_for("resumes.new_resume"))


@bp.route("/resumes/<int:resume_id>")
@security.login_required
def detail(resume_id):
    uid = g.user["id"]
    ctx = resume_service.get_detail_view(resume_id, uid)
    return render_template("resumes/detail.html", **ctx)


@bp.route("/resumes/<int:resume_id>/versions/<int:version_id>")
@security.login_required
def version_view(resume_id, version_id):
    uid = g.user["id"]
    resume = resume_service.get_owned(resume_id, uid)
    version = resume_service.get_version(resume_id, version_id, uid)
    source_analysis_id = None
    if version["source_analysis_id"]:
        try:
            source_analysis_id = analysis_service.get_owned(version["source_analysis_id"], uid)["id"]
        except NotFoundError:
            source_analysis_id = None
    return render_template("resumes/version_view.html", resume=resume, version=version,
                           source_analysis_id=source_analysis_id)


@bp.route("/resumes/<int:resume_id>/edit", methods=["GET", "POST"])
@security.login_required
def edit(resume_id):
    uid = g.user["id"]
    resume = resume_service.get_owned(resume_id, uid)
    current = resume_service.get_current_version(resume)
    if request.method == "GET":
        return render_template("resumes/edit.html", resume=resume, content=current["content"] if current else "",
                               change_note="", error=None, field=None)

    content = request.form.get("content", "")
    change_note = request.form.get("change_note", "")
    try:
        result = version_service.edit_to_new_version(resume_id, uid, content, change_note, client_ip())
    except ValidationError as exc:
        return render_template("resumes/edit.html", resume=resume, content=content,
                               change_note=change_note, error=exc.message, field=exc.field), 200
    if not result.get("created"):
        flash("内容未变化，未生成新版本", "info")
        return redirect(url_for("resumes.detail", resume_id=resume_id))
    flash(f"已保存为新版本 v{result['version_no']}", "success")
    return redirect(url_for("resumes.detail", resume_id=resume_id))


@bp.route("/resumes/<int:resume_id>/rename", methods=["POST"])
@security.login_required
def rename(resume_id):
    uid = g.user["id"]
    title = request.form.get("title", "")
    try:
        new_title = resume_service.rename(resume_id, uid, title, client_ip())
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
        return _back_or(url_for("resumes.detail", resume_id=resume_id))
    flash(f"已重命名为《{new_title}》", "success")
    return _back_or(url_for("resumes.detail", resume_id=resume_id))


@bp.route("/resumes/<int:resume_id>/delete", methods=["POST"])
@security.login_required
def delete(resume_id):
    uid = g.user["id"]
    resume_service.soft_delete(resume_id, uid, client_ip())
    flash("简历已删除", "success")
    return redirect(url_for("resumes.list_resumes"))


@bp.route("/resumes/<int:resume_id>/restore/<int:version_id>", methods=["POST"])
@security.login_required
def restore(resume_id, version_id):
    uid = g.user["id"]
    target = resume_service.get_version(resume_id, version_id, uid)
    try:
        result = version_service.restore_version(resume_id, version_id, uid, client_ip())
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
        return redirect(url_for("resumes.detail", resume_id=resume_id, _anchor="versions"))
    flash(f"已恢复自 v{target['version_no']}，生成新版本 v{result['version_no']}", "success")
    return redirect(url_for("resumes.detail", resume_id=resume_id, _anchor="versions"))


# ── 版本对比 ───────────────────────────────────────────────────────────────
@bp.route("/resumes/<int:resume_id>/compare")
@security.login_required
def compare(resume_id):
    uid = g.user["id"]
    data = resume_service.build_compare_data(
        resume_id, uid, a_raw=request.args.get("a", ""), b_raw=request.args.get("b", "")
    )
    if data.get("empty"):
        return render_template("resumes/compare.html", resume=data["resume"],
                               versions=data["versions"], version_a=None, version_b=None, empty=True)
    if data.get("redirect"):
        flash("请选择两个不同的版本进行对比", "warning")
        return redirect(url_for("resumes.compare", resume_id=resume_id, **data["redirect"]))
    return render_template("resumes/compare.html", **data)


@bp.route("/resumes/<int:resume_id>/trend")
@security.login_required
def trend(resume_id):
    uid = g.user["id"]
    ctx = resume_service.build_trend_data(resume_id, uid, job=request.args.get("job", ""))
    return render_template("resumes/trend.html", **ctx)


# ── 我的岗位 ───────────────────────────────────────────────────────────────
@bp.route("/jobs", methods=["GET"])
@security.login_required
def jobs():
    uid = g.user["id"]
    mine = job_service.list_my(uid)
    builtin = job_service.list_builtin_enabled()
    return render_template("resumes/jobs.html", mine=mine, builtin=builtin)


@bp.route("/jobs", methods=["POST"])
@security.login_required
def jobs_create():
    uid = g.user["id"]
    try:
        job_service.create_my_job(uid, request.form.get("title", ""),
                                  request.form.get("jd_text", ""), client_ip())
        flash("岗位已保存", "success")
    except BusinessError as exc:
        flash(exc.message, "error")
    return redirect(url_for("resumes.jobs"))


@bp.route("/jobs/<int:job_id>/update", methods=["POST"])
@security.login_required
def jobs_update(job_id):
    uid = g.user["id"]
    try:
        job_service.update_my_job(job_id, uid, request.form.get("title", ""),
                                  request.form.get("jd_text", ""), client_ip())
        flash("岗位已更新", "success")
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
    return redirect(url_for("resumes.jobs"))


@bp.route("/jobs/<int:job_id>/delete", methods=["POST"])
@security.login_required
def jobs_delete(job_id):
    uid = g.user["id"]
    try:
        job_service.delete_my_job(job_id, uid, client_ip())
        flash("岗位已删除", "success")
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
    return redirect(url_for("resumes.jobs"))
