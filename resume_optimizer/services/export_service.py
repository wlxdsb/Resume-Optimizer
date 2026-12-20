# -*- coding: utf-8 -*-
"""
导出服务：解析目标（简历/版本/模板）→ 构建视图模型 → 生成预览数据或 Word 字节流。
"""
import json
import logging
from dataclasses import dataclass

from core import db, security
from core.seed import CLASSIC_STYLE
from core.utils import (BusinessError, NotFoundError, export_filename, now_str,
                        sanitize_filename)
from exporters import docx_exporter, resume_model
from services import resume_service

logger = logging.getLogger(__name__)

REQUIRED_STYLE_KEYS = ("key", "page", "font_family", "title", "contact",
                       "section_title", "body", "bullet")


@dataclass
class ResolvedTarget:
    resume: object
    version: object
    template: object


def list_enabled_templates():
    return db.query_all(
        "SELECT * FROM resume_template WHERE status=1 ORDER BY sort_order ASC, id ASC"
    )


def resolve_target(user_id, resume_id, template_id=None, version_id=None):
    resume = resume_service.get_owned(resume_id, user_id)
    templates = list_enabled_templates()
    template = None
    if template_id in (None, ""):
        template = templates[0] if templates else None
    else:
        try:
            tid = int(template_id)
        except (TypeError, ValueError):
            raise NotFoundError("模板不可用")
        template = db.query_one("SELECT * FROM resume_template WHERE id=? AND status=1", (tid,))
        if template is None:
            raise NotFoundError("模板不可用")
    if template is None:
        raise NotFoundError("模板不可用")

    if version_id in (None, ""):
        version = db.query_one("SELECT * FROM resume_version WHERE id=?",
                               (resume["current_version_id"],))
        if version is None:
            raise NotFoundError()
    else:
        try:
            vid = int(version_id)
        except (TypeError, ValueError):
            raise NotFoundError()
        version = db.query_one("SELECT * FROM resume_version WHERE id=? AND resume_id=?",
                               (vid, resume_id))
        if version is None:
            raise NotFoundError()
    return ResolvedTarget(resume=resume, version=version, template=template)


def _parse_style(template):
    try:
        style = json.loads(template["style_config_json"])
        if isinstance(style, dict) and all(k in style for k in REQUIRED_STYLE_KEYS):
            return style
    except Exception:
        pass
    logger.warning("模板样式配置非法，回退默认 classic 样式 template_id=%s", template["id"])
    return dict(CLASSIC_STYLE)


def build_preview(user_id, resume_id, template_id=None, version_id=None):
    target = resolve_target(user_id, resume_id, template_id, version_id)
    style = _parse_style(target.template)
    model = resume_model.build(target.version, target.resume["title"])
    versions = db.query_all(
        "SELECT id, version_no, source, created_at FROM resume_version "
        "WHERE resume_id=? ORDER BY version_no DESC", (resume_id,)
    )
    return {
        "resume": target.resume,
        "version": target.version,
        "template": target.template,
        "style": style,
        "model": model,
        "versions": versions,
        "templates": list_enabled_templates(),
        "share_date": now_str()[:10],
    }


def build_docx(user_id, resume_id, template_id=None, version_id=None, ip=None):
    target = resolve_target(user_id, resume_id, template_id, version_id)
    style = _parse_style(target.template)
    model = resume_model.build(target.version, target.resume["title"])
    try:
        content_bytes = docx_exporter.build(model, style)
    except Exception:
        logger.error("Word 导出失败 resume_id=%s", resume_id, exc_info=True)
        raise BusinessError("Word 导出失败，请稍后重试")

    safe_title = sanitize_filename(target.resume["title"], "简历", 50)
    filename = export_filename(safe_title, target.version["version_no"], "docx")

    with db.tx() as conn:
        urow = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
        user = {"id": user_id, "username": urow["username"] if urow else None,
                "role": urow["role"] if urow else "user"}
        security.log_operation(
            conn, user, "export_word", "resume", resume_id,
            f"《{target.resume['title']}》v{target.version['version_no']}，模板《{target.template['name']}》",
            ip,
        )
    return filename, content_bytes
