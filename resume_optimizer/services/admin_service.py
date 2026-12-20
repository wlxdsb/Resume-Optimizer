# -*- coding: utf-8 -*-
"""
管理后台服务：看板统计、用户管理、内容检索与查看/删除、岗位模板、简历模板、
模型配置、提示词版本、操作日志查询。
"""
import json
import logging
import secrets
import string
import sqlite3
import time
from datetime import datetime, timedelta

from core import config_manager, db, llm_client, security
from core.seed import DEFAULT_PROMPT_CONTENT, DEFAULT_PROMPT_NAME
from core.utils import (BusinessError, NotFoundError, ValidationError, like_escape,
                        now_str, paginate)

logger = logging.getLogger(__name__)

ACTION_LABELS = {
    "register": "注册",
    "login": "登录",
    "login_failed": "登录失败",
    "logout": "登出",
    "profile_update": "修改资料",
    "password_change": "修改密码",
    "resume_create": "新建简历",
    "resume_rename": "重命名简历",
    "resume_delete": "删除简历",
    "version_edit": "手动编辑",
    "version_adopt": "采纳改写",
    "version_restore": "恢复版本",
    "analysis_create": "发起分析",
    "analysis_retry": "重试分析",
    "analysis_delete": "删除分析",
    "export_word": "导出 Word",
    "admin_access_denied": "越权访问后台",
    "admin_user_enable": "启用用户",
    "admin_user_disable": "禁用用户",
    "admin_user_reset_password": "重置密码",
    "admin_view_resume": "查看简历原文",
    "admin_view_analysis": "查看分析结果",
    "admin_resume_delete": "后台删除简历",
    "admin_analysis_delete": "后台删除分析",
    "admin_job_template_save": "维护岗位模板",
    "admin_job_template_delete": "删除岗位模板",
    "admin_resume_template_update": "维护简历模板",
    "admin_model_update": "保存模型配置",
    "admin_model_test": "测试模型连接",
    "admin_prompt_save": "保存提示词",
    "admin_prompt_restore_default": "恢复默认提示词",
}


def _admin_brief(admin):
    return {"id": admin["id"], "username": admin["username"], "role": admin["role"]}


def _valid_date(s):
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except (ValueError, TypeError):
        return False


def _normalize_dates(date_from, date_to):
    date_from = (date_from or "").strip()
    date_to = (date_to or "").strip()
    if not _valid_date(date_from):
        date_from = ""
    if not _valid_date(date_to):
        date_to = ""
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


# ── 看板 ──────────────────────────────────────────────────────────────────
def dashboard_stats():
    today = datetime.now().strftime("%Y-%m-%d")
    start_7d = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")

    users_total = db.query_one("SELECT COUNT(*) AS c FROM user")["c"]
    users_today = db.query_one(
        "SELECT COUNT(*) AS c FROM user WHERE substr(created_at,1,10)=?", (today,)
    )["c"]
    users_7d = db.query_one(
        "SELECT COUNT(*) AS c FROM user WHERE substr(created_at,1,10)>=?", (start_7d,)
    )["c"]
    resumes_total = db.query_one("SELECT COUNT(*) AS c FROM resume WHERE is_deleted=0")["c"]

    arow = db.query_one(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success_cnt, "
        "SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed_cnt, "
        "AVG(CASE WHEN status='success' THEN score END) AS avg_score "
        "FROM analysis WHERE is_deleted=0"
    )
    analyses_total = arow["total"] or 0
    analyses_success = arow["success_cnt"] or 0
    analyses_failed = arow["failed_cnt"] or 0
    avg_score = round(arow["avg_score"], 1) if arow["avg_score"] is not None else None

    daily_rows = db.query_all(
        "SELECT substr(created_at,1,10) AS d, COUNT(*) AS c FROM analysis "
        "WHERE is_deleted=0 AND substr(created_at,1,10)>=? GROUP BY d", (start_7d,)
    )
    daily_map = {r["d"]: r["c"] for r in daily_rows}
    daily_7d = []
    for i in range(6, -1, -1):
        d = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        daily_7d.append({"date": d, "count": daily_map.get(d, 0)})

    top_rows = db.query_all(
        "SELECT target_job, COUNT(*) AS c FROM analysis WHERE is_deleted=0 AND target_job<>'' "
        "GROUP BY target_job ORDER BY c DESC, target_job ASC LIMIT 5"
    )
    top_jobs = [{"job": r["target_job"], "count": r["c"]} for r in top_rows]

    return {
        "users_total": users_total,
        "users_today": users_today,
        "users_7d": users_7d,
        "resumes_total": resumes_total,
        "analyses_total": analyses_total,
        "analyses_success": analyses_success,
        "analyses_failed": analyses_failed,
        "avg_score": avg_score,
        "daily_7d": daily_7d,
        "top_jobs": top_jobs,
    }


# ── 用户管理 ───────────────────────────────────────────────────────────────
def list_users(q="", status="", page=1):
    q = (q or "").strip()[:50]
    status = status if status in ("0", "1") else ""
    where = ["(?='' OR u.username LIKE ? ESCAPE '\\' OR u.email LIKE ? ESCAPE '\\')",
             "(?='' OR u.status=?)"]
    like = like_escape(q)
    params = [q, like, like, status, status]
    total = db.query_one(f"SELECT COUNT(*) AS c FROM user u WHERE {' AND '.join(where)}",
                         tuple(params))["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        "SELECT u.id,u.username,u.nickname,u.email,u.role,u.status,u.created_at,u.last_login_at, "
        "(SELECT COUNT(*) FROM resume r WHERE r.user_id=u.id AND r.is_deleted=0) AS resume_count, "
        "(SELECT COUNT(*) FROM analysis a WHERE a.user_id=u.id AND a.is_deleted=0) AS analysis_count "
        f"FROM user u WHERE {' AND '.join(where)} ORDER BY u.id ASC LIMIT ? OFFSET ?",
        tuple(params) + (page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def get_user_detail(user_id):
    user = db.query_one(
        "SELECT id,username,email,nickname,role,status,job_intention,created_at,last_login_at "
        "FROM user WHERE id=?", (user_id,)
    )
    if user is None:
        raise NotFoundError()
    resumes = db.query_all(
        "SELECT r.id, r.title, r.source_type, r.is_deleted, r.created_at, r.updated_at, "
        "v.version_no AS current_version_no FROM resume r "
        "LEFT JOIN resume_version v ON v.id=r.current_version_id "
        "WHERE r.user_id=? ORDER BY r.id DESC LIMIT 10", (user_id,)
    )
    analyses = db.query_all(
        "SELECT a.id, a.target_job, a.status, a.score, a.created_at, r.title AS resume_title "
        "FROM analysis a JOIN resume r ON r.id=a.resume_id WHERE a.user_id=? ORDER BY a.id DESC LIMIT 10",
        (user_id,),
    )
    return {"user": user, "resumes": resumes, "analyses": analyses}


def toggle_user(admin, target_id, ip=None):
    if admin["id"] == target_id:
        raise BusinessError("不能禁用当前登录的管理员账号")
    target = db.query_one("SELECT * FROM user WHERE id=?", (target_id,))
    if target is None:
        raise NotFoundError()
    if target["role"] == "admin":
        raise BusinessError("不能禁用管理员账号")
    new_status = 1 - int(target["status"])
    with db.tx() as conn:
        conn.execute("UPDATE user SET status=? WHERE id=?", (new_status, target_id))
        action = "admin_user_enable" if new_status == 1 else "admin_user_disable"
        label = "启用" if new_status == 1 else "禁用"
        security.log_operation(conn, _admin_brief(admin), action, "user", target_id,
                               f"用户 {target['username']}（{label}）", ip)
    return {"id": target_id, "username": target["username"], "status": new_status}


def _generate_temp_password(length=12):
    upper = string.ascii_uppercase
    lower = string.ascii_lowercase
    digits = string.digits
    pool = upper + lower + digits
    chars = [secrets.choice(upper) for _ in range(2)]
    chars += [secrets.choice(lower) for _ in range(2)]
    chars += [secrets.choice(digits) for _ in range(2)]
    chars += [secrets.choice(pool) for _ in range(length - 6)]
    # Fisher-Yates 洗牌
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def get_username(user_id):
    row = db.query_one("SELECT username FROM user WHERE id=?", (user_id,))
    if row is None:
        raise NotFoundError()
    return row["username"]


def reset_password(admin, target_id, ip=None):
    if admin["id"] == target_id:
        raise BusinessError("请通过个人中心修改本人密码")
    target = db.query_one("SELECT * FROM user WHERE id=?", (target_id,))
    if target is None:
        raise NotFoundError()
    if target["role"] == "admin":
        raise BusinessError("不能重置管理员账号的密码")
    temp_pwd = _generate_temp_password()
    pw_hash = security.hash_password(temp_pwd)
    with db.tx() as conn:
        conn.execute("UPDATE user SET password_hash=? WHERE id=?", (pw_hash, target_id))
        security.log_operation(conn, _admin_brief(admin), "admin_user_reset_password", "user",
                               target_id, "已重置密码", ip)
    return temp_pwd


# ── 内容管理 ───────────────────────────────────────────────────────────────
def search_resumes(q_user="", q_title="", date_from="", date_to="", page=1):
    q_user = (q_user or "").strip()[:50]
    q_title = (q_title or "").strip()[:50]
    date_from, date_to = _normalize_dates(date_from, date_to)
    where = ["r.is_deleted=0",
             "(?='' OR u.username LIKE ? ESCAPE '\\')",
             "(?='' OR r.title LIKE ? ESCAPE '\\')",
             "(?='' OR substr(r.created_at,1,10) >= ?)",
             "(?='' OR substr(r.created_at,1,10) <= ?)"]
    like_user = like_escape(q_user)
    like_title = like_escape(q_title)
    params = [q_user, like_user, q_title, like_title, date_from, date_from, date_to, date_to]
    total = db.query_one(
        f"SELECT COUNT(*) AS c FROM resume r JOIN user u ON u.id=r.user_id WHERE {' AND '.join(where)}",
        tuple(params),
    )["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        "SELECT r.*, u.username, "
        "(SELECT version_no FROM resume_version v WHERE v.id=r.current_version_id) AS current_version_no "
        f"FROM resume r JOIN user u ON u.id=r.user_id WHERE {' AND '.join(where)} "
        "ORDER BY r.created_at DESC, r.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def search_analyses(q_user="", q_job="", date_from="", date_to="", page=1):
    q_user = (q_user or "").strip()[:50]
    q_job = (q_job or "").strip()[:50]
    date_from, date_to = _normalize_dates(date_from, date_to)
    where = ["a.is_deleted=0", "r.is_deleted=0",
             "(?='' OR u.username LIKE ? ESCAPE '\\')",
             "(?='' OR a.target_job LIKE ? ESCAPE '\\')",
             "(?='' OR substr(a.created_at,1,10) >= ?)",
             "(?='' OR substr(a.created_at,1,10) <= ?)"]
    like_user = like_escape(q_user)
    like_job = like_escape(q_job)
    params = [q_user, like_user, q_job, like_job, date_from, date_from, date_to, date_to]
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM analysis a JOIN resume r ON r.id=a.resume_id "
        f"JOIN user u ON u.id=a.user_id WHERE {' AND '.join(where)}",
        tuple(params),
    )["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        "SELECT a.*, u.username, r.title AS resume_title, v.version_no AS version_no "
        "FROM analysis a JOIN resume r ON r.id=a.resume_id JOIN user u ON u.id=a.user_id "
        "JOIN resume_version v ON v.id=a.version_id "
        f"WHERE {' AND '.join(where)} ORDER BY a.created_at DESC, a.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def admin_view_resume(resume_id, admin, ip=None):
    resume = db.query_one(
        "SELECT r.*, u.username, u.id AS owner_id FROM resume r JOIN user u ON u.id=r.user_id "
        "WHERE r.id=? AND r.is_deleted=0", (resume_id,)
    )
    if resume is None:
        raise NotFoundError()
    version = db.query_one("SELECT * FROM resume_version WHERE id=?",
                           (resume["current_version_id"],))
    versions = db.query_all(
        "SELECT id, version_no, source, change_note, created_at, length(content) AS char_count "
        "FROM resume_version WHERE resume_id=? ORDER BY version_no DESC", (resume_id,)
    )
    with db.tx() as conn:
        security.log_operation(conn, _admin_brief(admin), "admin_view_resume", "resume", resume_id,
                               f"《{resume['title']}》所属用户 {resume['username']}", ip)
    return {"resume": resume, "version": version, "versions": versions}


def admin_view_analysis(analysis_id, admin, ip=None):
    row = db.query_one(
        "SELECT a.*, u.username, r.title AS resume_title, v.version_no AS version_no, "
        "v.content AS version_content FROM analysis a JOIN resume r ON r.id=a.resume_id "
        "JOIN user u ON u.id=a.user_id JOIN resume_version v ON v.id=a.version_id "
        "WHERE a.id=? AND a.is_deleted=0 AND r.is_deleted=0", (analysis_id,)
    )
    if row is None:
        raise NotFoundError()
    data = None
    if row["result_json"]:
        try:
            parsed = json.loads(row["result_json"])
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = None
    with db.tx() as conn:
        security.log_operation(conn, _admin_brief(admin), "admin_view_analysis", "analysis",
                               analysis_id, f"分析#{analysis_id}《{row['resume_title']}》所属用户 {row['username']}", ip)
    return {"analysis": row, "data": data}


def admin_delete_resume(resume_id, admin, ip=None):
    resume = db.query_one("SELECT * FROM resume WHERE id=? AND is_deleted=0", (resume_id,))
    if resume is None:
        raise NotFoundError()
    with db.tx() as conn:
        conn.execute("UPDATE resume SET is_deleted=1, updated_at=? WHERE id=? AND is_deleted=0",
                     (now_str(), resume_id))
        security.log_operation(conn, _admin_brief(admin), "admin_resume_delete", "resume",
                               resume_id, f"《{resume['title']}》", ip)


def admin_delete_analysis(analysis_id, admin, ip=None):
    row = db.query_one("SELECT * FROM analysis WHERE id=? AND is_deleted=0", (analysis_id,))
    if row is None:
        raise NotFoundError()
    with db.tx() as conn:
        conn.execute("UPDATE analysis SET is_deleted=1 WHERE id=? AND is_deleted=0", (analysis_id,))
        security.log_operation(conn, _admin_brief(admin), "admin_analysis_delete", "analysis",
                               analysis_id, f"分析#{analysis_id} {row['target_job']}", ip)


# ── 岗位模板 ───────────────────────────────────────────────────────────────
def list_job_templates(q="", page=1):
    q = (q or "").strip()[:50]
    like = like_escape(q)
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM job_template j WHERE (?='' OR j.title LIKE ? ESCAPE '\\')",
        (q, like),
    )["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        "SELECT j.*, u.username AS owner_username, "
        "(SELECT COUNT(*) FROM analysis a WHERE a.job_template_id=j.id) AS ref_count "
        "FROM job_template j LEFT JOIN user u ON u.id=j.owner_user_id "
        "WHERE (?='' OR j.title LIKE ? ESCAPE '\\') "
        "ORDER BY CASE WHEN j.owner_user_id IS NULL THEN 0 ELSE 1 END, j.sort_order ASC, j.id ASC "
        "LIMIT ? OFFSET ?",
        (q, like, page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def save_job_template(admin, template_id=None, title="", category="", jd_text="",
                      status=1, sort_order=0, ip=None):
    title = (title or "").strip()
    if not (1 <= len(title) <= 100):
        raise ValidationError("请填写岗位名称（1~100 字）", "title")
    category = (category or "").strip()
    if len(category) > 20:
        raise ValidationError("岗位类别不能超过 20 字", "category")
    jd_text = (jd_text or "").strip()
    if len(jd_text) > 5000:
        raise ValidationError("岗位描述不能超过 5000 字", "jd_text")
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = -1
    if status not in (0, 1):
        raise ValidationError("状态不合法", "status")
    try:
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise ValidationError("排序需为整数", "sort_order")
    if not (-999 <= sort_order <= 999):
        raise ValidationError("排序需在 -999~999 之间", "sort_order")
    now = now_str()
    try:
        with db.tx() as conn:
            if template_id is None:
                exists = conn.execute(
                    "SELECT 1 FROM job_template WHERE owner_user_id IS NULL AND title=?", (title,)
                ).fetchone()
                if exists:
                    raise BusinessError("已存在同名内置岗位")
                cur = conn.execute(
                    "INSERT INTO job_template(title,category,jd_text,owner_user_id,is_builtin,status,"
                    "sort_order,created_at,updated_at) VALUES (?,?,?,NULL,0,?,?,?,?)",
                    (title, category or None, jd_text, status, sort_order, now, now),
                )
                tid = cur.lastrowid
                security.log_operation(conn, _admin_brief(admin), "admin_job_template_save",
                                       "job_template", tid, f"新增《{title}》", ip)
                return tid
            row = conn.execute(
                "SELECT * FROM job_template WHERE id=? AND owner_user_id IS NULL", (template_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError()
            dup = conn.execute(
                "SELECT 1 FROM job_template WHERE owner_user_id IS NULL AND title=? AND id<>?",
                (title, template_id),
            ).fetchone()
            if dup:
                raise BusinessError("已存在同名内置岗位")
            conn.execute(
                "UPDATE job_template SET title=?, category=?, jd_text=?, status=?, sort_order=?, "
                "updated_at=? WHERE id=? AND owner_user_id IS NULL",
                (title, category or None, jd_text, status, sort_order, now, template_id),
            )
            security.log_operation(conn, _admin_brief(admin), "admin_job_template_save",
                                   "job_template", template_id, f"修改《{title}》", ip)
            return template_id
    except sqlite3.IntegrityError:
        raise BusinessError("已存在同名内置岗位")


def delete_job_template(admin, template_id, ip=None):
    row = db.query_one("SELECT * FROM job_template WHERE id=? AND owner_user_id IS NULL", (template_id,))
    if row is None:
        raise NotFoundError()
    if row["is_builtin"]:
        raise BusinessError("内置岗位模板不可删除，可将其停用")
    refs = db.query_one("SELECT COUNT(*) AS c FROM analysis WHERE job_template_id=?",
                        (template_id,))["c"]
    with db.tx() as conn:
        if refs > 0:
            conn.execute("UPDATE job_template SET status=0, updated_at=? WHERE id=?",
                         (now_str(), template_id))
            security.log_operation(conn, _admin_brief(admin), "admin_job_template_delete",
                                   "job_template", template_id, f"降级停用《{row['title']}》", ip)
            return {"deleted": False, "disabled": True}
        conn.execute("DELETE FROM job_template WHERE id=?", (template_id,))
        security.log_operation(conn, _admin_brief(admin), "admin_job_template_delete",
                               "job_template", template_id, f"删除《{row['title']}》", ip)
        return {"deleted": True}


# ── 简历模板 ───────────────────────────────────────────────────────────────
def list_resume_templates():
    return db.query_all("SELECT * FROM resume_template ORDER BY sort_order ASC, id ASC")


_STYLE_REQUIRED = ("key", "page", "font_family", "title", "contact", "section_title", "body", "bullet")


def update_resume_template(admin, template_id, name=None, description=None, status=None,
                           sort_order=None, style_config_json=None, ip=None):
    row = db.query_one("SELECT * FROM resume_template WHERE id=?", (template_id,))
    if row is None:
        raise NotFoundError()
    new_name = row["name"]
    if name is not None:
        name_clean = str(name).strip()
        if not row["is_builtin"]:
            if not (1 <= len(name_clean) <= 30):
                raise ValidationError("模板名称需为 1~30 字", "name")
            dup = db.query_one("SELECT 1 FROM resume_template WHERE name=? AND id<>?",
                               (name_clean, template_id))
            if dup:
                raise ValidationError("已存在同名简历模板", "name")
            new_name = name_clean
    new_desc = row["description"]
    if description is not None:
        desc_clean = str(description).strip()
        if len(desc_clean) > 200:
            raise ValidationError("模板描述不能超过 200 字", "description")
        new_desc = desc_clean or None
    new_status = row["status"]
    if status is not None:
        try:
            new_status = int(status)
        except (TypeError, ValueError):
            new_status = -1
        if new_status not in (0, 1):
            raise ValidationError("状态不合法", "status")
    new_sort = row["sort_order"]
    if sort_order is not None:
        try:
            new_sort = int(sort_order)
        except (TypeError, ValueError):
            raise ValidationError("排序需为整数", "sort_order")
        if not (-999 <= new_sort <= 999):
            raise ValidationError("排序需在 -999~999 之间", "sort_order")
    new_style = row["style_config_json"]
    if style_config_json is not None:
        raw = str(style_config_json)
        try:
            parsed = json.loads(raw)
        except Exception:
            raise ValidationError("样式配置 JSON 不合法：无法解析为 JSON", "style_config_json")
        if not isinstance(parsed, dict):
            raise ValidationError("样式配置 JSON 不合法：顶层必须为对象", "style_config_json")
        for key in _STYLE_REQUIRED:
            if key not in parsed:
                raise ValidationError(f"样式配置 JSON 不合法：缺少字段 {key}", "style_config_json")
        new_style = json.dumps(parsed, ensure_ascii=False)
    with db.tx() as conn:
        conn.execute(
            "UPDATE resume_template SET name=?, description=?, status=?, sort_order=?, "
            "style_config_json=?, updated_at=? WHERE id=?",
            (new_name, new_desc, new_status, new_sort, new_style, now_str(), template_id),
        )
        security.log_operation(conn, _admin_brief(admin), "admin_resume_template_update",
                               "resume_template", template_id, f"更新模板《{new_name}》", ip)


# ── 模型配置 ───────────────────────────────────────────────────────────────
_MODEL_FIELDS = [
    ("base_url", "llm.base_url"),
    ("api_key", "llm.api_key"),
    ("model", "llm.model"),
    ("temperature", "llm.temperature"),
    ("timeout", "llm.timeout"),
    ("task_timeout", "llm.task_timeout"),
    ("max_resume_chars", "llm.max_resume_chars"),
    ("max_workers", "task.max_workers"),
    ("max_retry", "task.max_retry"),
    ("max_upload_mb", "limit.max_upload_mb"),
    ("max_concurrent_per_user", "limit.max_concurrent_per_user"),
]


def get_effective_config():
    return config_manager.get_all()


def save_model_config(admin, form, ip=None):
    errors = {}
    changes = {}
    for field_name, key in _MODEL_FIELDS:
        if field_name not in form:
            continue
        raw = form.get(field_name)
        if field_name == "api_key" and (raw is None or str(raw).strip() == ""):
            continue
        try:
            value = config_manager._coerce(key, raw)
        except ValueError as exc:
            errors[field_name] = str(exc)
            continue
        current = config_manager.get(key)
        if field_name == "api_key":
            same = str(value) == str(current)
        else:
            same = value == current
        if not same:
            changes[key] = (value, field_name)

    if errors:
        first_field = next(iter(errors))
        err = ValidationError(errors[first_field], first_field)
        err.errors = errors
        raise err
    if not changes:
        return []

    now = now_str()
    changed_keys = list(changes.keys())
    with db.tx(immediate=True) as conn:
        for key, (value, _field) in changes.items():
            is_secret = 1 if key == "llm.api_key" else 0
            stored = security.encrypt_secret(value) if is_secret else str(value)
            conn.execute(
                "INSERT INTO system_config(config_key,config_value,is_secret,updated_by,updated_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(config_key) DO UPDATE SET "
                "config_value=excluded.config_value, is_secret=excluded.is_secret, "
                "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                (key, stored, is_secret, admin["id"], now),
            )
        security.log_operation(conn, _admin_brief(admin), "admin_model_update", "model_config",
                               None, "修改项: " + ", ".join(changed_keys), ip)
    config_manager.invalidate()
    if "llm.api_key" in changes:
        security.set_known_secret(config_manager.get("llm.api_key"))
    return changed_keys


_TEST_ERROR_MESSAGES = {
    llm_client.CATEGORY_AUTH: "鉴权失败：API Key 无效、已过期或无权限，请检查 API Key 与接口地址",
    llm_client.CATEGORY_RATE_LIMIT: "请求被限流：服务返回 429，请稍后重试",
    llm_client.CATEGORY_BAD_REQUEST: "请求被拒绝：请检查接口地址 base_url、模型名称 model 及参数",
    llm_client.CATEGORY_NETWORK: "网络连接失败：无法连接到接口地址，请检查 base_url 与网络",
    llm_client.CATEGORY_TIMEOUT: "连接超时：模型服务未在规定时间内响应，请检查网络或稍后重试",
    llm_client.CATEGORY_UPSTREAM: "上游服务异常：模型服务返回 5xx，请稍后重试",
    llm_client.CATEGORY_BAD_RESPONSE: "响应格式异常：接口返回不符合 OpenAI 兼容格式，请检查 base_url",
}


def test_model_connection(admin, ip=None):
    """用当前生效配置发起一次最小请求测试模型连通性，结果与日志均不包含 API Key。"""
    snap = config_manager.get_llm_snapshot()
    started = time.perf_counter()
    ok = False
    category = "ok"
    model_name = snap["model"]
    if not str(snap.get("api_key") or "").strip():
        category = "not_configured"
        message = "未配置 API Key：请先填写并保存 API Key，再测试连接"
    else:
        try:
            resp = llm_client.chat(
                [{"role": "user", "content": "请仅回复 OK"}],
                base_url=snap["base_url"],
                api_key=snap["api_key"],
                model=snap["model"],
                temperature=0,
                timeout=snap["timeout"],
            )
            ok = True
            model_name = resp.model or snap["model"]
            message = f"连接成功：模型 {model_name} 响应正常（耗时 {int((time.perf_counter() - started) * 1000)} ms）"
        except llm_client.LLMError as exc:
            category = exc.category
            message = _TEST_ERROR_MESSAGES.get(exc.category, "连接失败：未知错误，请检查模型配置")
            logger.warning("模型连接测试失败 category=%s", exc.category)
        except Exception as exc:
            category = "unknown"
            message = "连接失败：发生未知错误，请检查模型配置"
            logger.warning("模型连接测试异常 type=%s", type(exc).__name__)
    latency_ms = int((time.perf_counter() - started) * 1000)
    result = {
        "ok": ok,
        "category": category,
        "message": message,
        "model": model_name,
        "latency_ms": latency_ms,
    }
    with db.tx() as conn:
        security.log_operation(conn, _admin_brief(admin), "admin_model_test", "model_config",
                               None, f"{'成功' if ok else '失败'}（{category}）：{message}", ip)
    return result


# ── 提示词 ─────────────────────────────────────────────────────────────────
def list_prompts():
    active = db.query_one(
        "SELECT p.*, u.username AS updater_username FROM prompt_template p "
        "LEFT JOIN user u ON u.id=p.updated_by WHERE p.name=? AND p.is_active=1",
        (DEFAULT_PROMPT_NAME,),
    )
    versions = db.query_all(
        "SELECT p.*, u.username AS updater_username FROM prompt_template p "
        "LEFT JOIN user u ON u.id=p.updated_by WHERE p.name=? ORDER BY p.version DESC",
        (DEFAULT_PROMPT_NAME,),
    )
    return {"active": active, "versions": versions}


def get_prompt(prompt_id):
    row = db.query_one(
        "SELECT p.*, u.username AS updater_username FROM prompt_template p "
        "LEFT JOIN user u ON u.id=p.updated_by WHERE p.id=?", (prompt_id,)
    )
    if row is None:
        raise NotFoundError()
    return row


def _save_prompt_impl(admin, content, ip, action, detail_prefix):
    content = (content or "").strip()
    if not (50 <= len(content) <= 8000):
        raise ValidationError("提示词长度需在 50~8000 字之间", "content")
    now = now_str()
    with db.tx(immediate=True) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_v FROM prompt_template WHERE name=?",
            (DEFAULT_PROMPT_NAME,),
        ).fetchone()
        new_version = row["next_v"]
        old = conn.execute(
            "SELECT version FROM prompt_template WHERE name=? AND is_active=1",
            (DEFAULT_PROMPT_NAME,),
        ).fetchone()
        old_version = old["version"] if old else 0
        conn.execute(
            "UPDATE prompt_template SET is_active=0, updated_at=? WHERE name=? AND is_active=1",
            (now, DEFAULT_PROMPT_NAME),
        )
        cur = conn.execute(
            "INSERT INTO prompt_template(name,content,version,is_active,updated_by,created_at,updated_at) "
            "VALUES (?,?,?,1,?,?,?)",
            (DEFAULT_PROMPT_NAME, content, new_version, admin["id"], now, now),
        )
        new_id = cur.lastrowid
        detail = f"{detail_prefix} v{old_version} → v{new_version}" if detail_prefix else f"v{old_version} → v{new_version}"
        security.log_operation(conn, _admin_brief(admin), action, "prompt", new_id, detail, ip)
    return {"version": new_version, "id": new_id}


def save_prompt_version(admin, content, ip=None):
    return _save_prompt_impl(admin, content, ip, "admin_prompt_save", "")


def restore_default_prompt(admin, ip=None):
    return _save_prompt_impl(admin, DEFAULT_PROMPT_CONTENT, ip, "admin_prompt_restore_default", "恢复默认")


def activate_prompt(prompt_id, admin, ip=None):
    row = get_prompt(prompt_id)
    return _save_prompt_impl(admin, row["content"], ip, "admin_prompt_save",
                             f"发布历史版本 v{row['version']}")


# ── 操作日志 ───────────────────────────────────────────────────────────────
def list_logs(username="", action="", date_from="", date_to="", page=1):
    username = (username or "").strip()[:50]
    action = (action or "").strip()[:50]
    date_from, date_to = _normalize_dates(date_from, date_to)
    where = ["(?='' OR username LIKE ? ESCAPE '\\')",
             "(?='' OR action = ?)",
             "(?='' OR substr(created_at,1,10) >= ?)",
             "(?='' OR substr(created_at,1,10) <= ?)"]
    like_user = like_escape(username)
    params = [username, like_user, action, action, date_from, date_from, date_to, date_to]
    total = db.query_one(f"SELECT COUNT(*) AS c FROM operation_log WHERE {' AND '.join(where)}",
                         tuple(params))["c"]
    page_info = paginate(page, total, 20)
    rows = db.query_all(
        f"SELECT * FROM operation_log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    action_rows = db.query_all("SELECT DISTINCT action FROM operation_log ORDER BY action ASC")
    page_info["actions"] = [r["action"] for r in action_rows]
    return rows, page_info
