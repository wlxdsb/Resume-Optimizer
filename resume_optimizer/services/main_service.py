# -*- coding: utf-8 -*-
"""
工作台服务：统计概览、最近分析、最近简历与评分趋势迷你图数据。
"""
from core import db


def build_dashboard(user_id):
    resume_count = db.query_one(
        "SELECT COUNT(*) AS c FROM resume WHERE user_id=? AND is_deleted=0", (user_id,)
    )["c"]
    arow = db.query_one(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN a.status='success' THEN 1 ELSE 0 END) AS success_cnt, "
        "AVG(CASE WHEN a.status='success' THEN a.score END) AS avg_score, "
        "MAX(CASE WHEN a.status='success' THEN a.score END) AS max_score "
        "FROM analysis a JOIN resume r ON r.id=a.resume_id AND r.is_deleted=0 "
        "WHERE a.user_id=? AND a.is_deleted=0", (user_id,)
    )
    stats = {
        "resume_count": resume_count,
        "analysis_count": arow["total"] or 0,
        "success_count": arow["success_cnt"] or 0,
        "avg_score": round(arow["avg_score"], 1) if arow["avg_score"] is not None else None,
        "max_score": arow["max_score"],
    }
    recent = db.query_all(
        "SELECT a.id, r.title AS resume_title, v.version_no, a.target_job, a.score, a.status, "
        "a.created_at FROM analysis a JOIN resume r ON r.id=a.resume_id AND r.is_deleted=0 "
        "JOIN resume_version v ON v.id=a.version_id "
        "WHERE a.user_id=? AND a.is_deleted=0 ORDER BY a.id DESC LIMIT 5", (user_id,)
    )
    latest_resume = db.query_one(
        "SELECT id, title, current_version_id FROM resume WHERE user_id=? AND is_deleted=0 "
        "ORDER BY updated_at DESC, id DESC LIMIT 1", (user_id,)
    )

    mini_points = []
    if latest_resume is not None:
        latest_success = db.query_one(
            "SELECT target_job FROM analysis WHERE resume_id=? AND user_id=? AND status='success' "
            "AND is_deleted=0 ORDER BY finished_at DESC, id DESC LIMIT 1",
            (latest_resume["id"], user_id),
        )
        if latest_success is not None:
            rows = db.query_all(
                "SELECT a.id, a.score, v.version_no FROM analysis a "
                "JOIN resume_version v ON v.id=a.version_id "
                "WHERE a.resume_id=? AND a.user_id=? AND a.target_job=? AND a.status='success' "
                "AND a.is_deleted=0 ORDER BY a.finished_at ASC, a.id ASC",
                (latest_resume["id"], user_id, latest_success["target_job"]),
            )
            rows = rows[-8:]
            mini_points = [{"label": f"v{r['version_no']}", "score": r["score"]} for r in rows]

    return {
        "stats": stats,
        "recent": recent,
        "latest_resume": latest_resume,
        "mini_points": mini_points,
        "mini_data": {"points": mini_points},
    }
