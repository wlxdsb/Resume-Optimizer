# -*- coding: utf-8 -*-
"""
配置管理：DB(管理员覆盖) > 环境变量 > config.json > DB(种子默认) > 内置默认。
带进程内快照缓存，保存配置后调用 invalidate() 即时生效。
"""
import json
import logging
import os
import threading
import urllib.parse
from pathlib import Path

from core import db

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
_custom_config_file = None

DEFAULTS = {
    "llm.base_url": "https://api.deepseek.com",
    "llm.api_key": "",
    "llm.model": "deepseek-chat",
    "llm.temperature": 0.4,
    "llm.timeout": 120,
    "llm.task_timeout": 180,
    "llm.max_resume_chars": 8000,
    "task.max_workers": 3,
    "task.max_retry": 3,
    "limit.max_upload_mb": 5,
    "limit.max_concurrent_per_user": 3,
    "seed.demo_resume": False,
    "seed.admin_username": "admin",
    "seed.admin_password": "Admin@123456",
}

SECRET_KEYS = {"llm.api_key", "seed.admin_password"}

SOURCE_ADMIN = "后台设置"
SOURCE_ENV = "环境变量"
SOURCE_FILE = "config.json"
SOURCE_SEED = "种子默认"
SOURCE_DEFAULT = "内置默认"

_cache = None
_source_cache = None
_lock = threading.Lock()


def set_root(path):
    global ROOT, _custom_config_file
    ROOT = Path(path)
    _custom_config_file = None
    invalidate()


def set_config_file(path):
    global _custom_config_file
    _custom_config_file = Path(path)
    invalidate()


def config_file_path():
    if _custom_config_file is not None:
        return _custom_config_file
    env_path = os.environ.get("RESUME_OPT_CONFIG_FILE")
    if env_path:
        return Path(env_path)
    return ROOT / "config.json"


def env_name(key):
    return "RESUME_OPT_" + key.upper().replace(".", "_")


def invalidate():
    global _cache, _source_cache
    with _lock:
        _cache = None
        _source_cache = None


# ── 类型转换与校验 ─────────────────────────────────────────────────────────
def _coerce(key, raw):
    """按 §4.1 规则转换并校验，返回合法值或抛 ValueError。"""
    if key == "llm.base_url":
        v = str(raw).strip()
        if len(v) > 200 or not v.startswith(("http://", "https://")):
            raise ValueError("llm.base_url 需以 http(s):// 开头且不超过 200 字符")
        parsed = urllib.parse.urlparse(v)
        if not parsed.netloc:
            raise ValueError("llm.base_url 缺少主机名")
        return v
    if key == "llm.api_key":
        v = str(raw).strip()
        if v == "":
            return ""
        if not (8 <= len(v) <= 256) or any(ch.isspace() for ch in v):
            raise ValueError("llm.api_key 需为 8~256 位可见字符")
        if v.startswith("enc:v1:"):
            raise ValueError("llm.api_key 不能为密文格式")
        return v
    if key == "llm.model":
        v = str(raw).strip()
        if not (1 <= len(v) <= 64):
            raise ValueError("llm.model 需为 1~64 字符")
        return v
    if key in ("llm.temperature",):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            raise ValueError("llm.temperature 需为 0.0~1.0 的数字")
        if not (0.0 <= v <= 1.0):
            raise ValueError("temperature 需在 0~1 之间")
        return v
    if key in ("llm.timeout", "llm.task_timeout", "llm.max_resume_chars", "task.max_workers",
               "task.max_retry", "limit.max_upload_mb", "limit.max_concurrent_per_user"):
        ranges = {
            "llm.timeout": (10, 600),
            "llm.task_timeout": (30, 1800),
            "llm.max_resume_chars": (1000, 30000),
            "task.max_workers": (1, 10),
            "task.max_retry": (0, 10),
            "limit.max_upload_mb": (1, 50),
            "limit.max_concurrent_per_user": (1, 10),
        }
        name = key.split(".", 1)[1]
        try:
            if isinstance(raw, bool):
                raise ValueError
            v = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{name} 需为整数")
        lo, hi = ranges[key]
        if not (lo <= v <= hi):
            raise ValueError(f"{name} 需在 {lo}~{hi} 之间")
        return v
    if key == "seed.demo_resume":
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in ("true", "1"):
            return True
        if s in ("false", "0"):
            return False
        raise ValueError("seed.demo_resume 需为 true/false")
    if key == "seed.admin_username":
        v = str(raw).strip()
        if not (3 <= len(v) <= 20):
            raise ValueError("seed.admin_username 需为 3~20 字符")
        return v
    if key == "seed.admin_password":
        v = str(raw)
        if not (8 <= len(v) <= 32) or not any(c.isalpha() for c in v) or not any(c.isdigit() for c in v):
            raise ValueError("seed.admin_password 需为 8~32 位且包含字母和数字")
        return v
    return raw


def _read_config_file():
    path = config_file_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("配置文件解析失败，已忽略 %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    flat = {}
    # 嵌套形式
    for section in ("llm", "task", "limit", "seed"):
        sub = data.get(section)
        if isinstance(sub, dict):
            for k, v in sub.items():
                flat[f"{section}.{k}"] = v
    # 原型扁平键兼容（仅当前者缺失时使用）
    flat_alias = {
        "base_url": "llm.base_url",
        "api_key": "llm.api_key",
        "model": "llm.model",
    }
    for old, new in flat_alias.items():
        if new not in flat and old in data:
            flat[new] = data[old]
    return flat


def _read_db_rows():
    try:
        rows = db.query_all("SELECT config_key, config_value, is_secret, updated_by FROM system_config")
    except Exception:
        return {}
    return {r["config_key"]: r for r in rows}


def _decode_row(key, row):
    """返回 DB 行对应的明文值。"""
    from core import security

    raw = row["config_value"]
    if row["is_secret"]:
        if raw is None:
            return None
        if str(raw).startswith("enc:v1:"):
            return security.decrypt_secret(raw)
        if str(raw) != "":
            logger.warning("检测到疑似明文配置，请在后台重新保存 key=%s", key)
        return raw
    return raw


def _build_snapshot():
    db_rows = _read_db_rows()
    file_cfg = _read_config_file()
    values = {}
    sources = {}
    for key, default in DEFAULTS.items():
        candidates = []
        row = db_rows.get(key)
        if row is not None:
            decrypted = _decode_row(key, row)
            if row["updated_by"] is not None:
                candidates.append((decrypted, SOURCE_ADMIN))
        env_val = os.environ.get(env_name(key))
        if env_val is not None and str(env_val) != "":
            candidates.append((env_val, SOURCE_ENV))
        if key in file_cfg and file_cfg[key] is not None:
            candidates.append((file_cfg[key], SOURCE_FILE))
        if row is not None and row["updated_by"] is None:
            candidates.append((decrypted, SOURCE_SEED))
        candidates.append((default, SOURCE_DEFAULT))

        chosen = None
        chosen_source = SOURCE_DEFAULT
        for raw, source in candidates:
            try:
                chosen = _coerce(key, raw)
                chosen_source = source
                break
            except ValueError as exc:
                logger.warning("配置项 %s 来源「%s」非法，回退下一层：%s", key, source, exc)
        values[key] = chosen if chosen is not None else default
        sources[key] = chosen_source
    return values, sources


def _ensure_cache():
    global _cache, _source_cache
    if _cache is not None:
        return
    with _lock:
        if _cache is None:
            values, sources = _build_snapshot()
            _cache = values
            _source_cache = sources


def get(key):
    _ensure_cache()
    return _cache[key]


def get_all():
    _ensure_cache()
    from core import security

    result = {}
    for key in DEFAULTS:
        value = _cache[key]
        display = security.mask_secret(value) if key in SECRET_KEYS else value
        source = _source_cache[key]
        result[key] = {
            "value": display,
            "raw_value": "" if key in SECRET_KEYS else value,
            "source": source,
            "is_default": source in (SOURCE_DEFAULT, SOURCE_SEED),
            "is_secret": key in SECRET_KEYS,
        }
    return result


def get_llm_snapshot():
    _ensure_cache()
    return {
        "base_url": _cache["llm.base_url"],
        "api_key": _cache["llm.api_key"],
        "model": _cache["llm.model"],
        "temperature": _cache["llm.temperature"],
        "timeout": _cache["llm.timeout"],
        "task_timeout": _cache["llm.task_timeout"],
        "max_resume_chars": _cache["llm.max_resume_chars"],
    }
