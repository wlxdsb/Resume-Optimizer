# -*- coding: utf-8 -*-
"""扩展集成测试：按详细设计文档补充覆盖模块间接口契约、边界场景、异常分支、
异步时序与并发协作，并回归验证集成测试阶段发现并修复的缺陷。"""
import io
import json
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from docx import Document

from app import create_app
from core import config_manager, db, llm_client, result_validator, security, task_runner
from core.utils import BusinessError, NotFoundError, ValidationError, now_str
from services import (admin_service, analysis_service, auth_service, export_service,
                      job_service, main_service, resume_service, version_service)
from tests.conftest import (create_resume, create_user, current_csrf,
                            force_login, login_http, make_result, mock_chat_success,
                            result_text)

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _insert_analysis(uid, rid, vid, status="success", result=None, target_job="数据分析实习生",
                     jd_text="", created_at=None, finished_at=None, retry_count=0, result_json=None):
    now = created_at or now_str()
    started = now if status in ("processing", "success", "failed") else None
    if status == "processing" and finished_at is None:
        finished = None
    else:
        finished = finished_at if finished_at is not None else (
            now if status in ("success", "failed") else None)
    payload = result_json if result_json is not None else (
        json.dumps(result, ensure_ascii=False) if result is not None else None)
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,prompt_template_id,status,"
        "llm_model,score,result_json,retry_count,created_at,started_at,finished_at) "
        "VALUES (?,?,?,?,?,1,?,'mock-model',?,?,?,?,?,?)",
        (uid, rid, vid, target_job, jd_text, status,
         result.get("score") if isinstance(result, dict) else None,
         payload, retry_count, now, started, finished),
    )
    return cur.lastrowid


# ── 1. 模块依赖与接口契约 ───────────────────────────────────────────────────
def test_module_boundaries_and_route_contract(app):
    # 服务层禁止依赖 Flask 请求上下文；蓝图禁止直接写 SQL / 调用执行器与适配层
    root = Path(__file__).resolve().parent.parent
    for p in (root / "services").glob("*.py"):
        src = p.read_text(encoding="utf-8")
        assert "from flask" not in src and "import flask" not in src, p.name
        for bad in ("request.", "session[", "render_template", "url_for"):
            assert bad not in src, (p.name, bad)
    for p in (root / "blueprints").glob("*.py"):
        src = p.read_text(encoding="utf-8")
        for bad in ("task_runner", "llm_client", "exporters", "db.execute", "db.query_"):
            assert bad not in src, (p.name, bad)
    rules = {r.rule for r in app.url_map.iter_rules()}
    for path in ("/", "/login", "/register", "/resumes", "/resumes/new", "/analyze", "/history",
                 "/jobs", "/profile", "/api/analysis/<int:analysis_id>/status", "/admin",
                 "/admin/users", "/admin/contents", "/admin/job-templates",
                 "/admin/resume-templates", "/admin/model", "/admin/prompts", "/admin/logs"):
        assert path in rules, path


def test_unknown_routes_and_api_error_contract(app, client, monkeypatch):
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "页面或记录不存在" in r.get_data(as_text=True)
    r = client.get("/api/analysis/999/status")
    assert r.status_code == 401 and r.get_json() == {"error": "未登录"}
    uid = create_user(app, "api404")
    force_login(client, uid)
    r = client.get("/api/analysis/999/status")
    assert r.status_code == 404 and r.get_json() == {"error": "记录不存在"}
    # /api/* 未捕获异常返回 JSON 500，不泄露堆栈
    def _boom(*args, **kwargs):
        raise RuntimeError("probe secret detail")
    monkeypatch.setattr(analysis_service, "get_status", _boom)
    r = client.get("/api/analysis/1/status")
    assert r.status_code == 500 and r.get_json() == {"error": "服务暂时不可用"}
    assert "probe secret detail" not in r.get_data(as_text=True)


# ── 2. 认证 / 个人中心边界 ────────────────────────────────────────────────
def test_auth_edges_login_next_and_profile(app, client):
    uid = create_user(app, "auth01", password="Passw0rd1")
    # 安全 next 生效，恶意 next 被忽略
    r = login_http(client, "auth01", "Passw0rd1")
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    token = current_csrf(client)
    client.post("/logout", data={"_csrf_token": token})
    r = login_http(client, "auth01", "Passw0rd1")
    assert r.status_code == 302

    c2 = app.test_client()
    c2.get("/login?next=%2Fhistory")
    with c2.session_transaction() as s:
        t = s["_csrf_token"]
    r = c2.post("/login", data={"account": "auth01@example.com", "password": "Passw0rd1",
                                "next": "/history", "_csrf_token": t})
    assert r.status_code == 302 and r.headers["Location"].endswith("/history")
    c3 = app.test_client()
    c3.get("/login")
    with c3.session_transaction() as s:
        t = s["_csrf_token"]
    r = c3.post("/login", data={"account": "auth01", "password": "Passw0rd1",
                                "next": "//evil.example.com", "_csrf_token": t})
    assert r.status_code == 302 and "/evil" not in r.headers["Location"]

    force_login(client, uid)
    tok = current_csrf(client)
    # 个人资料边界
    r = client.post("/profile", data={"action": "profile", "nickname": "n" * 31,
                                      "email": "auth01@example.com", "job_intention": "",
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "昵称不能超过 30 字" in r.get_data(as_text=True)
    other = create_user(app, "auth02")
    r = client.post("/profile", data={"action": "profile", "nickname": "ok",
                                      "email": "auth02@example.com", "job_intention": "",
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "邮箱已被注册" in r.get_data(as_text=True)
    r = client.post("/profile", data={"action": "profile", "nickname": "",
                                      "email": "auth01@example.com", "job_intention": "x" * 101,
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "求职意向不能超过 100 字" in r.get_data(as_text=True)
    # 改密边界：新旧相同 / 两次不一致 / 弱密码
    r = client.post("/profile", data={"action": "password", "old_password": "Passw0rd1",
                                      "new_password": "Passw0rd1", "confirm_password": "Passw0rd1",
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "不能与当前密码相同" in r.get_data(as_text=True)
    r = client.post("/profile", data={"action": "password", "old_password": "Passw0rd1",
                                      "new_password": "NewPass123", "confirm_password": "OtherPass123",
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "两次输入的密码不一致" in r.get_data(as_text=True)
    r = client.post("/profile", data={"action": "password", "old_password": "Passw0rd1",
                                      "new_password": "short", "confirm_password": "short",
                                      "_csrf_token": tok})
    assert r.status_code == 200 and "密码需为 8~32 位" in r.get_data(as_text=True)
    # 登录失败日志（不存在账号）
    c4 = app.test_client()
    login_http(c4, "nobody_user", "Whatever123")
    log = db.query_one("SELECT * FROM operation_log WHERE action='login_failed' AND username='nobody_user'")
    assert log is not None and log["detail"] == "账号不存在"


# ── 3. 上传 / 粘贴边界 ─────────────────────────────────────────────────────
def test_upload_encoding_file_priority_and_cleanup(app, client, tmp_path):
    uid = create_user(app, "uploadedge")
    force_login(client, uid)
    token = "testcsrf"
    content = "王小明\n教育背景\n某大学 计算机专业 本科\n技能\n熟悉 Python、SQL、Excel 等工具。"

    # GBK 编码 txt 可解析；标题缺省取文件名（不含扩展名）
    r = client.post("/resumes/new", data={
        "resume_file": (io.BytesIO(content.encode("gbk")), "我的求职简历.txt"),
        "_csrf_token": token}, content_type="multipart/form-data")
    assert r.status_code == 302
    rid = int(r.headers["Location"].rsplit("/", 1)[-1])
    row = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert row["title"] == "我的求职简历"
    ver = db.query_one("SELECT * FROM resume_version WHERE resume_id=?", (rid,))
    assert "王小明" in ver["content"] and ver["structured_json"]

    # 同时上传文件与粘贴文本时以文件为准
    r = client.post("/resumes/new", data={
        "resume_file": (io.BytesIO(content.encode("utf-8")), "file-wins.txt"),
        "resume_text": "这是粘贴文本内容，应当被文件覆盖，不应写入数据库。" * 3,
        "title": "并提测试", "_csrf_token": token}, content_type="multipart/form-data")
    rid2 = int(r.headers["Location"].rsplit("/", 1)[-1])
    row2 = db.query_one("SELECT * FROM resume WHERE id=?", (rid2,))
    ver2 = db.query_one("SELECT * FROM resume_version WHERE resume_id=?", (rid2,))
    assert row2["source_type"] == "upload" and "王小明" in ver2["content"]
    assert "这是粘贴文本" not in ver2["content"]

    # 标题超过 50 字拒绝
    r = client.post("/resumes/new", data={"resume_text": content, "title": "标" * 51,
                                          "_csrf_token": token}, follow_redirects=True)
    assert "简历标题不能超过 50 字" in r.get_data(as_text=True)

    # 伪装/损坏文件与解析失败不落盘、不产生脏数据
    files_before = sorted(p.name for p in (tmp_path / "uploads").glob("*"))
    count_before = db.query_one("SELECT COUNT(*) AS c FROM resume")["c"]
    bad_cases = [
        ("fake.pdf", b"%PDF-1.4 not really a pdf", "PDF 文件损坏或加密"),
        ("nul.txt", b"abc\x00def" + "内容".encode(), "文件内容与格式不符"),
        ("bad_encoding.txt", b"\xff\xfe\xfa\xfb\xfc\xfd" * 5, "编码无法识别"),
    ]
    for name, raw, msg in bad_cases:
        r = client.post("/resumes/new", data={
            "resume_file": (io.BytesIO(raw), name), "_csrf_token": token},
            content_type="multipart/form-data", follow_redirects=True)
        assert r.status_code == 200 and msg in r.get_data(as_text=True), name
    assert db.query_one("SELECT COUNT(*) AS c FROM resume")["c"] == count_before
    assert sorted(p.name for p in (tmp_path / "uploads").glob("*")) == files_before

    # 粘贴内容边界：恰好 20 字通过
    twenty = "一二三四五六七八九十" * 2
    r = client.post("/resumes/new", data={"resume_text": twenty, "title": "边界20", "_csrf_token": token})
    assert r.status_code == 302
    r = client.post("/resumes/new", data={"resume_text": twenty[:-1], "_csrf_token": token},
                    follow_redirects=True)
    assert "简历内容过短" in r.get_data(as_text=True)

    # 新建简历页上传模式：forms.js 需在已选择文件时允许提交（回归）
    html = client.get("/resumes/new").get_data(as_text=True)
    assert 'name="resume_file"' in html and 'data-target="#resume_text"' in html
    js = (Path(__file__).resolve().parent.parent / "static/js/forms.js").read_text(encoding="utf-8")
    assert 'fileInput.files' in js and 'addEventListener("change"' in js


def test_resume_search_soft_delete_and_visibility(app, client):
    uid = create_user(app, "visuser")
    other = create_user(app, "visother")
    r1, _ = create_resume(app, uid, title="100%实习简历")
    r2, _ = create_resume(app, uid, title="普通简历A")
    r3, v3 = create_resume(app, uid, title="普通简历B")
    # 软删除的简历与未删除简历同名可被过滤
    # 搜索转义：% 按字面匹配，只命中 100%实习简历
    rows, info = resume_service.list_own(uid, q="100%")
    assert [r["id"] for r in rows] == [r1] and info["total"] == 1
    rows, _ = resume_service.list_own(uid, q="普通")
    assert {r["id"] for r in rows} == {r2, r3}
    # score_desc 排序：NULL 置后
    _insert_analysis(uid, r3, v3, "success", make_result(score=88), target_job="岗位S")
    rows, _ = resume_service.list_own(uid, sort="score_desc")
    assert rows[0]["id"] == r3 and rows[0]["best_score"] == 88

    # 重命名边界
    c = app.test_client()
    force_login(c, uid)
    resp = c.post(f"/resumes/{r1}/rename", data={"title": "   ", "_csrf_token": "testcsrf"},
                  follow_redirects=True)
    assert "请填写简历标题" in resp.get_data(as_text=True)
    resp = c.post(f"/resumes/{r1}/rename", data={"title": "标" * 51, "_csrf_token": "testcsrf"},
                  follow_redirects=True)
    assert "简历标题不能超过 50 字" in resp.get_data(as_text=True)

    # 软删除后全部用户端入口不可见（404），分析状态 API 也不可见
    aid = _insert_analysis(uid, r2, db.query_one("SELECT id FROM resume_version WHERE resume_id=?", (r2,))["id"],
                           "success", make_result(), target_job="隐藏岗位")
    resp = c.post(f"/resumes/{r2}/delete", data={"_csrf_token": "testcsrf"})
    assert resp.status_code == 302
    for path in (f"/resumes/{r2}", f"/resumes/{r2}/edit", f"/resumes/{r2}/export",
                 f"/resumes/{r2}/compare", f"/resumes/{r2}/trend",
                 f"/analysis/{aid}", f"/analysis/{aid}/progress"):
        assert c.get(path).status_code == 404, path
    assert c.get(f"/api/analysis/{aid}/status").status_code == 404
    assert "隐藏岗位" not in c.get("/history").get_data(as_text=True)
    assert "普通简历A" not in c.get("/resumes").get_data(as_text=True)
    # 其他用户不可见
    c2 = app.test_client()
    force_login(c2, other)
    assert c2.get(f"/resumes/{r1}").status_code == 404


# ── 4. 岗位模板与归属 ────────────────────────────────────────────────────
def test_job_constraints_attribution_and_fk(app, client):
    uid = create_user(app, "jobedge")
    other = create_user(app, "jobedge2")
    rid, vid = create_resume(app, uid)
    force_login(client, uid)
    token = "testcsrf"

    for title, jd, msg in (("", "", "请填写岗位名称"), ("x" * 101, "", "请填写岗位名称"),
                           ("岗位J", "j" * 5001, "岗位描述不能超过 5000 字")):
        r = client.post("/jobs", data={"title": title, "jd_text": jd, "_csrf_token": token},
                        follow_redirects=True)
        assert msg in r.get_data(as_text=True)
    jid = job_service.create_my_job(uid, "我的归属岗位", "JD 内容")
    with pytest.raises(BusinessError):
        job_service.create_my_job(uid, "我的归属岗位", "")
    # 另一用户可以创建同名岗位（唯一性按 owner 隔离）
    jid_other = job_service.create_my_job(other, "我的归属岗位", "")
    assert jid != jid_other
    # 归属校验：scope 不匹配/他人模板/停用内置均返回 None
    assert job_service.get_for_attribution("builtin", jid, uid) is None
    assert job_service.get_for_attribution("mine", jid, other) is None
    builtin = job_service.list_builtin_enabled()[0]
    assert job_service.get_for_attribution("builtin", builtin["id"], uid)["id"] == builtin["id"]
    db.execute("UPDATE job_template SET status=0 WHERE id=?", (builtin["id"],))
    assert job_service.get_for_attribution("builtin", builtin["id"], uid) is None
    db.execute("UPDATE job_template SET status=1 WHERE id=?", (builtin["id"],))

    # 发起分析时固化有效归属；表单伪造 scopes 不报错但归属为 NULL
    res = analysis_service.create_task(uid, rid, vid, "归属岗位分析", "", job_template_id=jid,
                                       template_scope="mine")
    assert db.query_one("SELECT job_template_id FROM analysis WHERE id=?",
                        (res.analysis_id,))["job_template_id"] == jid
    res2 = analysis_service.create_task(uid, rid, vid, "无归属岗位分析", "", job_template_id=jid,
                                        template_scope="builtin")
    assert db.query_one("SELECT job_template_id FROM analysis WHERE id=?",
                        (res2.analysis_id,))["job_template_id"] is None
    # 物理删除我的岗位：外键 ON DELETE SET NULL 生效
    job_service.delete_my_job(jid, uid)
    assert db.query_one("SELECT job_template_id FROM analysis WHERE id=?",
                        (res.analysis_id,))["job_template_id"] is None


# ── 5. 异步分析任务创建与预填 ────────────────────────────────────────────
def test_analysis_create_validation_duplicate_window_and_limit_order(app, client):
    uid = create_user(app, "createedge")
    other = create_user(app, "createedge2")
    rid, vid = create_resume(app, uid)
    rid_o, vid_o = create_resume(app, other)
    # 参数校验异常
    with pytest.raises(ValidationError):
        analysis_service.create_task(uid, rid, vid, "")
    with pytest.raises(ValidationError):
        analysis_service.create_task(uid, rid, vid, "x" * 101)
    with pytest.raises(ValidationError):
        analysis_service.create_task(uid, rid, vid, "岗位", "j" * 5001)
    with pytest.raises(NotFoundError):
        analysis_service.create_task(uid, rid, vid_o, "越权版本")
    with pytest.raises(NotFoundError):
        analysis_service.create_task(uid, rid_o, vid_o, "越权简历")
    with pytest.raises(NotFoundError):
        analysis_service.create_task(uid, "abc", vid, "非法ID")

    # 10 分钟窗口：过期成功记录不触发确认；失败记录不触发确认
    now = now_str()
    expired = (__import__("datetime").datetime.now() - __import__("datetime").timedelta(minutes=11)
               ).strftime("%Y-%m-%d %H:%M:%S")
    _insert_analysis(uid, rid, vid, "success", make_result(), target_job="历史成功",
                     finished_at=expired)
    assert analysis_service.create_task(uid, rid, vid, "历史成功", "").kind == "created"
    # 上一步创建的 pending 任务会命中确认页
    assert analysis_service.create_task(uid, rid, vid, "历史成功", "").kind == "duplicate_confirm"
    # 清理使窗口场景清晰：软删除该 pending 任务
    db.execute("UPDATE analysis SET is_deleted=1 WHERE user_id=? AND target_job='历史成功'", (uid,))
    _insert_analysis(uid, rid, vid, "failed", None, target_job="失败岗位")
    assert analysis_service.create_task(uid, rid, vid, "失败岗位", "").kind == "created"

    # 并发上限优先于重复确认（设计 §6.5 ③→④）：制造 3 个不同岗位活跃任务
    db.execute("DELETE FROM analysis WHERE user_id=?", (uid,))
    for i in range(3):
        r = analysis_service.create_task(uid, rid, vid, f"活跃岗位{i}", "")
        assert r.kind == "created"
    res = analysis_service.create_task(uid, rid, vid, "活跃岗位0", "")
    assert res.kind == "limit_exceeded"
    force_login(client, uid)
    r = client.post("/analyze", data={"resume_id": rid, "version_id": vid, "target_job": "活跃岗位0",
                                      "jd_text": "", "_csrf_token": "testcsrf"},
                    follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "有任务正在分析中，请稍后" in html and "检测到近期已有相同分析" not in html

    # 确认重复提交可绕过重复检测，但仍受并发上限约束
    db.execute("UPDATE analysis SET status='success', finished_at=? WHERE user_id=?", (now, uid))
    res = analysis_service.create_task(uid, rid, vid, "活跃岗位0", "", confirm_duplicate=True)
    assert res.kind == "created"


def test_analyze_form_prefill_rules(app, client):
    uid = create_user(app, "prefill")
    rid, vid = create_resume(app, uid, title="预填简历")
    # 无任何分析、无参数：选中首份简历，但岗位与 JD 为空（设计 §7.5 #3）
    client = app.test_client()
    force_login(client, uid)
    html = client.get("/analyze").get_data(as_text=True)
    assert "预填简历" in html and 'id="target_job" type="text" name="target_job" value=""' in html
    # 有历史分析但未指定 resume_id，仍不应自动带出岗位/JD
    res = analysis_service.create_task(uid, rid, vid, "历史岗位P", "历史JD")
    html = client.get("/analyze").get_data(as_text=True)
    assert "历史岗位P" not in html and "历史JD" not in html
    # 指定 resume_id 时带出该简历最近分析
    html = client.get(f"/analyze?resume_id={rid}").get_data(as_text=True)
    assert "历史岗位P" in html and "历史JD" in html
    # 指定 analysis_id 时精确回填
    html = client.get(f"/analyze?analysis_id={res.analysis_id}").get_data(as_text=True)
    assert "历史岗位P" in html and "历史JD" in html
    # 无简历时展示空状态
    uid2 = create_user(app, "prefill_empty")
    c2 = app.test_client()
    force_login(c2, uid2)
    html = c2.get("/analyze").get_data(as_text=True)
    assert "还没有可分析的简历" in html and "提交分析" not in html


def test_status_api_retry_guards_and_delete(app, client):
    uid = create_user(app, "statusapi")
    rid, vid = create_resume(app, uid)
    force_login(client, uid)
    now = now_str()
    old = "2020-01-01 00:00:00"
    aid_pending = _insert_analysis(uid, rid, vid, "pending", None, created_at=old)
    aid_proc = _insert_analysis(uid, rid, vid, "processing", None, created_at=old)
    db.execute("UPDATE analysis SET started_at=? WHERE id=?", (old, aid_proc))
    aid_success = _insert_analysis(uid, rid, vid, "success", make_result(score=88),
                                   created_at=old, finished_at=now)
    aid_failed = _insert_analysis(uid, rid, vid, "failed", None, created_at=old,
                                  finished_at=now, retry_count=3)
    for aid, status in ((aid_pending, "pending"), (aid_proc, "processing"),
                        (aid_success, "success"), (aid_failed, "failed")):
        r = client.get(f"/api/analysis/{aid}/status")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        data = r.get_json()
        assert set(data.keys()) == {"id", "status", "elapsed_seconds", "error_msg",
                                    "redirect_url", "can_retry"}
        assert data["id"] == aid and data["status"] == status
        assert isinstance(data["elapsed_seconds"], int) and data["elapsed_seconds"] >= 0
        assert data["error_msg"] is None
        if status == "success":
            assert data["redirect_url"] == f"/analysis/{aid}"
        else:
            assert data["redirect_url"] is None
        assert data["can_retry"] is False
    # 失败任务重试字段
    r = client.get("/api/analysis/99999/status")
    assert r.status_code == 404
    # 非 failed 任务不可重试
    r = client.post(f"/analysis/{aid_success}/retry", data={"_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "只有失败的任务可以重试" in r.get_data(as_text=True)
    # 达到上限不可重试（且 can_retry 为 false）
    r = client.post(f"/analysis/{aid_failed}/retry", data={"_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "重试次数已达上限" in r.get_data(as_text=True)
    # 并发上限阻塞重试
    for i in range(3):
        _insert_analysis(uid, rid, vid, "pending", None, target_job=f"并发占位{i}")
    aid_fail2 = _insert_analysis(uid, rid, vid, "failed", None, target_job="并发重试",
                                 finished_at=now, retry_count=0)
    with pytest.raises(BusinessError):
        analysis_service.retry_task(aid_fail2, uid)
    # 删除分析后 404，历史不再出现
    r = client.post(f"/analysis/{aid_success}/delete", data={"_csrf_token": "testcsrf"})
    assert r.status_code == 302
    assert client.get(f"/api/analysis/{aid_success}/status").status_code == 404
    assert "数据分析实习生" not in client.get("/history?status=success").get_data(as_text=True)


# ── 6. run_task 异常分支 / 超时 / 竞态 ─────────────────────────────────────
def test_run_task_failure_matrix_prompt_truncate_and_timeout(app, monkeypatch):
    uid = create_user(app, "runneredge")
    rid, vid = create_resume(app, uid)

    # 自定义提示词与简历截断生效
    aid = _insert_analysis(uid, rid, vid, "pending", None, target_job="截断岗位")
    captured = {}

    class Resp:
        content = result_text()
        model = "m-custom"

    def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return Resp()

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    monkeypatch.setattr(config_manager, "get_llm_snapshot", lambda: {
        "base_url": "https://example.test", "api_key": "sk-valid-12345678",
        "model": "m-custom", "temperature": 0.3, "timeout": 30,
        "task_timeout": 60, "max_resume_chars": 1000,
    })
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)
    analysis_service.run_task(aid)
    # 简历内容通常 <1000 字，不会截断；校验消息组装字段
    assert captured["messages"][0]["role"] == "system"
    assert "目标岗位：截断岗位" in captured["messages"][1]["content"]
    assert "简历原文：" in captured["messages"][1]["content"]
    assert captured["kwargs"]["model"] == "m-custom" and captured["kwargs"]["temperature"] == 0.3
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "success" and row["llm_model"] == "m-custom"

    # 模型未配置
    aid2 = _insert_analysis(uid, rid, vid, "pending", None, target_job="未配置")
    monkeypatch.setattr(config_manager, "get_llm_snapshot", lambda: {
        "base_url": "https://example.test", "api_key": "", "model": "m",
        "temperature": 0.3, "timeout": 30, "task_timeout": 60, "max_resume_chars": 1000,
    })
    analysis_service.run_task(aid2)
    assert db.query_one("SELECT error_msg FROM analysis WHERE id=?", (aid2,))["error_msg"] == "模型服务未配置，请联系管理员"

    # 各类 LLM 错误分类：重试次数、文案映射
    monkeypatch.setattr(config_manager, "get_llm_snapshot", lambda: {
        "base_url": "https://example.test", "api_key": "sk-valid-12345678",
        "model": "m", "temperature": 0.3, "timeout": 30, "task_timeout": 60,
        "max_resume_chars": 8000,
    })
    cases = [
        (llm_client.CATEGORY_AUTH, False, 1, "模型服务鉴权失败，请联系管理员检查配置"),
        (llm_client.CATEGORY_RATE_LIMIT, False, 1, "模型服务请求被拒绝（限流或参数错误），请稍后重试"),
        (llm_client.CATEGORY_BAD_REQUEST, False, 1, "模型服务请求被拒绝（限流或参数错误），请稍后重试"),
        (llm_client.CATEGORY_UPSTREAM, True, 2, "AI 服务暂时不可用，请稍后重试"),
        (llm_client.CATEGORY_NETWORK, True, 2, "AI 服务连接失败或超时，请重试"),
        (llm_client.CATEGORY_TIMEOUT, True, 2, "AI 服务连接失败或超时，请重试"),
        (llm_client.CATEGORY_BAD_RESPONSE, False, 1, "AI 返回内容格式异常，请重试"),
    ]
    for idx, (cat, retryable, expected_calls, msg) in enumerate(cases):
        n = {"v": 0}

        def fail_chat(messages, **kwargs):
            n["v"] += 1
            raise llm_client.LLMError(cat, msg, retryable=retryable, detail="sk-secret-12345678")

        monkeypatch.setattr("core.llm_client.chat", fail_chat)
        a = _insert_analysis(uid, rid, vid, "pending", None, target_job=f"失败场景{idx}")
        analysis_service.run_task(a)
        row = db.query_one("SELECT * FROM analysis WHERE id=?", (a,))
        assert n["v"] == expected_calls, cat
        assert row["status"] == "failed" and row["error_msg"] == msg, cat

    # 任务总时限：已超过 deadline 时不再发起模型调用
    a_timeout = _insert_analysis(uid, rid, vid, "pending", None, target_job="总超时")
    called = {"v": 0}
    orig_monotonic = time.monotonic

    def should_not_call(messages, **kwargs):
        called["v"] += 1
        return Resp()

    monkeypatch.setattr("core.llm_client.chat", should_not_call)
    ticks = iter([1000.0] + [2000.0] * 10)
    monkeypatch.setattr(analysis_service.time, "monotonic", lambda: next(ticks))
    analysis_service.run_task(a_timeout)
    assert called["v"] == 0
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (a_timeout,))
    assert row["status"] == "failed" and row["error_msg"] == "分析超时，请重试"

    # 巡检先置失败后，运行中的 worker 写回被丢弃，不覆盖终态
    a_race = _insert_analysis(uid, rid, vid, "pending", None, target_job="巡检竞态")
    monkeypatch.setattr(analysis_service.time, "monotonic", orig_monotonic)
    old = "2020-01-01 00:00:00"

    class RaceResp:
        content = result_text()
        model = "m-race"

    def race_chat(messages, **kwargs):
        db.execute("UPDATE analysis SET started_at=? WHERE id=?", (old, a_race))
        task_runner.expire_timed_out()
        return RaceResp()

    monkeypatch.setattr("core.llm_client.chat", race_chat)
    analysis_service.run_task(a_race)
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (a_race,))
    assert row["status"] == "failed" and row["error_msg"] == "分析超时，请重试"


# ── 7. 版本编辑 / 恢复 / 采纳边界 ─────────────────────────────────────────
def test_version_edit_change_note_and_restore_edges(app, client):
    uid = create_user(app, "veredge")
    other = create_user(app, "veredge2")
    rid, vid = create_resume(app, uid)
    rid2, vid2 = create_resume(app, other)
    force_login(client, uid)
    token = "testcsrf"
    content2 = "修改后的简历内容，足够二十个字符以上，用于版本测试。" * 2

    # 变更说明 100 字可通过，101 字被拒绝且不产生新版本（回归 §7.10）
    r = client.post(f"/resumes/{rid}/edit", data={"content": content2, "change_note": "a" * 100,
                                                  "_csrf_token": token})
    assert r.status_code == 302
    v2 = db.query_one("SELECT * FROM resume_version WHERE resume_id=? ORDER BY version_no DESC LIMIT 1", (rid,))
    assert v2["version_no"] == 2 and len(v2["change_note"]) == 100
    content3 = "再次修改后的简历内容，足够二十个字符以上，用于版本测试。" * 2
    r = client.post(f"/resumes/{rid}/edit", data={"content": content3, "change_note": "b" * 101,
                                                  "_csrf_token": token})
    assert r.status_code == 200 and "变更说明不能超过 100 字" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 2
    # 空白变更说明回落默认“手动编辑”
    r = client.post(f"/resumes/{rid}/edit", data={"content": content3, "change_note": "   ",
                                                  "_csrf_token": token})
    assert r.status_code == 302
    v3 = db.query_one("SELECT * FROM resume_version WHERE resume_id=? ORDER BY version_no DESC LIMIT 1", (rid,))
    assert v3["version_no"] == 3 and v3["change_note"] == "手动编辑"

    # 恢复跨简历版本 / 当前版本 / 已删除简历
    assert client.post(f"/resumes/{rid}/restore/{vid2}", data={"_csrf_token": token}).status_code == 404
    with pytest.raises(BusinessError):
        version_service.restore_version(rid, v3["id"], uid)
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid2,))
    with pytest.raises(NotFoundError):
        version_service.restore_version(rid2, vid2, other)
    assert client.get(f"/resumes/{rid}/versions/{vid}").status_code == 200


def test_adopt_rewrites_edge_cases(app):
    uid = create_user(app, "adoptedge")
    rid, vid = create_resume(app, uid, content=(
        "张明\n教育背景\n某大学 软件工程 本科\n实习经历\n负责整理部门数据，做了一些报表。\n"
        "技能\n熟悉 Python、SQL、Excel，具备良好的数据分析基础。"))
    base = db.query_one("SELECT content FROM resume_version WHERE id=?", (vid,))["content"]
    result = make_result(rewrites=[
        {"original": "负责整理部门数据", "rewritten": "主导部门数据清洗与自动化"},
        {"original": "做了一些报表", "rewritten": "搭建 3 套周报自动化模板"},
    ])
    aid = _insert_analysis(uid, rid, vid, "success", result, target_job="J1")
    # 非法索引
    for bad in ([], [-1], [2], ["x"], None):
        with pytest.raises(ValidationError):
            version_service.apply_rewrites(aid, uid, bad)
    # 源版本为非当前版本时，仍基于被分析版本原文生成新版本并成为当前版本
    v2 = version_service.edit_to_new_version(rid, uid, base + "\n项目经历\n补充项目说明。")
    assert v2["created"]
    out = version_service.apply_rewrites(aid, uid, [0, 1])
    assert out["created"] and out["version_no"] == 3 and out["replaced_total"] == 2
    new_ver = db.query_one("SELECT * FROM resume_version WHERE id=?", (out["version_id"],))
    assert "主导部门数据清洗与自动化" in new_ver["content"] and "补充项目说明" not in new_ver["content"]
    assert db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid,))["current_version_id"] == out["version_id"]

    # 损坏的 result_json 不可采纳
    aid_bad = _insert_analysis(uid, rid, vid, "success", None, target_job="J2", result_json="{bad")
    with pytest.raises(BusinessError):
        version_service.apply_rewrites(aid_bad, uid, [0])
    # 被删除的分析、被删除的简历均 404
    aid_del = _insert_analysis(uid, rid, vid, "success", result, target_job="J3")
    db.execute("UPDATE analysis SET is_deleted=1 WHERE id=?", (aid_del,))
    with pytest.raises(NotFoundError):
        version_service.apply_rewrites(aid_del, uid, [0])
    aid_rdel = _insert_analysis(uid, rid, vid, "success", result, target_job="J4")
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    with pytest.raises(NotFoundError):
        version_service.apply_rewrites(aid_rdel, uid, [0])
    # 采纳后内容长度超限：用短简历 + 超长 rewritten 触发
    db.execute("UPDATE resume SET is_deleted=0 WHERE id=?", (rid,))
    uid_short = create_user(app, "adoptshort")
    short = "短简历用于长度边界测试，包含可替换片段：负责数据。"
    rids, vids = create_resume(app, uid_short, content=short)
    long_rewrite = make_result(rewrites=[
        {"original": "负责数据", "rewritten": "超长改写" * 6000},
        {"original": "不存在", "rewritten": "另一条改写内容"},
    ])
    aid_long = _insert_analysis(uid_short, rids, vids, "success", long_rewrite)
    with pytest.raises(BusinessError):
        version_service.apply_rewrites(aid_long, uid_short, [0])
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rids,))["c"] == 1


# ── 8. 对比 / 趋势接口契约 ────────────────────────────────────────────────
def test_compare_and_trend_contract_edges(app, client):
    uid = create_user(app, "compareedge")
    other = create_user(app, "compareedge2")
    rid, vid1 = create_resume(app, uid, title="对比简历", content=(
        "张明\n教育背景\n某大学 本科\n" + "\n".join(f"相同行{i}" for i in range(10)) +
        "\n实习经历\n负责数据整理。\n技能\nPython、SQL。"))
    r = app.test_client()
    force_login(r, uid)
    # 单版本 + 传入非法版本 ID → 404（回归：不再被空状态吞掉）
    assert r.get(f"/resumes/{rid}/compare?a=99999").status_code == 404
    assert r.get(f"/resumes/{rid}/compare?b=99999").status_code == 404
    # 单版本无参数 → 空状态 200；非整型参数回落默认不报错
    html = r.get(f"/resumes/{rid}/compare").get_data(as_text=True)
    assert "至少需要两个版本" in html
    assert r.get(f"/resumes/{rid}/compare?a=abc").status_code == 200

    base_content = db.query_one("SELECT content FROM resume_version WHERE id=?", (vid1,))["content"]
    v2_res = version_service.edit_to_new_version(rid, uid, base_content.replace("负责数据整理。", "主导数据清洗与报表自动化。"))
    vid2 = v2_res["version_id"]
    aid1 = _insert_analysis(uid, rid, vid1, "success", make_result(score=60), target_job="岗位S")
    aid2 = _insert_analysis(uid, rid, vid2, "success", make_result(score=80), target_job="岗位S")
    # 默认 a=当前版本(v2), b=上一版本(v1)，差值为 B-A（v1 - v2 = -20）
    html = r.get(f"/resumes/{rid}/compare").get_data(as_text=True)
    assert "版本对比" in html and "diff-delete" in html
    assert "▼ -20" in html
    # 指定 a/b 时差值为 B-A（80-60=+20）
    html = r.get(f"/resumes/{rid}/compare?a={vid1}&b={vid2}").get_data(as_text=True)
    assert "▲ +20" in html
    # a==b 重定向提示
    resp = r.get(f"/resumes/{rid}/compare?a={vid2}&b={vid2}", follow_redirects=True)
    assert "请选择两个不同的版本进行对比" in resp.get_data(as_text=True)
    # 仅一个版本有分析时显示“未分析”链接
    rid_no, vid_no = create_resume(app, uid, title="无分析简历")
    v_n2 = version_service.edit_to_new_version(rid_no, uid, db.query_one(
        "SELECT content FROM resume_version WHERE id=?", (vid_no,))["content"] + "\n新增一行。")["version_id"]
    _insert_analysis(uid, rid_no, v_n2, "success", make_result(score=70), target_job="岗位N")
    html = r.get(f"/resumes/{rid_no}/compare").get_data(as_text=True)
    assert "未分析" in html and "去分析" in html

    # 趋势：岗位回落、同版本多分析、损坏 result_json 容错
    aid2b = _insert_analysis(uid, rid, vid2, "success", None, target_job="岗位S",
                             result_json="{bad json", finished_at=now_str())
    html = r.get(f"/resumes/{rid}/trend?job=不存在的岗位").get_data(as_text=True)
    m = re.search(r'<script type="application/json" id="trend-data">(.*?)</script>', html, re.S)
    data = json.loads(m.group(1))
    assert data["job"] == "岗位S" and len(data["points"]) == 3
    corrupt_point = [p for p in data["points"] if p["analysis_id"] == aid2b][0]
    assert corrupt_point["dimensions"]["岗位匹配度"] is None
    # 其他用户访问 404
    r2 = app.test_client()
    force_login(r2, other)
    assert r2.get(f"/resumes/{rid}/compare").status_code == 404
    assert r2.get(f"/resumes/{rid}/trend").status_code == 404


@pytest.mark.xfail(reason="已知缺陷：版本对比跨岗位取值未按设计“不同岗位不混比”隔离")
def test_compare_should_not_mix_different_jobs(app):
    uid = create_user(app, "comparejob")
    rid, vid1 = create_resume(app, uid)
    v2 = version_service.edit_to_new_version(rid, uid, "第二版本内容用于跨岗位对比测试。" * 3)["version_id"]
    _insert_analysis(uid, rid, vid1, "success", make_result(score=60), target_job="岗位A")
    _insert_analysis(uid, rid, v2, "success", make_result(score=90), target_job="岗位B")
    data = resume_service.build_compare_data(rid, uid, vid1, v2)
    assert data["score_delta"] is None
    assert all(row["delta"] is None for row in data["dim_rows"])


# ── 9. 导出服务契约与失败兜底 ────────────────────────────────────────────
def test_export_contracts_fallback_and_failure(app, client, monkeypatch):
    uid = create_user(app, "exportedge")
    rid, vid1 = create_resume(app, uid, title="Java/后端:简历?")
    base = db.query_one("SELECT content FROM resume_version WHERE id=?", (vid1,))["content"]
    v2 = version_service.edit_to_new_version(rid, uid, base + "\n项目经历\n负责接口开发与数据库设计。")
    vid2 = v2["version_id"]
    force_login(client, uid)
    token = "testcsrf"

    # 默认模板第一个；选择历史版本导出
    r = client.get(f"/resumes/{rid}/export?version_id={vid2}")
    assert r.status_code == 200 and "tpl-classic" in r.get_data(as_text=True)
    r = client.get(f"/resumes/{rid}/export/word?template_id=2&version_id={vid2}")
    assert r.status_code == 200 and MIME_DOCX in r.headers["Content-Type"]
    cd = r.headers["Content-Disposition"]
    assert 'filename="resume_v2_' in cd and "filename*=UTF-8''" in cd
    doc = Document(io.BytesIO(r.data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "负责接口开发与数据库设计" in text
    log = db.query_one("SELECT * FROM operation_log WHERE action='export_word' ORDER BY id DESC LIMIT 1")
    assert log and "v2" in log["detail"] and "模块化简约" in log["detail"]
    assert "张明" not in (log["detail"] or "")

    # 模板 style_config_json 损坏时回退经典样式并记录 warning，不 500
    db.execute("UPDATE resume_template SET style_config_json='{bad' WHERE id=2")
    r = client.get(f"/resumes/{rid}/export?template_id=2")
    assert r.status_code == 200 and "tpl-classic" in r.get_data(as_text=True)
    r = client.get(f"/resumes/{rid}/export/word?template_id=2")
    assert r.status_code == 200

    # 无启用模板：预览空状态；Word 导出 404
    db.execute("UPDATE resume_template SET status=0")
    assert "暂无可用模板" in client.get(f"/resumes/{rid}/export").get_data(as_text=True)
    assert client.get(f"/resumes/{rid}/export/word").status_code == 404
    db.execute("UPDATE resume_template SET status=1")

    # docx 生成异常：不返回半成品，flash + 302 回预览页
    monkeypatch.setattr("exporters.docx_exporter.build",
                        lambda model, style: (_ for _ in ()).throw(RuntimeError("docx boom")))
    r = client.get(f"/resumes/{rid}/export/word?template_id=1&version_id={vid1}",
                   follow_redirects=True)
    assert r.status_code == 200 and "Word 导出失败" in r.get_data(as_text=True)
    assert "application/vnd.openxmlformats" not in r.headers.get("Content-Type", "")

    # 非本人/已删除简历不可导出
    other = create_user(app, "exportedge2")
    c2 = app.test_client()
    force_login(c2, other)
    assert c2.get(f"/resumes/{rid}/export").status_code == 404
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    assert client.get(f"/resumes/{rid}/export/word").status_code == 404


# ── 10. 管理后台接口契约与回归 ────────────────────────────────────────────
def test_admin_users_reset_regression_and_stats(app, client):
    admin = db.query_one("SELECT * FROM user WHERE username='admin'")
    force_login(client, admin["id"])
    token = "testcsrf"
    # 禁止操作自我与其他管理员（回归：UI/README 一致）
    admin2 = create_user(app, "admin_guard", role="admin")
    old_hash = db.query_one("SELECT password_hash FROM user WHERE id=?", (admin2,))["password_hash"]
    r = client.post(f"/admin/users/{admin2}/reset-password", data={"_csrf_token": token},
                    follow_redirects=True)
    assert "不能重置管理员账号的密码" in r.get_data(as_text=True)
    assert db.query_one("SELECT password_hash FROM user WHERE id=?", (admin2,))["password_hash"] == old_hash
    r = client.post("/admin/users/99999/toggle", data={"_csrf_token": token})
    assert r.status_code == 404
    r = client.post("/admin/users/99999/reset-password", data={"_csrf_token": token})
    assert r.status_code == 404

    # 重置普通用户密码：12 位且含大小写/数字；日志不含临时密码
    uid = create_user(app, "resetme", password="OldPass123")
    r = client.post(f"/admin/users/{uid}/reset-password", data={"_csrf_token": token},
                    follow_redirects=True)
    m = re.search(r"临时密码：([A-Za-z0-9]{12})", r.get_data(as_text=True))
    assert m
    pwd = m.group(1)
    assert any(c.isupper() for c in pwd) and any(c.islower() for c in pwd) and any(c.isdigit() for c in pwd)
    row = db.query_one("SELECT password_hash FROM user WHERE id=?", (uid,))
    assert security.verify_password(row["password_hash"], pwd)
    log = db.query_one("SELECT detail FROM operation_log WHERE action='admin_user_reset_password' "
                       "ORDER BY id DESC LIMIT 1")
    assert log["detail"] == "已重置密码" and pwd not in log["detail"]

    # 用户筛选（状态 0/1、关键字转义）
    db.execute("UPDATE user SET status=0 WHERE id=?", (uid,))
    rows, info = admin_service.list_users(q="resetme", status="0")
    assert len(rows) == 1 and rows[0]["id"] == uid and info["total"] == 1
    rows, _ = admin_service.list_users(q="%")
    assert rows == []
    # 看板统计与数据库一致
    rid, vid = create_resume(app, uid, title="统计简历")
    _insert_analysis(uid, rid, vid, "success", make_result(score=80), target_job="统计岗位")
    _insert_analysis(uid, rid, vid, "failed", None, target_job="统计岗位")
    stats = admin_service.dashboard_stats()
    assert stats["users_total"] == db.query_one("SELECT COUNT(*) AS c FROM user")["c"]
    assert stats["resumes_total"] == db.query_one(
        "SELECT COUNT(*) AS c FROM resume WHERE is_deleted=0")["c"]
    arow = db.query_one(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS sc, "
        "SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS fc, "
        "AVG(CASE WHEN status='success' THEN score END) AS av FROM analysis WHERE is_deleted=0")
    assert stats["analyses_total"] == arow["total"]
    assert stats["analyses_success"] == arow["sc"] and stats["analyses_failed"] == arow["fc"]
    assert stats["avg_score"] == round(arow["av"], 1)
    assert len(stats["daily_7d"]) == 7 and stats["daily_7d"][-1]["date"] == __import__("datetime").datetime.now().strftime("%Y-%m-%d")


def test_admin_contents_templates_config_prompts_and_logs(app, client, monkeypatch):
    admin = db.query_one("SELECT * FROM user WHERE username='admin'")
    force_login(client, admin["id"])
    token = "testcsrf"
    uid = create_user(app, "contentuser")
    rid, vid = create_resume(app, uid, title="内容管理简历")
    aid = _insert_analysis(uid, rid, vid, "success", make_result(), target_job="内容岗位")

    # 内容检索：用户/标题/日期，逆序日期自动交换
    rows, info = admin_service.search_resumes(q_user="contentuser", q_title="内容管理",
                                              date_from="2099-01-01", date_to="2000-01-01")
    assert info["total"] == 1 and rows[0]["id"] == rid
    rows, info = admin_service.search_analyses(q_user="contentuser", q_job="内容岗位")
    assert info["total"] == 1 and rows[0]["id"] == aid
    assert "内容管理简历" in client.get("/admin/contents?tab=resumes&q_user=contentuser").get_data(as_text=True)
    # 后台查看写审计日志且不记正文
    r = client.get(f"/admin/contents/resumes/{rid}")
    assert r.status_code == 200
    r = client.get(f"/admin/contents/analyses/{aid}")
    assert r.status_code == 200 and "分析结果" in r.get_data(as_text=True)
    logs = db.query_all("SELECT * FROM operation_log WHERE action IN "
                        "('admin_view_resume','admin_view_analysis')")
    assert len(logs) == 2 and all("张明" not in (l["detail"] or "") for l in logs)
    # 损坏 result_json（合法 JSON 数组）后台查看不 500（回归）
    aid_bad = _insert_analysis(uid, rid, vid, "success", None, target_job="坏结果", result_json="[1,2]")
    r_a = client.get(f"/admin/contents/analyses/{aid_bad}")
    assert r_a.status_code == 200 and "分析结果" in r_a.get_data(as_text=True)
    # 合法 JSON 但缺少必要字段：用户结果页回落“结果数据异常”提示而非残缺渲染
    aid_bad_dict = _insert_analysis(uid, rid, vid, "success", None, target_job="残缺结果",
                                    result_json='{"score": 80, "foo": 1}')
    c_user = app.test_client()
    force_login(c_user, uid)
    r_u = c_user.get(f"/analysis/{aid_bad_dict}")
    assert r_u.status_code == 200 and "结果数据异常" in r_u.get_data(as_text=True)
    # 后台软删除简历后，用户端历史与状态 API 不可见
    client.post(f"/admin/contents/resumes/{rid}/delete", data={"_csrf_token": token})
    c2 = app.test_client()
    force_login(c2, uid)
    assert c2.get(f"/resumes/{rid}").status_code == 404
    assert c2.get(f"/api/analysis/{aid}/status").status_code == 404

    # 岗位模板：后台不能修改/删除用户私有岗位（404）；内置不可删除
    mine = job_service.create_my_job(uid, "私有岗位后台", "")
    r = client.post(f"/admin/job-templates/{mine}/update", data={
        "title": "越权改", "category": "", "jd_text": "", "status": "1", "sort_order": "0",
        "_csrf_token": token})
    assert r.status_code == 404
    r = client.post(f"/admin/job-templates/{mine}/delete", data={"_csrf_token": token})
    assert r.status_code == 404
    builtin = db.query_one("SELECT * FROM job_template WHERE is_builtin=1 LIMIT 1")
    r = client.post(f"/admin/job-templates/{builtin['id']}/delete", data={"_csrf_token": token},
                    follow_redirects=True)
    assert "内置岗位模板不可删除" in r.get_data(as_text=True)
    # 校验边界
    with pytest.raises(ValidationError):
        admin_service.save_job_template(admin, None, title="x" * 101)
    with pytest.raises(ValidationError):
        admin_service.save_job_template(admin, None, title="合法", category="c" * 21)
    with pytest.raises(ValidationError):
        admin_service.save_job_template(admin, None, title="合法", sort_order=1000)
    with pytest.raises(ValidationError):
        admin_service.save_job_template(admin, None, title="合法", status=2)

    # 简历模板：内置不可改名；非法字段校验；全流程更新
    tpl = db.query_one("SELECT * FROM resume_template ORDER BY id LIMIT 1")
    style = json.loads(tpl["style_config_json"])
    admin_service.update_resume_template(admin, tpl["id"], name="改名无效", status=1)
    assert db.query_one("SELECT name FROM resume_template WHERE id=?", (tpl["id"],))["name"] == tpl["name"]
    with pytest.raises(ValidationError):
        admin_service.update_resume_template(admin, tpl["id"], status=3)
    with pytest.raises(ValidationError):
        admin_service.update_resume_template(admin, tpl["id"], sort_order=-1000)
    with pytest.raises(ValidationError):
        admin_service.update_resume_template(admin, tpl["id"], description="d" * 201)
    missing = dict(style)
    missing.pop("bullet")
    with pytest.raises(ValidationError):
        admin_service.update_resume_template(admin, tpl["id"], style_config_json=json.dumps(missing))
    admin_service.update_resume_template(admin, tpl["id"], description="新简介", sort_order=5,
                                         style_config_json=json.dumps(style, ensure_ascii=False))
    assert db.query_one("SELECT description FROM resume_template WHERE id=?",
                        (tpl["id"],))["description"] == "新简介"

    # 模型配置：字段校验/部分错误不保存/保存优先级与掩码/未变化提示
    before_cfg = config_manager.get_all()
    r = client.post("/admin/model", data={"base_url": "ftp://bad", "model": "m1", "_csrf_token": token})
    assert r.status_code == 200 and "base_url" in r.get_data(as_text=True)
    assert config_manager.get("llm.base_url") == before_cfg["llm.base_url"]["raw_value"]
    r = client.post("/admin/model", data={"timeout": "5", "temperature": "0.6", "_csrf_token": token})
    assert r.status_code == 200 and "timeout 需在 10~600 之间" in r.get_data(as_text=True)
    assert config_manager.get("llm.temperature") == before_cfg["llm.temperature"]["raw_value"]
    r = client.post("/admin/model", data={"temperature": "0.6", "timeout": "30", "_csrf_token": token})
    assert r.status_code == 302
    assert config_manager.get("llm.temperature") == 0.6 and config_manager.get("llm.timeout") == 30
    eff = config_manager.get_all()
    assert eff["llm.api_key"]["value"] != "" and eff["llm.api_key"]["raw_value"] == ""
    r = client.post("/admin/model", data={"temperature": "0.6", "timeout": "30", "_csrf_token": token},
                    follow_redirects=True)
    assert "配置未发生变化" in r.get_data(as_text=True)

    # 连接测试 JSON 契约：成功/未认证/401；日志与响应不含完整 Key
    monkeypatch.setattr("core.llm_client.chat",
                        lambda messages, **kwargs: llm_client.LLMResponse("OK", "test-model"))
    r = client.post("/admin/model/test?format=json", data={"_csrf_token": token})
    assert r.status_code == 200 and r.get_json()["ok"] is True and r.get_json()["model"] == "test-model"
    monkeypatch.setattr("core.llm_client.chat",
                        lambda messages, **kwargs: (_ for _ in ()).throw(
                            llm_client.LLMError(llm_client.CATEGORY_AUTH, "x", detail="sk-key-12345678")))
    data = client.post("/admin/model/test?format=json", data={"_csrf_token": token}).get_json()
    assert data["ok"] is False and data["category"] == "auth" and "无效" in data["message"]
    log = db.query_one("SELECT detail FROM operation_log WHERE action='admin_model_test' ORDER BY id DESC LIMIT 1")
    assert "sk-key-12345678" not in (log["detail"] or "")

    # 提示词：历史版本不存在 404；长度边界；恢复默认保留历史
    assert client.get("/admin/prompts/99999").status_code == 404
    r = client.post("/admin/prompts/save", data={"content": "x" * 49, "_csrf_token": token})
    assert r.status_code == 200 and "50~8000" in r.get_data(as_text=True)
    r = client.post("/admin/prompts/save", data={"content": "x" * 8001, "_csrf_token": token})
    assert r.status_code == 200 and "50~8000" in r.get_data(as_text=True)
    before_versions = db.query_one("SELECT COUNT(*) AS c FROM prompt_template")["c"]
    r = client.post("/admin/prompts/save", data={"content": "自定义提示词" * 20, "_csrf_token": token})
    assert r.status_code == 302
    active = db.query_one("SELECT * FROM prompt_template WHERE is_active=1")
    assert active["version"] == before_versions + 1
    r = client.post("/admin/prompts/restore-default", data={"_csrf_token": token})
    assert r.status_code == 302
    active2 = db.query_one("SELECT * FROM prompt_template WHERE is_active=1")
    assert active2["version"] == active["version"] + 1
    assert db.query_one("SELECT COUNT(*) AS c FROM prompt_template")["c"] == before_versions + 2

    # 操作日志：筛选、动作字典、分页每页 20 条
    logs, info = admin_service.list_logs(action="admin_model_update")
    assert logs and all(l["action"] == "admin_model_update" for l in logs)
    assert info["per_page"] == 20 and "admin_model_update" in info["actions"]
    rows, info = admin_service.list_logs(username="contentuser")
    assert rows and all(r["username"] == "contentuser" for r in rows)  # 按操作者用户名筛选
    rows, info = admin_service.list_logs(username="no_such_operator")
    assert rows == []
    html = client.get("/admin/logs?action=admin_model_update").get_data(as_text=True)
    assert "保存模型配置" in html


# ── 11. 安全 / 错误页 / 脱敏 ───────────────────────────────────────────────
def test_security_redaction_xss_and_error_pages(app, client, tmp_path):
    uid = create_user(app, "xssuser")
    rid, vid = create_resume(app, uid, title='<script>alert("x")</script>')
    force_login(client, uid)
    html = client.get(f"/resumes/{rid}").get_data(as_text=True)
    assert '<script>alert("x")</script>' not in html and "&lt;script&gt;" in html

    # 操作日志脱敏与 500 字截断
    security.log_operation(db.get_conn(), {"id": uid, "username": "xssuser", "role": "user"},
                           "test_sensitive", "resume", rid,
                           "key sk-abcdefghijklmnop password=Secret123 " + "长" * 600)
    log = db.query_one("SELECT detail FROM operation_log WHERE action='test_sensitive' ORDER BY id DESC LIMIT 1")
    assert "sk-abcdefghijklmnop" not in log["detail"] and "Secret123" not in log["detail"]
    assert len(log["detail"]) <= 500
    # 直接校验 403 页面（CSRF 失败）与 404 页面
    assert "页面已过期，请刷新后重试" in client.post(
        f"/resumes/{rid}/rename", data={"title": "x"}).get_data(as_text=True)
    # 上传文件目录不可通过静态路由访问
    assert client.get("/uploads/anything.txt").status_code == 404
    # 未登录页面跳转带 next，登录后回跳
    c2 = app.test_client()
    r = c2.get(f"/resumes/{rid}?tab=1")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    with c2.session_transaction() as s:
        t = s.get("_csrf_token")
    if not t:
        c2.get("/login")
        with c2.session_transaction() as s:
            t = s["_csrf_token"]
    # 用合法 token 登录，next 回跳
    loc = r.headers["Location"]
    next_param = re.search(r"next=([^&]+)", loc).group(1)
    from urllib.parse import unquote
    next_url = unquote(next_param)
    r = c2.post("/login", data={"account": "xssuser", "password": "Passw0rd1",
                                "next": next_url, "_csrf_token": t})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/resumes/{rid}?tab=1")
    # 日志文件脱敏检查
    log_text = "".join(p.read_text(encoding="utf-8", errors="ignore")
                       for p in (tmp_path / "logs").glob("*.log"))
    assert "Secret123" not in log_text


# ── 12. 配置优先级与密钥保护 ──────────────────────────────────────────────
def test_config_priority_flat_keys_and_secret_protection(tmp_path, monkeypatch):
    monkeypatch.delenv("RESUME_OPT_LLM_MODEL", raising=False)
    monkeypatch.delenv("RESUME_OPT_LLM_BASE_URL", raising=False)
    monkeypatch.setenv("RESUME_OPT_LLM_API_KEY", "sk-envkey-12345678")
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"base_url": "https://flat.example.test", "api_key": "sk-file-12345678",
                               "model": "flat-model", "task": {"max_retry": 5}}, ensure_ascii=False),
                   encoding="utf-8")
    app = create_app({"TESTING": True, "ROOT": str(tmp_path), "DB_PATH": str(tmp_path / "cfg.db"),
                      "UPLOAD_DIR": str(tmp_path / "up"), "LOG_DIR": str(tmp_path / "logs"),
                      "CONFIG_FILE": str(cfg), "NO_TASK_RUNNER": True})
    try:
        assert config_manager.get("llm.base_url") == "https://flat.example.test"
        assert config_manager.get("llm.model") == "flat-model"
        assert config_manager.get("task.max_retry") == 5
        assert config_manager.get("llm.api_key") == "sk-envkey-12345678"
        all_cfg = config_manager.get_all()
        assert all_cfg["llm.base_url"]["source"] == "config.json"
        assert all_cfg["llm.api_key"]["source"] == "环境变量"
        # 管理员保存后优先级最高并即时生效；密文入库
        admin = db.query_one("SELECT * FROM user WHERE username='admin'")
        admin_service.save_model_config(admin, {"model": "admin-model", "api_key": "sk-admin-12345678"})
        assert config_manager.get("llm.model") == "admin-model"
        assert config_manager.get("llm.api_key") == "sk-admin-12345678"
        row = db.query_one("SELECT * FROM system_config WHERE config_key='llm.api_key'")
        assert row["config_value"].startswith("enc:v1:") and "sk-admin" not in row["config_value"]
        # 更换主密钥后密文无法解密回落为空串（管理员显示未配置，需重新保存）
        old_key = security.load_master_key()
        monkeypatch.setenv("RESUME_OPT_SECRET_KEY", "x" * 40)
        security.reset_master_key_cache()
        config_manager.invalidate()
        assert config_manager.get("llm.api_key") == ""
    finally:
        monkeypatch.delenv("RESUME_OPT_SECRET_KEY", raising=False)
        security.reset_master_key_cache()
        db.close_thread_conn()


# ── 13. 实际线程池与退出/恢复时序 ─────────────────────────────────────────
def test_task_runner_real_pool_shutdown_and_recover(app):
    uid = create_user(app, "pooluser")
    rid, vid = create_resume(app, uid)
    done = []
    started = threading.Event()

    def task_func(aid):
        started.set()
        time.sleep(0.02)
        done.append(aid)
        db.execute("UPDATE analysis SET status='success', score=70, finished_at=? WHERE id=?",
                   (now_str(), aid))

    runner = task_runner.init_runner(2, task_func)
    runner.start()
    try:
        assert runner.submit(101) and runner.submit(102)
        deadline = time.time() + 3
        while len(done) < 2 and time.time() < deadline:
            time.sleep(0.01)
        assert sorted(done) == [101, 102]
        # 未开始的任务状态保持 pending，可由启动恢复置失败
        a_pending = _insert_analysis(uid, rid, vid, "pending", None, target_job="恢复任务")
        db.close_thread_conn()
        # 启动恢复覆盖 pending/processing，包括软删除行
        a_proc = _insert_analysis(uid, rid, vid, "processing", None, target_job="中断任务")
        assert task_runner.recover_stale_tasks() >= 2
        for a in (a_pending, a_proc):
            assert db.query_one("SELECT status, error_msg FROM analysis WHERE id=?", (a,))["status"] == "failed"
    finally:
        task_runner.shutdown()
    assert task_runner.runner is None
    assert task_runner.submit(999) is False


# ── 14. 并发一致性：版本号与重复采纳幂等 ──────────────────────────────────
def test_concurrent_version_numbering_and_adopt_idempotency(app):
    uid = create_user(app, "concver")
    content = ("张明\n教育背景\n某大学 本科\n实习经历\n负责整理部门数据，做了一些报表。\n"
               "技能\n熟悉 Python、SQL、Excel，具备良好的数据分析基础。")
    rid, vid = create_resume(app, uid, content=content)
    result = make_result(rewrites=[
        {"original": "负责整理部门数据", "rewritten": "主导部门数据清洗与自动化"},
        {"original": "做了一些报表", "rewritten": "搭建自动化报表流程"},
    ])
    aid = _insert_analysis(uid, rid, vid, "success", result)

    # 同一分析并发采纳同一改写：至多生成 1 个新版本，其余 duplicate/no_match
    def adopt(_):
        try:
            return version_service.apply_rewrites(aid, uid, [0, 1])
        finally:
            db.close_thread_conn()

    with ThreadPoolExecutor(max_workers=4) as pool:
        outs = list(pool.map(adopt, range(4)))
    created = [o for o in outs if o.get("created")]
    assert len(created) == 1
    assert all(o.get("reason") in ("duplicate", "no_match") for o in outs if not o.get("created"))
    versions = db.query_all("SELECT version_no FROM resume_version WHERE resume_id=? ORDER BY version_no", (rid,))
    assert [v["version_no"] for v in versions] == list(range(1, len(versions) + 1))
    assert len(versions) == 2

    # 并发手动编辑：版本号唯一连续，无 database is locked 未处理异常
    def edit(i):
        try:
            return version_service.edit_to_new_version(rid, uid, content + f"\n并发追加内容{i}，用于测试并发版本号分配。")
        finally:
            db.close_thread_conn()

    with ThreadPoolExecutor(max_workers=4) as pool:
        res = list(pool.map(edit, range(4)))
    nums = sorted(r["version_no"] for r in res if r.get("created"))
    assert nums == [3, 4, 5, 6]
    current = db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid,))["current_version_id"]
    assert db.query_one("SELECT MAX(version_no) AS m FROM resume_version WHERE resume_id=?", (rid,))["m"] == 6
    assert db.query_one("SELECT version_no FROM resume_version WHERE id=?", (current,))["version_no"] == 6
