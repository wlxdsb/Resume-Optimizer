# -*- coding: utf-8 -*-
"""单元测试：services/analysis_service 各函数逻辑。"""
import json

import pytest

from core import config_manager, db, llm_client, task_runner
from core.utils import BusinessError, NotFoundError, ValidationError, now_str
from services import analysis_service, job_service, version_service
from tests.conftest import create_resume, create_user, make_result, result_text


def _insert_analysis(uid, rid, vid, status="pending", target_job="数据分析实习生", jd_text="",
                     score=None, result_json=None, retry_count=0, error_msg=None,
                     created_at=None, started_at=None, finished_at=None, is_deleted=0,
                     prompt_template_id=None, job_template_id=None, llm_model=None):
    now = created_at or now_str()
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,job_template_id,target_job,jd_text,"
        "prompt_template_id,status,llm_model,score,result_json,error_msg,retry_count,is_deleted,"
        "created_at,started_at,finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, rid, vid, job_template_id, target_job, jd_text, prompt_template_id, status,
         llm_model, score, result_json, error_msg, retry_count, is_deleted,
         now, started_at, finished_at),
    )
    return cur.lastrowid


class _Resp:
    def __init__(self, content, model="mock-model"):
        self.content = content
        self.model = model


# ══════════════════════════════════════════════════════════════════════════
# 辅助函数
# ══════════════════════════════════════════════════════════════════════════
def test_messages_and_small_helpers(app, monkeypatch):
    msgs = analysis_service.build_messages("SYS", "后端", "", "简历正文")
    assert msgs == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "目标岗位：后端\n\n简历原文：\n简历正文"},
    ]
    msgs2 = analysis_service.build_messages("SYS", "后端", "  JD内容  ", "简历")
    assert "岗位描述(JD)：\nJD内容\n\n简历原文：" in msgs2[1]["content"]
    assert analysis_service.build_messages("SYS", "后端", "   ", "简历")[1]["content"] == \
        "目标岗位：后端\n\n简历原文：\n简历"

    uid = create_user(app, "smalluser")
    with db.tx() as conn:
        assert analysis_service._user_brief(conn, uid) == {
            "id": uid, "username": "smalluser", "role": "user"}
        assert analysis_service._user_brief(conn, 99999) == {
            "id": 99999, "username": None, "role": "user"}

    assert analysis_service._is_valid_date("2026-12-19") is True
    assert analysis_service._is_valid_date("2026-13-01") is False
    assert analysis_service._is_valid_date("") is False
    assert analysis_service._is_valid_date(None) is False

    called = []
    monkeypatch.setattr(version_service, "apply_rewrites",
                        lambda aid, uid, idx, ip=None: called.append((aid, uid, idx, ip)) or {"ok": 1})
    assert analysis_service.adopt_rewrites(5, 6, [0, 1], ip="1.1.1.1") == {"ok": 1}
    assert called == [(5, 6, [0, 1], "1.1.1.1")]


def test_active_task_count(app):
    uid = create_user(app, "activeuser")
    other = create_user(app, "activeuser2")
    rid, vid = create_resume(app, uid)
    rid2, vid2 = create_resume(app, other)
    with db.tx() as conn:
        assert analysis_service._active_task_count(conn, uid) == 0
        _insert_analysis(uid, rid, vid, "pending")
        _insert_analysis(uid, rid, vid, "processing")
        _insert_analysis(uid, rid, vid, "success")
        _insert_analysis(uid, rid, vid, "failed")
        _insert_analysis(uid, rid, vid, "pending", is_deleted=1)
        _insert_analysis(other, rid2, vid2, "pending")
        assert analysis_service._active_task_count(conn, uid) == 2
        assert analysis_service._active_task_count(conn, other) == 1


# ══════════════════════════════════════════════════════════════════════════
# create_task
# ══════════════════════════════════════════════════════════════════════════
def test_create_task_validation_and_attribution(app, monkeypatch):
    uid = create_user(app, "createuser")
    other = create_user(app, "createuser2")
    rid, vid = create_resume(app, uid)
    rid2, vid2 = create_resume(app, uid)

    with pytest.raises(ValidationError) as ei:
        analysis_service.create_task(uid, rid, vid, "  ")
    assert ei.value.field == "target_job"
    with pytest.raises(ValidationError) as ei:
        analysis_service.create_task(uid, rid, vid, "岗" * 101)
    assert ei.value.field == "target_job"
    with pytest.raises(ValidationError) as ei:
        analysis_service.create_task(uid, rid, vid, "岗位", "J" * 5001)
    assert ei.value.field == "jd_text"
    for bad_r, bad_v in [("abc", vid), (rid, "abc"), (99999, vid), (rid, 99999), (rid, None)]:
        with pytest.raises(NotFoundError):
            analysis_service.create_task(uid, bad_r, bad_v, "岗位")
    with pytest.raises(NotFoundError):
        analysis_service.create_task(other, rid, vid, "岗位")
    # 版本不属于该简历
    with pytest.raises(NotFoundError):
        analysis_service.create_task(uid, rid2, vid, "岗位")

    # 提示词未配置
    db.execute("UPDATE prompt_template SET is_active=0 WHERE is_active=1")
    with pytest.raises(BusinessError) as ei:
        analysis_service.create_task(uid, rid, vid, "岗位")
    assert "提示词未配置" in ei.value.message
    restore_id = db.query_one("SELECT id FROM prompt_template ORDER BY id LIMIT 1")["id"]
    db.execute("UPDATE prompt_template SET is_active=1 WHERE id=?", (restore_id,))

    submitted = []
    monkeypatch.setattr(analysis_service.task_runner, "submit",
                        lambda aid: submitted.append(aid) or True)
    builtin = job_service.list_builtin_enabled()[0]
    res = analysis_service.create_task(uid, rid, vid, "  数据分析师  ", "  JD内容  ",
                                       job_template_id=builtin["id"], template_scope="builtin",
                                       ip="3.3.3.3")
    assert res.kind == "created" and res.analysis_id
    assert submitted == [res.analysis_id]
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (res.analysis_id,))
    assert row["status"] == "pending" and row["target_job"] == "数据分析师"
    assert row["jd_text"] == "JD内容" and row["job_template_id"] == builtin["id"]
    assert row["prompt_template_id"] == restore_id and row["retry_count"] == 0
    log = db.query_one("SELECT * FROM operation_log WHERE action='analysis_create' AND target_id=?",
                       (res.analysis_id,))
    assert "含JD" in log["detail"] and log["ip"] == "3.3.3.3"
    # 非法归属模板置空
    res2 = analysis_service.create_task(uid, rid, vid, "岗位2", "",
                                        job_template_id="99999", template_scope="builtin")
    row2 = db.query_one("SELECT * FROM analysis WHERE id=?", (res2.analysis_id,))
    assert row2["job_template_id"] is None and row2["jd_text"] == ""
    # 我的岗位归属
    jid = job_service.create_my_job(uid, "我的岗位", "JD")
    res3 = analysis_service.create_task(uid, rid, vid, "岗位3", "",
                                        job_template_id=jid, template_scope="mine")
    assert db.query_one("SELECT job_template_id FROM analysis WHERE id=?",
                        (res3.analysis_id,))["job_template_id"] == jid
    # 伪造 scope -> 不归属
    res4 = analysis_service.create_task(other, *create_resume(app, other), "岗位4",
                                        job_template_id=jid, template_scope="mine")
    assert db.query_one("SELECT job_template_id FROM analysis WHERE id=?",
                        (res4.analysis_id,))["job_template_id"] is None
    # 日志 detail 不含“含JD”当 JD 为空
    log4 = db.query_one("SELECT * FROM operation_log WHERE action='analysis_create' AND target_id=?",
                        (res4.analysis_id,))
    assert "含JD" not in log4["detail"]


def test_create_task_limit_and_duplicate_order(app, monkeypatch):
    uid = create_user(app, "dupuser")
    rid, vid = create_resume(app, uid)
    now = now_str()
    # 并发上限优先于重复检测：3 个 active（含 1 个同参 pending）
    for i in range(3):
        _insert_analysis(uid, rid, vid, status="pending", target_job="岗位X", jd_text="JD")
    res = analysis_service.create_task(uid, rid, vid, "岗位X", "JD")
    assert res.kind == "limit_exceeded" and "正在分析中" in res.message
    # 删除一条后不再占并发，但同参 pending 命中重复确认
    db.execute("UPDATE analysis SET is_deleted=1 WHERE id="
               "(SELECT MAX(id) FROM analysis WHERE user_id=?)", (uid,))
    res = analysis_service.create_task(uid, rid, vid, "岗位X", "JD")
    assert res.kind == "duplicate_confirm" and res.existing["status"] == "pending"
    assert res.existing["target_job"] == "岗位X"
    # 确认后绕过重复检查可创建
    res_ok = analysis_service.create_task(uid, rid, vid, "岗位X", "JD", confirm_duplicate=True)
    assert res_ok.kind == "created"

    # 新用户测各种重复窗口
    uid2 = create_user(app, "dupuser2")
    rid2, vid2 = create_resume(app, uid2)
    # failed 不触发重复
    _insert_analysis(uid2, rid2, vid2, status="failed", target_job="岗位Y", jd_text="",
                     created_at=now, finished_at=now)
    r = analysis_service.create_task(uid2, rid2, vid2, "岗位Y", "")
    assert r.kind == "created"
    # 本次创建的 pending 触发重复
    r2 = analysis_service.create_task(uid2, rid2, vid2, "岗位Y", "")
    assert r2.kind == "duplicate_confirm" and r2.existing["id"] == r.analysis_id
    # 标记成功且在 10 分钟内 -> 仍重复
    db.execute("UPDATE analysis SET status='success', finished_at=? WHERE id=?", (now, r.analysis_id))
    r3 = analysis_service.create_task(uid2, rid2, vid2, "岗位Y", "")
    assert r3.kind == "duplicate_confirm"
    # 超过 10 分钟 -> 不重复
    db.execute("UPDATE analysis SET finished_at='2020-01-01 00:00:00' WHERE id=?", (r.analysis_id,))
    r4 = analysis_service.create_task(uid2, rid2, vid2, "岗位Y", "", confirm_duplicate=True)
    assert r4.kind == "created"
    # 软删除的 pending 不算并发/重复
    db.execute("UPDATE analysis SET is_deleted=1 WHERE user_id=?", (uid2,))
    r5 = analysis_service.create_task(uid2, rid2, vid2, "岗位Z", "")
    assert r5.kind == "created"


# ══════════════════════════════════════════════════════════════════════════
# get_owned / get_status / retry / delete
# ══════════════════════════════════════════════════════════════════════════
def test_get_owned_and_status(app):
    uid = create_user(app, "statususer")
    other = create_user(app, "statususer2")
    rid, vid = create_resume(app, uid, title="状态简历")
    now = now_str()
    aid = _insert_analysis(uid, rid, vid, status="pending", target_job="岗位", created_at=now)
    row = analysis_service.get_owned(aid, uid)
    assert row["version_no"] == 1 and row["version_content"] and row["resume_title"] == "状态简历"
    with pytest.raises(NotFoundError):
        analysis_service.get_owned(aid, other)
    db.execute("UPDATE analysis SET is_deleted=1 WHERE id=?", (aid,))
    with pytest.raises(NotFoundError):
        analysis_service.get_owned(aid, uid)
    db.execute("UPDATE analysis SET is_deleted=0 WHERE id=?", (aid,))

    # pending
    st = analysis_service.get_status(aid, uid)
    assert st["id"] == aid and st["status"] == "pending"
    assert st["elapsed_seconds"] >= 0 and st["error_msg"] is None
    assert st["redirect_url"] is None and st["can_retry"] is False

    # processing：从 started_at 计算
    _insert_analysis(uid, rid, vid, status="processing", created_at=now,
                     started_at="2020-01-01 00:00:00", target_job="P")
    pid = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    st = analysis_service.get_status(pid, uid)
    assert st["status"] == "processing" and st["elapsed_seconds"] > 1000
    assert st["error_msg"] is None and st["redirect_url"] is None

    # success：finished - started；负数夹取为 0
    _insert_analysis(uid, rid, vid, status="success", target_job="S", score=88,
                     started_at="2026-12-01 10:00:00", finished_at="2026-12-01 10:00:30")
    sid = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    st = analysis_service.get_status(sid, uid)
    assert st["status"] == "success" and st["elapsed_seconds"] == 30
    assert st["redirect_url"] == f"/analysis/{sid}" and st["error_msg"] is None
    assert st["can_retry"] is False
    db.execute("UPDATE analysis SET started_at='2026-12-01 11:00:00', finished_at='2026-12-01 10:00:00' "
               "WHERE id=?", (sid,))
    assert analysis_service.get_status(sid, uid)["elapsed_seconds"] == 0

    # failed：error_msg / can_retry 受 max_retry 控制
    _insert_analysis(uid, rid, vid, status="failed", target_job="F", error_msg="失败原因",
                     retry_count=0, created_at="2020-01-01 00:00:00",
                     started_at="2020-01-01 00:00:01", finished_at="2020-01-01 00:00:05")
    fid = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    st = analysis_service.get_status(fid, uid)
    assert st["status"] == "failed" and st["error_msg"] == "失败原因"
    assert st["redirect_url"] is None and st["can_retry"] is True
    assert st["elapsed_seconds"] == 4
    db.execute("UPDATE analysis SET retry_count=3 WHERE id=?", (fid,))
    assert analysis_service.get_status(fid, uid)["can_retry"] is False
    # 时间字段非法 -> elapsed 0
    db.execute("UPDATE analysis SET status='failed', started_at='bad', finished_at='bad' WHERE id=?", (fid,))
    assert analysis_service.get_status(fid, uid)["elapsed_seconds"] == 0
    with pytest.raises(NotFoundError):
        analysis_service.get_status(fid, other)


def test_retry_task_and_delete_task(app, monkeypatch):
    uid = create_user(app, "retryuser")
    rid, vid = create_resume(app, uid)
    now = now_str()
    submitted = []
    monkeypatch.setattr(analysis_service.task_runner, "submit",
                        lambda aid: submitted.append(aid) or True)

    # 非失败不可重试
    aid_s = _insert_analysis(uid, rid, vid, status="success", target_job="S")
    with pytest.raises(BusinessError) as ei:
        analysis_service.retry_task(aid_s, uid)
    assert "只有失败的任务可以重试" in ei.value.message
    with pytest.raises(NotFoundError):
        analysis_service.retry_task(99999, uid)

    # 失败但达到重试上限
    aid_limit = _insert_analysis(uid, rid, vid, status="failed", target_job="L", retry_count=3)
    with pytest.raises(BusinessError) as ei:
        analysis_service.retry_task(aid_limit, uid)
    assert "重试次数已达上限" in ei.value.message

    # 并发上限已满
    aid_f = _insert_analysis(uid, rid, vid, status="failed", target_job="F", retry_count=1,
                             error_msg="旧错误", score=50, result_json="{}", llm_model="m",
                             started_at=now, finished_at=now)
    for i in range(3):
        _insert_analysis(uid, rid, vid, status="pending", target_job=f"P{i}")
    with pytest.raises(BusinessError) as ei:
        analysis_service.retry_task(aid_f, uid, ip="1.2.3.4")
    assert "正在分析中" in ei.value.message
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (aid_f,))["status"] == "failed"

    # 清理占位任务后重试成功
    db.execute("UPDATE analysis SET is_deleted=1 WHERE target_job LIKE 'P_' AND user_id=?", (uid,))
    out = analysis_service.retry_task(aid_f, uid, ip="1.2.3.4")
    assert out == {"analysis_id": aid_f, "retry_count": 2}
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid_f,))
    assert row["status"] == "pending" and row["retry_count"] == 2
    assert row["error_msg"] is None and row["started_at"] is None and row["finished_at"] is None
    assert row["result_json"] is None and row["score"] is None and row["llm_model"] is None
    assert submitted == [aid_f]
    log = db.query_one("SELECT * FROM operation_log WHERE action='analysis_retry' AND target_id=?",
                       (aid_f,))
    assert "第 2 次重试" in log["detail"] and log["ip"] == "1.2.3.4"

    # 删除
    analysis_service.delete_task(aid_s, uid, ip="5.5.5.5")
    assert db.query_one("SELECT is_deleted FROM analysis WHERE id=?", (aid_s,))["is_deleted"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='analysis_delete' AND target_id=?",
                       (aid_s,))
    assert log is not None and log["ip"] == "5.5.5.5"
    with pytest.raises(NotFoundError):
        analysis_service.delete_task(aid_s, uid)


# ══════════════════════════════════════════════════════════════════════════
# list_history / finders
# ══════════════════════════════════════════════════════════════════════════
def test_list_history_filters_and_finders(app):
    uid = create_user(app, "histuser")
    other = create_user(app, "histuser2")
    rid, vid = create_resume(app, uid, title="100%独特简历")
    rid_del, vid_del = create_resume(app, uid, title="已删简历")
    rid_o, vid_o = create_resume(app, other, title="他人简历")
    a1 = _insert_analysis(uid, rid, vid, status="success", target_job="数据分析", score=80,
                          created_at="2026-12-01 10:00:00", llm_model="m1")
    a2 = _insert_analysis(uid, rid, vid, status="failed", target_job="Java开发", score=None,
                          error_msg="err", created_at="2026-12-05 10:00:00")
    a3 = _insert_analysis(uid, rid, vid, status="success", target_job="前端开发", score=60,
                          created_at="2026-12-10 10:00:00")
    a4 = _insert_analysis(uid, rid, vid, status="success", target_job="数据分析", score=95,
                          created_at="2026-12-15 10:00:00", is_deleted=1)
    a5 = _insert_analysis(uid, rid_del, vid_del, status="success", target_job="隐藏岗位", score=70,
                          created_at="2026-12-12 10:00:00")
    _insert_analysis(other, rid_o, vid_o, status="success", target_job="他人岗位", score=99)
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid_del,))

    rows, info = analysis_service.list_history(uid)
    assert [r["id"] for r in rows] == [a3, a2, a1]
    assert info["total"] == 3 and info["page"] == 1 and info["pages"] == 1
    assert rows[0]["resume_title"] == "100%独特简历" and rows[0]["version_no"] == 1

    # 关键词匹配岗位或标题；% 转义
    rows, _ = analysis_service.list_history(uid, q="Java")
    assert [r["id"] for r in rows] == [a2]
    rows, _ = analysis_service.list_history(uid, q="100%")
    assert [r["id"] for r in rows] == [a3, a2, a1]
    rows, _ = analysis_service.list_history(uid, q="100_")
    assert rows == []
    # 状态过滤；非法状态忽略
    rows, _ = analysis_service.list_history(uid, status="failed")
    assert [r["id"] for r in rows] == [a2]
    rows, _ = analysis_service.list_history(uid, status="bad")
    assert len(rows) == 3
    # 评分区间（含端点）；min>max 自动交换；非法/越界忽略
    rows, _ = analysis_service.list_history(uid, score_min=60, score_max=80)
    assert [r["id"] for r in rows] == [a3, a1]
    rows, _ = analysis_service.list_history(uid, score_min=80, score_max=60)
    assert [r["id"] for r in rows] == [a3, a1]
    rows, _ = analysis_service.list_history(uid, score_min="abc", score_max="101")
    assert len(rows) == 3
    rows, _ = analysis_service.list_history(uid, score_min=90)
    assert rows == []  # 只有软删除的 95 与已删简历 70 之外
    # 日期过滤（含端点）；反序自动交换；非法忽略
    rows, _ = analysis_service.list_history(uid, date_from="2026-12-05", date_to="2026-12-10")
    assert [r["id"] for r in rows] == [a3, a2]
    rows, _ = analysis_service.list_history(uid, date_from="2026-12-10", date_to="2026-12-05")
    assert [r["id"] for r in rows] == [a3, a2]
    rows, _ = analysis_service.list_history(uid, date_from="bad", date_to="2026-12-01")
    assert [r["id"] for r in rows] == [a1]

    # finders
    latest = analysis_service.find_latest_for_resume(uid, rid)
    assert latest["target_job"] == "前端开发" and latest["jd_text"] == ""
    assert analysis_service.find_latest_for_resume(uid, 99999) is None
    assert analysis_service.find_latest_for_resume(other, rid) is None
    pre = analysis_service.find_for_prefill(a2, uid)
    assert pre["resume_id"] == rid and pre["version_id"] == vid and pre["target_job"] == "Java开发"
    assert analysis_service.find_for_prefill(a2, other) is None
    assert analysis_service.find_for_prefill(a4, uid) is None
    all_rows = analysis_service.get_resume_analyses(uid, rid)
    assert [r["id"] for r in all_rows] == [a3, a2, a1]
    assert "llm_model" in all_rows[0].keys() and "error_msg" in all_rows[0].keys()


# ══════════════════════════════════════════════════════════════════════════
# build_form_context
# ══════════════════════════════════════════════════════════════════════════
def test_build_form_context_branches(app):
    uid = create_user(app, "formuser")
    other = create_user(app, "formuser2")
    empty = analysis_service.build_form_context(uid)
    assert empty["has_resumes"] is False and empty["resume_options"] == []
    assert empty["selected_resume_id"] is None and empty["selected_version_id"] is None
    assert empty["target_job"] == "" and empty["jd_text"] == ""
    assert len(empty["jobs_grouped"]["builtin"]) == 6

    r1, v1 = create_resume(app, uid, title="简历1")
    r2, v2 = create_resume(app, uid, title="简历2")
    edit = version_service.edit_to_new_version(r1, uid,
                                               "姓名：测试用户\n教育背景\n某大学计算机专业本科。\n技能\nPython、SQL。")
    v1_new = edit["version_id"]
    # 编辑会刷新 updated_at，之后重设时间以控制默认排序
    db.execute("UPDATE resume SET updated_at=? WHERE id=?", ("2026-01-01 00:00:00", r1))
    db.execute("UPDATE resume SET updated_at=? WHERE id=?", ("2026-02-01 00:00:00", r2))

    # 默认：第一份（updated_at 最新），岗位/JD 为空
    ctx = analysis_service.build_form_context(uid)
    assert ctx["has_resumes"] is True
    assert ctx["selected_resume_id"] == r2 and ctx["selected_version_id"] == v2
    assert ctx["target_job"] == "" and ctx["jd_text"] == ""
    assert [r["resume"]["id"] for r in ctx["resume_options"]] == [r2, r1]
    assert [v["version_no"] for v in ctx["resume_map"][r1]["versions"]] == [2, 1]

    # form 提交回填：非法 version 回落 current；非法 resume 保持空但保留文本
    form = {"resume_id": str(r1), "version_id": "99999", "target_job": " 岗位 ",
            "jd_text": "JD", "job_template_id": "8", "template_scope": "builtin"}
    ctx = analysis_service.build_form_context(uid, form=form)
    assert ctx["selected_resume_id"] == r1 and ctx["selected_version_id"] == v1_new
    assert ctx["target_job"] == " 岗位 " and ctx["jd_text"] == "JD"
    assert ctx["selected_job_template_id"] == "8" and ctx["selected_template_scope"] == "builtin"
    form2 = {"resume_id": str(r1), "version_id": str(v1), "target_job": "T", "jd_text": ""}
    ctx = analysis_service.build_form_context(uid, form=form2)
    assert ctx["selected_version_id"] == v1
    ctx = analysis_service.build_form_context(uid, form={"resume_id": "99999", "target_job": "T"})
    assert ctx["selected_resume_id"] is None and ctx["target_job"] == "T"

    # analysis_id 预填优先
    aid = _insert_analysis(uid, r1, v1, status="success", target_job="预填岗位", jd_text="预填JD")
    ctx = analysis_service.build_form_context(uid, analysis_id=str(aid), resume_id=r2)
    assert ctx["selected_resume_id"] == r1 and ctx["selected_version_id"] == v1
    assert ctx["target_job"] == "预填岗位" and ctx["jd_text"] == "预填JD"
    # 无效 analysis_id 落入 resume_id 分支
    ctx = analysis_service.build_form_context(uid, analysis_id="99999", resume_id=r1,
                                              version_id=v1)
    assert ctx["selected_resume_id"] == r1 and ctx["selected_version_id"] == v1
    assert ctx["target_job"] == "预填岗位" and ctx["jd_text"] == "预填JD"
    # 无效 analysis_id 且无 resume_id -> 默认第一份
    ctx = analysis_service.build_form_context(uid, analysis_id="abc")
    assert ctx["selected_resume_id"] == r2

    # resume_id 预填：使用该简历最近一次分析的岗位/JD
    ctx = analysis_service.build_form_context(uid, resume_id=str(r1), version_id="bad")
    assert ctx["selected_resume_id"] == r1 and ctx["selected_version_id"] == v1_new
    assert ctx["target_job"] == "预填岗位" and ctx["jd_text"] == "预填JD"
    # 显式传入无效/不属于自己的 resume_id -> 不选中任何简历，岗位/JD 为空
    ctx = analysis_service.build_form_context(uid, resume_id="99999")
    assert ctx["selected_resume_id"] is None and ctx["selected_version_id"] is None
    assert ctx["target_job"] == "" and ctx["jd_text"] == ""
    rid_o, vid_o = create_resume(app, other)
    ctx = analysis_service.build_form_context(uid, resume_id=str(rid_o))
    assert ctx["selected_resume_id"] is None and ctx["target_job"] == ""


# ══════════════════════════════════════════════════════════════════════════
# _load_bundle / _mark_failed / _log_llm_error / run_task
# ══════════════════════════════════════════════════════════════════════════
def test_load_bundle_and_mark_failed_and_log(app, monkeypatch):
    uid = create_user(app, "bundleuser")
    rid, vid = create_resume(app, uid)
    active = db.query_one("SELECT * FROM prompt_template WHERE name=? AND is_active=1",
                          (__import__("core.seed", fromlist=["DEFAULT_PROMPT_NAME"]).DEFAULT_PROMPT_NAME,))
    assert active is not None
    aid = _insert_analysis(uid, rid, vid, prompt_template_id=active["id"], target_job="岗位")
    bundle = analysis_service._load_bundle(aid)
    assert bundle["prompt_content"] == active["content"]
    assert bundle["version_content"]
    assert bundle["max_chars"] == config_manager.get("llm.max_resume_chars")
    assert bundle["task_timeout"] == config_manager.get("llm.task_timeout")
    assert bundle["llm"]["model"] == config_manager.get("llm.model")

    # prompt_template_id 为空 -> 回退到当前启用提示词
    db.execute("UPDATE analysis SET prompt_template_id=NULL WHERE id=?", (aid,))
    assert analysis_service._load_bundle(aid)["prompt_content"] == active["content"]
    # 禁用所有启用提示词，且引用一个空内容模板 -> prompt_content None
    db.execute("UPDATE prompt_template SET is_active=0")
    cur = db.execute("INSERT INTO prompt_template(name,content,version,is_active,created_at,updated_at) "
                     "VALUES ('empty','',1,0,datetime('now'),datetime('now'))")
    db.execute("UPDATE analysis SET prompt_template_id=? WHERE id=?", (cur.lastrowid, aid))
    # 空字符串在 LEFT JOIN 中仍为 ''，not bundle.get 触发回退；active 无 -> None
    b2 = analysis_service._load_bundle(aid)
    assert b2["prompt_content"] is None
    db.execute("UPDATE prompt_template SET is_active=1 WHERE id=?", (active["id"],))

    # 已删除 / 不存在
    assert analysis_service._load_bundle(99999) is None
    db.execute("UPDATE analysis SET is_deleted=1 WHERE id=?", (aid,))
    assert analysis_service._load_bundle(aid) is None
    db.execute("UPDATE analysis SET is_deleted=0 WHERE id=?", (aid,))
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    assert analysis_service._load_bundle(aid) is None
    db.execute("UPDATE resume SET is_deleted=0 WHERE id=?", (rid,))

    # _mark_failed
    aid_proc = _insert_analysis(uid, rid, vid, status="processing")
    analysis_service._mark_failed(aid_proc, "错误X")
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid_proc,))
    assert row["status"] == "failed" and row["error_msg"] == "错误X" and row["finished_at"]
    aid_pending = _insert_analysis(uid, rid, vid, status="pending")
    analysis_service._mark_failed(aid_pending, "不应写入")
    assert db.query_one("SELECT status,error_msg FROM analysis WHERE id=?",
                        (aid_pending,))["status"] == "pending"
    aid_del = _insert_analysis(uid, rid, vid, status="processing", is_deleted=1)
    analysis_service._mark_failed(aid_del, "不应写入")
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (aid_del,))["status"] == "processing"

    # _log_llm_error 级别
    calls = []
    monkeypatch.setattr(analysis_service.logger, "log", lambda level, msg, *args: calls.append(level))
    for cat, level in ((llm_client.CATEGORY_AUTH, 40), (llm_client.CATEGORY_RATE_LIMIT, 40),
                       (llm_client.CATEGORY_BAD_REQUEST, 40), (llm_client.CATEGORY_NETWORK, 30),
                       (llm_client.CATEGORY_TIMEOUT, 30), (llm_client.CATEGORY_UPSTREAM, 30)):
        exc = llm_client.LLMError(cat, "msg", detail="d")
        analysis_service._log_llm_error(1, 1, exc)
        assert calls[-1] == level


def test_run_task_guard_branches(app, monkeypatch):
    uid = create_user(app, "runtaskuser")
    rid, vid = create_resume(app, uid)

    # 不存在 / 非 pending 不执行
    analysis_service.run_task(99999)
    aid_s = _insert_analysis(uid, rid, vid, status="success", target_job="S", score=80)
    analysis_service.run_task(aid_s)
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (aid_s,))["status"] == "success"

    # 简历删除导致 bundle 为空 -> 数据异常
    aid1 = _insert_analysis(uid, rid, vid, status="pending", target_job="J")
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    analysis_service.run_task(aid1)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid1,))
    assert row["status"] == "failed" and row["error_msg"] == "分析任务数据异常，请重试"
    db.execute("UPDATE resume SET is_deleted=0 WHERE id=?", (rid,))

    # 提示词缺失 -> 数据异常
    aid2 = _insert_analysis(uid, rid, vid, status="pending", target_job="J",
                            prompt_template_id=None)
    db.execute("UPDATE prompt_template SET is_active=0")
    analysis_service.run_task(aid2)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid2,))
    assert row["status"] == "failed" and row["error_msg"] == "分析任务数据异常，请重试"
    active_id = db.query_one("SELECT id FROM prompt_template ORDER BY id LIMIT 1")["id"]
    db.execute("UPDATE prompt_template SET is_active=1 WHERE id=?", (active_id,))

    # 模型未配置
    monkeypatch.setattr(analysis_service.config_manager, "get_llm_snapshot",
                        lambda: {"base_url": "https://x", "api_key": "", "model": "m",
                                 "temperature": 0.4, "timeout": 10, "task_timeout": 30,
                                 "max_resume_chars": 8000})
    aid3 = _insert_analysis(uid, rid, vid, status="pending", target_job="J")
    analysis_service.run_task(aid3)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid3,))
    assert row["status"] == "failed" and row["error_msg"] == "模型服务未配置，请联系管理员"

    # 任务总时限已到 -> 超时失败且不调用模型
    calls = []
    monkeypatch.setattr(analysis_service.config_manager, "get_llm_snapshot",
                        lambda: {"base_url": "https://x", "api_key": "sk-12345678", "model": "m",
                                 "temperature": 0.4, "timeout": 10, "task_timeout": 30,
                                 "max_resume_chars": 8000})
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: calls.append(1))
    aid4 = _insert_analysis(uid, rid, vid, status="pending", target_job="J")
    # t0=1000，deadline=1030；循环内已到 1030，remaining=0 <= 1 触发超时
    seq = iter([1000.0, 1030.0])
    monkeypatch.setattr(analysis_service.time, "monotonic", lambda: next(seq, 2000.0))
    analysis_service.run_task(aid4)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid4,))
    assert row["status"] == "failed" and row["error_msg"] == "分析超时，请重试"
    assert calls == []

    # 未预期异常
    aid5 = _insert_analysis(uid, rid, vid, status="pending", target_job="J")
    monkeypatch.setattr(analysis_service, "_load_bundle",
                        lambda aid: (_ for _ in ()).throw(RuntimeError("boom")))
    analysis_service.run_task(aid5)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid5,))
    assert row["status"] == "failed" and row["error_msg"] == "分析失败，请重试"


def test_run_task_truncation_kwargs_retry_and_race(app, monkeypatch):
    uid = create_user(app, "runtaskuser2")
    long_content = "字" * 1500
    rid, vid = create_resume(app, uid, content=long_content)
    snap = {"base_url": "https://api.test", "api_key": "sk-abcdefgh1234", "model": "m1",
            "temperature": 0.3, "timeout": 40, "task_timeout": 180, "max_resume_chars": 1000}
    monkeypatch.setattr(analysis_service.config_manager, "get_llm_snapshot", lambda: dict(snap))
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)

    calls = []

    def fake_chat(messages, **kwargs):
        calls.append((messages, kwargs))
        return _Resp(result_text(), model="real-model")

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    aid = _insert_analysis(uid, rid, vid, status="pending", target_job="数据分析师", jd_text="JD")
    analysis_service.run_task(aid)
    fb = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert fb["status"] == "success" and fb["score"] == 78 and fb["llm_model"] == "real-model"
    assert fb["error_msg"] is None and fb["started_at"] and fb["finished_at"]
    assert len(calls) == 1
    messages, kwargs = calls[0]
    assert kwargs["base_url"] == "https://api.test" and kwargs["model"] == "m1"
    assert kwargs["api_key"] == "sk-abcdefgh1234" and kwargs["temperature"] == 0.3
    assert kwargs["timeout"] <= 40
    user_msg = messages[1]["content"]
    assert "目标岗位：数据分析师" in user_msg and "岗位描述(JD)：\nJD" in user_msg
    resume_part = user_msg.split("\n简历原文：\n", 1)[1]
    assert len(resume_part) == 1000 and resume_part == "字" * 1000

    # 第一次可重试网络错误，第二次成功
    calls2 = []

    def fake_chat_retry(messages, **kwargs):
        calls2.append(1)
        if len(calls2) == 1:
            raise llm_client.LLMError(llm_client.CATEGORY_NETWORK, llm_client.MSG_TIMEOUT,
                                      retryable=True, detail="x")
        return _Resp(result_text(), model="m2")

    monkeypatch.setattr(llm_client, "chat", fake_chat_retry)
    aid2 = _insert_analysis(uid, rid, vid, status="pending", target_job="岗位")
    analysis_service.run_task(aid2)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid2,))
    assert row["status"] == "success" and row["llm_model"] == "m2" and len(calls2) == 2

    # 执行过程中被巡检置失败 -> 结果写回被丢弃
    def fake_chat_race(messages, **kwargs):
        db.execute("UPDATE analysis SET status='failed', error_msg='巡检失败' WHERE id=?", (aid3,))
        return _Resp(result_text(), model="m3")

    monkeypatch.setattr(llm_client, "chat", fake_chat_race)
    aid3 = _insert_analysis(uid, rid, vid, status="pending", target_job="岗位")
    analysis_service.run_task(aid3)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid3,))
    assert row["status"] == "failed" and row["error_msg"] == "巡检失败"
    assert row["result_json"] is None and row["score"] is None
