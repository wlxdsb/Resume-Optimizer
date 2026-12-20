# -*- coding: utf-8 -*-
"""
岗位模板服务：内置岗位（只读）+ 我的岗位 CRUD。
"""
import sqlite3

from core import db
from core.utils import BusinessError, NotFoundError, ValidationError, now_str


def _validate_job_fields(title, jd_text):
    title = (title or "").strip()
    if not (1 <= len(title) <= 100):
        raise ValidationError("请填写岗位名称", "title")
    jd_text = (jd_text or "").strip()
    if len(jd_text) > 5000:
        raise ValidationError("岗位描述不能超过 5000 字", "jd_text")
    return title, jd_text


def list_available_grouped(user_id):
    builtin = db.query_all(
        "SELECT id,title,category,jd_text FROM job_template WHERE owner_user_id IS NULL AND status=1 "
        "ORDER BY sort_order ASC, id ASC"
    )
    mine = db.query_all(
        "SELECT id,title,jd_text FROM job_template WHERE owner_user_id=? AND status=1 "
        "ORDER BY updated_at DESC, id DESC",
        (user_id,),
    )
    return {"builtin": builtin, "mine": mine}


def list_builtin_enabled():
    return db.query_all(
        "SELECT id,title,category,jd_text FROM job_template WHERE owner_user_id IS NULL AND status=1 "
        "ORDER BY sort_order ASC, id ASC"
    )


def list_my(user_id):
    return db.query_all(
        "SELECT * FROM job_template WHERE owner_user_id=? ORDER BY updated_at DESC, id DESC",
        (user_id,),
    )


def get_for_attribution(template_scope, template_id, user_id):
    try:
        tid = int(template_id)
    except (TypeError, ValueError):
        return None
    if tid <= 0:
        return None
    if template_scope == "builtin":
        return db.query_one(
            "SELECT * FROM job_template WHERE id=? AND owner_user_id IS NULL AND status=1", (tid,)
        )
    if template_scope == "mine":
        return db.query_one(
            "SELECT * FROM job_template WHERE id=? AND owner_user_id=?", (tid, user_id)
        )
    return None


def create_my_job(user_id, title, jd_text, ip=None):
    title, jd_text = _validate_job_fields(title, jd_text)
    now = now_str()
    try:
        with db.tx() as conn:
            exists = conn.execute(
                "SELECT 1 FROM job_template WHERE owner_user_id=? AND title=?", (user_id, title)
            ).fetchone()
            if exists:
                raise BusinessError("已存在同名岗位，请修改名称")
            cur = conn.execute(
                "INSERT INTO job_template(title,jd_text,owner_user_id,is_builtin,status,sort_order,"
                "created_at,updated_at) VALUES (?,?,?,0,1,0,?,?)",
                (title, jd_text, user_id, now, now),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError:
        raise BusinessError("已存在同名岗位，请修改名称")


def update_my_job(job_id, user_id, title, jd_text, ip=None):
    title, jd_text = _validate_job_fields(title, jd_text)
    row = db.query_one("SELECT * FROM job_template WHERE id=? AND owner_user_id=?", (job_id, user_id))
    if row is None:
        raise NotFoundError()
    try:
        with db.tx() as conn:
            other = conn.execute(
                "SELECT 1 FROM job_template WHERE owner_user_id=? AND title=? AND id<>?",
                (user_id, title, job_id),
            ).fetchone()
            if other:
                raise BusinessError("已存在同名岗位，请修改名称")
            conn.execute(
                "UPDATE job_template SET title=?, jd_text=?, updated_at=? WHERE id=? AND owner_user_id=?",
                (title, jd_text, now_str(), job_id, user_id),
            )
    except sqlite3.IntegrityError:
        raise BusinessError("已存在同名岗位，请修改名称")


def delete_my_job(job_id, user_id, ip=None):
    row = db.query_one("SELECT * FROM job_template WHERE id=? AND owner_user_id=?", (job_id, user_id))
    if row is None:
        raise NotFoundError()
    with db.tx() as conn:
        conn.execute("DELETE FROM job_template WHERE id=? AND owner_user_id=?", (job_id, user_id))


def get_my_job(job_id, user_id):
    row = db.query_one("SELECT * FROM job_template WHERE id=? AND owner_user_id=?", (job_id, user_id))
    if row is None:
        raise NotFoundError()
    return row
