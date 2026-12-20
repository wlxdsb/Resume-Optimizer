# -*- coding: utf-8 -*-
"""
日志初始化：logs/app.log（INFO+）、logs/error.log（ERROR+），轮转 5MB×5，
所有 Handler 挂脱敏过滤器，避免密码 / API Key 落日志。
"""
import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from core.security import strip_sensitive

_initialized = False

_RE_PASSWORD = re.compile(r"(?i)(password[\"':\s=]+)[^\s,}]+")
_RE_APIKEY = re.compile(r"(?i)(api_key[\"':\s=]+)[^\s,}]+")


class SensitiveFilter(logging.Filter):
    def filter(self, record):
        try:
            msg = strip_sensitive(record.getMessage())
            msg = _RE_PASSWORD.sub(r"\1****", msg)
            msg = _RE_APIKEY.sub(r"\1****", msg)
            record.msg = msg
            record.args = ()
        except Exception:
            pass
        return True


class SanitizingFormatter(logging.Formatter):
    """格式化后再次脱敏，覆盖异常堆栈中的敏感信息。"""

    def format(self, record):
        text = super().format(record)
        try:
            text = strip_sensitive(text)
            text = _RE_PASSWORD.sub(r"\1****", text)
            text = _RE_APIKEY.sub(r"\1****", text)
        except Exception:
            pass
        return text


def init_logging(log_dir):
    global _initialized
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)
    fmt = SanitizingFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s",
                              datefmt="%Y-%m-%d %H:%M:%S")
    sensitive_filter = SensitiveFilter()

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # 清理旧 handler（重复初始化 / 测试切换目录）
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    app_handler = RotatingFileHandler(str(log_path / "app.log"), maxBytes=5 * 1024 * 1024,
                                      backupCount=5, encoding="utf-8")
    app_handler.setLevel(logging.INFO)
    app_handler.setFormatter(fmt)
    app_handler.addFilter(sensitive_filter)
    root.addHandler(app_handler)

    error_handler = RotatingFileHandler(str(log_path / "error.log"), maxBytes=5 * 1024 * 1024,
                                        backupCount=5, encoding="utf-8")
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(fmt)
    error_handler.addFilter(sensitive_filter)
    root.addHandler(error_handler)

    stream = logging.StreamHandler(sys.stderr)
    stream.setLevel(logging.WARNING)
    stream.setFormatter(fmt)
    stream.addFilter(sensitive_filter)
    root.addHandler(stream)

    _initialized = True
