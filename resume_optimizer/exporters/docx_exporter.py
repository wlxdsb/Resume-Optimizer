# -*- coding: utf-8 -*-
"""
Word 导出：按模板样式配置生成 A4 docx 字节流，样式完全由 style 驱动。
"""
import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

_ALIGN_MAP = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
}


def _rgb(color, default="000000"):
    hex_str = str(color or default).lstrip("#")
    try:
        return RGBColor.from_string(hex_str)
    except Exception:
        return RGBColor.from_string(default)


def _set_run_font(run, font_name, size_pt=None, bold=None, color=None):
    run.font.name = font_name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)
    rfonts.set(qn("w:ascii"), font_name)
    rfonts.set(qn("w:hAnsi"), font_name)
    if size_pt is not None:
        run.font.size = Pt(float(size_pt))
    if bold is not None:
        run.font.bold = bool(bold)
    if color:
        run.font.color.rgb = _rgb(color)


def _add_border(paragraph, edge, size, color, space):
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = OxmlElement("w:pBdr")
        ppr.append(pbdr)
    el = OxmlElement(f"w:{edge}")
    el.set(qn("w:val"), "single")
    el.set(qn("w:sz"), str(int(size)))
    el.set(qn("w:space"), str(space))
    el.set(qn("w:color"), str(color or "000000").lstrip("#"))
    pbdr.append(el)


def build(model, style):
    doc = Document()

    # 页面设置
    page = style.get("page") or {}
    section = doc.sections[0]
    section.page_width = Cm(float(page.get("width_mm", 210)) / 10)
    section.page_height = Cm(float(page.get("height_mm", 297)) / 10)
    section.top_margin = Cm(float(page.get("margin_top_mm", 18)) / 10)
    section.bottom_margin = Cm(float(page.get("margin_bottom_mm", 16)) / 10)
    section.left_margin = Cm(float(page.get("margin_left_mm", 18)) / 10)
    section.right_margin = Cm(float(page.get("margin_right_mm", 18)) / 10)

    font_family = style.get("font_family") or "宋体"
    normal = doc.styles["Normal"]
    normal.font.name = font_family
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font_family)
    rfonts.set(qn("w:ascii"), font_family)
    rfonts.set(qn("w:hAnsi"), font_family)

    title_style = style.get("title") or {}
    contact_style = style.get("contact") or {}
    sec_style = style.get("section_title") or {}
    body_style = style.get("body") or {}
    bullet_style = style.get("bullet") or {}

    # 姓名（标题）
    p = doc.add_paragraph()
    p.alignment = _ALIGN_MAP.get(title_style.get("align", "center"), WD_ALIGN_PARAGRAPH.CENTER)
    if title_style.get("space_after_pt") is not None:
        p.paragraph_format.space_after = Pt(float(title_style.get("space_after_pt", 4)))
    run = p.add_run(model.get("display_name") or "")
    _set_run_font(run, font_family, title_style.get("font_size_pt", 20),
                  title_style.get("bold", True), title_style.get("color", "#1A1A1A"))

    # 联系方式
    contact_items = model.get("contact") or []
    if contact_items:
        separator = contact_style.get("separator", "  |  ")
        contact_text = separator.join(str(c.get("value") or "") for c in contact_items if c.get("value"))
        if contact_text:
            p = doc.add_paragraph()
            p.alignment = _ALIGN_MAP.get(contact_style.get("align", "center"), WD_ALIGN_PARAGRAPH.CENTER)
            if contact_style.get("space_after_pt") is not None:
                p.paragraph_format.space_after = Pt(float(contact_style.get("space_after_pt", 10)))
            run = p.add_run(contact_text)
            _set_run_font(run, font_family, contact_style.get("font_size_pt", 10.5), False,
                          contact_style.get("color", "#333333"))

    for sec in model.get("sections") or []:
        if sec.get("title"):
            p = doc.add_paragraph()
            p.alignment = _ALIGN_MAP.get(sec_style.get("align", "left"), WD_ALIGN_PARAGRAPH.LEFT)
            if sec_style.get("space_before_pt") is not None:
                p.paragraph_format.space_before = Pt(float(sec_style.get("space_before_pt", 10)))
            if sec_style.get("space_after_pt") is not None:
                p.paragraph_format.space_after = Pt(float(sec_style.get("space_after_pt", 4)))
            p.paragraph_format.keep_with_next = True
            bb = sec_style.get("border_bottom")
            if isinstance(bb, dict):
                _add_border(p, "bottom", bb.get("size", 6), bb.get("color", "#333333"), 2)
            bl = sec_style.get("border_left")
            if isinstance(bl, dict):
                _add_border(p, "left", bl.get("size", 24), bl.get("color", "#2F6FEB"), 6)
            run = p.add_run(sec.get("title"))
            _set_run_font(run, font_family, sec_style.get("font_size_pt", 13),
                          sec_style.get("bold", True), sec_style.get("color", "#1A1A1A"))

        for block in sec.get("blocks") or []:
            if block.get("type") == "paragraph":
                p = doc.add_paragraph()
                if body_style.get("line_spacing") is not None:
                    p.paragraph_format.line_spacing = float(body_style.get("line_spacing", 1.4))
                if body_style.get("space_after_pt") is not None:
                    p.paragraph_format.space_after = Pt(float(body_style.get("space_after_pt", 3)))
                text = str(block.get("text") or "")
                parts = text.split("\n")
                run = p.add_run(parts[0])
                _set_run_font(run, font_family, body_style.get("font_size_pt", 10.5), False,
                              body_style.get("color", "#222222"))
                for part in parts[1:]:
                    run.add_break()
                    run = p.add_run(part)
                    _set_run_font(run, font_family, body_style.get("font_size_pt", 10.5), False,
                                  body_style.get("color", "#222222"))
            elif block.get("type") == "bullets":
                bullet_char = bullet_style.get("char", "•")
                indent_mm = float(bullet_style.get("indent_mm", 4))
                for item in block.get("items") or []:
                    p = doc.add_paragraph()
                    if body_style.get("line_spacing") is not None:
                        p.paragraph_format.line_spacing = float(body_style.get("line_spacing", 1.4))
                    if body_style.get("space_after_pt") is not None:
                        p.paragraph_format.space_after = Pt(float(body_style.get("space_after_pt", 3)))
                    p.paragraph_format.left_indent = Cm(indent_mm / 10)
                    p.paragraph_format.first_line_indent = Cm(-indent_mm / 10)
                    run = p.add_run(f"{bullet_char} {item}")
                    _set_run_font(run, font_family, body_style.get("font_size_pt", 10.5), False,
                                  body_style.get("color", "#222222"))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
