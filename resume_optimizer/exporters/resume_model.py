# -*- coding: utf-8 -*-
"""
统一简历视图模型：结构化优先 → 实时解析 → 原文分块兜底。预览与 Word 共用。
"""
import json
import re

from core import structure_parser

_BULLET_RE = re.compile(r"^\s*(?:[-*•·▪●○◆▸]\s*|\d{1,2}[.、)）](?!\d)\s*|[（(]\d+[)）]\s*)")
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d[\s-]?\d{4}[\s-]?\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_INTENT_RE = re.compile(r"(?:求职意向|意向岗位)[:：]\s*(.+)")


def _strip_bullet(line):
    return _BULLET_RE.sub("", line, count=1).strip()


def _lines_to_blocks(lines):
    blocks = []
    bullet_items = []
    para_lines = []

    def flush_para():
        if para_lines:
            blocks.append({"type": "paragraph", "text": "\n".join(para_lines)})
            para_lines.clear()

    def flush_bullets():
        if bullet_items:
            blocks.append({"type": "bullets", "items": list(bullet_items)})
            bullet_items.clear()

    for raw in lines:
        line = str(raw).rstrip()
        if not line.strip():
            continue
        if _BULLET_RE.match(line):
            flush_para()
            text = _strip_bullet(line)
            if text:
                bullet_items.append(text)
        else:
            flush_bullets()
            para_lines.append(line.strip())
    flush_bullets()
    flush_para()
    return blocks


def _convert_structured(data, resume_title):
    contact_raw = data.get("contact") or {}
    display_name = (contact_raw.get("name") or "").strip() or (resume_title or "") or "个人简历"
    contact = []
    for label, field in (("电话", "phone"), ("邮箱", "email"), ("求职意向", "job_intention")):
        val = (contact_raw.get(field) or "").strip()
        if val:
            contact.append({"label": label, "value": val})
    sections = []
    for sec in data.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        lines = sec.get("lines") or []
        blocks = _lines_to_blocks(lines)
        if not blocks:
            continue
        sections.append({
            "key": str(sec.get("key") or "other"),
            "title": str(sec.get("title") or ""),
            "blocks": blocks,
        })
    return {
        "display_name": display_name,
        "contact": contact,
        "sections": sections,
        "fallback": False,
    }


def _fallback_contact(content):
    contact = []
    m = _PHONE_RE.search(content)
    if m:
        contact.append({"label": "电话", "value": m.group(1).strip()})
    m = _EMAIL_RE.search(content)
    if m:
        contact.append({"label": "邮箱", "value": m.group(0).strip()})
    m = _INTENT_RE.search(content)
    if m:
        contact.append({"label": "求职意向", "value": m.group(1).strip()[:50]})
    return contact


def _is_pseudo_heading(line, next_line):
    s = line.strip()
    if not s or len(s) > 20:
        return False
    if _BULLET_RE.match(s):
        return False
    if s[-1] in "。，；,;.!?":
        return False
    if _PHONE_RE.search(s) or _EMAIL_RE.search(s):
        return False
    if next_line is None or not next_line.strip():
        return False
    return True


def _fallback_build(content, resume_title):
    lines = content.splitlines()
    non_empty_idx = [i for i, l in enumerate(lines) if l.strip()]

    def next_non_empty(i):
        for j in range(i + 1, len(lines)):
            if lines[j].strip():
                return lines[j]
        return None

    sections = []
    current = None
    first_section_implicit = False
    has_heading = False

    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if _is_pseudo_heading(line, next_non_empty(i)):
            has_heading = True
            current = {"key": "raw", "title": line.strip(), "lines": []}
            sections.append(current)
            continue
        if current is None:
            current = {"key": "raw", "title": "", "lines": []}
            sections.append(current)
            first_section_implicit = True
        current["lines"].append(line)

    model_sections = []
    for sec in sections:
        blocks = _lines_to_blocks(sec["lines"])
        if not blocks:
            continue
        model_sections.append({"key": sec["key"], "title": sec["title"], "blocks": blocks})

    if not model_sections:
        blocks = _lines_to_blocks(lines) or [{"type": "paragraph", "text": content}]
        model_sections = [{"key": "raw", "title": "", "blocks": blocks}]
    elif not has_heading:
        model_sections = [{"key": "raw", "title": "", "blocks": model_sections[0]["blocks"]}]

    return {
        "display_name": (resume_title or "").strip() or "个人简历",
        "contact": _fallback_contact(content),
        "sections": model_sections,
        "fallback": True,
    }


def build(version_row, resume_title=None):
    def _get(row, key, default=None):
        try:
            return row[key]
        except Exception:
            try:
                return row.get(key, default)
            except Exception:
                return default

    content = _get(version_row, "content") or ""
    structured_json = _get(version_row, "structured_json")

    data = None
    if structured_json:
        try:
            parsed = json.loads(structured_json)
            if isinstance(parsed, dict) and parsed.get("sections"):
                data = parsed
        except Exception:
            data = None
    if data is None:
        parsed = structure_parser.parse_structure(content)
        if parsed and parsed.get("sections"):
            data = parsed
    if data is not None:
        model = _convert_structured(data, resume_title)
        if model["sections"]:
            return model
    return _fallback_build(content, resume_title)
