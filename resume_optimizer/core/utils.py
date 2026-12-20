# -*- coding: utf-8 -*-
"""
通用工具：时间、分页、文本截断、文件名净化、响应头、异常类型。
本模块不依赖 Flask（client_ip 内部延迟导入，仅在路由层调用）。
"""
import math
import re
import urllib.parse
from datetime import datetime


# ── 异常类型 ──────────────────────────────────────────────────────────────
class BusinessError(Exception):
    """可向用户展示的业务错误。category 映射 flash 类别。"""

    def __init__(self, message, category="error"):
        super().__init__(message)
        self.message = message
        self.category = category if category in ("error", "warning", "info", "success") else "error"


class NotFoundError(BusinessError):
    """资源不存在或不属于当前用户，由全局 errorhandler 渲染 404。"""

    def __init__(self, message="记录不存在"):
        super().__init__(message, category="error")


class ValidationError(BusinessError):
    """表单校验失败，field 用于模板内联标记。"""

    def __init__(self, message, field=None):
        super().__init__(message, category="error")
        self.field = field


# ── 时间 ──────────────────────────────────────────────────────────────────
def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_time(s):
    if not s:
        return None
    try:
        return datetime.strptime(str(s), "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return None


def epoch(s):
    dt = parse_time(s)
    return dt.timestamp() if dt else None


# ── 文本与查询辅助 ─────────────────────────────────────────────────────────
def like_escape(q):
    """转义 LIKE 通配符并包裹 %...%；输入超过 100 字符截断。"""
    raw = (q or "").strip()[:100]
    escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def clamp(v, lo, hi):
    try:
        v = int(v)
    except (TypeError, ValueError):
        v = lo
    return max(lo, min(hi, v))


def truncate_text(text, max_chars):
    """纯截断（不加省略号），返回 (截断后文本, 是否发生截断)。"""
    text = text or ""
    if max_chars is None or max_chars < 0:
        return text, False
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def paginate(page, total, per_page=10):
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)
    total = max(0, int(total or 0))
    pages = max(1, math.ceil(total / per_page)) if per_page else 1
    page = min(page, pages)
    window = [p for p in range(page - 2, page + 3) if 1 <= p <= pages]
    return {
        "page": page,
        "pages": pages,
        "total": total,
        "per_page": per_page,
        "has_prev": page > 1,
        "has_next": page < pages,
        "prev_num": page - 1 if page > 1 else None,
        "next_num": page + 1 if page < pages else None,
        "window": window,
    }


_INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def sanitize_filename(name, fallback="简历", max_len=50):
    s = _INVALID_FILENAME_RE.sub("", str(name or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s[:max_len].strip(" .")
    return s or fallback


def export_filename(title, version_no, ext, date=None):
    safe_title = sanitize_filename(title, "简历", 50)
    date_str = date or datetime.now().strftime("%Y%m%d")
    ext = (ext or "").lstrip(".")
    return f"{safe_title}_v{version_no}_{date_str}.{ext}"


def content_disposition(filename):
    """同时输出 ASCII 回退文件名与 RFC 5987 的 UTF-8 文件名。"""
    filename = filename or "resume.docx"
    m = re.search(r"_v(\d+)_(\d{8})\.([A-Za-z0-9]+)$", filename)
    if m:
        fallback = f"resume_v{m.group(1)}_{m.group(2)}.{m.group(3)}"
    else:
        ext_m = re.search(r"\.([A-Za-z0-9]+)$", filename)
        ext = ext_m.group(1) if ext_m else "bin"
        fallback = f"resume.{ext}"
    quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quoted}"


def safe_next(next_url):
    """仅接受以单个 / 开头且不以 // 开头的站内路径。"""
    if not next_url:
        return None
    s = str(next_url)
    if not s.startswith("/") or s.startswith("//") or "\\" in s:
        return None
    return s


def client_ip():
    """仅在蓝图/路由中调用。"""
    from flask import request

    forwarded = request.headers.get("X-Forwarded-For", "")
    first = forwarded.split(",")[0].strip() if forwarded else ""
    return first or (request.remote_addr or "")
