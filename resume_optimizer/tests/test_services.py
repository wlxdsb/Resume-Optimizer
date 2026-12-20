# -*- coding: utf-8 -*-
"""服务层测试：版本管理、采纳改写、run_task 重试编排等。"""
import json

import pytest

from core import db, llm_client, task_runner
from core.utils import BusinessError, NotFoundError, ValidationError, now_str
from services import analysis_service, resume_service, version_service
from tests.conftest import (create_resume, create_user, make_result,
                            mock_chat_success, result_text)


def _insert_analysis(uid, rid, vid, status="success", result=None, target_job="数据分析实习生"):
    now = now_str()
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,prompt_template_id,status,"
        "llm_model,score,result_json,created_at,finished_at) VALUES (?,?,?,?, '',1,?,?,?,?,?,?)",
        (uid, rid, vid, target_job, status, "mock-model",
         result.get("score") if result else None,
         json.dumps(result, ensure_ascii=False) if result else None, now, now),
    )
    return cur.lastrowid


def test_resume_search_total_matches_q_filter(app):
    uid = create_user(app, "searchtotal")
    for i in range(12):
        create_resume(app, uid, title=f"普通简历{i}")
    target_rid, _ = create_resume(app, uid, title="独特关键词XYZ 简历")

    # 总数 > 每页条数（10），但关键词命中数 < 每页条数
    rows, page_info = resume_service.list_own(uid, q="独特关键词XYZ")
    assert len(rows) == 1 and rows[0]["id"] == target_rid
    assert page_info["total"] == 1 and page_info["pages"] == 1
    assert page_info["page"] == 1 and not page_info["has_next"]

    all_rows, all_info = resume_service.list_own(uid)
    assert all_info["total"] == 13 and all_info["pages"] == 2
    assert len(all_rows) == 10 and all_info["has_next"]


def test_version_edit_and_restore(app):
    uid = create_user(app, "vuser")
    rid, vid = create_resume(app, uid, content=(
        "姓名：测试用户\n教育背景\n某大学 计算机专业 本科\n主修课程：数据库、操作系统\n"
        "技能\n熟悉 Python、SQL 与常用数据分析工具，具备良好的沟通协作能力。"
    ))
    current = db.query_one("SELECT * FROM resume_version WHERE id=?", (vid,))
    assert current["version_no"] == 1

    # 相同内容不生成新版本
    res = version_service.edit_to_new_version(rid, uid, current["content"])
    assert res == {"created": False, "reason": "unchanged"}

    # 编辑生成 v2
    new_content = current["content"] + "\n新增一段项目经历：负责接口开发与性能优化。"
    res = version_service.edit_to_new_version(rid, uid, new_content, "手动补充项目经历")
    assert res["created"] and res["version_no"] == 2
    v2 = db.query_one("SELECT * FROM resume_version WHERE id=?", (res["version_id"],))
    assert v2["source"] == "manual" and v2["change_note"] == "手动补充项目经历"
    assert v2["structured_json"]
    resume = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert resume["current_version_id"] == v2["id"]

    # 恢复 v1 → 生成 v3
    res = version_service.restore_version(rid, vid, uid)
    assert res["created"] and res["version_no"] == 3
    v3 = db.query_one("SELECT * FROM resume_version WHERE id=?", (res["version_id"],))
    assert v3["source"] == "restore" and v3["change_note"] == "恢复自 v1"
    assert v3["content"] == current["content"]

    # 恢复当前版本报错
    with pytest.raises(BusinessError):
        version_service.restore_version(rid, v3["id"], uid)

    # 内容长度校验
    with pytest.raises(ValidationError):
        version_service.edit_to_new_version(rid, uid, "太短")
    # 非本人
    other = create_user(app, "vuser2")
    with pytest.raises(NotFoundError):
        version_service.edit_to_new_version(rid, other, new_content)


def test_create_version_tx_rollback(app):
    uid = create_user(app, "txuser")
    rid, vid = create_resume(app, uid)
    before = db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"]
    with pytest.raises(RuntimeError):
        with db.tx(immediate=True) as conn:
            version_service._create_version_in_tx(conn, rid, "回滚测试内容" * 10, "manual", "test")
            raise RuntimeError("boom")
    after = db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"]
    assert before == after == 1
    resume = db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid,))
    assert resume["current_version_id"] == vid


def test_apply_rewrites_flow(app):
    uid = create_user(app, "rwuser")
    content = ("姓名：王五\n求职意向：数据分析\n\n实习经历\n负责整理部门数据，做了一些报表，"
               "参与了数据清洗工作。\n" + "补充说明文字用于满足长度要求。" * 3)
    rid, vid = create_resume(app, uid, content=content)
    result = make_result(rewrites=[
        {"original": "负责整理部门数据", "rewritten": "主导部门数据整理与自动化"},
        {"original": "不存在的原文片段", "rewritten": "不会命中"},
        {"original": "参与了数据清洗工作", "rewritten": "独立完成数据清洗流程搭建"},
    ])
    aid = _insert_analysis(uid, rid, vid, "success", result)

    # 索引非法
    with pytest.raises(ValidationError):
        version_service.apply_rewrites(aid, uid, [9])
    # 非本人
    other = create_user(app, "rwuser2")
    with pytest.raises(NotFoundError):
        version_service.apply_rewrites(aid, other, [0])

    # 全部未命中
    res = version_service.apply_rewrites(aid, uid, [1])
    assert res["created"] is False and res["reason"] == "no_match"
    assert res["skipped"] and len(res["skipped"]) == 1
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 1

    # 部分命中
    res = version_service.apply_rewrites(aid, uid, [0, 1])
    assert res["created"] is True and res["version_no"] == 2
    assert res["replaced_total"] == 1
    assert len(res["applied"]) == 1 and len(res["skipped"]) == 1
    v2 = db.query_one("SELECT * FROM resume_version WHERE id=?", (res["version_id"],))
    assert v2["source"] == "rewrite"
    assert v2["source_analysis_id"] == aid
    assert "主导部门数据整理与自动化" in v2["content"]
    assert "参与了数据清洗工作" in v2["content"]
    assert v2["change_note"] == "采纳改写 1 条（替换 1 处，跳过 1 条）"
    log = db.query_one("SELECT * FROM operation_log WHERE action='version_adopt' ORDER BY id DESC LIMIT 1")
    assert log is not None and f"来自分析#{aid}" in log["detail"]

    # 幂等重复采纳
    res2 = version_service.apply_rewrites(aid, uid, [0, 1])
    assert res2["created"] is False and res2["reason"] == "duplicate"
    assert res2["existing_version_no"] == 2
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 2

    # 全局替换所有出现位置
    uid2 = create_user(app, "rwuser3")
    twice_content = "重复句子：负责数据报表。中间其他内容。" * 3 + "\n重复句子：负责数据报表。"
    rid2, vid2 = create_resume(app, uid2, content=twice_content)
    count = twice_content.count("负责数据报表")
    assert count >= 2
    result2 = make_result(rewrites=[
        {"original": "负责数据报表", "rewritten": "主导数据报表自动化"},
        {"original": "不存在的片段", "rewritten": "x"},
    ])
    aid2 = _insert_analysis(uid2, rid2, vid2, "success", result2)
    res3 = version_service.apply_rewrites(aid2, uid2, [0])
    assert res3["replaced_total"] == count

    # 失败任务不可采纳
    aid_failed = _insert_analysis(uid, rid, vid, "failed", None)
    with pytest.raises(BusinessError):
        version_service.apply_rewrites(aid_failed, uid, [0])


def test_run_task_correction_retry_success(app, monkeypatch):
    uid = create_user(app, "taskuser")
    rid, vid = create_resume(app, uid)
    aid = _insert_analysis(uid, rid, vid, "pending")
    calls = []

    class Resp:
        def __init__(self, content):
            self.content = content
            self.model = "mock-model"

    bad_payload = {"score": 70, "summary": "ok", "dimensions": [], "suggestions": [], "rewrites": []}
    outputs = [json.dumps(bad_payload, ensure_ascii=False), result_text()]

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        return Resp(outputs[len(calls) - 1])

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)
    analysis_service.run_task(aid)

    assert len(calls) == 2
    assert any(m.get("role") == "assistant" for m in calls[1])
    assert "未通过格式校验" in calls[1][-1]["content"]
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "success"
    assert row["score"] == 78
    assert row["llm_model"] == "mock-model"
    assert row["finished_at"] and row["error_msg"] is None
    data = json.loads(row["result_json"])
    assert len(data["dimensions"]) == 4


def test_run_task_retryable_network_and_upstream(app, monkeypatch):
    uid = create_user(app, "taskuser2")
    rid, vid = create_resume(app, uid)
    aid = _insert_analysis(uid, rid, vid, "pending")
    calls = {"n": 0}

    def fake_chat(messages, **kwargs):
        calls["n"] += 1
        raise llm_client.LLMError(llm_client.CATEGORY_NETWORK, llm_client.MSG_TIMEOUT,
                                  retryable=True, detail="sk-secret-12345678")

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)
    analysis_service.run_task(aid)
    assert calls["n"] == 2
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "failed"
    assert row["error_msg"] == "AI 服务连接失败或超时，请重试"
    assert row["score"] is None and row["result_json"] is None


def test_run_task_auth_not_retryable(app, monkeypatch):
    uid = create_user(app, "taskuser3")
    rid, vid = create_resume(app, uid)
    aid = _insert_analysis(uid, rid, vid, "pending")
    calls = {"n": 0}

    def fake_chat(messages, **kwargs):
        calls["n"] += 1
        raise llm_client.LLMError(llm_client.CATEGORY_AUTH, llm_client.MSG_AUTH, retryable=False)

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    analysis_service.run_task(aid)
    assert calls["n"] == 1
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "failed"
    assert row["error_msg"] == "模型服务鉴权失败，请联系管理员检查配置"


def test_run_task_bad_format_twice_failed(app, monkeypatch):
    uid = create_user(app, "taskuser4")
    rid, vid = create_resume(app, uid)
    aid = _insert_analysis(uid, rid, vid, "pending")
    calls = {"n": 0}

    class Resp:
        content = "not json at all"
        model = "m"

    def fake_chat(messages, **kwargs):
        calls["n"] += 1
        return Resp()

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)
    analysis_service.run_task(aid)
    assert calls["n"] == 2
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "failed"
    assert row["error_msg"] == "AI 返回内容格式异常，请重试"


def test_run_task_claim_and_prompt_fallback(app, monkeypatch):
    uid = create_user(app, "taskuser5")
    rid, vid = create_resume(app, uid)
    # 任务不存在：run_task 直接返回，不抛异常
    analysis_service.run_task(99999)

    aid = _insert_analysis(uid, rid, vid, "pending")
    db.execute("UPDATE analysis SET prompt_template_id=NULL WHERE id=?", (aid,))
    calls = mock_chat_success(monkeypatch)
    analysis_service.run_task(aid)
    assert len(calls) == 1
    assert "目标岗位：" in calls[0]["messages"][1]["content"]
    # 已成功任务再次执行不被认领
    analysis_service.run_task(aid)
    assert len(calls) == 1


def test_startup_recover_and_timeout_expire(app):
    uid = create_user(app, "taskuser6")
    rid, vid = create_resume(app, uid)
    aid1 = _insert_analysis(uid, rid, vid, "pending")
    aid2 = _insert_analysis(uid, rid, vid, "processing")
    count = task_runner.recover_stale_tasks()
    assert count >= 2
    for aid in (aid1, aid2):
        row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
        assert row["status"] == "failed"
        assert row["error_msg"] == "服务重启，任务中断，请重试"

    aid3 = _insert_analysis(uid, rid, vid, "processing")
    db.execute("UPDATE analysis SET started_at='2020-01-01 00:00:00' WHERE id=?", (aid3,))
    affected = task_runner.expire_timed_out()
    assert affected >= 1
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid3,))
    assert row["status"] == "failed" and row["error_msg"] == "分析超时，请重试"
    # 巡检先置失败后，worker 条件写回失效
    cur = db.execute(
        "UPDATE analysis SET status='success', score=90 WHERE id=? AND status='processing'",
        (aid3,),
    )
    assert cur.rowcount == 0
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (aid3,))["status"] == "failed"
