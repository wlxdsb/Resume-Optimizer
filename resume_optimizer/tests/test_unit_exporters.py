# -*- coding: utf-8 -*-
"""单元测试：exporters/resume_model 与 exporters/docx_exporter 内部逻辑。"""
import io
import json

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from exporters import docx_exporter, resume_model


# ── resume_model ──────────────────────────────────────────────────────────
def test_resume_model_bullet_and_blocks():
    rm = resume_model
    assert rm._strip_bullet(" - 内容 ") == "内容"
    assert rm._strip_bullet("* 内容") == "内容"
    assert rm._strip_bullet("• 内容") == "内容"
    assert rm._strip_bullet("▸ 内容") == "内容"
    assert rm._strip_bullet("1. 内容") == "内容"
    assert rm._strip_bullet("1、内容") == "内容"
    assert rm._strip_bullet("1) 内容") == "内容"
    assert rm._strip_bullet("(1) 内容") == "内容"
    assert rm._strip_bullet("（2）内容") == "内容"
    # 1.5 不是列表序号
    assert rm._strip_bullet("1.5 版本") == "1.5 版本"
    assert rm._strip_bullet("普通内容") == "普通内容"

    blocks = rm._lines_to_blocks([
        "第一段", "  ", "- 要点1", "• 要点2", "", "第二段", "1. 要点3", "  3.5 版本",
    ])
    assert blocks == [
        {"type": "paragraph", "text": "第一段"},
        {"type": "bullets", "items": ["要点1", "要点2"]},
        {"type": "paragraph", "text": "第二段"},
        {"type": "bullets", "items": ["要点3"]},
        {"type": "paragraph", "text": "3.5 版本"},
    ]
    assert rm._lines_to_blocks([]) == []
    assert rm._lines_to_blocks(["   "]) == []
    # 只有空 bullet 行不产生 block
    assert rm._lines_to_blocks(["-   "]) == []


def test_resume_model_convert_structured():
    rm = resume_model
    data = {
        "contact": {"name": " 张三 ", "phone": "13800000000", "email": "", "job_intention": "后端"},
        "sections": [
            "not-dict",
            {"key": None, "title": None, "lines": []},
            {"key": "edu", "title": "教育", "lines": ["某大学", "- GPA 3.6"]},
        ],
    }
    model = rm._convert_structured(data, "备用标题")
    assert model["fallback"] is False
    assert model["display_name"] == "张三"
    assert model["contact"] == [
        {"label": "电话", "value": "13800000000"},
        {"label": "求职意向", "value": "后端"},
    ]
    assert model["sections"] == [{
        "key": "edu", "title": "教育",
        "blocks": [
            {"type": "paragraph", "text": "某大学"},
            {"type": "bullets", "items": ["GPA 3.6"]},
        ],
    }]
    # 无姓名时使用标题，无标题使用“个人简历”
    assert rm._convert_structured({"contact": {}, "sections": []}, "标题")["display_name"] == "标题"
    assert rm._convert_structured({}, "")["display_name"] == "个人简历"
    # 空行 / 空 sections 被跳过，缺省 key 回落 other
    m2 = rm._convert_structured(
        {"contact": {}, "sections": [{"key": "x", "title": "T", "lines": []},
                                     {"title": "U", "lines": ["内容"]}]}, "")
    assert m2["sections"] == [{"key": "other", "title": "U",
                               "blocks": [{"type": "paragraph", "text": "内容"}]}]


def test_resume_model_fallback_helpers():
    rm = resume_model
    c = rm._fallback_contact(
        "手机 138-0000-1111 邮箱 a.b@example.com 求职意向：" + "岗" * 60
    )
    assert c[0] == {"label": "电话", "value": "138-0000-1111"}
    assert c[1] == {"label": "邮箱", "value": "a.b@example.com"}
    assert c[2]["label"] == "求职意向" and len(c[2]["value"]) == 50
    assert rm._fallback_contact("无联系方式") == []

    assert rm._is_pseudo_heading("教育背景", "某大学") is True
    assert rm._is_pseudo_heading("", "x") is False
    assert rm._is_pseudo_heading("超长" * 15, "x") is False
    assert rm._is_pseudo_heading("- 列表", "x") is False
    assert rm._is_pseudo_heading("教育背景。", "x") is False
    assert rm._is_pseudo_heading("电话 13800000000", "x") is False
    assert rm._is_pseudo_heading("a@b.com", "x") is False
    assert rm._is_pseudo_heading("教育背景", None) is False
    assert rm._is_pseudo_heading("教育背景", "   ") is False


def test_resume_model_fallback_build_and_build():
    rm = resume_model
    # 无标题文本（行以句号结尾不被识别为标题）
    content = (
        "姓名：李雷 电话：13900001111 邮箱：ll@example.com\n"
        "这是一段很长的经历描述内容，用于测试没有任何标题时的兜底分块。\n"
        "第二行同样是一段较长的描述内容，所以不会被误判成标题。"
    )
    m = rm._fallback_build(content, "我的简历")
    assert m["fallback"] is True
    assert m["display_name"] == "我的简历"
    assert len(m["sections"]) == 1
    assert m["sections"][0]["key"] == "raw" and m["sections"][0]["title"] == ""
    assert m["sections"][0]["blocks"][0]["type"] == "paragraph"
    assert "电话" in [c["label"] for c in m["contact"]]
    assert "求职意向" not in [c["label"] for c in m["contact"]]

    # 有伪标题
    content2 = ("教育背景\n某大学计算机科学与技术专业本科毕业并获得学士学位。\n"
                "主修课程：数据库原理、操作系统、计算机网络。\n- GPA 3.6")
    m2 = rm._fallback_build(content2, "")
    assert m2["display_name"] == "个人简历"
    assert len(m2["sections"]) == 1 and m2["sections"][0]["title"] == "教育背景"
    assert [b["type"] for b in m2["sections"][0]["blocks"]] == ["paragraph", "bullets"]

    # 空内容仍生成兜底 section
    m3 = rm._fallback_build("", "标题")
    assert m3["display_name"] == "标题" and m3["sections"][0]["blocks"] == [
        {"type": "paragraph", "text": ""}
    ]

    # build：结构化 JSON 优先
    structured = {
        "contact": {"name": "结构化姓名"},
        "sections": [{"key": "edu", "title": "教育", "lines": ["某大学"]}],
    }
    row = {"content": "原文", "structured_json": json.dumps(structured, ensure_ascii=False)}
    m4 = rm.build(row, "标题")
    assert m4["fallback"] is False and m4["display_name"] == "结构化姓名"
    # structured_json 损坏 / 无 sections -> 实时解析
    row2 = {"content": content2, "structured_json": "{bad"}
    m5 = rm.build(row2, "标题")
    assert m5["fallback"] is False and m5["sections"][0]["title"] == "教育背景"
    # 结构化数据 sections 为空 -> 实时解析；仍无结构 -> 兜底
    row3 = {"content": "短内容", "structured_json": json.dumps({"contact": {}, "sections": []})}
    m6 = rm.build(row3, "标题")
    assert m6["fallback"] is True and m6["display_name"] == "标题"
    # 不支持的 row 类型
    class Weird:
        pass
    m7 = rm.build(Weird(), "标题")
    assert m7["fallback"] is True


# ── docx_exporter ─────────────────────────────────────────────────────────
def test_docx_exporter_helpers():
    de = docx_exporter
    assert de._rgb("#FF0000") == de._rgb("FF0000")
    assert str(de._rgb("bad-color", default="00FF00")) == str(de._rgb("00FF00"))
    assert str(de._rgb(None, default="123456")) == str(de._rgb("123456"))
    assert str(de._rgb("abc", default="123456")) == str(de._rgb("123456"))

    doc = Document()
    p = doc.add_paragraph()
    run = p.add_run("文本")
    de._set_run_font(run, "宋体", 12, True, "#112233")
    assert run.font.name == "宋体"
    assert run.font.size.pt == 12
    assert run.font.bold is True
    rfonts = run._element.get_or_add_rPr().find(qn("w:rFonts"))
    assert rfonts.get(qn("w:eastAsia")) == "宋体"
    assert rfonts.get(qn("w:ascii")) == "宋体"
    assert rfonts.get(qn("w:hAnsi")) == "宋体"

    p2 = doc.add_paragraph()
    de._add_border(p2, "bottom", 8, "#334455", 2)
    de._add_border(p2, "left", 24, "2F6FEB", 6)
    ppr = p2._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    assert pbdr is not None
    bottom = pbdr.find(qn("w:bottom"))
    assert bottom.get(qn("w:val")) == "single"
    assert bottom.get(qn("w:sz")) == "8"
    assert bottom.get(qn("w:space")) == "2"
    assert bottom.get(qn("w:color")) == "334455"
    left = pbdr.find(qn("w:left"))
    assert left.get(qn("w:color")) == "2F6FEB" and left.get(qn("w:sz")) == "24"


def test_docx_exporter_build_defaults_and_edge_blocks():
    model = {
        "display_name": "李四",
        "contact": [{"label": "电话", "value": "13800000000"}, {"label": "空", "value": ""}],
        "sections": [
            {"key": "x", "title": "", "blocks": [
                {"type": "paragraph", "text": "第一行\n第二行"},
                {"type": "bullets", "items": ["要点A", "要点B"]},
                {"type": "unknown", "text": "忽略"},
            ]},
            {"key": "y", "title": "技能", "blocks": [{"type": "paragraph", "text": "Python"}]},
        ],
    }
    # 空 style 使用默认值
    data = docx_exporter.build(model, {})
    doc = Document(io.BytesIO(data))
    texts = [p.text for p in doc.paragraphs]
    assert texts[0] == "李四"
    assert texts[1] == "13800000000"
    assert "第一行\n第二行" in texts
    assert "• 要点A" in texts and "• 要点B" in texts
    assert "技能" in texts and "Python" in texts
    assert "忽略" not in "".join(texts)
    assert doc.styles["Normal"].font.name == "宋体"
    assert doc.sections[0].page_width.cm == pytest.approx(21.0, abs=0.01)
    assert doc.sections[0].page_height.cm == pytest.approx(29.7, abs=0.01)
    assert doc.paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER

    # 自定义样式：右对齐、无联系方式、标题左右边框
    style = {
        "page": {"width_mm": 210, "height_mm": 297, "margin_top_mm": 10, "margin_bottom_mm": 12,
                 "margin_left_mm": 14, "margin_right_mm": 16},
        "font_family": "微软雅黑",
        "title": {"font_size_pt": 22, "bold": False, "color": "#112233", "align": "right",
                  "space_after_pt": 0},
        "contact": {"separator": " / ", "align": "left", "space_after_pt": 5},
        "section_title": {"align": "left", "space_before_pt": 6, "space_after_pt": 2,
                          "font_size_pt": 12, "bold": False, "color": "#445566",
                          "border_bottom": {"size": 4, "color": "#AAAAAA"},
                          "border_left": {"size": 12, "color": "#BBBBBB"}},
        "body": {"font_size_pt": 9, "color": "#333333", "line_spacing": 1.2, "space_after_pt": 1},
        "bullet": {"char": "-", "indent_mm": 6},
    }
    m2 = {"display_name": "王五", "contact": [], "sections": [{
        "title": "教育", "blocks": [{"type": "paragraph", "text": "A\nB\nC"},
                                    {"type": "bullets", "items": ["x"]}]
    }], "fallback": False}
    doc2 = Document(io.BytesIO(docx_exporter.build(m2, style)))
    assert doc2.styles["Normal"].font.name == "微软雅黑"
    assert doc2.paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.RIGHT
    assert doc2.sections[0].top_margin.cm == pytest.approx(1.0, abs=0.01)
    assert doc2.sections[0].left_margin.cm == pytest.approx(1.4, abs=0.01)
    texts2 = [p.text for p in doc2.paragraphs]
    assert "教育" in texts2 and "A\nB\nC" in texts2 and "- x" in texts2
    # 标题段落具有左右边框
    title_p = [p for p in doc2.paragraphs if p.text == "教育"][0]
    pbdr = title_p._p.get_or_add_pPr().find(qn("w:pBdr"))
    assert pbdr.find(qn("w:bottom")) is not None and pbdr.find(qn("w:left")) is not None
    # 无联系方式时不生成联系段落
    assert texts2[1] == "教育"
