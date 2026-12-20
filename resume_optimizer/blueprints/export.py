# -*- coding: utf-8 -*-
"""导出蓝图：预览页与 Word 下载。"""
import io

from flask import (Blueprint, flash, g, make_response, redirect, render_template,
                   request, send_file, url_for)

from core import security
from core.utils import BusinessError, NotFoundError, client_ip, content_disposition
from services import export_service, resume_service

bp = Blueprint("export", __name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@bp.route("/resumes/<int:resume_id>/export")
@security.login_required
def preview(resume_id):
    uid = g.user["id"]
    resume = resume_service.get_owned(resume_id, uid)
    templates = export_service.list_enabled_templates()
    template_id = request.args.get("template_id", "")
    version_id = request.args.get("version_id", "")
    if not templates:
        return render_template(
            "export/preview.html", resume=resume, version=None, template=None,
            style=None, model=None, versions=[], templates=[], no_templates=True,
            template_id="", version_id="",
        )
    ctx = export_service.build_preview(uid, resume_id, template_id or None, version_id or None)
    ctx["no_templates"] = False
    ctx["template_id"] = str(ctx["template"]["id"])
    ctx["version_id"] = str(ctx["version"]["id"])
    return render_template("export/preview.html", **ctx)


@bp.route("/resumes/<int:resume_id>/export/word")
@security.login_required
def word(resume_id):
    uid = g.user["id"]
    template_id = request.args.get("template_id", "")
    version_id = request.args.get("version_id", "")
    try:
        filename, content = export_service.build_docx(
            uid, resume_id, template_id or None, version_id or None, client_ip()
        )
    except NotFoundError:
        raise
    except BusinessError as exc:
        flash(exc.message, "error")
        params = {}
        if template_id:
            params["template_id"] = template_id
        if version_id:
            params["version_id"] = version_id
        return redirect(url_for("export.preview", resume_id=resume_id, **params))

    resp = make_response(send_file(
        io.BytesIO(content), mimetype=DOCX_MIME, as_attachment=True, download_name=filename
    ))
    resp.headers["Content-Disposition"] = content_disposition(filename)
    return resp
