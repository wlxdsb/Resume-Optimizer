# -*- coding: utf-8 -*-
"""集成测试：Flask test_client + 临时 DB + mock llm_client.chat，覆盖 INT-01 ~ INT-20。"""
import io
import json
import re
from datetime import datetime, timedelta

import pytest
from docx import Document

from app import create_app
from core import config_manager, db, security, seed, task_runner
from core.utils import now_str
from services import analysis_service, auth_service, resume_service
from tests.conftest import (create_resume, create_user, current_csrf,
                            force_login, login_http, make_result,
                            mock_chat_success, result_text)

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_docx_bytes():
    doc = Document()
    doc.add_paragraph("李雷")
    doc.add_paragraph("教育背景")
    doc.add_paragraph("2019.9-2023.6 某某大学 软件工程专业 本科")
    doc.add_paragraph("技能：熟悉 Python、SQL、Java 与常用数据结构，具备项目开发经验。")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "证书"
    table.cell(0, 1).text = "CET-6"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pdf_bytes():
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Resume PDF sample content for integration upload test.")
    page.insert_text((72, 100), "Education: Computer Science, Bachelor degree, 2026.")
    raw = doc.tobytes()
    doc.close()
    return raw


def _insert_analysis(uid, rid, vid, status="success", result=None, target_job="数据分析实习生"):
    now = now_str()
    started = now if status != "pending" else None
    finished = now if status in ("success", "failed") else None
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,prompt_template_id,status,"
        "llm_model,score,result_json,created_at,started_at,finished_at) VALUES (?,?,?,?,'',1,?,?,?,?,?,?,?)",
        (uid, rid, vid, target_job, status, "mock-model",
         result.get("score") if result else None,
         json.dumps(result, ensure_ascii=False) if result else None, now, started, finished),
    )
    return cur.lastrowid


# ── 认证与权限 ─────────────────────────────────────────────────────────────
def test_int01_register_login_logout(app, client):
    resp = client.get("/register")
    assert resp.status_code == 200
    with client.session_transaction() as s:
        token = s["_csrf_token"]
    # 弱密码被拒
    r = client.post("/register", data={"username": "bob", "email": "bob@example.com",
                                       "password": "abc", "confirm_password": "abc",
                                       "_csrf_token": token})
    assert r.status_code == 200 and "密码需为 8~32 位" in r.get_data(as_text=True)
    # 两次密码不一致
    r = client.post("/register", data={"username": "bob", "email": "bob@example.com",
                                       "password": "Passw0rd1", "confirm_password": "Passw0rd2",
                                       "_csrf_token": token})
    assert r.status_code == 200 and "两次输入的密码不一致" in r.get_data(as_text=True)
    # 正常注册
    r = client.post("/register", data={"username": "bob", "email": "bob@example.com",
                                       "password": "Passw0rd1", "confirm_password": "Passw0rd1",
                                       "nickname": "波波", "_csrf_token": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    row = db.query_one("SELECT * FROM user WHERE username='bob'")
    assert row and row["password_hash"] != "Passw0rd1"
    assert security.verify_password(row["password_hash"], "Passw0rd1")
    assert db.query_one("SELECT action FROM operation_log WHERE action='register' AND user_id=?", (row["id"],))
    # 重复注册
    client.post("/logout", data={"_csrf_token": current_csrf(client)})
    client.get("/register")
    with client.session_transaction() as s:
        token = s["_csrf_token"]
    r = client.post("/register", data={"username": "bob", "email": "bob2@example.com",
                                       "password": "Passw0rd1", "confirm_password": "Passw0rd1",
                                       "_csrf_token": token})
    assert r.status_code == 200 and "用户名已被注册" in r.get_data(as_text=True)
    # 登录错误密码
    r = login_http(client, "bob", "WrongPass1")
    assert r.status_code == 200 and "账号或密码错误" in r.get_data(as_text=True)
    # 正确登录
    r = login_http(client, "bob", "Passw0rd1")
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    assert db.query_one("SELECT action FROM operation_log WHERE action='login' AND user_id=?", (row["id"],))
    # 登出
    token = current_csrf(client)
    r = client.post("/logout", data={"_csrf_token": token})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert client.get("/").status_code == 302
    # 管理员登录后跳转 /admin
    r = login_http(client, "admin", "Admin@123456")
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin")


def test_int02_disabled_user_immediate_logout(app, client):
    uid = create_user(app, "carol")
    force_login(client, uid)
    assert client.get("/").status_code == 200
    db.execute("UPDATE user SET status=0 WHERE id=?", (uid,))
    r = client.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    # 禁用账号登录提示
    client.get("/login")
    with client.session_transaction() as s:
        token = s.get("_csrf_token")
    if not token:
        client.get("/register")
        with client.session_transaction() as s:
            token = s["_csrf_token"]
    # 重新获取新 session 的 token
    client.get("/login")
    with client.session_transaction() as s:
        token = s.get("_csrf_token") or "x"
    # 通过服务层验证禁用判定
    code, row = auth_service.authenticate("carol", "Passw0rd1")
    assert code == "disabled"
    log = db.query_one("SELECT * FROM operation_log WHERE action='login_failed' AND username='carol' ORDER BY id DESC LIMIT 1")
    assert log and log["detail"] == "账号已禁用"
    # 通过 HTTP 登录显示禁用提示（重新创建会话后 token 生成）
    client2 = app.test_client()
    r = login_http(client2, "carol", "Passw0rd1")
    assert r.status_code == 200 and "账号已被禁用" in r.get_data(as_text=True)


def test_int03_csrf_required(app, client):
    uid = create_user(app, "csrfuser")
    force_login(client, uid)
    r = client.post("/resumes/new", data={"resume_text": "这是一段足够长的简历文本内容用于测试 CSRF 校验。"})
    assert r.status_code == 403
    r = client.post("/resumes/new", data={"resume_text": "这是一段足够长的简历文本内容用于测试 CSRF 校验。",
                                          "_csrf_token": "wrong"})
    assert r.status_code == 403
    r = client.post("/resumes/new", data={"resume_text": "这是一段足够长的简历文本内容用于测试 CSRF 校验。",
                                          "_csrf_token": "testcsrf"})
    assert r.status_code == 302


def test_int04_permission_isolation(app, client):
    alice = create_user(app, "alice")
    bob = create_user(app, "bob")
    rid, vid = create_resume(app, alice, title="Alice简历")
    res = make_result()
    aid = _insert_analysis(alice, rid, vid, "success", res)
    force_login(client, bob)

    for path in (f"/resumes/{rid}", f"/resumes/{rid}/edit", f"/resumes/{rid}/export",
                 f"/resumes/{rid}/export/word", f"/resumes/{rid}/compare",
                 f"/resumes/{rid}/trend", f"/resumes/{rid}/versions/{vid}",
                 f"/analysis/{aid}", f"/analysis/{aid}/progress"):
        assert client.get(path).status_code == 404, path
    api = client.get(f"/api/analysis/{aid}/status")
    assert api.status_code == 404 and api.get_json()["error"] == "记录不存在"
    # 写操作同样 404
    token = "testcsrf"
    assert client.post(f"/resumes/{rid}/delete", data={"_csrf_token": token}).status_code == 404
    assert client.post(f"/resumes/{rid}/rename", data={"title": "x", "_csrf_token": token}).status_code == 404
    assert client.post(f"/resumes/{rid}/restore/{vid}", data={"_csrf_token": token}).status_code == 404
    assert client.post(f"/analysis/{aid}/adopt", data={"rewrite_indices": "0", "_csrf_token": token}).status_code == 404
    assert client.post(f"/analysis/{aid}/delete", data={"_csrf_token": token}).status_code == 404
    assert client.post(f"/analysis/{aid}/retry", data={"_csrf_token": token}).status_code == 404
    # 普通用户访问后台 403 + 日志
    r = client.get("/admin")
    assert r.status_code == 403
    r = client.post("/admin/job-templates", data={"title": "x", "_csrf_token": token})
    assert r.status_code == 403
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_access_denied' AND user_id=?", (bob,))
    assert log is not None and log["target_type"] == "route"
    # 未登录访问 API 返回 401 JSON
    guest = app.test_client()
    r = guest.get(f"/api/analysis/{aid}/status")
    assert r.status_code == 401 and r.get_json()["error"] == "未登录"
    assert guest.get("/").status_code == 302


def test_profile_update_and_password_change(app, client):
    uid = create_user(app, "profuser", password="OldPass123")
    force_login(client, uid)
    token = current_csrf(client)
    r = client.post("/profile", data={"action": "profile", "nickname": "新昵称",
                                      "email": "new@example.com", "job_intention": "测试工程师",
                                      "_csrf_token": token})
    assert r.status_code == 302
    row = db.query_one("SELECT * FROM user WHERE id=?", (uid,))
    assert row["nickname"] == "新昵称" and row["email"] == "new@example.com"
    assert row["job_intention"] == "测试工程师"
    # 旧密码错误
    r = client.post("/profile", data={"action": "password", "old_password": "bad",
                                      "new_password": "NewPass123", "confirm_password": "NewPass123",
                                      "_csrf_token": token})
    assert r.status_code == 200 and "当前密码不正确" in r.get_data(as_text=True)
    # 成功改密
    r = client.post("/profile", data={"action": "password", "old_password": "OldPass123",
                                      "new_password": "NewPass123", "confirm_password": "NewPass123",
                                      "_csrf_token": token})
    assert r.status_code == 302
    code, _ = auth_service.authenticate("profuser", "NewPass123")
    assert code == "ok"


# ── 简历管理 ───────────────────────────────────────────────────────────────
def test_int05_upload_txt_docx_pdf_and_invalid(app, client, tmp_path):
    uid = create_user(app, "uploader")
    force_login(client, uid)
    token = "testcsrf"
    sample = ("张明\n求职意向：数据分析实习生\n教育背景\n某大学 网络工程 本科\n"
              "技能\n熟悉 Python、SQL、Excel，具备数据分析基础。")

    # 上传 txt
    r = client.post("/resumes/new", data={
        "title": "上传简历",
        "resume_file": (io.BytesIO(sample.encode("utf-8")), "我的简历.txt"),
        "_csrf_token": token,
    }, content_type="multipart/form-data")
    assert r.status_code == 302
    rid = int(r.headers["Location"].rsplit("/", 1)[-1])
    resume = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert resume["source_type"] == "upload" and resume["source_filename"] == "我的简历.txt"
    version = db.query_one("SELECT * FROM resume_version WHERE resume_id=?", (rid,))
    assert version["version_no"] == 1 and version["source"] == "upload"
    assert version["structured_json"]
    assert "上传自" in version["change_note"]
    uploads = list((tmp_path / "uploads").glob("*"))
    assert len(uploads) == 1 and uploads[0].suffix == ".txt"
    # 上传文件不可经 URL 访问
    assert client.get(f"/uploads/{uploads[0].name}").status_code == 404

    # 上传 docx
    r = client.post("/resumes/new", data={
        "resume_file": (io.BytesIO(_make_docx_bytes()), "resume.docx"), "_csrf_token": token
    }, content_type="multipart/form-data")
    assert r.status_code == 302
    rid2 = int(r.headers["Location"].rsplit("/", 1)[-1])
    v2 = db.query_one("SELECT * FROM resume_version WHERE resume_id=?", (rid2,))
    assert "CET-6" in v2["content"]

    # 上传 pdf
    r = client.post("/resumes/new", data={
        "resume_file": (io.BytesIO(_make_pdf_bytes()), "resume.pdf"), "_csrf_token": token
    }, content_type="multipart/form-data")
    assert r.status_code == 302
    rid3 = int(r.headers["Location"].rsplit("/", 1)[-1])
    v3 = db.query_one("SELECT * FROM resume_version WHERE resume_id=?", (rid3,))
    assert "Resume PDF" in v3["content"]

    count_before = db.query_one("SELECT COUNT(*) AS c FROM resume")["c"]

    def upload_and_check(filename, raw_data, expected_msg):
        r = client.post("/resumes/new", data={
            "resume_file": (io.BytesIO(raw_data), filename), "_csrf_token": token
        }, content_type="multipart/form-data", follow_redirects=True)
        assert r.status_code == 200
        assert expected_msg in r.get_data(as_text=True), (filename, expected_msg)

    upload_and_check("a.exe", b"hello", "仅支持 txt / docx / pdf 格式")
    upload_and_check("fake.pdf", b"not a pdf", "文件内容与格式不符或已损坏")
    upload_and_check("fake.docx", b"PK\x03\x04badzip", "文件内容与格式不符或已损坏")
    # 普通 zip 伪装 docx（无 word/document.xml）
    import zipfile
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("hello.txt", "hi")
    upload_and_check("zip.docx", zbuf.getvalue(), "文件内容与格式不符或已损坏")
    upload_and_check("empty.txt", b"", "文件为空")
    upload_and_check("short.txt", "太短".encode("utf-8"), "内容过短")
    assert db.query_one("SELECT COUNT(*) AS c FROM resume")["c"] == count_before


def test_int05_upload_size_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("RESUME_OPT_LLM_API_KEY", "sk-testkey-1234567890")
    monkeypatch.setenv("RESUME_OPT_LIMIT_MAX_UPLOAD_MB", "1")
    app = create_app({"TESTING": True, "ROOT": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"),
                      "UPLOAD_DIR": str(tmp_path / "up"), "LOG_DIR": str(tmp_path / "logs"),
                      "NO_TASK_RUNNER": True})
    try:
        uid = create_user(app, "biguser")
        client = app.test_client()
        force_login(client, uid)
        big = ("很长的文本内容" * 200000).encode("utf-8")  # > 1MB
        r = client.post("/resumes/new", data={
            "resume_file": (io.BytesIO(big), "big.txt"), "_csrf_token": "testcsrf"
        }, content_type="multipart/form-data", follow_redirects=True)
        assert r.status_code == 200
        assert "文件超过大小限制" in r.get_data(as_text=True)
        assert db.query_one("SELECT COUNT(*) AS c FROM resume")["c"] == 0
    finally:
        db.close_thread_conn()


def test_int06_paste_create_boundaries(app, client):
    uid = create_user(app, "pasteuser")
    force_login(client, uid)
    token = "testcsrf"
    r = client.post("/resumes/new", data={"resume_text": "太短", "_csrf_token": token}, follow_redirects=True)
    assert "简历内容过短" in r.get_data(as_text=True)
    r = client.post("/resumes/new", data={"resume_text": "字" * 20001, "_csrf_token": token}, follow_redirects=True)
    assert "简历内容过长" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM resume")["c"] == 0
    content = "李华\n教育背景\n某大学 计算机专业 本科\n技能\n熟悉 Python、SQL，具备良好的学习能力与团队精神。"
    r = client.post("/resumes/new", data={"resume_text": content, "title": "粘贴简历", "_csrf_token": token})
    assert r.status_code == 302
    rid = int(r.headers["Location"].rsplit("/", 1)[-1])
    row = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert row["source_type"] == "paste" and row["source_filename"] is None
    assert row["title"] == "粘贴简历"
    # 列表/详情/搜索
    assert client.get("/resumes").status_code == 200
    assert client.get(f"/resumes/{rid}").status_code == 200
    r = client.get(f"/resumes?q=粘贴")
    assert "粘贴简历" in r.get_data(as_text=True)
    # 重命名
    r = client.post(f"/resumes/{rid}/rename", data={"title": "新标题", "_csrf_token": token})
    assert r.status_code == 302
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid,))["title"] == "新标题"


# ── 岗位模板 ───────────────────────────────────────────────────────────────
def test_int07_jobs_templates(app, client):
    uid = create_user(app, "jobuser")
    other = create_user(app, "jobuser2")
    create_resume(app, uid)
    force_login(client, uid)
    token = "testcsrf"
    r = client.get("/analyze")
    html = r.get_data(as_text=True)
    assert "数据分析实习生" in html and "Java 后端开发工程师" in html
    # 内置岗位启用且排序正确
    from services import job_service
    builtin = job_service.list_builtin_enabled()
    assert len(builtin) == 6 and builtin[0]["title"] == "数据分析实习生"
    # 创建我的岗位
    r = client.post("/jobs", data={"title": "我的岗位A", "jd_text": "负责测试工作与质量保障。", "_csrf_token": token})
    assert r.status_code == 302
    row = db.query_one("SELECT * FROM job_template WHERE title='我的岗位A' AND owner_user_id=?", (uid,))
    assert row is not None and row["is_builtin"] == 0
    # 同名冲突
    r = client.post("/jobs", data={"title": "我的岗位A", "jd_text": "", "_csrf_token": token}, follow_redirects=True)
    assert "已存在同名岗位" in r.get_data(as_text=True)
    # 更新
    r = client.post(f"/jobs/{row['id']}/update", data={"title": "我的岗位B", "jd_text": "新的JD", "_csrf_token": token})
    assert r.status_code == 302
    assert db.query_one("SELECT title FROM job_template WHERE id=?", (row["id"],))["title"] == "我的岗位B"
    # 他人不可见且不可修改
    force_login(client, other, token="othercsrf")
    r = client.post(f"/jobs/{row['id']}/update", data={"title": "越权", "jd_text": "", "_csrf_token": "othercsrf"})
    assert r.status_code == 404
    r = client.post(f"/jobs/{row['id']}/delete", data={"_csrf_token": "othercsrf"})
    assert r.status_code == 404
    force_login(client, uid)
    # 删除
    r = client.post(f"/jobs/{row['id']}/delete", data={"_csrf_token": token})
    assert r.status_code == 302
    assert db.query_one("SELECT COUNT(*) AS c FROM job_template WHERE id=?", (row["id"],))["c"] == 0
    # 选择模板归属校验
    tpl = job_service.get_for_attribution("builtin", builtin[0]["id"], uid)
    assert tpl is not None
    assert job_service.get_for_attribution("mine", builtin[0]["id"], uid) is None


# ── 异步分析 ───────────────────────────────────────────────────────────────
def test_int08_analysis_async_full_flow(app, client, monkeypatch):
    uid = create_user(app, "analyseuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid)
    calls = mock_chat_success(monkeypatch)

    r = client.post("/analyze", data={
        "resume_id": str(rid), "version_id": str(vid),
        "target_job": "数据分析实习生", "jd_text": "负责数据提取与清洗。", "_csrf_token": "testcsrf"
    })
    assert r.status_code == 302
    m = re.search(r"/analysis/(\d+)/progress", r.headers["Location"])
    assert m
    aid = int(m.group(1))
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "pending" and row["prompt_template_id"] is not None
    assert row["target_job"] == "数据分析实习生" and row["jd_text"] == "负责数据提取与清洗。"

    # 进度页与状态 API（pending）
    r = client.get(f"/analysis/{aid}/progress")
    assert r.status_code == 200 and f'data-id="{aid}"' in r.get_data(as_text=True)
    api = client.get(f"/api/analysis/{aid}/status")
    assert api.status_code == 200 and api.headers.get("Cache-Control") == "no-store"
    data = api.get_json()
    assert set(data.keys()) == {"id", "status", "elapsed_seconds", "error_msg", "redirect_url", "can_retry"}
    assert data["status"] == "pending" and data["redirect_url"] is None and data["can_retry"] is False
    # pending 时结果页跳转进度页
    assert client.get(f"/analysis/{aid}").status_code == 302

    # 执行任务
    analysis_service.run_task(aid)
    assert len(calls) == 1
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "success" and row["score"] == 78
    assert row["llm_model"] == "mock-model" and row["finished_at"]
    parsed = json.loads(row["result_json"])
    assert len(parsed["dimensions"]) == 4

    api = client.get(f"/api/analysis/{aid}/status").get_json()
    assert api["status"] == "success" and api["redirect_url"] == f"/analysis/{aid}"

    r = client.get(f"/analysis/{aid}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "78" in html and "优化建议" in html and "经历改写示范" in html
    assert 'id="result-chart-data"' in html
    # progress 已完成跳转结果页
    r = client.get(f"/analysis/{aid}/progress")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/analysis/{aid}")
    # 历史页与筛选
    r = client.get("/history")
    assert r.status_code == 200 and "数据分析实习生" in r.get_data(as_text=True)
    r = client.get("/history?q=不存在岗位")
    assert "没有符合条件的分析记录" in r.get_data(as_text=True)
    r = client.get("/history?status=success&score_min=70&score_max=80")
    assert "数据分析实习生" in r.get_data(as_text=True)
    r = client.get("/history?date_from=2099-01-01&date_to=2000-01-01")
    assert "日期范围已自动调整" in r.get_data(as_text=True)
    # 再次分析预填
    r = client.get(f"/analyze?analysis_id={aid}")
    html = r.get_data(as_text=True)
    assert "数据分析实习生" in html and "负责数据提取与清洗。" in html
    # 工作台
    r = client.get("/")
    assert r.status_code == 200 and "最近分析" in r.get_data(as_text=True)


def test_int09_duplicate_confirm_and_limit(app, client, monkeypatch):
    uid = create_user(app, "dupuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid)
    base = {"resume_id": str(rid), "version_id": str(vid), "target_job": "测试工程师",
            "jd_text": "", "_csrf_token": "testcsrf"}
    r = client.post("/analyze", data=base)
    assert r.status_code == 302
    # 相同参数再次提交 → 确认页
    r = client.post("/analyze", data=base)
    assert r.status_code == 200 and "检测到近期已有相同分析" in r.get_data(as_text=True)
    # 确认后创建
    base2 = dict(base, confirm_duplicate="1")
    r = client.post("/analyze", data=base2)
    assert r.status_code == 302
    assert db.query_one("SELECT COUNT(*) AS c FROM analysis WHERE user_id=?", (uid,))["c"] == 2
    # 并发上限（默认 3）：再提交一个不同岗位成功，第 4 个被拦截
    r = client.post("/analyze", data=dict(base, target_job="网络工程师"))
    assert r.status_code == 302
    r = client.post("/analyze", data=dict(base, target_job="产品经理助理"), follow_redirects=True)
    assert "有任务正在分析中，请稍后" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM analysis WHERE user_id=?", (uid,))["c"] == 3


def test_int10_and_11_retry_and_failure_messages(app, client, monkeypatch):
    uid = create_user(app, "failuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid)

    # 格式异常重试成功（已由服务层覆盖，这里走 HTTP 全链路）
    from core import llm_client

    class Resp:
        def __init__(self, content):
            self.content = content
            self.model = "mock-model"

    outputs = ['{"score": 60}', result_text()]
    calls = {"n": 0}

    def fake_chat(messages, **kwargs):
        calls["n"] += 1
        return Resp(outputs[calls["n"] - 1])

    monkeypatch.setattr("core.llm_client.chat", fake_chat)
    monkeypatch.setattr(analysis_service, "RETRY_BACKOFF_SECONDS", 0)
    r = client.post("/analyze", data={"resume_id": rid, "version_id": vid, "target_job": "前端开发工程师",
                                      "jd_text": "", "_csrf_token": "testcsrf"})
    aid = int(re.search(r"/analysis/(\d+)/progress", r.headers["Location"]).group(1))
    analysis_service.run_task(aid)
    assert calls["n"] == 2
    assert db.query_one("SELECT status FROM analysis WHERE id=?", (aid,))["status"] == "success"

    # auth 失败不重试
    calls["n"] = 0

    def fake_auth(messages, **kwargs):
        calls["n"] += 1
        raise llm_client.LLMError(llm_client.CATEGORY_AUTH, llm_client.MSG_AUTH, retryable=False)

    monkeypatch.setattr("core.llm_client.chat", fake_auth)
    r = client.post("/analyze", data={"resume_id": rid, "version_id": vid, "target_job": "网络工程师",
                                      "jd_text": "", "_csrf_token": "testcsrf"})
    aid2 = int(re.search(r"/analysis/(\d+)/progress", r.headers["Location"]).group(1))
    analysis_service.run_task(aid2)
    assert calls["n"] == 1
    api = client.get(f"/api/analysis/{aid2}/status").get_json()
    assert api["status"] == "failed" and api["error_msg"] == "模型服务鉴权失败，请联系管理员检查配置"
    assert api["can_retry"] is True


def test_int12_manual_retry_limit_and_fields_cleared(app, client, monkeypatch):
    uid = create_user(app, "retryuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid)
    from core import llm_client

    def fake_auth(messages, **kwargs):
        raise llm_client.LLMError(llm_client.CATEGORY_AUTH, llm_client.MSG_AUTH, retryable=False)

    monkeypatch.setattr("core.llm_client.chat", fake_auth)
    aid = _insert_analysis(uid, rid, vid, "failed", None)
    db.execute("UPDATE analysis SET error_msg='失败原因', retry_count=0 WHERE id=?", (aid,))
    for expected in (1, 2, 3):
        r = client.post(f"/analysis/{aid}/retry", data={"_csrf_token": "testcsrf"}, follow_redirects=True)
        assert "已重新提交分析" in r.get_data(as_text=True)
        row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
        assert row["status"] == "pending" and row["retry_count"] == expected
        assert row["error_msg"] is None and row["result_json"] is None and row["score"] is None
        analysis_service.run_task(aid)
        row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
        assert row["status"] == "failed"
    # 超过上限
    r = client.post(f"/analysis/{aid}/retry", data={"_csrf_token": "testcsrf"}, follow_redirects=True)
    assert "重试次数已达上限" in r.get_data(as_text=True)
    assert db.query_one("SELECT retry_count FROM analysis WHERE id=?", (aid,))["retry_count"] == 3
    assert client.get(f"/api/analysis/{aid}/status").get_json()["can_retry"] is False


def test_int13_14_15_adopt_edit_restore_compare_trend(app, client, monkeypatch):
    uid = create_user(app, "flowuser")
    force_login(client, uid)
    content = ("张明\n求职意向：数据分析实习生\n教育背景\n某大学 网络工程 本科\n"
               "实习经历\n负责整理部门数据，做了一些报表。\n"
               "技能\n熟悉 Python、SQL、Excel，了解 pandas 数据分析工具。")
    rid, vid = create_resume(app, uid, title="流程简历", content=content)
    mock_chat_success(monkeypatch)
    r = client.post("/analyze", data={"resume_id": rid, "version_id": vid,
                                      "target_job": "数据分析实习生", "jd_text": "", "_csrf_token": "testcsrf"})
    aid = int(re.search(r"/analysis/(\d+)/progress", r.headers["Location"]).group(1))
    analysis_service.run_task(aid)

    # 未勾选
    r = client.post(f"/analysis/{aid}/adopt", data={"_csrf_token": "testcsrf"}, follow_redirects=True)
    assert "请至少选择一条改写示范" in r.get_data(as_text=True)
    # 非法索引
    r = client.post(f"/analysis/{aid}/adopt", data={"rewrite_indices": "9", "_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "请至少选择一条改写示范" in r.get_data(as_text=True)
    # 正常采纳
    r = client.post(f"/analysis/{aid}/adopt", data={"rewrite_indices": "0", "_csrf_token": "testcsrf"})
    assert r.status_code == 302 and r.headers["Location"].endswith("#versions")
    v2 = db.query_one("SELECT * FROM resume_version WHERE resume_id=? AND version_no=2", (rid,))
    assert v2 is not None and v2["source"] == "rewrite" and v2["source_analysis_id"] == aid
    assert "主导部门数据清洗与报表自动化" in v2["content"]
    assert v2["change_note"] == "采纳改写 1 条（替换 1 处，跳过 0 条）"
    # 幂等重复采纳
    r = client.post(f"/analysis/{aid}/adopt", data={"rewrite_indices": "0", "_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "内容与当前最新版本一致，未生成新版本" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 2

    # 全部未命中的采纳
    bad_result = make_result(rewrites=[
        {"original": "完全不存在的原文", "rewritten": "改写一"},
        {"original": "也不存在的片段", "rewritten": "改写二"},
    ])
    aid_miss = _insert_analysis(uid, rid, vid, "success", bad_result)
    r = client.post(f"/analysis/{aid_miss}/adopt", data={"rewrite_indices": "0", "_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "改写内容未能匹配原文" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 2

    # 手动编辑：相同内容不生成版本
    cur = db.query_one("SELECT content FROM resume_version WHERE id=?", (v2["id"],))["content"]
    r = client.post(f"/resumes/{rid}/edit", data={"content": cur, "change_note": "", "_csrf_token": "testcsrf"},
                    follow_redirects=True)
    assert "内容未变化，未生成新版本" in r.get_data(as_text=True)
    # 新内容生成 v3
    new_content = cur + "\n项目经历\n校园二手交易平台，负责后端接口开发与数据库设计。"
    r = client.post(f"/resumes/{rid}/edit", data={"content": new_content, "change_note": "补充项目经历",
                                                  "_csrf_token": "testcsrf"})
    assert r.status_code == 302
    v3 = db.query_one("SELECT * FROM resume_version WHERE resume_id=? AND version_no=3", (rid,))
    assert v3 and v3["source"] == "manual" and v3["change_note"] == "补充项目经历"
    # 编辑校验失败重渲染 200
    r = client.post(f"/resumes/{rid}/edit", data={"content": "太短", "_csrf_token": "testcsrf"})
    assert r.status_code == 200 and "20~20000" in r.get_data(as_text=True)
    # 恢复 v1 → v4
    r = client.post(f"/resumes/{rid}/restore/{vid}", data={"_csrf_token": "testcsrf"})
    assert r.status_code == 302 and r.headers["Location"].endswith("#versions")
    v4 = db.query_one("SELECT * FROM resume_version WHERE resume_id=? AND version_no=4", (rid,))
    assert v4 and v4["source"] == "restore" and v4["change_note"] == "恢复自 v1"
    assert v4["content"] == content
    # 恢复当前版本报错
    r = client.post(f"/resumes/{rid}/restore/{v4['id']}", data={"_csrf_token": "testcsrf"}, follow_redirects=True)
    assert "当前已是该版本" in r.get_data(as_text=True)

    # 版本查看页
    r = client.get(f"/resumes/{rid}/versions/{vid}")
    assert r.status_code == 200 and "恢复此版本" in r.get_data(as_text=True) or "当前" in r.get_data(as_text=True)

    # 为两个版本各自创建成功分析，供对比与趋势
    ana_v1 = make_result(score=65)
    _insert_analysis(uid, rid, v3["id"], "success", make_result(score=82))
    r = client.get(f"/resumes/{rid}/compare?a={vid}&b={v3['id']}")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "版本对比" in html and "综合评分对比" in html and "compare-chart-data" in html
    assert "diff-" in html
    # 对比 a==b 重定向提示
    r = client.get(f"/resumes/{rid}/compare?a={vid}&b={vid}", follow_redirects=True)
    assert "请选择两个不同的版本进行对比" in r.get_data(as_text=True)
    # 趋势页
    r = client.get(f"/resumes/{rid}/trend?job=数据分析实习生")
    assert r.status_code == 200 and 'id="trend-data"' in r.get_data(as_text=True)
    m = re.search(r'<script type="application/json" id="trend-data">(.*?)</script>', r.get_data(as_text=True), re.S)
    assert m
    trend_data = json.loads(m.group(1))
    assert trend_data["job"] == "数据分析实习生" and len(trend_data["points"]) == 3
    # 无成功分析的简历趋势空状态
    rid_empty, _ = create_resume(app, uid, title="空数据简历")
    r = client.get(f"/resumes/{rid_empty}/trend")
    assert "暂无成功分析记录" in r.get_data(as_text=True)
    # 只有 1 个版本的对比页空状态
    r = client.get(f"/resumes/{rid_empty}/compare")
    assert "至少需要两个版本才能对比" in r.get_data(as_text=True)


def test_int16_export_preview_and_word(app, client):
    uid = create_user(app, "exportuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid, title="Java后端简历")
    r = client.get(f"/resumes/{rid}/export")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "tpl-classic" in html and "下载 Word" in html and 'id="btn-export-pdf"' in html
    r = client.get(f"/resumes/{rid}/export?template_id=2")
    assert r.status_code == 200 and "tpl-modern" in r.get_data(as_text=True)

    r = client.get(f"/resumes/{rid}/export/word")
    assert r.status_code == 200
    assert MIME_DOCX in r.headers["Content-Type"]
    cd = r.headers["Content-Disposition"]
    assert "attachment;" in cd and "filename*=UTF-8''" in cd
    assert 'filename="resume_v1_' in cd
    doc = Document(io.BytesIO(r.data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert len(text) > 20
    log = db.query_one("SELECT * FROM operation_log WHERE action='export_word' ORDER BY id DESC LIMIT 1")
    assert log is not None and "Java后端简历" in log["detail"] and "经典单栏" in log["detail"]
    assert "张明" not in log["detail"]

    # 非法模板 / 版本不属于该简历 → 404
    assert client.get(f"/resumes/{rid}/export/word?template_id=999").status_code == 404
    assert client.get(f"/resumes/{rid}/export/word?template_id=1&version_id=99999").status_code == 404
    # 停用模板不可用
    db.execute("UPDATE resume_template SET status=0 WHERE id=2")
    assert client.get(f"/resumes/{rid}/export?template_id=2").status_code == 404
    # 全部停用 → 空状态
    db.execute("UPDATE resume_template SET status=0")
    r = client.get(f"/resumes/{rid}/export")
    assert r.status_code == 200 and "暂无可用模板" in r.get_data(as_text=True)
    # 静态资源可访问
    assert client.get("/static/css/style.css").status_code == 200
    assert client.get("/static/vendor/echarts.min.js").status_code == 200
    # 响应头安全检查
    h = client.get("/login").headers
    assert h.get("X-Content-Type-Options") == "nosniff"
    assert h.get("X-Frame-Options") == "SAMEORIGIN"
    assert h.get("Referrer-Policy") == "same-origin"
    assert "default-src 'self'" in h.get("Content-Security-Policy", "")


# ── 管理后台 ───────────────────────────────────────────────────────────────
def test_int17_admin_features(app, client):
    admin = db.query_one("SELECT * FROM user WHERE username='admin'")
    force_login(client, admin["id"])
    token = "testcsrf"

    r = client.get("/admin")
    assert r.status_code == 200 and "用户总数" in r.get_data(as_text=True)
    assert 'id="admin-dashboard-data"' in r.get_data(as_text=True)

    # 用户管理
    bob = create_user(app, "bobadmin")
    r = client.get("/admin/users")
    assert r.status_code == 200 and "bobadmin" in r.get_data(as_text=True)
    r = client.post(f"/admin/users/{bob}/toggle", data={"_csrf_token": token}, follow_redirects=True)
    assert "已禁用用户 bobadmin" in r.get_data(as_text=True)
    assert db.query_one("SELECT status FROM user WHERE id=?", (bob,))["status"] == 0
    r = client.post(f"/admin/users/{bob}/toggle", data={"_csrf_token": token}, follow_redirects=True)
    assert "已启用用户 bobadmin" in r.get_data(as_text=True)
    # 重置密码
    old_hash = db.query_one("SELECT password_hash FROM user WHERE id=?", (bob,))["password_hash"]
    r = client.post(f"/admin/users/{bob}/reset-password", data={"_csrf_token": token}, follow_redirects=True)
    html = r.get_data(as_text=True)
    m = re.search(r"临时密码：([A-Za-z0-9]{12})", html)
    assert m, html[:500]
    temp_pwd = m.group(1)
    new_hash = db.query_one("SELECT password_hash FROM user WHERE id=?", (bob,))["password_hash"]
    assert new_hash != old_hash and security.verify_password(new_hash, temp_pwd)
    log = db.query_one("SELECT detail FROM operation_log WHERE action='admin_user_reset_password' ORDER BY id DESC LIMIT 1")
    assert log["detail"] == "已重置密码" and temp_pwd not in log["detail"]
    # 禁止操作自身/管理员
    r = client.post(f"/admin/users/{admin['id']}/toggle", data={"_csrf_token": token}, follow_redirects=True)
    assert "不能禁用当前登录的管理员账号" in r.get_data(as_text=True)
    r = client.post(f"/admin/users/{admin['id']}/reset-password", data={"_csrf_token": token}, follow_redirects=True)
    assert "请通过个人中心修改本人密码" in r.get_data(as_text=True)
    admin2 = create_user(app, "admin2", role="admin")
    r = client.post(f"/admin/users/{admin2}/toggle", data={"_csrf_token": token}, follow_redirects=True)
    assert "不能禁用管理员账号" in r.get_data(as_text=True)
    r = client.get(f"/admin/users/{bob}")
    assert r.status_code == 200 and "资料摘要" in r.get_data(as_text=True)

    # 内容管理
    rid, vid = create_resume(app, bob, title="Bob简历")
    aid = _insert_analysis(bob, rid, vid, "success", make_result())
    r = client.get("/admin/contents?tab=resumes")
    assert r.status_code == 200 and "Bob简历" in r.get_data(as_text=True)
    r = client.get("/admin/contents?tab=analyses")
    assert r.status_code == 200 and "数据分析实习生" in r.get_data(as_text=True)
    # 按所属用户筛选（页面输入框 + 路由传递 q_user）
    r = client.get("/admin/contents?tab=resumes&q_user=bobadmin")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Bob简历" in html and 'name="q_user"' in html
    r = client.get("/admin/contents?tab=resumes&q_user=nobody")
    assert "Bob简历" not in r.get_data(as_text=True)
    r = client.get("/admin/contents?tab=analyses&q_user=bobadmin")
    assert "数据分析实习生" in r.get_data(as_text=True)
    r = client.get("/admin/contents?tab=analyses&q_user=nobody")
    assert "数据分析实习生" not in r.get_data(as_text=True)
    r = client.get(f"/admin/contents/resumes/{rid}")
    assert r.status_code == 200 and "Bob简历" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM operation_log WHERE action='admin_view_resume'")["c"] == 1
    r = client.get(f"/admin/contents/analyses/{aid}")
    assert r.status_code == 200 and "分项评价" not in r.get_data(as_text=True) or "分析结果" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM operation_log WHERE action='admin_view_analysis'")["c"] == 1
    # 删除内容
    r = client.post(f"/admin/contents/analyses/{aid}/delete", data={"_csrf_token": token}, follow_redirects=True)
    assert "分析记录已删除" in r.get_data(as_text=True)
    assert db.query_one("SELECT is_deleted FROM analysis WHERE id=?", (aid,))["is_deleted"] == 1
    r = client.post(f"/admin/contents/resumes/{rid}/delete", data={"_csrf_token": token}, follow_redirects=True)
    assert "简历已删除" in r.get_data(as_text=True)
    assert db.query_one("SELECT is_deleted FROM resume WHERE id=?", (rid,))["is_deleted"] == 1

    # 岗位模板管理
    r = client.get("/admin/job-templates")
    assert r.status_code == 200 and "数据分析实习生" in r.get_data(as_text=True)
    r = client.post("/admin/job-templates", data={"title": "新全局岗位", "category": "测试类",
                                                  "jd_text": "JD 内容", "status": "1", "sort_order": "20",
                                                  "_csrf_token": token}, follow_redirects=True)
    assert "岗位模板已创建" in r.get_data(as_text=True)
    tpl = db.query_one("SELECT * FROM job_template WHERE title='新全局岗位'")
    assert tpl and tpl["owner_user_id"] is None
    # 同名冲突
    r = client.post("/admin/job-templates", data={"title": "新全局岗位", "category": "", "jd_text": "",
                                                  "status": "1", "sort_order": "0", "_csrf_token": token},
                    follow_redirects=True)
    assert "已存在同名内置岗位" in r.get_data(as_text=True)
    # 更新
    r = client.post(f"/admin/job-templates/{tpl['id']}/update", data={
        "title": "新全局岗位改", "category": "测试类", "jd_text": "更新 JD", "status": "1",
        "sort_order": "21", "_csrf_token": token}, follow_redirects=True)
    assert "岗位模板已更新" in r.get_data(as_text=True)
    assert db.query_one("SELECT title FROM job_template WHERE id=?", (tpl["id"],))["title"] == "新全局岗位改"
    # 被引用时降级停用
    bob2 = create_user(app, "bob2")
    rid2, vid2 = create_resume(app, bob2)
    aid2 = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,job_template_id,target_job,jd_text,status,created_at) "
        "VALUES (?,?,?,?,?,'','failed',?)", (bob2, rid2, vid2, tpl["id"], "x", now_str())
    ).lastrowid
    r = client.post(f"/admin/job-templates/{tpl['id']}/delete", data={"_csrf_token": token}, follow_redirects=True)
    assert "已停用而非删除" in r.get_data(as_text=True)
    assert db.query_one("SELECT status FROM job_template WHERE id=?", (tpl["id"],))["status"] == 0
    # 无引用可删除
    r = client.post("/admin/job-templates", data={"title": "待删除岗位", "category": "", "jd_text": "",
                                                  "status": "1", "sort_order": "30", "_csrf_token": token})
    tpl_del = db.query_one("SELECT * FROM job_template WHERE title='待删除岗位'")
    r = client.post(f"/admin/job-templates/{tpl_del['id']}/delete", data={"_csrf_token": token}, follow_redirects=True)
    assert "岗位模板已删除" in r.get_data(as_text=True)
    assert db.query_one("SELECT COUNT(*) AS c FROM job_template WHERE id=?", (tpl_del["id"],))["c"] == 0
    # 内置模板不可删除
    builtin = db.query_one("SELECT * FROM job_template WHERE is_builtin=1 LIMIT 1")
    r = client.post(f"/admin/job-templates/{builtin['id']}/delete", data={"_csrf_token": token}, follow_redirects=True)
    assert "内置岗位模板不可删除" in r.get_data(as_text=True)

    # 简历模板管理
    r = client.get("/admin/resume-templates")
    assert r.status_code == 200 and "经典单栏" in r.get_data(as_text=True)
    # 非法 JSON 保留重渲染
    r = client.post("/admin/resume-templates/1/update", data={
        "name": "经典单栏", "description": "新描述", "status": "1", "sort_order": "1",
        "style_config_json": "{bad json", "_csrf_token": token})
    assert r.status_code == 200 and "样式配置 JSON 不合法" in r.get_data(as_text=True)
    # 缺少必需字段
    r = client.post("/admin/resume-templates/1/update", data={
        "name": "经典单栏", "description": "新描述", "status": "1", "sort_order": "1",
        "style_config_json": "{\"key\":\"classic\"}", "_csrf_token": token})
    assert r.status_code == 200 and "缺少字段" in r.get_data(as_text=True)
    # 合法更新
    style = json.loads(db.query_one("SELECT style_config_json FROM resume_template WHERE id=1")["style_config_json"])
    style["body"]["font_size_pt"] = 11
    r = client.post("/admin/resume-templates/1/update", data={
        "name": "经典单栏", "description": "新描述", "status": "1", "sort_order": "1",
        "style_config_json": json.dumps(style, ensure_ascii=False), "_csrf_token": token})
    assert r.status_code == 302
    tpl_row = db.query_one("SELECT * FROM resume_template WHERE id=1")
    assert tpl_row["description"] == "新描述" and '"font_size_pt": 11' in tpl_row["style_config_json"]

    # 模型配置
    r = client.get("/admin/model")
    assert r.status_code == 200 and "模型与系统配置" in r.get_data(as_text=True)
    # 非法 temperature → 200 逐字段错误，不保存
    r = client.post("/admin/model", data={"model": "deepseek-chat", "temperature": "2.0",
                                          "_csrf_token": token})
    assert r.status_code == 200 and "temperature 需在 0~1 之间" in r.get_data(as_text=True)
    # 合法保存
    r = client.post("/admin/model", data={
        "base_url": "https://api.deepseek.com", "model": "new-model", "api_key": "sk-newkey-12345678",
        "temperature": "0.5", "timeout": "120", "task_timeout": "180", "max_resume_chars": "8000",
        "max_workers": "3", "max_retry": "3", "max_upload_mb": "5", "max_concurrent_per_user": "3",
        "_csrf_token": token})
    assert r.status_code == 302
    assert config_manager.get("llm.model") == "new-model"
    assert config_manager.get("llm.api_key") == "sk-newkey-12345678"
    stored = db.query_one("SELECT * FROM system_config WHERE config_key='llm.api_key'")
    assert stored["config_value"].startswith("enc:v1:") and "sk-newkey" not in stored["config_value"]
    log = db.query_one("SELECT detail FROM operation_log WHERE action='admin_model_update' ORDER BY id DESC LIMIT 1")
    assert "llm.model" in log["detail"] and "sk-newkey" not in log["detail"]
    r = client.get("/admin/model")
    html = r.get_data(as_text=True)
    assert "sk-newkey-12345678" not in html and "sk-****5678" in html
    # api_key 留空不覆盖
    r = client.post("/admin/model", data={
        "base_url": "https://api.deepseek.com", "model": "new-model", "api_key": "",
        "temperature": "0.5", "timeout": "120", "task_timeout": "180", "max_resume_chars": "8000",
        "max_workers": "3", "max_retry": "3", "max_upload_mb": "5", "max_concurrent_per_user": "3",
        "_csrf_token": token})
    assert r.status_code == 302
    assert config_manager.get("llm.api_key") == "sk-newkey-12345678"

    # 提示词管理
    r = client.get("/admin/prompts")
    assert r.status_code == 200 and "简历分析默认提示词" in r.get_data(as_text=True)
    r = client.post("/admin/prompts/save", data={"content": "太短", "_csrf_token": token})
    assert r.status_code == 200 and "50~8000" in r.get_data(as_text=True)
    new_prompt = seed.DEFAULT_PROMPT_CONTENT + "\n补充要求：保持客观。"
    r = client.post("/admin/prompts/save", data={"content": new_prompt, "_csrf_token": token})
    assert r.status_code == 302
    active = db.query_one("SELECT * FROM prompt_template WHERE is_active=1")
    assert active["version"] == 2 and "保持客观" in active["content"]
    old = db.query_one("SELECT * FROM prompt_template WHERE version=1")
    assert old["is_active"] == 0
    r = client.get(f"/admin/prompts/{old['id']}")
    assert r.status_code == 200 and "简历分析默认提示词" in r.get_data(as_text=True)
    r = client.post("/admin/prompts/restore-default", data={"_csrf_token": token}, follow_redirects=True)
    assert "已以内置默认内容创建并启用新版本 v3" in r.get_data(as_text=True)
    r = client.post(f"/admin/prompts/{old['id']}/activate", data={"_csrf_token": token}, follow_redirects=True)
    assert "已将 v1 内容发布为 v4" in r.get_data(as_text=True)
    active = db.query_one("SELECT * FROM prompt_template WHERE is_active=1")
    assert active["version"] == 4 and active["content"] == seed.DEFAULT_PROMPT_CONTENT

    # 操作日志
    r = client.get("/admin/logs")
    assert r.status_code == 200 and "操作日志" in r.get_data(as_text=True)
    r = client.get("/admin/logs?action=admin_model_update")
    assert "保存模型配置" in r.get_data(as_text=True)
    r = client.get("/admin/logs?username=admin")
    assert r.status_code == 200
    assert client.post("/admin/logs/1/delete", data={"_csrf_token": token}).status_code in (404, 405)


def test_int17_model_config_log_no_secret_in_file(app, tmp_path):
    admin = db.query_one("SELECT * FROM user WHERE username='admin'")
    client = app.test_client()
    force_login(client, admin["id"])
    r = client.post("/admin/model", data={"api_key": "sk-supersecret-987654321", "model": "deepseek-chat",
                                          "_csrf_token": "testcsrf"})
    assert r.status_code == 302
    log_text = ""
    for p in (tmp_path / "logs").glob("*.log"):
        log_text += p.read_text(encoding="utf-8", errors="ignore")
    assert "sk-supersecret-987654321" not in log_text


def test_int18_seed_idempotent_and_demo(tmp_path, monkeypatch):
    monkeypatch.setenv("RESUME_OPT_LLM_API_KEY", "sk-testkey-1234567890")
    app = create_app({"TESTING": True, "ROOT": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"),
                      "UPLOAD_DIR": str(tmp_path / "up"), "LOG_DIR": str(tmp_path / "logs"),
                      "NO_TASK_RUNNER": True})
    try:
        counts = {
            "user": db.query_one("SELECT COUNT(*) AS c FROM user")["c"],
            "job": db.query_one("SELECT COUNT(*) AS c FROM job_template")["c"],
            "tpl": db.query_one("SELECT COUNT(*) AS c FROM resume_template")["c"],
            "prompt": db.query_one("SELECT COUNT(*) AS c FROM prompt_template")["c"],
            "config": db.query_one("SELECT COUNT(*) AS c FROM system_config")["c"],
        }
        db.execute("UPDATE user SET nickname='自定义昵称' WHERE username='admin'")
        db.init_db()
        seed.run(config_manager)
        for table, col in (("user", "c"), ("job_template", "c"), ("resume_template", "c"),
                           ("prompt_template", "c"), ("system_config", "c")):
            after = db.query_one(f"SELECT COUNT(*) AS c FROM {table}")["c"]
            key = {"job_template": "job", "resume_template": "tpl", "prompt_template": "prompt",
                   "system_config": "config", "user": "user"}[table]
            assert after == counts[key]
        assert db.query_one("SELECT nickname FROM user WHERE username='admin'")["nickname"] == "自定义昵称"
        assert db.query_one("SELECT COUNT(*) AS c FROM user WHERE username='demo'")["c"] == 0
    finally:
        db.close_thread_conn()

    # demo 数据开关
    tmp2 = tmp_path / "demo"
    monkeypatch.setenv("RESUME_OPT_SEED_DEMO_RESUME", "true")
    app2 = create_app({"TESTING": True, "ROOT": str(tmp2), "DB_PATH": str(tmp2 / "t.db"),
                       "UPLOAD_DIR": str(tmp2 / "up"), "LOG_DIR": str(tmp2 / "logs"),
                       "NO_TASK_RUNNER": True})
    try:
        demo = db.query_one("SELECT * FROM user WHERE username='demo'")
        assert demo is not None and demo["nickname"] == "演示用户"
        resume = db.query_one("SELECT * FROM resume WHERE user_id=?", (demo["id"],))
        assert resume is not None and resume["title"] == "示例简历（网络工程）"
        assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (resume["id"],))["c"] == 1
    finally:
        db.close_thread_conn()


def test_int19_20_recover_expire_via_api_context(app, client):
    uid = create_user(app, "recuser")
    force_login(client, uid)
    rid, vid = create_resume(app, uid)
    aid = _insert_analysis(uid, rid, vid, "pending")
    assert task_runner.recover_stale_tasks() == 1
    row = db.query_one("SELECT * FROM analysis WHERE id=?", (aid,))
    assert row["status"] == "failed" and row["error_msg"] == "服务重启，任务中断，请重试"
    api = client.get(f"/api/analysis/{aid}/status").get_json()
    assert api["status"] == "failed" and api["error_msg"] == "服务重启，任务中断，请重试"

    aid2 = _insert_analysis(uid, rid, vid, "processing")
    db.execute("UPDATE analysis SET started_at=? WHERE id=?",
               ("2020-01-01 00:00:00", aid2))
    assert task_runner.expire_timed_out() >= 1
    row2 = db.query_one("SELECT * FROM analysis WHERE id=?", (aid2,))
    assert row2["status"] == "failed" and row2["error_msg"] == "分析超时，请重试"


def test_500_page_and_security_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("RESUME_OPT_LLM_API_KEY", "sk-testkey-1234567890")
    app = create_app({"TESTING": True, "ROOT": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"),
                      "UPLOAD_DIR": str(tmp_path / "up"), "LOG_DIR": str(tmp_path / "logs"),
                      "NO_TASK_RUNNER": True})

    @app.route("/_boom")
    def _boom():
        raise RuntimeError("boom test")

    client = app.test_client()
    try:
        r = client.get("/_boom")
        assert r.status_code == 500
        html = r.get_data(as_text=True)
        assert "服务暂时不可用" in html and "Traceback" not in html and "boom test" not in html
        error_log = (tmp_path / "logs" / "error.log").read_text(encoding="utf-8", errors="ignore")
        assert "RuntimeError: boom test" in error_log
        # 404 页面与响应头
        r = client.get("/no-such-page")
        assert r.status_code == 404 and "页面或记录不存在" in r.get_data(as_text=True)
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
    finally:
        db.close_thread_conn()
