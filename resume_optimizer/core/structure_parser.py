# -*- coding: utf-8 -*-
"""
简历结构解析：从纯文本中抽取联系信息与区块（教育/经历/项目/技能/自我评价等）。
纯函数，任何异常都不阻断主流程（返回 None）。
"""
import logging
import re

logger = logging.getLogger(__name__)

# key → (标准标题, 标题关键词列表)，按最长关键词优先匹配
SECTION_RULES = [
    ("education", "教育背景", ["教育背景", "教育经历", "学习经历", "学历"]),
    ("experience", "工作/实习经历", ["工作及实习经历", "工作/实习经历", "实习经历", "工作经历", "工作经验", "实践经历"]),
    ("project", "项目经历", ["项目经历", "项目经验", "实践项目"]),
    ("skills", "专业技能", ["专业技能", "技能特长", "技术栈", "个人技能", "技能"]),
    ("self_eval", "自我评价", ["自我评价", "个人评价", "个人总结", "自我描述"]),
    ("other", "其他", ["获奖情况", "荣誉奖项", "校园经历", "证书", "其他"]),
    ("basic", "基本信息", ["基本信息", "个人信息", "个人资料", "联系方式"]),
]

# 关键词 → (key, 标准标题)，最长优先
_KEYWORD_MAP = []
for _key, _std, _words in SECTION_RULES:
    for _w in _words:
        _KEYWORD_MAP.append((_w, _key, _std))
_KEYWORD_MAP.sort(key=lambda x: len(x[0]), reverse=True)

_PREFIX_RE = re.compile(
    r"^(?:[#＃]+\s*|【\s*|\[|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\)|"
    r"[一二三四五六七八九十]+[、.．]|"
    r"\d+[、.．)）]\s*)\s*"
)
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d[\s-]?\d{4}[\s-]?\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_NAME_LABEL_RE = re.compile(r"姓名[:：]\s*(\S{2,10})")
_INTENT_RE = re.compile(r"(?:求职意向|意向岗位)[:：]\s*(.+)")


def _clean_heading(line: str) -> str:
    s = line.strip()
    s = _PREFIX_RE.sub("", s).strip()
    s = s.strip("【】[]#＃ ").strip()
    s = s.rstrip(":：").strip()
    return s


def _match_heading(line: str):
    stripped = line.strip()
    if not stripped or len(stripped) > 20:
        return None
    if stripped[-1] in "。，；,;":
        return None
    cleaned = _clean_heading(stripped)
    if not cleaned:
        return None
    for keyword, key, std_title in _KEYWORD_MAP:
        if cleaned == keyword:
            return key, cleared_title(stripped, keyword, std_title)
    return None


def cleared_title(original: str, keyword: str, std_title: str) -> str:
    cleaned = _clean_heading(original)
    return cleaned or std_title


def _extract_contact(content: str) -> dict:
    contact = {"name": "", "phone": "", "email": "", "job_intention": ""}
    m = _NAME_LABEL_RE.search(content)
    if m:
        contact["name"] = m.group(1).strip()[:20]
    else:
        first_line = ""
        for line in content.splitlines():
            if line.strip():
                first_line = line.strip()
                break
        if 2 <= len(first_line) <= 4 and re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", first_line):
            contact["name"] = first_line
        elif re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,29}", first_line):
            contact["name"] = first_line

    m = _PHONE_RE.search(content)
    if m:
        contact["phone"] = m.group(1).strip()
    m = _EMAIL_RE.search(content)
    if m:
        contact["email"] = m.group(0).strip()
    m = _INTENT_RE.search(content)
    if m:
        contact["job_intention"] = m.group(1).strip()[:50]
    return contact


def parse_structure(content: str):
    try:
        if not content or not str(content).strip():
            return None
        content = str(content)

        contact = _extract_contact(content)
        sections = []
        section_index = {}
        current_lines = None
        basic_buffer = []
        in_basic = True

        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            heading = _match_heading(line)
            if heading:
                key, title = heading
                if key == "basic":
                    in_basic = True
                    current_lines = basic_buffer
                else:
                    in_basic = False
                    if key in section_index:
                        current_lines = section_index[key]["lines"]
                    else:
                        sec = {"key": key, "title": title, "lines": []}
                        sections.append(sec)
                        section_index[key] = sec
                        current_lines = sec["lines"]
                continue
            if in_basic:
                basic_buffer.append(line)
            else:
                if current_lines is not None:
                    current_lines.append(line)

        # 仅保留有内容的 section
        sections = [s for s in sections if s["lines"]]
        if not sections and not any(contact.values()):
            return None
        return {"contact": contact, "sections": sections}
    except Exception:
        logger.warning("解析简历结构失败", exc_info=True)
        return None
