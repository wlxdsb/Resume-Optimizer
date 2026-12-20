# -*- coding: utf-8 -*-
"""
简历版本服务：手动编辑、版本恢复、采纳改写生成新版本。版本只追加不可变。
"""
import json
import logging

from core import db, security, structure_parser
from core.utils import BusinessError, NotFoundError, ValidationError, now_str

logger = logging.getLogger(__name__)


def _user_brief(conn, user_id):
    row = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
    return {"id": user_id, "username": row["username"] if row else None,
            "role": row["role"] if row else "user"}


def _create_version_in_tx(conn, resume_id, content, source, change_note=None,
                          source_analysis_id=None, structured=None,
                          *, skip_duplicate_check=False):
    now = now_str()
    row = conn.execute(
        "SELECT COALESCE(MAX(version_no), 0) + 1 AS next_no FROM resume_version WHERE resume_id=?",
        (resume_id,),
    ).fetchone()
    next_no = row["next_no"]
    cur = conn.execute(
        "INSERT INTO resume_version(resume_id,version_no,content,structured_json,source,"
        "source_analysis_id,change_note,created_at) VALUES (?,?,?,?,?,?,?,?)",
        (resume_id, next_no, content,
         json.dumps(structured, ensure_ascii=False) if structured else None,
         source, source_analysis_id, change_note, now),
    )
    version_id = cur.lastrowid
    conn.execute("UPDATE resume SET current_version_id=?, updated_at=? WHERE id=? AND is_deleted=0",
                 (version_id, now, resume_id))
    return {"version_id": version_id, "version_no": next_no}


def edit_to_new_version(resume_id, user_id, content, change_note=None, ip=None):
    content = (content or "").strip()
    if not (20 <= len(content) <= 20000):
        raise ValidationError("简历内容需在 20~20000 字之间", "content")
    note = (change_note or "").strip()
    if len(note) > 100:
        raise ValidationError("变更说明不能超过 100 字", "change_note")
    note = note or "手动编辑"
    structured = structure_parser.parse_structure(content)

    with db.tx(immediate=True) as conn:
        resume = conn.execute(
            "SELECT * FROM resume WHERE id=? AND user_id=? AND is_deleted=0", (resume_id, user_id)
        ).fetchone()
        if resume is None:
            raise NotFoundError()
        current = conn.execute("SELECT * FROM resume_version WHERE id=?",
                               (resume["current_version_id"],)).fetchone()
        if current is not None and current["content"] == content:
            return {"created": False, "reason": "unchanged"}
        result = _create_version_in_tx(conn, resume_id, content, "manual", note,
                                       structured=structured)
        security.log_operation(conn, _user_brief(conn, user_id), "version_edit", "resume", resume_id,
                               f"v{result['version_no']}，{len(content)} 字", ip)
        return {"created": True, "version_no": result["version_no"],
                "version_id": result["version_id"]}


def restore_version(resume_id, target_version_id, user_id, ip=None):
    with db.tx(immediate=True) as conn:
        resume = conn.execute(
            "SELECT * FROM resume WHERE id=? AND user_id=? AND is_deleted=0", (resume_id, user_id)
        ).fetchone()
        if resume is None:
            raise NotFoundError()
        target = conn.execute(
            "SELECT * FROM resume_version WHERE id=? AND resume_id=?", (target_version_id, resume_id)
        ).fetchone()
        if target is None:
            raise NotFoundError()
        if resume["current_version_id"] == target_version_id:
            raise BusinessError("当前已是该版本，无需恢复")
        structured = structure_parser.parse_structure(target["content"])
        note = f"恢复自 v{target['version_no']}"
        result = _create_version_in_tx(conn, resume_id, target["content"], "restore", note,
                                       structured=structured)
        security.log_operation(conn, _user_brief(conn, user_id), "version_restore", "resume", resume_id,
                               f"v{target['version_no']} → v{result['version_no']}", ip)
        return {"created": True, "version_no": result["version_no"],
                "version_id": result["version_id"]}


def apply_rewrites(analysis_id, user_id, indices, ip=None):
    if not indices:
        raise ValidationError("请至少选择一条改写示范", "rewrite_indices")
    cleaned = []
    for idx in indices:
        try:
            cleaned.append(int(idx))
        except (TypeError, ValueError):
            raise ValidationError("请至少选择一条改写示范", "rewrite_indices")
    cleaned = sorted(set(cleaned))

    with db.tx(immediate=True) as conn:
        a = conn.execute(
            "SELECT a.*, r.is_deleted AS resume_deleted FROM analysis a "
            "JOIN resume r ON r.id = a.resume_id "
            "WHERE a.id=? AND a.user_id=? AND a.is_deleted=0",
            (analysis_id, user_id),
        ).fetchone()
        if a is None:
            raise NotFoundError()
        if a["status"] != "success" or not a["result_json"]:
            raise BusinessError("该分析结果不可采纳")
        if a["resume_deleted"]:
            raise NotFoundError()
        try:
            result = json.loads(a["result_json"])
        except Exception:
            raise BusinessError("该分析结果不可采纳")
        rewrites = result.get("rewrites") if isinstance(result, dict) else None
        if not isinstance(rewrites, list):
            rewrites = []
        if not cleaned or any(i < 0 or i >= len(rewrites) for i in cleaned):
            raise ValidationError("请至少选择一条改写示范", "rewrite_indices")

        version = conn.execute("SELECT * FROM resume_version WHERE id=?", (a["version_id"],)).fetchone()
        if version is None:
            raise BusinessError("源版本不存在")
        base_content = version["content"]
        new_content = base_content
        applied = []
        skipped = []
        replaced_total = 0

        for idx in cleaned:
            rw = rewrites[idx] if isinstance(rewrites[idx], dict) else {}
            original = str(rw.get("original") or "").strip()
            rewritten = str(rw.get("rewritten") or "").strip()
            count = new_content.count(original) if original else 0
            if original == "" or count == 0:
                skipped.append({"index": idx, "original": original[:50]})
                continue
            new_content = new_content.replace(original, rewritten)
            replaced_total += count
            applied.append({"index": idx, "count": count})

        if replaced_total == 0 or new_content == base_content:
            conn.execute("ROLLBACK")
            return {"created": False, "reason": "no_match", "skipped": skipped}

        latest = conn.execute(
            "SELECT * FROM resume_version WHERE resume_id=? ORDER BY version_no DESC LIMIT 1",
            (a["resume_id"],),
        ).fetchone()
        if latest is not None and latest["content"] == new_content:
            conn.execute("ROLLBACK")
            return {"created": False, "reason": "duplicate",
                    "existing_version_no": latest["version_no"], "resume_id": a["resume_id"]}

        if not (20 <= len(new_content) <= 20000):
            conn.execute("ROLLBACK")
            raise BusinessError("采纳后内容长度超出限制，请手动编辑")

        structured = structure_parser.parse_structure(new_content)
        note = f"采纳改写 {len(applied)} 条（替换 {replaced_total} 处，跳过 {len(skipped)} 条）"
        v = _create_version_in_tx(conn, a["resume_id"], new_content, "rewrite", note,
                                  source_analysis_id=analysis_id, structured=structured)
        security.log_operation(conn, _user_brief(conn, user_id), "version_adopt", "resume",
                               a["resume_id"], f"来自分析#{analysis_id}，{note}", ip)
        return {"created": True, "version_no": v["version_no"], "version_id": v["version_id"],
                "replaced_total": replaced_total, "applied": applied, "skipped": skipped,
                "resume_id": a["resume_id"]}


def get_structured_or_parse(content, structured_json):
    if structured_json:
        try:
            data = json.loads(structured_json)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return structure_parser.parse_structure(content)
