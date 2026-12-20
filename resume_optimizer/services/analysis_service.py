# -*- coding: utf-8 -*-
"""
分析任务服务：创建任务（校验/并发/重复检测）、状态查询、重试、删除、历史筛选、
worker 执行 run_task（认领 → 读取快照 → 调用模型 → 校验纠错重试 → 条件写回）。
"""
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from core import (config_manager, db, llm_client, result_validator, security,
                  structure_parser, task_runner)
from core.seed import DEFAULT_PROMPT_NAME
from core.utils import (BusinessError, NotFoundError, ValidationError, epoch,
                        like_escape, now_str, paginate, truncate_text)
from services import job_service, version_service

logger = logging.getLogger(__name__)

DUPLICATE_WINDOW_MINUTES = 10
RETRY_BACKOFF_SECONDS = 1.5


@dataclass
class CreateTaskResult:
    kind: str
    analysis_id: int = None
    message: str = None
    existing: dict = None


class _TaskTimeout(Exception):
    pass


def _user_brief(conn, user_id):
    row = conn.execute("SELECT username, role FROM user WHERE id=?", (user_id,)).fetchone()
    return {"id": user_id, "username": row["username"] if row else None,
            "role": row["role"] if row else "user"}


def _active_task_count(conn, user_id):
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM analysis WHERE user_id=? AND is_deleted=0 "
        "AND status IN ('pending','processing')",
        (user_id,),
    ).fetchone()
    return row["c"] if row else 0


def create_task(user_id, resume_id, version_id, target_job, jd_text="",
                job_template_id=None, template_scope="", confirm_duplicate=False, ip=None):
    target_job = (target_job or "").strip()
    if not (1 <= len(target_job) <= 100):
        raise ValidationError("请填写目标岗位（1~100 字）", "target_job")
    jd_text = (jd_text or "").strip()
    if len(jd_text) > 5000:
        raise ValidationError("岗位描述不能超过 5000 字", "jd_text")

    try:
        resume_id = int(resume_id)
        version_id = int(version_id)
    except (TypeError, ValueError):
        raise NotFoundError()

    resume = db.query_one("SELECT * FROM resume WHERE id=? AND user_id=? AND is_deleted=0",
                          (resume_id, user_id))
    if resume is None:
        raise NotFoundError()
    version = db.query_one("SELECT * FROM resume_version WHERE id=? AND resume_id=?",
                           (version_id, resume_id))
    if version is None:
        raise NotFoundError()

    max_concurrent = config_manager.get("limit.max_concurrent_per_user")
    window = (datetime.now() - timedelta(minutes=DUPLICATE_WINDOW_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")

    attribution_id = None
    if job_template_id not in (None, ""):
        tpl = job_service.get_for_attribution(template_scope, job_template_id, user_id)
        if tpl is not None:
            attribution_id = tpl["id"]

    prompt_row = db.query_one(
        "SELECT id FROM prompt_template WHERE name=? AND is_active=1", (DEFAULT_PROMPT_NAME,)
    )
    if prompt_row is None:
        raise BusinessError("系统提示词未配置，请联系管理员")

    now = now_str()
    with db.tx(immediate=True) as conn:
        # 设计顺序：先校验并发上限，再执行重复分析检测（同一事务内保证原子性）
        if _active_task_count(conn, user_id) >= max_concurrent:
            return CreateTaskResult(kind="limit_exceeded", message="有任务正在分析中，请稍后")
        if not confirm_duplicate:
            dup = conn.execute(
                "SELECT id, status, target_job, created_at, finished_at FROM analysis "
                "WHERE user_id=? AND version_id=? AND target_job=? AND jd_text=? AND is_deleted=0 "
                "AND (status IN ('pending','processing') OR (status='success' AND finished_at >= ?)) "
                "ORDER BY id DESC LIMIT 1",
                (user_id, version_id, target_job, jd_text, window),
            ).fetchone()
            if dup is not None:
                return CreateTaskResult(
                    kind="duplicate_confirm",
                    existing={"id": dup["id"], "status": dup["status"], "target_job": dup["target_job"],
                              "created_at": dup["created_at"], "finished_at": dup["finished_at"]},
                )
        cur = conn.execute(
            "INSERT INTO analysis(user_id,resume_id,version_id,job_template_id,target_job,jd_text,"
            "prompt_template_id,status,created_at) VALUES (?,?,?,?,?,?,?,'pending',?)",
            (user_id, resume_id, version_id, attribution_id, target_job, jd_text, prompt_row["id"], now),
        )
        analysis_id = cur.lastrowid
        detail = f"《{resume['title']}》v{version['version_no']} → {target_job}"
        if jd_text:
            detail += "，含JD"
        security.log_operation(conn, _user_brief(conn, user_id), "analysis_create", "analysis",
                               analysis_id, detail, ip)

    task_runner.submit(analysis_id)
    return CreateTaskResult(kind="created", analysis_id=analysis_id)


def get_owned(analysis_id, user_id):
    row = db.query_one(
        "SELECT a.*, v.version_no AS version_no, v.content AS version_content, "
        "r.title AS resume_title FROM analysis a "
        "JOIN resume r ON r.id=a.resume_id AND r.is_deleted=0 "
        "JOIN resume_version v ON v.id=a.version_id "
        "WHERE a.id=? AND a.user_id=? AND a.is_deleted=0",
        (analysis_id, user_id),
    )
    if row is None:
        raise NotFoundError()
    return row


def get_status(analysis_id, user_id):
    row = get_owned(analysis_id, user_id)
    status = row["status"]
    now = now_str()
    created_at = row["created_at"]
    started_at = row["started_at"]
    finished_at = row["finished_at"]
    try:
        if status == "pending":
            elapsed = int(epoch(now) - epoch(created_at))
        elif status == "processing":
            elapsed = int(epoch(now) - epoch(started_at or created_at))
        else:
            elapsed = int(epoch(finished_at or now) - epoch(started_at or created_at))
    except (TypeError, ValueError):
        elapsed = 0
    elapsed = max(0, elapsed)
    max_retry = config_manager.get("task.max_retry")
    return {
        "id": row["id"],
        "status": status,
        "elapsed_seconds": elapsed,
        "error_msg": row["error_msg"] if status == "failed" else None,
        "redirect_url": f"/analysis/{row['id']}" if status == "success" else None,
        "can_retry": bool(status == "failed" and (row["retry_count"] or 0) < max_retry),
    }


def retry_task(analysis_id, user_id, ip=None):
    row = get_owned(analysis_id, user_id)
    if row["status"] != "failed":
        raise BusinessError("只有失败的任务可以重试")
    max_retry = config_manager.get("task.max_retry")
    if (row["retry_count"] or 0) >= max_retry:
        raise BusinessError(f"重试次数已达上限（{max_retry} 次），请重新发起分析")
    max_concurrent = config_manager.get("limit.max_concurrent_per_user")
    new_count = (row["retry_count"] or 0) + 1
    now = now_str()
    with db.tx(immediate=True) as conn:
        if _active_task_count(conn, user_id) >= max_concurrent:
            raise BusinessError("有任务正在分析中，请稍后")
        cur = conn.execute(
            "UPDATE analysis SET status='pending', retry_count=retry_count+1, error_msg=NULL, "
            "started_at=NULL, finished_at=NULL, result_json=NULL, score=NULL, llm_model=NULL "
            "WHERE id=? AND user_id=? AND status='failed' AND is_deleted=0 AND retry_count < ?",
            (analysis_id, user_id, max_retry),
        )
        if cur.rowcount == 0:
            raise BusinessError("任务状态已变化，请刷新后重试")
        security.log_operation(conn, _user_brief(conn, user_id), "analysis_retry", "analysis",
                               analysis_id, f"第 {new_count} 次重试", ip)
    task_runner.submit(analysis_id)
    return {"analysis_id": analysis_id, "retry_count": new_count}


def delete_task(analysis_id, user_id, ip=None):
    row = get_owned(analysis_id, user_id)
    with db.tx() as conn:
        conn.execute(
            "UPDATE analysis SET is_deleted=1 WHERE id=? AND user_id=? AND is_deleted=0",
            (analysis_id, user_id),
        )
        security.log_operation(conn, _user_brief(conn, user_id), "analysis_delete", "analysis",
                               analysis_id, f"分析#{analysis_id} {row['target_job']}", ip)


def _is_valid_date(s):
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except (ValueError, TypeError):
        return False


def list_history(user_id, q="", status="", score_min=None, score_max=None,
                 date_from="", date_to="", page=1):
    q = (q or "").strip()[:50]
    status = status if status in ("pending", "processing", "success", "failed") else ""

    def _to_score(v):
        if v in (None, ""):
            return None
        try:
            n = int(v)
        except (TypeError, ValueError):
            return None
        return n if 0 <= n <= 100 else None

    smin = _to_score(score_min)
    smax = _to_score(score_max)
    if smin is not None and smax is not None and smin > smax:
        smin, smax = smax, smin
    date_from = (date_from or "").strip()
    date_to = (date_to or "").strip()
    if not _is_valid_date(date_from):
        date_from = ""
    if not _is_valid_date(date_to):
        date_to = ""
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    where = ["a.user_id=?", "a.is_deleted=0", "r.is_deleted=0"]
    params = [user_id]
    if q:
        like = like_escape(q)
        where.append("(a.target_job LIKE ? ESCAPE '\\' OR r.title LIKE ? ESCAPE '\\')")
        params.extend([like, like])
    if status:
        where.append("a.status=?")
        params.append(status)
    if smin is not None:
        where.append("a.score >= ?")
        params.append(smin)
    if smax is not None:
        where.append("a.score <= ?")
        params.append(smax)
    if date_from:
        where.append("substr(a.created_at,1,10) >= ?")
        params.append(date_from)
    if date_to:
        where.append("substr(a.created_at,1,10) <= ?")
        params.append(date_to)
    where_sql = " AND ".join(where)

    total = db.query_one(
        f"SELECT COUNT(*) AS c FROM analysis a JOIN resume r ON r.id=a.resume_id WHERE {where_sql}",
        tuple(params),
    )["c"]
    page_info = paginate(page, total, 10)
    rows = db.query_all(
        f"SELECT a.id, a.status, a.score, a.llm_model, a.target_job, a.created_at, a.finished_at, "
        f"a.retry_count, a.error_msg, r.title AS resume_title, v.version_no AS version_no "
        f"FROM analysis a JOIN resume r ON r.id=a.resume_id "
        f"JOIN resume_version v ON v.id=a.version_id "
        f"WHERE {where_sql} ORDER BY a.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_info["per_page"], (page_info["page"] - 1) * page_info["per_page"]),
    )
    return rows, page_info


def find_latest_for_resume(user_id, resume_id):
    return db.query_one(
        "SELECT target_job, jd_text FROM analysis WHERE resume_id=? AND user_id=? AND is_deleted=0 "
        "ORDER BY id DESC LIMIT 1",
        (resume_id, user_id),
    )


def find_for_prefill(analysis_id, user_id):
    return db.query_one(
        "SELECT resume_id, version_id, target_job, jd_text FROM analysis "
        "WHERE id=? AND user_id=? AND is_deleted=0",
        (analysis_id, user_id),
    )


def get_resume_analyses(user_id, resume_id):
    return db.query_all(
        "SELECT id, status, score, target_job, created_at, finished_at, llm_model, error_msg "
        "FROM analysis WHERE user_id=? AND resume_id=? AND is_deleted=0 ORDER BY id DESC",
        (user_id, resume_id),
    )


def build_form_context(user_id, resume_id=None, version_id=None, analysis_id=None, form=None):
    resumes = db.query_all(
        "SELECT id, title, current_version_id, source_type, updated_at FROM resume "
        "WHERE user_id=? AND is_deleted=0 ORDER BY updated_at DESC, id DESC", (user_id,)
    )
    resume_options = []
    resume_map = {}
    for r in resumes:
        versions = db.query_all(
            "SELECT id, version_no, source, created_at FROM resume_version "
            "WHERE resume_id=? ORDER BY version_no DESC", (r["id"],)
        )
        item = {"resume": r, "versions": versions}
        resume_options.append(item)
        resume_map[r["id"]] = item

    jobs_grouped = job_service.list_available_grouped(user_id)
    selected_resume_id = None
    selected_version_id = None
    target_job = ""
    jd_text = ""
    selected_job_template_id = ""
    selected_template_scope = ""

    if form is not None:
        try:
            rid = int(form.get("resume_id", ""))
        except (TypeError, ValueError):
            rid = None
        if rid in resume_map:
            selected_resume_id = rid
            try:
                vid = int(form.get("version_id", ""))
            except (TypeError, ValueError):
                vid = None
            valid_vids = {v["id"] for v in resume_map[rid]["versions"]}
            selected_version_id = vid if vid in valid_vids else resume_map[rid]["resume"]["current_version_id"]
        target_job = form.get("target_job", "")
        jd_text = form.get("jd_text", "")
        selected_job_template_id = form.get("job_template_id", "")
        selected_template_scope = form.get("template_scope", "")
    else:
        prefill = None
        if analysis_id not in (None, ""):
            try:
                aid = int(analysis_id)
            except (TypeError, ValueError):
                aid = None
            if aid:
                prefill = find_for_prefill(aid, user_id)
        if prefill is not None:
            rid = prefill["resume_id"]
            if rid in resume_map:
                selected_resume_id = rid
                valid_vids = {v["id"] for v in resume_map[rid]["versions"]}
                selected_version_id = prefill["version_id"] if prefill["version_id"] in valid_vids \
                    else resume_map[rid]["resume"]["current_version_id"]
            target_job = prefill["target_job"] or ""
            jd_text = prefill["jd_text"] or ""
        elif resume_id not in (None, ""):
            try:
                rid = int(resume_id)
            except (TypeError, ValueError):
                rid = None
            if rid in resume_map:
                selected_resume_id = rid
                valid_vids = {v["id"] for v in resume_map[rid]["versions"]}
                try:
                    vid = int(version_id) if version_id not in (None, "") else None
                except (TypeError, ValueError):
                    vid = None
                selected_version_id = vid if vid in valid_vids \
                    else resume_map[rid]["resume"]["current_version_id"]
                latest = find_latest_for_resume(user_id, rid)
                if latest is not None:
                    target_job = latest["target_job"] or ""
                    jd_text = latest["jd_text"] or ""
        elif resume_options:
            first = resume_options[0]
            selected_resume_id = first["resume"]["id"]
            selected_version_id = first["resume"]["current_version_id"]
            # 无 resume_id / analysis_id 预填来源时，按设计保持岗位与 JD 为空

    return {
        "resume_options": resume_options,
        "resume_map": resume_map,
        "jobs_grouped": jobs_grouped,
        "selected_resume_id": selected_resume_id,
        "selected_version_id": selected_version_id,
        "target_job": target_job,
        "jd_text": jd_text,
        "selected_job_template_id": selected_job_template_id,
        "selected_template_scope": selected_template_scope,
        "has_resumes": bool(resume_options),
    }


def adopt_rewrites(analysis_id, user_id, indices, ip=None):
    return version_service.apply_rewrites(analysis_id, user_id, indices, ip)


# ── worker 执行 ────────────────────────────────────────────────────────────
def build_messages(system_prompt, target_job, jd_text, resume_text):
    user_msg = "目标岗位：" + target_job + "\n"
    if jd_text and jd_text.strip():
        user_msg += "岗位描述(JD)：\n" + jd_text.strip() + "\n"
    user_msg += "\n简历原文：\n" + resume_text
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_msg},
    ]


def _mark_failed(analysis_id, msg):
    cur = db.execute(
        "UPDATE analysis SET status='failed', error_msg=?, finished_at=? "
        "WHERE id=? AND status='processing' AND is_deleted=0",
        (msg, now_str(), analysis_id),
    )
    if cur.rowcount == 0:
        logger.info("任务已由巡检置失败或已删除 id=%s", analysis_id)


def _load_bundle(analysis_id):
    row = db.query_one(
        "SELECT a.id, a.version_id, a.target_job, a.jd_text, a.prompt_template_id, "
        "v.content AS version_content, p.content AS prompt_content, p.id AS prompt_row_id "
        "FROM analysis a JOIN resume_version v ON v.id=a.version_id "
        "JOIN resume r ON r.id=a.resume_id "
        "LEFT JOIN prompt_template p ON p.id=a.prompt_template_id "
        "WHERE a.id=? AND a.is_deleted=0 AND r.is_deleted=0",
        (analysis_id,),
    )
    if row is None:
        return None
    bundle = dict(row)
    if not bundle.get("prompt_content"):
        active = db.query_one(
            "SELECT id, content FROM prompt_template WHERE name=? AND is_active=1",
            (DEFAULT_PROMPT_NAME,),
        )
        if active is not None:
            bundle["prompt_content"] = active["content"]
        else:
            bundle["prompt_content"] = None
    llm = config_manager.get_llm_snapshot()
    bundle["llm"] = llm
    bundle["max_chars"] = llm["max_resume_chars"]
    bundle["task_timeout"] = llm["task_timeout"]
    return bundle


def _log_llm_error(analysis_id, attempt, exc):
    level = logging.ERROR if exc.category in (llm_client.CATEGORY_AUTH,
                                              llm_client.CATEGORY_RATE_LIMIT,
                                              llm_client.CATEGORY_BAD_REQUEST) else logging.WARNING
    logger.log(level, "模型调用失败 id=%s attempt=%s category=%s detail=%s",
               analysis_id, attempt, exc.category, exc.detail)


def run_task(analysis_id):
    now = now_str()
    claimed = db.execute(
        "UPDATE analysis SET status='processing', started_at=? "
        "WHERE id=? AND status='pending' AND is_deleted=0",
        (now, analysis_id),
    ).rowcount
    if claimed == 0:
        logger.info("任务未被认领（状态已变更或已删除） id=%s", analysis_id)
        return
    logger.info("任务认领 id=%s", analysis_id)
    t0 = time.monotonic()
    try:
        bundle = _load_bundle(analysis_id)
        if bundle is None or not bundle.get("prompt_content"):
            _mark_failed(analysis_id, "分析任务数据异常，请重试")
            return
        llm = bundle["llm"]
        if not llm["api_key"] or not llm["base_url"]:
            logger.error("模型服务未配置 id=%s", analysis_id)
            _mark_failed(analysis_id, "模型服务未配置，请联系管理员")
            return

        content, truncated = truncate_text(bundle["version_content"], bundle["max_chars"])
        if truncated:
            logger.info("简历文本超长已截断 id=%s 原长=%s 限长=%s",
                        analysis_id, len(bundle["version_content"]), bundle["max_chars"])
        messages = build_messages(bundle["prompt_content"], bundle["target_job"],
                                  bundle["jd_text"] or "", content)
        deadline = t0 + bundle["task_timeout"]
        response = None
        validation = None
        attempt = 1

        for attempt in (1, 2):
            remaining = deadline - time.monotonic()
            if remaining <= 1:
                raise _TaskTimeout()
            try:
                response = llm_client.chat(
                    messages,
                    base_url=bundle["llm"]["base_url"],
                    api_key=bundle["llm"]["api_key"],
                    model=bundle["llm"]["model"],
                    temperature=bundle["llm"]["temperature"],
                    timeout=int(min(bundle["llm"]["timeout"], remaining)),
                )
            except llm_client.LLMError as exc:
                _log_llm_error(analysis_id, attempt, exc)
                if exc.retryable and attempt == 1:
                    sleep_seconds = min(RETRY_BACKOFF_SECONDS,
                                        max(0.0, deadline - time.monotonic() - 1))
                    if sleep_seconds > 0:
                        time.sleep(sleep_seconds)
                    continue
                _mark_failed(analysis_id, exc.user_message)
                return
            validation = result_validator.validate(response.content)
            if validation.ok:
                break
            logger.warning("校验失败 id=%s attempt=%s errors=%s",
                           analysis_id, attempt, validation.errors)
            if attempt == 1:
                messages = messages + [
                    {"role": "assistant", "content": response.content[:4000]},
                    {"role": "user", "content": result_validator.build_correction_message(validation.errors)},
                ]

        if validation is None or not validation.ok:
            _mark_failed(analysis_id, "AI 返回内容格式异常，请重试")
            return

        data = validation.data
        rowcount = db.execute(
            "UPDATE analysis SET status='success', score=?, result_json=?, llm_model=?, "
            "finished_at=?, error_msg=NULL WHERE id=? AND status='processing' AND is_deleted=0",
            (data["score"], json.dumps(data, ensure_ascii=False),
             response.model or bundle["llm"]["model"], now_str(), analysis_id),
        ).rowcount
        if rowcount:
            logger.info("分析成功 id=%s score=%s 耗时=%.1fs attempt=%s",
                        analysis_id, data["score"], time.monotonic() - t0, attempt)
        else:
            logger.warning("任务已不在 processing，结果丢弃 id=%s", analysis_id)
    except _TaskTimeout:
        logger.warning("任务超时 id=%s", analysis_id)
        _mark_failed(analysis_id, "分析超时，请重试")
    except Exception:
        logger.exception("分析任务未预期异常 id=%s", analysis_id)
        _mark_failed(analysis_id, "分析失败，请重试")
