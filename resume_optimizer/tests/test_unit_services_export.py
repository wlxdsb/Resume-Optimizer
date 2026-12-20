# -*- coding: utf-8 -*-
"""单元测试：services/export_service。"""
import io
import json
import re

import pytest
from docx import Document

from core import db
from core.seed import CLASSIC_STYLE, RESUME_TEMPLATES
from core.utils import BusinessError, NotFoundError
from exporters import docx_exporter
from services import export_service, version_service
from tests.conftest import create_resume, create_user


def test_export_templates_resolve_style_and_preview(app):
    es = export_service
    enabled = es.list_enabled_templates()
    assert [t["name"] for t in enabled] == ["经典单栏", "模块化简约"]

    uid = create_user(app, "exportuser")
    other = create_user(app, "exportuser2")
    rid, vid1 = create_resume(app, uid, title="Java/后端:简历")
    edit = version_service.edit_to_new_version(rid, uid, (
        "姓名：导出测试\n教育背景\n某大学计算机专业本科。\n技能\nPython、SQL、Excel。"
    ))
    vid2 = edit["version_id"]

    # 默认解析
    target = es.resolve_target(uid, rid)
    assert target.resume["id"] == rid
    assert target.version["id"] == vid2
    assert target.template["id"] == enabled[0]["id"]

    # 显式模板与历史版本
    t2 = es.resolve_target(uid, rid, template_id=str(enabled[1]["id"]), version_id=str(vid1))
    assert t2.template["id"] == enabled[1]["id"] and t2.version["id"] == vid1
    # 显式版本非法 / 不属于该简历
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid, version_id="abc")
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid, version_id="99999")
    rid2, vid_other = create_resume(app, uid, title="另一份")
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid, version_id=str(vid_other))
    # 模板非法 / 不存在 / 已停用
    with pytest.raises(NotFoundError) as ei:
        es.resolve_target(uid, rid, template_id="abc")
    assert ei.value.message == "模板不可用"
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid, template_id="99999")
    db.execute("UPDATE resume_template SET status=0 WHERE id=?", (enabled[1]["id"],))
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid, template_id=enabled[1]["id"])
    # 非本人
    with pytest.raises(NotFoundError):
        es.resolve_target(other, rid)
    # 全部停用 -> 默认无模板
    db.execute("UPDATE resume_template SET status=0")
    with pytest.raises(NotFoundError):
        es.resolve_target(uid, rid)
    assert es.list_enabled_templates() == []
    db.execute("UPDATE resume_template SET status=1")

    # _parse_style
    tpl = enabled[0]
    assert es._parse_style(tpl)["key"] == "classic"
    bad_tpl = {"id": 99, "style_config_json": "{bad"}
    fallback = es._parse_style(bad_tpl)
    assert fallback == CLASSIC_STYLE and fallback is not CLASSIC_STYLE
    for bad in ("[1,2]", json.dumps({"key": "x"}), "null"):
        assert es._parse_style({"id": 1, "style_config_json": bad}) == CLASSIC_STYLE
    custom = dict(CLASSIC_STYLE)
    custom["key"] = "custom"
    assert es._parse_style({"id": 1, "style_config_json": json.dumps(custom)})["key"] == "custom"

    # build_preview
    ctx = es.build_preview(uid, rid)
    assert ctx["resume"]["id"] == rid and ctx["version"]["id"] == vid2
    assert ctx["template"]["id"] == enabled[0]["id"]
    assert ctx["style"]["key"] == "classic"
    assert ctx["model"]["fallback"] is False
    assert [v["version_no"] for v in ctx["versions"]] == [2, 1]
    assert [t["id"] for t in ctx["templates"]] == [enabled[0]["id"], enabled[1]["id"]]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", ctx["share_date"])
    ctx2 = es.build_preview(uid, rid, template_id=enabled[1]["id"], version_id=vid1)
    assert ctx2["version"]["id"] == vid1 and ctx2["template"]["id"] == enabled[1]["id"]


def test_export_build_docx_success_and_failure(app, monkeypatch):
    es = export_service
    uid = create_user(app, "docxuser")
    rid, vid = create_resume(app, uid, title="Java/后端:简历")
    filename, content = es.build_docx(uid, rid, ip="7.7.7.7")
    assert re.fullmatch(r"Java后端简历_v1_\d{8}\.docx", filename)
    doc = Document(io.BytesIO(content))
    all_text = "\n".join(p.text for p in doc.paragraphs)
    assert "张明" in all_text  # 示例简历首行姓名
    log = db.query_one("SELECT * FROM operation_log WHERE action='export_word' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert log["ip"] == "7.7.7.7" and "v1" in log["detail"]
    assert "经典单栏" in log["detail"]
    assert "负责整理部门数据" not in log["detail"]  # 不记录简历正文

    # 生成失败 -> BusinessError，不写审计日志
    log_count = db.query_one("SELECT COUNT(*) AS c FROM operation_log WHERE action='export_word'")["c"]
    monkeypatch.setattr(docx_exporter, "build",
                        lambda model, style: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(BusinessError) as ei:
        es.build_docx(uid, rid)
    assert "Word 导出失败" in ei.value.message
    assert db.query_one("SELECT COUNT(*) AS c FROM operation_log WHERE action='export_word'")["c"] == log_count
