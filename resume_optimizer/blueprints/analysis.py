# -*- coding: utf-8 -*-
"""分析蓝图：发起分析、进度轮询、结果展示、重试、采纳改写、历史记录、状态 API。"""
import json
from datetime import datetime

from flask import (Blueprint, flash, g, jsonify, redirect, render_template,
                   request, url_for)

from core import security
from core.result_validator import FIXED_DIMENSIONS
from core.utils import BusinessError, NotFoundError, ValidationError, client_ip, safe_next
from services import analysis_service, version_service

bp = Blueprint("analysis", __name__)


def _grade_for(score):
    try:
        s = int(score)
    except (TypeError, ValueError):
        return "待提升"
    if s >= 85:
        return "优秀"
    if s >= 70:
        return "良好"
    if s >= 60:
        return "合格"
    return "待提升"


@bp.route("/analyze", methods=["GET", "POST"])
@security.login_required
def analyze():
    uid = g.user["id"]
    if request.method == "GET":
        ctx = analysis_service.build_form_context(
            uid,
            resume_id=request.args.get("resume_id"),
            version_id=request.args.get("version_id"),
            analysis_id=request.args.get("analysis_id"),
        )
        if "target_job" in request.args:
            ctx["target_job"] = request.args.get("target_job", "")
        if "jd_text" in request.args:
            ctx["jd_text"] = request.args.get("jd_text", "")
        ctx["error"] = None
        ctx["field"] = None
        return render_template("analysis/analyze.html", **ctx)

    form = request.form
    confirm_duplicate = form.get("confirm_duplicate") == "1"
    try:
        result = analysis_service.create_task(
            uid,
            form.get("resume_id"),
            form.get("version_id"),
            form.get("target_job", ""),
            form.get("jd_text", ""),
            job_template_id=form.get("job_template_id") or None,
            template_scope=form.get("template_scope", ""),
            confirm_duplicate=confirm_duplicate,
            ip=client_ip(),
        )
    except ValidationError as exc:
        ctx = analysis_service.build_form_context(uid, form=form)
        ctx["error"] = exc.message
        ctx["field"] = exc.field
        return render_template("analysis/analyze.html", **ctx), 200

    if result.kind == "created":
        return redirect(url_for("analysis.progress", analysis_id=result.analysis_id))
    if result.kind == "duplicate_confirm":
        return render_template(
            "analysis/confirm_duplicate.html",
            existing=result.existing,
            hidden={
                "resume_id": form.get("resume_id", ""),
                "version_id": form.get("version_id", ""),
                "target_job": form.get("target_job", ""),
                "jd_text": form.get("jd_text", ""),
                "job_template_id": form.get("job_template_id", ""),
                "template_scope": form.get("template_scope", ""),
            },
        )
    # limit_exceeded
    flash(result.message or "有任务正在分析中，请稍后", "error")
    params = {
        "resume_id": form.get("resume_id", ""),
        "version_id": form.get("version_id", ""),
        "target_job": form.get("target_job", ""),
        "jd_text": form.get("jd_text", ""),
    }
    return redirect(url_for("analysis.analyze", **params))


@bp.route("/analysis/<int:analysis_id>/progress")
@security.login_required
def progress(analysis_id):
    uid = g.user["id"]
    row = analysis_service.get_owned(analysis_id, uid)
    if row["status"] == "success":
        return redirect(url_for("analysis.result", analysis_id=analysis_id))
    from core import config_manager
    max_retry = config_manager.get("task.max_retry")
    can_retry = bool(row["status"] == "failed" and (row["retry_count"] or 0) < max_retry)
    return render_template("analysis/progress.html", row=row, can_retry=can_retry,
                           elapsed=analysis_service.get_status(analysis_id, uid)["elapsed_seconds"],
                           redirect_url=f"/analysis/{analysis_id}" if row["status"] == "success" else "")


@bp.route("/analysis/<int:analysis_id>")
@security.login_required
def result(analysis_id):
    uid = g.user["id"]
    row = analysis_service.get_owned(analysis_id, uid)
    if row["status"] != "success":
        return redirect(url_for("analysis.progress", analysis_id=analysis_id))
    data = None
    try:
        data = json.loads(row["result_json"]) if row["result_json"] else None
        if not isinstance(data, dict):
            data = None
        elif not (isinstance(data.get("score"), (int, float)) and isinstance(data.get("summary"), str)
                  and isinstance(data.get("dimensions"), list) and isinstance(data.get("suggestions"), list)
                  and isinstance(data.get("rewrites"), list)):
            data = None
    except Exception:
        data = None
    chart_data = {"indicators": list(FIXED_DIMENSIONS), "values": [0, 0, 0, 0]}
    grade = _grade_for(row["score"])
    if data is not None:
        dim_map = {}
        for d in data.get("dimensions") or []:
            if isinstance(d, dict):
                dim_map[d.get("name")] = d.get("score") or 0
        chart_data["values"] = [dim_map.get(name) or 0 for name in FIXED_DIMENSIONS]
    return render_template("analysis/result.html", row=row, data=data, grade=grade,
                           chart_data=chart_data)


@bp.route("/analysis/<int:analysis_id>/retry", methods=["POST"])
@security.login_required
def retry(analysis_id):
    uid = g.user["id"]
    try:
        analysis_service.retry_task(analysis_id, uid, client_ip())
        flash("已重新提交分析", "info")
        return redirect(url_for("analysis.progress", analysis_id=analysis_id))
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
        back = safe_next(request.form.get("back"))
        if back:
            return redirect(back)
        return redirect(url_for("analysis.progress", analysis_id=analysis_id))


@bp.route("/analysis/<int:analysis_id>/adopt", methods=["POST"])
@security.login_required
def adopt(analysis_id):
    uid = g.user["id"]
    raw_indices = request.form.getlist("rewrite_indices")
    indices = []
    for item in raw_indices:
        try:
            indices.append(int(item))
        except (TypeError, ValueError):
            continue
    if not indices:
        flash("请至少选择一条改写示范", "warning")
        return redirect(url_for("analysis.result", analysis_id=analysis_id))
    try:
        outcome = version_service.apply_rewrites(analysis_id, uid, indices, client_ip())
    except NotFoundError:
        raise
    except ValidationError as exc:
        flash(exc.message, "warning")
        return redirect(url_for("analysis.result", analysis_id=analysis_id))
    except BusinessError as exc:
        flash(exc.message, "error")
        return redirect(url_for("analysis.result", analysis_id=analysis_id))

    if outcome.get("created"):
        flash(
            f"已根据采纳的改写生成新版本 v{outcome['version_no']}（替换 {outcome['replaced_total']} 处，"
            f"跳过 {len(outcome['skipped'])} 条）",
            "success",
        )
        return redirect(url_for("resumes.detail", resume_id=outcome["resume_id"], _anchor="versions"))
    if outcome.get("reason") == "duplicate":
        flash("内容与当前最新版本一致，未生成新版本", "info")
        return redirect(url_for("resumes.detail", resume_id=outcome["resume_id"]))
    flash("改写内容未能匹配原文，请尝试手动编辑", "warning")
    return redirect(url_for("analysis.result", analysis_id=analysis_id))


@bp.route("/analysis/<int:analysis_id>/delete", methods=["POST"])
@security.login_required
def delete(analysis_id):
    uid = g.user["id"]
    analysis_service.delete_task(analysis_id, uid, client_ip())
    flash("分析记录已删除", "success")
    back = safe_next(request.form.get("back"))
    if back:
        return redirect(back)
    return redirect(url_for("analysis.history"))


def _valid_date(s):
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except (ValueError, TypeError):
        return False


@bp.route("/history")
@security.login_required
def history():
    uid = g.user["id"]
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    score_min = request.args.get("score_min", "").strip()
    score_max = request.args.get("score_max", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    if _valid_date(date_from) and _valid_date(date_to) and date_from > date_to:
        flash("日期范围已自动调整", "warning")
    page = request.args.get("page", "1")
    rows, page_info = analysis_service.list_history(
        uid, q=q, status=status, score_min=score_min or None, score_max=score_max or None,
        date_from=date_from, date_to=date_to, page=page
    )
    from core import config_manager
    max_retry = config_manager.get("task.max_retry")
    filters = {
        "q": q, "status": status, "score_min": score_min, "score_max": score_max,
        "date_from": date_from, "date_to": date_to,
    }
    return render_template("analysis/history.html", rows=rows, page_info=page_info,
                           filters=filters, max_retry=max_retry)


@bp.route("/api/analysis/<int:analysis_id>/status")
@security.login_required
def api_status(analysis_id):
    uid = g.user["id"]
    data = analysis_service.get_status(analysis_id, uid)
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp
