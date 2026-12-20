# -*- coding: utf-8 -*-
"""并发正确性测试：多用户同时浏览、提交分析并执行任务，不出现数据库锁异常或数据丢失。"""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from core import db
from services import analysis_service
from tests.conftest import create_resume, create_user, force_login, result_text


def test_concurrent_requests_and_analysis(app, monkeypatch):
    users = []
    for i in range(3):
        uid = create_user(app, f"cuser{i}")
        rid, vid = create_resume(app, uid, title=f"并发简历{i}")
        users.append((uid, rid, vid))

    class Resp:
        def __init__(self):
            self.content = result_text()
            self.model = "mock-model"

    def slow_chat(messages, **kwargs):
        time.sleep(0.05)
        return Resp()

    monkeypatch.setattr("core.llm_client.chat", slow_chat)
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)

    def worker(idx):
        uid, rid, vid = users[idx]
        client = app.test_client()
        force_login(client, uid, token=f"csrf{idx}")
        # 并发浏览页面（含未登录页面）
        assert client.get("/").status_code == 200
        assert client.get("/resumes").status_code == 200
        assert client.get("/history").status_code == 200
        assert client.get(f"/resumes/{rid}").status_code == 200
        # 提交分析
        r = client.post("/analyze", data={
            "resume_id": rid, "version_id": vid, "target_job": "数据分析实习生",
            "jd_text": "", "_csrf_token": f"csrf{idx}",
        })
        assert r.status_code == 302
        aid = int(re.search(r"/analysis/(\d+)/progress", r.headers["Location"]).group(1))
        analysis_service.run_task(aid)
        status = client.get(f"/api/analysis/{aid}/status")
        assert status.status_code == 200 and status.get_json()["status"] == "success"
        return aid

    with ThreadPoolExecutor(max_workers=3) as pool:
        aids = list(pool.map(worker, range(3)))
    rows = db.query_all("SELECT id, status, score FROM analysis WHERE id IN (?,?,?)", tuple(aids))
    assert len(rows) == 3 and all(r["status"] == "success" and r["score"] == 78 for r in rows)
    # 每个用户仅 1 条记录，无串号
    for i, (uid, _rid, _vid) in enumerate(users):
        cnt = db.query_one("SELECT COUNT(*) AS c FROM analysis WHERE user_id=?", (uid,))["c"]
        assert cnt == 1


def test_concurrent_create_task_respects_limit(app):
    from core import db as _db
    from core.utils import BusinessError
    from services import analysis_service as _svc

    uid = create_user(app, "conclimit")
    rid, vid = create_resume(app, uid, title="并发上限简历")

    def submit(idx):
        return _svc.create_task(uid, rid, vid, target_job=f"并发岗位{idx}")

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(submit, range(12)))
    created = [r for r in results if r.kind == "created"]
    limited = [r for r in results if r.kind == "limit_exceeded"]
    assert len(created) == 3 and len(limited) == 9
    active = _db.query_one(
        "SELECT COUNT(*) AS c FROM analysis WHERE user_id=? AND is_deleted=0 "
        "AND status IN ('pending','processing')", (uid,)
    )["c"]
    assert active == 3

    # retry_task 同样受同一并发上限约束
    now = __import__("core.utils", fromlist=["now_str"]).now_str()
    failed_id = _db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,prompt_template_id,status,"
        "created_at,finished_at) VALUES (?,?,?,?,'',1,'failed',?,?)",
        (uid, rid, vid, "失败任务", now, now),
    ).lastrowid
    try:
        _svc.retry_task(failed_id, uid)
        raise AssertionError("retry_task 应因并发上限被拒绝")
    except BusinessError as exc:
        assert "有任务正在分析中" in exc.message
    assert _db.query_one("SELECT status FROM analysis WHERE id=?", (failed_id,))["status"] == "failed"
