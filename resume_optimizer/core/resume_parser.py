# -*- coding: utf-8 -*-
"""
简历解析：把 txt / docx / pdf 统一转为纯文本，支持内存字节解析（上传前校验）。
"""
import io
import re
from pathlib import Path

from core.utils import BusinessError


class ResumeParseError(BusinessError):
    pass


def parse_resume(filepath=None, ext=None, raw=None):
    """
    解析简历文件为纯文本。
    - filepath: 磁盘路径；ext 缺省按路径后缀推断
    - raw: 内存字节（优先于 filepath）
    """
    if ext is None and filepath:
        ext = Path(str(filepath)).suffix
    ext = (ext or "").lower()
    if ext not in (".txt", ".docx", ".pdf"):
        raise ResumeParseError(f"暂不支持的文件格式：{ext or '未知'}")

    if raw is None:
        if filepath is None:
            raise ResumeParseError("缺少简历文件")
        try:
            raw = Path(filepath).read_bytes()
        except OSError as exc:
            raise ResumeParseError("简历文件读取失败") from exc

    if ext == ".txt":
        text = _read_txt_bytes(raw)
    elif ext == ".docx":
        text = _read_docx_bytes(raw)
    else:
        text = _read_pdf_bytes(raw)

    text = _post_process(text)
    if len(text) < 20:
        raise ResumeParseError(
            "未识别到有效文本或内容过短（少于 20 字）：请上传可复制文本的 PDF/Word 或改用粘贴文本"
        )
    if len(text) > 20000:
        raise ResumeParseError("简历内容超过 20000 字，请精简后重试")
    return text


def _read_txt_bytes(raw: bytes) -> str:
    if b"\x00" in raw:
        raise ResumeParseError("文件内容与格式不符或已损坏")
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    raise ResumeParseError("文本文件编码无法识别，请另存为 UTF-8 后重试")


def _read_docx_bytes(raw: bytes) -> str:
    try:
        import docx
        from docx import Document
        from docx.opc.exceptions import PackageNotFoundError
    except ImportError as exc:
        raise ResumeParseError("Word 解析组件未安装") from exc
    try:
        doc = Document(io.BytesIO(raw))
    except Exception as exc:
        raise ResumeParseError("Word 文件损坏或格式异常") from exc

    lines = []
    for p in doc.paragraphs:
        t = p.text.strip()
        if t:
            lines.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _read_pdf_bytes(raw: bytes) -> str:
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise ResumeParseError("PDF 解析组件未安装") from exc
    try:
        pdf = fitz.open(stream=raw, filetype="pdf")
    except Exception as exc:
        raise ResumeParseError("PDF 文件损坏或加密，无法解析") from exc
    try:
        if getattr(pdf, "needs_pass", False):
            raise ResumeParseError("PDF 文件损坏或加密，无法解析")
        parts = []
        for page in pdf:
            parts.append(page.get_text())
        return "\n".join(parts)
    except ResumeParseError:
        raise
    except Exception as exc:
        raise ResumeParseError("PDF 文件损坏或加密，无法解析") from exc
    finally:
        try:
            pdf.close()
        except Exception:
            pass


def _post_process(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text
