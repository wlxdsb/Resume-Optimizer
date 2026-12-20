# -*- coding: utf-8 -*-
"""
简历管理服务：上传/粘贴创建、列表、版本列表、重命名、软删除。
"""
import difflib
import json
import logging
import os
import uuid
from pathlib import Path

from core import db, resume_parser, security, structure_parser
from core.result_validator import FIXED_DIMENSIONS
from core.utils import (BusinessError, NotFoundError, ValidationError, like_escape,
                        now_str, paginate)

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = ROOT / "uploads"


def set_upload_dir(path):
    global UPLOAD_DIR
    UPLOAD_DIR = Path(path)


def _validate_title(title, required=False):
    t = (title or "").strip() if title is not None else ""
    if required and not t:
        raise ValidationError("请填写简历标题", "title")
    if len(t) > 50:
        raise ValidationError("简历标题不能超过 50 字", "title")
    return t


def _default_title_from_filename(filename):
    stem = os.path.splitext(os.path.basename(filename or ""))[0].strip()
    stem = stem[:50].strip()
    return stem or "我的简历"


def _save_upload_file(ext, data):
    try:
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path = UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
        path.write_bytes(data)
        return path
    except Exception:
        logger.warning("上传文件落盘失败（不影响已入库文本）", exc_info=True)
        return None


def create_from_upload(user_id, filename, data, title=None, ip=None):
    original = os.path.basename(filename or "")
    ext = security.check_upload_ext(original)
    security.validate_file_size(data)
    security.check_upload_magic(ext, data)
    content = resume_parser.parse_resume(ext=ext, raw=data)

    title_clean = _validate_title(title)
    if not title_clean:
        title_clean = _default_title_from_filename(original)

    structured = structure_parser.parse_structure(content)
    now = now_str()
    original_short = original[:120]
    change_note = f"上传自 {original[:80]}" if original else None

    with db.tx(immediate=True) as conn:
        cur = conn.execute(
            "INSERT INTO resume(user_id,title,source_filename,source_type,created_at,updated_at) "
            "VALUES (?,?,?, 'upload', ?, ?)",
            (user_id, title_clean, original_short, now, now),
        )
        resume_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO resume_version(resume_id,version_no,content,structured_json,source,"
            "source_analysis_id,change_note,created_at) VALUES (?,1,?,?,?,NULL,?,?)",
            (resume_id, content,
             json.dumps(structured, ensure_ascii=False) if structured else None,
             "upload", change_note, now),
        )
        version_id = cur.lastrowid
        conn.execute("UPDATE resume SET current_version_id=?, updated_at=? WHERE id=?",
                     (version_id, now, resume_id))
        user = {"id": user_id, "username": None, "role": "user"}
        # 日志中的用户名由路由无法得知时保持简洁；从 user 表取用户名
        urow = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
        if urow:
            user = {"id": user_id, "username": urow["username"], "role": urow["role"]}
        security.log_operation(conn, user, "resume_create", "resume", resume_id,
                               f"上传创建，{ext.lstrip('.')}，{len(content)} 字", ip)

    _save_upload_file(ext, data)
    return resume_id


def create_from_paste(user_id, content, title=None, ip=None):
    content = (content or "").strip()
    if len(content) < 20:
        raise ValidationError("简历内容过短（至少 20 字）", "resume_text")
    if len(content) > 20000:
        raise ValidationError("简历内容过长（最多 20000 字）", "resume_text")
    title_clean = _validate_title(title) or "我的简历"
    structured = structure_parser.parse_structure(content)
    now = now_str()
    with db.tx(immediate=True) as conn:
        cur = conn.execute(
            "INSERT INTO resume(user_id,title,source_filename,source_type,created_at,updated_at) "
            "VALUES (?,?,NULL,'paste',?,?)",
            (user_id, title_clean, now, now),
        )
        resume_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO resume_version(resume_id,version_no,content,structured_json,source,"
            "source_analysis_id,change_note,created_at) VALUES (?,1,?,?,'paste',NULL,'粘贴文本创建',?)",
            (resume_id, content,
             json.dumps(structured, ensure_ascii=False) if structured else None, now),
        )
        version_id = cur.lastrowid
        conn.execute("UPDATE resume SET current_version_id=?, updated_at=? WHERE id=?",
                     (version_id, now, resume_id))
        urow = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
        user = {"id": user_id, "username": urow["username"] if urow else None,
                "role": urow["role"] if urow else "user"}
        security.log_operation(conn, user, "resume_create", "resume", resume_id,
                               f"粘贴创建，{len(content)} 字", ip)
    return resume_id


def get_owned(resume_id, user_id):
    row = db.query_one("SELECT * FROM resume WHERE id=? AND user_id=? AND is_deleted=0",
                       (resume_id, user_id))
    if row is None:
        raise NotFoundError()
    return row


def list_own(user_id, q="", sort="updated_desc", page=1):
    q = (q or "").strip()[:50]
    sort_map = {
        "updated_desc": "r.updated_at DESC, r.id DESC",
        "updated_asc": "r.updated_at ASC, r.id ASC",
        "score_desc": "best_score IS NULL, best_score DESC, r.updated_at DESC",
    }
    order_by = sort_map.get(sort, sort_map["updated_desc"])
    like = like_escape(q)
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM resume r WHERE r.user_id=? AND r.is_deleted=0 "
        "AND (?='' OR r.title LIKE ? ESCAPE '\\')",
        (user_id, q, like),
    )["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        f"SELECT r.id, r.title, r.source_type, r.created_at, r.updated_at, "
        f"v.version_no AS current_version_no, "
        f"(SELECT COUNT(*) FROM analysis a WHERE a.resume_id=r.id AND a.is_deleted=0) AS analysis_count, "
        f"(SELECT MAX(a.score) FROM analysis a WHERE a.resume_id=r.id AND a.status='success' "
        f" AND a.is_deleted=0) AS best_score "
        f"FROM resume r LEFT JOIN resume_version v ON v.id = r.current_version_id "
        f"WHERE r.user_id=? AND r.is_deleted=0 AND (?='' OR r.title LIKE ? ESCAPE '\\') "
        f"ORDER BY {order_by} LIMIT ? OFFSET ?",
        (user_id, q, like, page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def get_detail_view(resume_id, user_id):
    resume = get_owned(resume_id, user_id)
    versions = get_versions(resume_id, user_id)
    current_version = get_current_version(resume)
    analyses = list_analysis_brief(resume_id, user_id)
    return {
        "resume": resume,
        "versions": versions,
        "current_version": current_version,
        "analyses": analyses,
    }


def get_current_version(resume):
    return db.query_one("SELECT * FROM resume_version WHERE id=?",
                        (resume["current_version_id"],))


def get_versions(resume_id, user_id):
    get_owned(resume_id, user_id)
    return db.query_all(
        "SELECT id,resume_id,version_no,source,source_analysis_id,change_note,created_at,"
        "length(content) AS char_count FROM resume_version WHERE resume_id=? ORDER BY version_no DESC",
        (resume_id,),
    )


def get_version(resume_id, version_id, user_id):
    get_owned(resume_id, user_id)
    row = db.query_one("SELECT * FROM resume_version WHERE id=? AND resume_id=?",
                       (version_id, resume_id))
    if row is None:
        raise NotFoundError()
    return row


def rename(resume_id, user_id, title, ip=None):
    title_clean = _validate_title(title, required=True)
    get_owned(resume_id, user_id)
    old = db.query_one("SELECT title FROM resume WHERE id=?", (resume_id,))["title"]
    with db.tx() as conn:
        conn.execute("UPDATE resume SET title=?, updated_at=? WHERE id=? AND user_id=?",
                     (title_clean, now_str(), resume_id, user_id))
        urow = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
        user = {"id": user_id, "username": urow["username"] if urow else None,
                "role": urow["role"] if urow else "user"}
        security.log_operation(conn, user, "resume_rename", "resume", resume_id,
                               f"《{old}》→《{title_clean}》", ip)
    return title_clean


def soft_delete(resume_id, user_id, ip=None):
    row = get_owned(resume_id, user_id)
    with db.tx(immediate=True) as conn:
        cur = conn.execute(
            "UPDATE resume SET is_deleted=1, updated_at=? WHERE id=? AND user_id=? AND is_deleted=0",
            (now_str(), resume_id, user_id),
        )
        if cur.rowcount:
            urow = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
            user = {"id": user_id, "username": urow["username"] if urow else None,
                    "role": urow["role"] if urow else "user"}
            security.log_operation(conn, user, "resume_delete", "resume", resume_id,
                                   f"《{row['title']}》", ip)
    return {"id": resume_id, "title": row["title"]}


def list_analysis_brief(resume_id, user_id):
    return db.query_all(
        "SELECT id,status,score,target_job,created_at,finished_at FROM analysis "
        "WHERE resume_id=? AND user_id=? AND is_deleted=0 ORDER BY id DESC LIMIT 5",
        (resume_id, user_id),
    )


def get_previous_version(resume_id, current_version_id):
    cur = db.query_one("SELECT version_no FROM resume_version WHERE id=?", (current_version_id,))
    if cur is None:
        return None
    return db.query_one(
        "SELECT * FROM resume_version WHERE resume_id=? AND version_no < ? "
        "ORDER BY version_no DESC LIMIT 1",
        (resume_id, cur["version_no"]),
    )


def _latest_success_for_version(user_id, resume_id, version_id):
    row = db.query_one(
        "SELECT a.* FROM analysis a JOIN resume r ON r.id=a.resume_id AND r.is_deleted=0 "
        "WHERE a.resume_id=? AND a.version_id=? AND a.user_id=? AND a.status='success' "
        "AND a.is_deleted=0 ORDER BY a.finished_at DESC, a.id DESC LIMIT 1",
        (resume_id, version_id, user_id),
    )
    if row is None:
        return None
    dims = {name: None for name in FIXED_DIMENSIONS}
    score = row["score"]
    try:
        data = json.loads(row["result_json"]) if row["result_json"] else {}
        if isinstance(data, dict):
            for d in data.get("dimensions") or []:
                if isinstance(d, dict) and d.get("name") in dims:
                    dims[d["name"]] = d.get("score")
            if score is None:
                score = data.get("score")
    except Exception:
        pass
    return {
        "analysis_id": row["id"],
        "score": score,
        "dimensions": dims,
        "target_job": row["target_job"],
        "time": row["finished_at"] or row["created_at"],
    }


def _build_diff_items(lines_a, lines_b):
    sm = difflib.SequenceMatcher(None, lines_a, lines_b, autojunk=False)
    raw_rows = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            raw_rows.extend([("equal", la, lb) for la, lb in zip(lines_a[i1:i2], lines_b[j1:j2])])
        elif tag == "delete":
            raw_rows.extend([("delete", la, "") for la in lines_a[i1:i2]])
        elif tag == "insert":
            raw_rows.extend([("insert", "", lb) for lb in lines_b[j1:j2]])
        else:  # replace
            raw_rows.extend([("delete", la, "") for la in lines_a[i1:i2]])
            raw_rows.extend([("insert", "", lb) for lb in lines_b[j1:j2]])

    items = []
    i = 0
    n = len(raw_rows)
    while i < n:
        tag, la, lb = raw_rows[i]
        if tag == "equal":
            j = i
            while j < n and raw_rows[j][0] == "equal":
                j += 1
            run = raw_rows[i:j]
            if len(run) > 6:
                items.append({
                    "kind": "fold",
                    "head": run[:2],
                    "hidden": run[2:-2],
                    "tail": run[-2:],
                    "hidden_count": len(run) - 4,
                })
            else:
                for r in run:
                    items.append({"kind": "row", "tag": r[0], "left": r[1], "right": r[2]})
            i = j
        else:
            items.append({"kind": "row", "tag": tag, "left": la, "right": lb})
            i += 1
    return items


def build_compare_data(resume_id, user_id, a_raw="", b_raw=""):
    resume = get_owned(resume_id, user_id)
    versions = db.query_all(
        "SELECT id, version_no, source, created_at FROM resume_version WHERE resume_id=? "
        "ORDER BY version_no DESC", (resume_id,)
    )
    version_ids = {v["id"] for v in versions}
    a_id = None
    if a_raw:
        try:
            a_id = int(a_raw)
        except (TypeError, ValueError):
            a_id = None
        if a_id is not None and a_id not in version_ids:
            raise NotFoundError()
    b_explicit = None
    if b_raw:
        try:
            b_explicit = int(b_raw)
        except (TypeError, ValueError):
            b_explicit = None
        if b_explicit is not None and b_explicit not in version_ids:
            raise NotFoundError()
    if len(versions) < 2:
        return {"empty": True, "resume": resume, "versions": versions}

    if a_id is None:
        a_id = resume["current_version_id"]
    if a_id not in version_ids:
        raise NotFoundError()
    prev = db.query_one(
        "SELECT id FROM resume_version WHERE resume_id=? AND version_no < "
        "(SELECT version_no FROM resume_version WHERE id=?) ORDER BY version_no DESC LIMIT 1",
        (resume_id, a_id),
    )
    b_id = b_explicit if b_explicit is not None else (prev["id"] if prev else None)
    if b_id is None:
        # 当前已是最旧版本，默认与最新版本比较
        b_id = resume["current_version_id"]
    if b_id not in version_ids:
        raise NotFoundError()
    if a_id == b_id:
        default_b = prev["id"] if prev and prev["id"] != a_id else None
        if default_b is None:
            for v in versions:
                if v["id"] != a_id:
                    default_b = v["id"]
                    break
        return {
            "redirect": {"a": a_id, "b": default_b},
            "resume": resume,
            "versions": versions,
        }

    va = get_version(resume_id, a_id, user_id)
    vb = get_version(resume_id, b_id, user_id)
    ana_a = _latest_success_for_version(user_id, resume_id, a_id)
    ana_b = _latest_success_for_version(user_id, resume_id, b_id)

    dim_rows = []
    for name in FIXED_DIMENSIONS:
        sa = ana_a["dimensions"].get(name) if ana_a else None
        sb = ana_b["dimensions"].get(name) if ana_b else None
        delta = (sb - sa) if (sa is not None and sb is not None) else None
        dim_rows.append({"name": name, "a": sa, "b": sb, "delta": delta})

    score_delta = None
    if ana_a and ana_b and ana_a["score"] is not None and ana_b["score"] is not None:
        score_delta = ana_b["score"] - ana_a["score"]

    diff_items = _build_diff_items(va["content"].splitlines(), vb["content"].splitlines())
    chart_data = {
        "a": {"label": f"v{va['version_no']}",
              "score": ana_a["score"] if ana_a else None,
              "dimensions": [ana_a["dimensions"].get(n) if ana_a else None for n in FIXED_DIMENSIONS]},
        "b": {"label": f"v{vb['version_no']}",
              "score": ana_b["score"] if ana_b else None,
              "dimensions": [ana_b["dimensions"].get(n) if ana_b else None for n in FIXED_DIMENSIONS]},
    }
    return {
        "resume": resume,
        "versions": versions,
        "version_a": va,
        "version_b": vb,
        "ana_a": ana_a,
        "ana_b": ana_b,
        "dim_rows": dim_rows,
        "score_delta": score_delta,
        "diff_items": diff_items,
        "chart_data": chart_data,
        "dimensions": FIXED_DIMENSIONS,
        "empty": False,
    }


def build_trend_data(resume_id, user_id, job=""):
    resume = get_owned(resume_id, user_id)
    job_rows = db.query_all(
        "SELECT target_job, MAX(finished_at) AS last_at FROM analysis "
        "WHERE resume_id=? AND user_id=? AND status='success' AND is_deleted=0 "
        "GROUP BY target_job ORDER BY last_at DESC", (resume_id, user_id)
    )
    jobs = [r["target_job"] for r in job_rows]
    job = (job or "").strip()
    if job not in jobs:
        job = jobs[0] if jobs else ""
    points = []
    if job:
        rows = db.query_all(
            "SELECT a.id, a.version_id, v.version_no, a.score, a.result_json, a.finished_at "
            "FROM analysis a JOIN resume_version v ON v.id=a.version_id "
            "JOIN resume r ON r.id=a.resume_id AND r.is_deleted=0 "
            "WHERE a.resume_id=? AND a.user_id=? AND a.target_job=? AND a.status='success' "
            "AND a.is_deleted=0 ORDER BY a.finished_at ASC, a.id ASC",
            (resume_id, user_id, job),
        )
        for r in rows:
            dims = {name: None for name in FIXED_DIMENSIONS}
            try:
                data = json.loads(r["result_json"]) if r["result_json"] else {}
                for d in (data.get("dimensions") or []) if isinstance(data, dict) else []:
                    if isinstance(d, dict) and d.get("name") in dims:
                        dims[d["name"]] = d.get("score")
            except Exception:
                pass
            points.append({
                "analysis_id": r["id"],
                "version_no": r["version_no"],
                "time": r["finished_at"],
                "score": r["score"],
                "dimensions": dims,
            })
    data = {"job": job, "jobs": jobs, "points": points}
    return {
        "resume": resume,
        "data": data,
        "jobs": jobs,
        "job": job,
        "has_data": bool(points),
    }
