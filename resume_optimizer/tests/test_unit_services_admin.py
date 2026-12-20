# -*- coding: utf-8 -*-
"""单元测试：services/admin_service 全部函数。"""
import json
import re
from datetime import datetime, timedelta

import pytest

from core import config_manager, db, llm_client, security
from core.seed import DEFAULT_PROMPT_CONTENT, DEFAULT_PROMPT_NAME, CLASSIC_STYLE
from core.utils import BusinessError, NotFoundError, ValidationError, now_str
from services import admin_service
from tests.conftest import create_resume, create_user, make_result


def _admin():
    return db.query_one("SELECT * FROM user WHERE role='admin' ORDER BY id LIMIT 1")


def _mkuser(username, status=1, email=None, created=None, role="user"):
    created = created or now_str()
    cur = db.execute(
        "INSERT INTO user(username,email,password_hash,nickname,role,status,created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (username, email or f"{username}@example.com", security.hash_password("Passw0rd1"),
         username, role, status, created),
    )
    return cur.lastrowid


def _insert_analysis(uid, rid, vid, status="success", score=None, target_job="岗位",
                     created=None, finished=None, is_deleted=0, job_template_id=None,
                     result_json=None):
    now = created or now_str()
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,job_template_id,target_job,jd_text,status,"
        "score,result_json,is_deleted,created_at,finished_at) VALUES (?,?,?,?,?,'',?,?,?,?,?,?)",
        (uid, rid, vid, job_template_id, target_job, status, score, result_json,
         is_deleted, now, finished or now),
    )
    return cur.lastrowid


# ══════════════════════════════════════════════════════════════════════════
# 小工具与看板
# ══════════════════════════════════════════════════════════════════════════
def test_admin_small_helpers(app):
    admin = _admin()
    assert admin_service._admin_brief(admin) == {
        "id": admin["id"], "username": admin["username"], "role": "admin"}
    assert admin_service._valid_date("2026-12-19") is True
    assert admin_service._valid_date("2026/12/19") is False
    assert admin_service._valid_date(None) is False
    assert admin_service._normalize_dates(" 2026-12-10 ", "2026-12-01") == \
        ("2026-12-01", "2026-12-10")
    assert admin_service._normalize_dates("bad", "2026-12-01") == ("", "2026-12-01")
    assert admin_service._normalize_dates("", "") == ("", "")
    pwd = admin_service._generate_temp_password()
    assert len(pwd) == 12 and pwd.isalnum()
    assert re.search(r"[A-Z]", pwd) and re.search(r"[a-z]", pwd) and re.search(r"\d", pwd)
    pwd2 = admin_service._generate_temp_password(16)
    assert len(pwd2) == 16
    pwd3 = admin_service._generate_temp_password(6)
    assert len(pwd3) == 6 and re.search(r"[A-Z]", pwd3) and re.search(r"[a-z]", pwd3) \
        and re.search(r"\d", pwd3)


def test_admin_dashboard_stats(app):
    today = datetime.now().strftime("%Y-%m-%d")
    old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d 10:00:00")
    admin = _admin()
    db.execute("UPDATE user SET created_at=? WHERE id=?", (old, admin["id"]))
    u1 = _mkuser("stat1", created=now_str())
    u2 = _mkuser("stat2", created=(datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d 10:00:00"))
    r1, v1 = create_resume(app, u1, title="统计简历1")
    r2, v2 = create_resume(app, u1, title="统计简历2")
    r3, v3 = create_resume(app, u2, title="已删简历")
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (r3,))
    tb = _insert_analysis(u1, r1, v1, "success", 80, "岗位A", created=now_str())
    _insert_analysis(u1, r1, v1, "success", 90, "岗位A", created=now_str())
    _insert_analysis(u1, r1, v1, "success", 85, "岗位A", created=old)
    _insert_analysis(u1, r2, v2, "failed", None, "岗位B", created=now_str())
    _insert_analysis(u1, r2, v2, "pending", None, "岗位B", created=now_str())
    _insert_analysis(u1, r2, v2, "success", 99, "岗位C", created=now_str(), is_deleted=1)
    _insert_analysis(u1, r2, v2, "success", 60, "岗位D", created=now_str())
    _insert_analysis(u1, r2, v2, "success", 61, "岗位E", created=now_str())
    _insert_analysis(u1, r2, v2, "success", 62, "岗位F", created=now_str())
    _insert_analysis(u1, r2, v2, "success", 63, "", created=now_str())
    _insert_analysis(u1, r3, v3, "success", 70, "岗位G", created=now_str())

    stats = admin_service.dashboard_stats()
    assert stats["users_total"] == 3
    assert stats["users_today"] == 1  # 仅 stat1（admin 为 30 天前，stat2 为 2 天前）
    assert stats["users_7d"] == 2
    assert stats["resumes_total"] == 2
    # 统计仅按 analysis.is_deleted 过滤：80,90,85,失败,pending,60,61,62,63,70 = 10 条；成功 8 条
    assert stats["analyses_total"] == 10
    assert stats["analyses_success"] == 8
    assert stats["analyses_failed"] == 1
    assert stats["avg_score"] == round((80 + 90 + 85 + 60 + 61 + 62 + 63 + 70) / 8, 1)
    assert len(stats["daily_7d"]) == 7
    assert stats["daily_7d"][-1] == {"date": today, "count": 9}
    jobs = [j["job"] for j in stats["top_jobs"]]
    assert len(jobs) == 5 and jobs[:2] == ["岗位A", "岗位B"]
    counts = {j["job"]: j["count"] for j in stats["top_jobs"]}
    assert counts["岗位A"] == 3 and counts["岗位B"] == 2
    assert "岗位F" in jobs and "岗位C" not in jobs and "" not in jobs


# ══════════════════════════════════════════════════════════════════════════
# 用户管理
# ══════════════════════════════════════════════════════════════════════════
def test_admin_list_users_and_detail(app):
    _mkuser("alice", status=1, email="alice@test.com")
    _mkuser("bob", status=1, email="bob@test.com")
    _mkuser("a%b_c", status=1, email="special@test.com")
    db.execute("UPDATE user SET status=0 WHERE username='bob'")
    # 转为直接插入以加速分页测试
    for i in range(9):
        _mkuser(f"page{i:02d}", email=f"p{i}@test.com")

    rows, info = admin_service.list_users()
    expected_total = db.query_one("SELECT COUNT(*) AS c FROM user")["c"]
    assert info["total"] == expected_total
    assert info["per_page"] == 10 and info["pages"] == (expected_total + 9) // 10
    assert len(rows) == 10 and info["has_next"]
    assert rows[0]["id"] < rows[1]["id"]
    rows2, info2 = admin_service.list_users(page=2)
    assert len(rows2) == expected_total - 10

    # 搜索用户名/邮箱，% 转义
    rows, info = admin_service.list_users(q="alice")
    assert [r["username"] for r in rows] == ["alice"]
    rows, info = admin_service.list_users(q="bob@test.com")
    assert [r["username"] for r in rows] == ["bob"]
    rows, info = admin_service.list_users(q="a%b")
    assert [r["username"] for r in rows] == ["a%b_c"]
    rows, info = admin_service.list_users(q="a_")
    assert rows == []  # 下划线被转义为字面量

    rows, info = admin_service.list_users(status="0")
    assert [r["username"] for r in rows] == ["bob"]
    rows, info = admin_service.list_users(status="1")
    assert all(r["status"] == 1 for r in rows)
    rows, info = admin_service.list_users(status="bad")
    assert info["total"] == expected_total

    # 简历/分析计数排除已删除；包含当前版本号
    alice_id = db.query_one("SELECT id FROM user WHERE username='alice'")["id"]
    rid, vid = create_resume(app, alice_id, title="A1")
    create_resume(app, alice_id, title="A2")
    _insert_analysis(alice_id, rid, vid, "success", 80)
    _insert_analysis(alice_id, rid, vid, "failed", None, is_deleted=1)
    rows, _ = admin_service.list_users(q="alice")
    assert rows[0]["resume_count"] == 2 and rows[0]["analysis_count"] == 1

    detail = admin_service.get_user_detail(alice_id)
    assert detail["user"]["username"] == "alice"
    assert len(detail["resumes"]) == 2 and detail["resumes"][0]["current_version_no"] == 1
    assert len(detail["analyses"]) == 2  # 详情列表展示含软删除
    with pytest.raises(NotFoundError):
        admin_service.get_user_detail(99999)


def test_admin_toggle_user_reset_password(app):
    admin = _admin()
    admin_id = admin["id"]
    uid = create_user(app, "normaluser", password="Passw0rd1")
    admin2_id = _mkuser("admin2", role="admin")
    with pytest.raises(BusinessError) as ei:
        admin_service.toggle_user(admin, admin_id)
    assert "不能禁用当前登录的管理员" in ei.value.message
    with pytest.raises(NotFoundError):
        admin_service.toggle_user(admin, 99999)
    with pytest.raises(BusinessError) as ei:
        admin_service.toggle_user(admin, admin2_id)
    assert "不能禁用管理员账号" in ei.value.message

    out = admin_service.toggle_user(admin, uid, ip="1.2.3.4")
    assert out == {"id": uid, "username": "normaluser", "status": 0}
    assert db.query_one("SELECT status FROM user WHERE id=?", (uid,))["status"] == 0
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_user_disable' AND target_id=?",
                       (uid,))
    assert "禁用" in log["detail"] and log["ip"] == "1.2.3.4"
    out = admin_service.toggle_user(admin, uid)
    assert out["status"] == 1
    assert db.query_one("SELECT 1 FROM operation_log WHERE action='admin_user_enable' AND target_id=?",
                        (uid,)) is not None

    assert admin_service.get_username(uid) == "normaluser"
    with pytest.raises(NotFoundError):
        admin_service.get_username(99999)

    with pytest.raises(BusinessError) as ei:
        admin_service.reset_password(admin, admin_id)
    assert "个人中心" in ei.value.message
    with pytest.raises(NotFoundError):
        admin_service.reset_password(admin, 99999)
    with pytest.raises(BusinessError) as ei:
        admin_service.reset_password(admin, admin2_id)
    assert "不能重置管理员" in ei.value.message
    temp = admin_service.reset_password(admin, uid, ip="2.2.2.2")
    assert len(temp) == 12
    hash_row = db.query_one("SELECT password_hash FROM user WHERE id=?", (uid,))
    assert security.verify_password(hash_row["password_hash"], temp)
    assert not security.verify_password(hash_row["password_hash"], "Passw0rd1")
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_user_reset_password' AND target_id=?",
                       (uid,))
    assert log["detail"] == "已重置密码" and temp not in log["detail"] and log["ip"] == "2.2.2.2"


# ══════════════════════════════════════════════════════════════════════════
# 内容管理
# ══════════════════════════════════════════════════════════════════════════
def test_admin_search_and_view_delete_content(app):
    admin = _admin()
    u1 = _mkuser("creator1")
    u2 = _mkuser("creator2")
    r1, v1 = create_resume(app, u1, title="100%简历")
    r2, v2 = create_resume(app, u1, title="普通简历")
    r3, v3 = create_resume(app, u2, title="他人简历")
    db.execute("UPDATE resume SET created_at=? WHERE id=?", ("2026-12-01 10:00:00", r1))
    db.execute("UPDATE resume SET created_at=? WHERE id=?", ("2026-12-05 10:00:00", r2))
    db.execute("UPDATE resume SET created_at=? WHERE id=?", ("2026-12-10 10:00:00", r3))
    r_del, _ = create_resume(app, u1, title="已删除")
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (r_del,))

    rows, info = admin_service.search_resumes()
    assert [r["id"] for r in rows] == [r3, r2, r1]
    assert rows[0]["username"] == "creator2" and rows[0]["current_version_no"] == 1
    rows, _ = admin_service.search_resumes(q_user="creator1")
    assert [r["id"] for r in rows] == [r2, r1]
    rows, _ = admin_service.search_resumes(q_title="100%")
    assert [r["id"] for r in rows] == [r1]
    rows, _ = admin_service.search_resumes(q_title="100_")
    assert rows == []
    rows, _ = admin_service.search_resumes(date_from="2026-12-10", date_to="2026-12-01")
    assert [r["id"] for r in rows] == [r3, r2, r1]
    rows, _ = admin_service.search_resumes(date_from="2026-12-02", date_to="2026-12-06")
    assert [r["id"] for r in rows] == [r2]
    rows, _ = admin_service.search_resumes(date_from="bad")
    assert len(rows) == 3

    # 分析检索
    a1 = _insert_analysis(u1, r1, v1, "success", 80, "数据分析", created="2026-12-01 10:00:00")
    a2 = _insert_analysis(u1, r2, v2, "failed", None, "Java开发", created="2026-12-05 10:00:00")
    a3 = _insert_analysis(u2, r3, v3, "success", 90, "前端开发", created="2026-12-10 10:00:00")
    a4 = _insert_analysis(u1, r1, v1, "success", 85, "数据分析", created="2026-12-03 10:00:00",
                          is_deleted=1)
    a5 = _insert_analysis(u1, r_del, db.query_one("SELECT current_version_id AS v FROM resume WHERE id=?",
                                                  (r_del,))["v"],
                          "success", 70, "隐藏", created="2026-12-02 10:00:00")
    rows, info = admin_service.search_analyses()
    assert [r["id"] for r in rows] == [a3, a2, a1]
    assert rows[0]["username"] == "creator2" and rows[0]["resume_title"] == "他人简历"
    assert rows[0]["version_no"] == 1
    rows, _ = admin_service.search_analyses(q_user="creator1")
    assert [r["id"] for r in rows] == [a2, a1]
    rows, _ = admin_service.search_analyses(q_job="数据分析")
    assert [r["id"] for r in rows] == [a1]
    rows, _ = admin_service.search_analyses(date_from="2026-12-04", date_to="2026-12-10")
    assert [r["id"] for r in rows] == [a3, a2]
    rows, _ = admin_service.search_analyses(date_from="2026-12-10", date_to="2026-12-04")
    assert [r["id"] for r in rows] == [a3, a2]

    # admin_view_resume
    view = admin_service.admin_view_resume(r1, admin, ip="3.3.3.3")
    assert view["resume"]["username"] == "creator1" and view["version"]["id"] == v1
    assert len(view["versions"]) == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_view_resume' AND target_id=?",
                       (r1,))
    assert "100%简历" in log["detail"] and "creator1" in log["detail"] and log["ip"] == "3.3.3.3"
    with pytest.raises(NotFoundError):
        admin_service.admin_view_resume(r_del, admin)
    with pytest.raises(NotFoundError):
        admin_service.admin_view_resume(99999, admin)

    # admin_view_analysis：result_json 容错
    valid_json = json.dumps(make_result(), ensure_ascii=False)
    _insert_analysis(u1, r1, v1, "success", 80, "J", result_json=valid_json)
    aid_ok = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    v = admin_service.admin_view_analysis(aid_ok, admin, ip="4.4.4.4")
    assert isinstance(v["data"], dict) and v["data"]["score"] == 78
    assert v["analysis"]["username"] == "creator1"
    assert v["analysis"]["version_content"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_view_analysis' AND target_id=?",
                       (aid_ok,))
    assert log is not None and log["ip"] == "4.4.4.4"
    for bad_json in ("[1,2]", "{bad", "", None):
        _insert_analysis(u1, r1, v1, "success", 80, "J", result_json=bad_json)
        aid_bad = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
        assert admin_service.admin_view_analysis(aid_bad, admin)["data"] is None
    with pytest.raises(NotFoundError):
        admin_service.admin_view_analysis(a4, admin)  # 已删除
    with pytest.raises(NotFoundError):
        admin_service.admin_view_analysis(a5, admin)  # 简历已删除
    with pytest.raises(NotFoundError):
        admin_service.admin_view_analysis(99999, admin)

    # 后台删除
    with pytest.raises(NotFoundError):
        admin_service.admin_delete_resume(r_del, admin)
    admin_service.admin_delete_resume(r2, admin, ip="5.5.5.5")
    assert db.query_one("SELECT is_deleted FROM resume WHERE id=?", (r2,))["is_deleted"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_resume_delete' AND target_id=?",
                       (r2,))
    assert "普通简历" in log["detail"] and log["ip"] == "5.5.5.5"
    with pytest.raises(NotFoundError):
        admin_service.admin_delete_resume(r2, admin)

    with pytest.raises(NotFoundError):
        admin_service.admin_delete_analysis(a4, admin)
    admin_service.admin_delete_analysis(a2, admin, ip="6.6.6.6")
    assert db.query_one("SELECT is_deleted FROM analysis WHERE id=?", (a2,))["is_deleted"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_analysis_delete' AND target_id=?",
                       (a2,))
    assert "Java开发" in log["detail"] and log["ip"] == "6.6.6.6"
    with pytest.raises(NotFoundError):
        admin_service.admin_delete_analysis(a2, admin)


# ══════════════════════════════════════════════════════════════════════════
# 岗位模板
# ══════════════════════════════════════════════════════════════════════════
def test_admin_job_templates_crud(app):
    admin = _admin()
    uid = create_user(app, "jtuser")
    my_job = admin_service.save_job_template(
        admin, None, title="全局模板A", category=" 类别 ", jd_text=" JD ", status=1, sort_order=5,
        ip="1.1.1.1")
    row = db.query_one("SELECT * FROM job_template WHERE id=?", (my_job,))
    assert row["title"] == "全局模板A" and row["category"] == "类别" and row["jd_text"] == "JD"
    assert row["owner_user_id"] is None and row["is_builtin"] == 0 and row["status"] == 1
    assert row["sort_order"] == 5
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_job_template_save' AND target_id=?",
                       (my_job,))
    assert "新增《全局模板A》" in log["detail"] and log["ip"] == "1.1.1.1"

    # 校验错误
    cases = [
        ({"title": "  "}, "title"), ({"title": "x" * 101}, "title"),
        ({"title": "ok", "category": "c" * 21}, "category"),
        ({"title": "ok", "jd_text": "j" * 5001}, "jd_text"),
        ({"title": "ok", "status": 2}, "status"), ({"title": "ok", "status": "x"}, "status"),
        ({"title": "ok", "sort_order": "x"}, "sort_order"),
        ({"title": "ok", "sort_order": 1000}, "sort_order"),
    ]
    for kwargs, field in cases:
        with pytest.raises(ValidationError) as ei:
            admin_service.save_job_template(admin, None, **kwargs)
        assert ei.value.field == field
    # 同名内置岗位冲突
    with pytest.raises(BusinessError) as ei:
        admin_service.save_job_template(admin, None, title="全局模板A")
    assert "同名" in ei.value.message

    # 更新：不存在 / 私有模板不可改 / 同名冲突 / 成功
    with pytest.raises(NotFoundError):
        admin_service.save_job_template(admin, 99999, title="X")
    private_id = db.execute(
        "INSERT INTO job_template(title,owner_user_id,is_builtin,status,created_at,updated_at) "
        "VALUES ('私人岗位',?,0,1,datetime('now'),datetime('now'))", (uid,)).lastrowid
    with pytest.raises(NotFoundError):
        admin_service.save_job_template(admin, private_id, title="改名")
    builtin = db.query_one("SELECT * FROM job_template WHERE owner_user_id IS NULL AND is_builtin=1 "
                           "ORDER BY id LIMIT 1")
    with pytest.raises(BusinessError):
        admin_service.save_job_template(admin, builtin["id"], title="全局模板A")
    ret = admin_service.save_job_template(admin, my_job, title="全局模板A2", category="",
                                          jd_text="JD2", status=0, sort_order=-3, ip="2.2.2.2")
    assert ret == my_job
    row = db.query_one("SELECT * FROM job_template WHERE id=?", (my_job,))
    assert row["title"] == "全局模板A2" and row["category"] is None and row["jd_text"] == "JD2"
    assert row["status"] == 0 and row["sort_order"] == -3
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_job_template_save' AND target_id=? "
                       "ORDER BY id DESC", (my_job,))
    assert "修改《全局模板A2》" in log["detail"] and log["ip"] == "2.2.2.2"

    # 列表：内置优先 + 排序；搜索；引用数
    rows, info = admin_service.list_job_templates()
    assert info["total"] >= 8
    # 内置/全局模板（owner_user_id IS NULL）排在私有岗位之前，组内按 sort_order 升序
    assert rows[0]["id"] == my_job and rows[0]["sort_order"] == -3
    first_builtin = rows[1]
    assert first_builtin["owner_user_id"] is None and first_builtin["is_builtin"] == 1
    assert first_builtin["ref_count"] == 0
    rows, info = admin_service.list_job_templates(q="私人")
    assert len(rows) == 1 and rows[0]["owner_username"] == "jtuser"
    rows, _ = admin_service.list_job_templates(q="%")
    assert rows == []

    # 删除：内置不可删；私有不可删；无引用删除；有引用降级停用
    with pytest.raises(BusinessError) as ei:
        admin_service.delete_job_template(admin, builtin["id"])
    assert "内置" in ei.value.message
    with pytest.raises(NotFoundError):
        admin_service.delete_job_template(admin, private_id)
    with pytest.raises(NotFoundError):
        admin_service.delete_job_template(admin, 99999)
    out = admin_service.delete_job_template(admin, my_job, ip="3.3.3.3")
    assert out == {"deleted": True}
    assert db.query_one("SELECT 1 FROM job_template WHERE id=?", (my_job,)) is None
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_job_template_delete' AND target_id=?",
                       (my_job,))
    assert "删除《全局模板A2》" in log["detail"]

    ref_id = admin_service.save_job_template(admin, None, title="被引用模板")
    rid, vid = create_resume(app, uid)
    _insert_analysis(uid, rid, vid, "success", 80, "岗位", job_template_id=ref_id)
    rows, _ = admin_service.list_job_templates(q="被引用")
    assert rows[0]["ref_count"] == 1
    out2 = admin_service.delete_job_template(admin, ref_id, ip="4.4.4.4")
    assert out2 == {"deleted": False, "disabled": True}
    row = db.query_one("SELECT * FROM job_template WHERE id=?", (ref_id,))
    assert row is not None and row["status"] == 0
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_job_template_delete' AND target_id=? "
                       "ORDER BY id DESC", (ref_id,))
    assert "降级停用" in log["detail"] and log["ip"] == "4.4.4.4"


# ══════════════════════════════════════════════════════════════════════════
# 简历模板
# ══════════════════════════════════════════════════════════════════════════
def test_admin_resume_templates(app):
    admin = _admin()
    templates = admin_service.list_resume_templates()
    assert [t["name"] for t in templates] == ["经典单栏", "模块化简约"]
    builtin = templates[0]
    style = dict(CLASSIC_STYLE)
    style["font_family"] = "黑体"

    with pytest.raises(NotFoundError):
        admin_service.update_resume_template(admin, 99999, description="x")
    # 内置模板名称不可改；其他字段可改
    admin_service.update_resume_template(
        admin, builtin["id"], name="想改名", description="新描述", status=1, sort_order=9,
        style_config_json=json.dumps(style, ensure_ascii=False), ip="1.1.1.1")
    row = db.query_one("SELECT * FROM resume_template WHERE id=?", (builtin["id"],))
    assert row["name"] == "经典单栏" and row["description"] == "新描述"
    assert row["sort_order"] == 9 and "黑体" in row["style_config_json"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_resume_template_update' "
                       "AND target_id=? ORDER BY id DESC", (builtin["id"],))
    assert "经典单栏" in log["detail"] and log["ip"] == "1.1.1.1"

    # 描述清空 -> NULL
    admin_service.update_resume_template(admin, builtin["id"], description="   ")
    assert db.query_one("SELECT description FROM resume_template WHERE id=?",
                        (builtin["id"],))["description"] is None
    # 校验
    for kwargs, field in [
        ({"description": "d" * 201}, "description"),
        ({"status": 2}, "status"), ({"status": "bad"}, "status"),
        ({"sort_order": "x"}, "sort_order"), ({"sort_order": -1000}, "sort_order"),
        ({"style_config_json": "{bad"}, "style_config_json"),
        ({"style_config_json": "[1]"}, "style_config_json"),
        ({"style_config_json": json.dumps({"key": "x"})}, "style_config_json"),
    ]:
        with pytest.raises(ValidationError) as ei:
            admin_service.update_resume_template(admin, builtin["id"], **kwargs)
        assert ei.value.field == field

    # 非内置模板可改名，且校验长度与重名
    tmp_id = db.execute(
        "INSERT INTO resume_template(name,description,style_config_json,is_builtin,status,sort_order,"
        "created_at,updated_at) VALUES ('临时模板','d',?,0,1,0,datetime('now'),datetime('now'))",
        (json.dumps(CLASSIC_STYLE),)).lastrowid
    for kwargs, field in [({"name": ""}, "name"), ({"name": "x" * 31}, "name"),
                          ({"name": "经典单栏"}, "name")]:
        with pytest.raises(ValidationError) as ei:
            admin_service.update_resume_template(admin, tmp_id, **kwargs)
        assert ei.value.field == field
    admin_service.update_resume_template(admin, tmp_id, name=" 新模板名 ")
    row = db.query_one("SELECT name FROM resume_template WHERE id=?", (tmp_id,))
    assert row["name"] == "新模板名"
    # 未传字段保持原值
    admin_service.update_resume_template(admin, tmp_id, status=0)
    row = db.query_one("SELECT * FROM resume_template WHERE id=?", (tmp_id,))
    assert row["status"] == 0 and row["name"] == "新模板名"


# ══════════════════════════════════════════════════════════════════════════
# 模型配置
# ══════════════════════════════════════════════════════════════════════════
def test_admin_model_config(app):
    admin = _admin()
    effective = admin_service.get_effective_config()
    assert "llm.model" in effective and "task.max_workers" in effective
    assert "****" in effective["llm.api_key"]["value"]

    # 无变化 / 空 api_key 忽略
    assert admin_service.save_model_config(admin, {}) == []
    assert admin_service.save_model_config(admin, {"api_key": "  "}) == []
    assert admin_service.save_model_config(admin, {"model": config_manager.get("llm.model")}) == []
    assert admin_service.save_model_config(
        admin, {"api_key": config_manager.get("llm.api_key")}) == []

    # 多个字段校验错误
    with pytest.raises(ValidationError) as ei:
        admin_service.save_model_config(admin, {
            "model": "", "temperature": "5", "timeout": "abc", "base_url": "ftp://x"
        })
    err = ei.value
    assert set(err.errors.keys()) == {"base_url", "model", "temperature", "timeout"}
    assert err.field == "base_url" and err.message == err.errors["base_url"]
    assert config_manager.get("llm.model") == "deepseek-chat"

    # 有效保存（model + api_key + max_retry + max_upload_mb）
    changed = admin_service.save_model_config(admin, {
        "model": "  new-model ", "api_key": "sk-newkey-987654321",
        "max_retry": "2", "max_upload_mb": "10", "temperature": "0.4",
    }, ip="9.9.9.9")
    assert changed == ["llm.api_key", "llm.model", "task.max_retry", "limit.max_upload_mb"]
    assert config_manager.get("llm.model") == "new-model"
    assert config_manager.get("task.max_retry") == 2
    assert config_manager.get("limit.max_upload_mb") == 10
    assert config_manager.get("llm.api_key") == "sk-newkey-987654321"
    keys = [r["config_key"] for r in db.query_all("SELECT config_key FROM system_config")]
    assert "llm.model" in keys
    row = db.query_one("SELECT * FROM system_config WHERE config_key='llm.api_key'")
    assert row["is_secret"] == 1 and row["config_value"].startswith("enc:v1:")
    assert row["updated_by"] == admin["id"]
    assert security.decrypt_secret(row["config_value"]) == "sk-newkey-987654321"
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_model_update' ORDER BY id DESC")
    assert "llm.api_key" in log["detail"] and "llm.model" in log["detail"]
    assert "sk-newkey-987654321" not in log["detail"] and log["ip"] == "9.9.9.9"
    assert security._known_secret == "sk-newkey-987654321"
    # 再次保存相同值无变化
    assert admin_service.save_model_config(admin, {
        "model": "new-model", "api_key": "sk-newkey-987654321", "max_retry": 2,
        "max_upload_mb": 10, "temperature": "0.4",
    }) == []


def test_admin_model_connection(app, monkeypatch):
    admin = _admin()
    snap = {"base_url": "https://api.test", "api_key": "", "model": "m1",
            "temperature": 0.4, "timeout": 20, "task_timeout": 60, "max_resume_chars": 8000}
    monkeypatch.setattr(config_manager, "get_llm_snapshot", lambda: dict(snap))
    calls = []
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: calls.append((a, k)))

    res = admin_service.test_model_connection(admin, ip="1.1.1.1")
    assert res["ok"] is False and res["category"] == "not_configured"
    assert "未配置 API Key" in res["message"] and res["model"] == "m1"
    assert res["latency_ms"] >= 0 and calls == []
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_model_test' ORDER BY id DESC")
    assert "失败（not_configured）" in log["detail"]

    # 成功
    snap["api_key"] = "sk-conn-12345678"
    monkeypatch.setattr(llm_client, "chat",
                        lambda messages, **kwargs: (
                            calls.append((messages, kwargs)) or
                            __import__("core.llm_client", fromlist=["LLMResponse"]).LLMResponse("OK", "resp-model")))
    res = admin_service.test_model_connection(admin)
    assert res["ok"] is True and res["category"] == "ok" and res["model"] == "resp-model"
    assert "连接成功" in res["message"] and "耗时" in res["message"]
    assert calls and calls[-1][1]["temperature"] == 0 and calls[-1][1]["timeout"] == 20
    assert calls[-1][0] == [{"role": "user", "content": "请仅回复 OK"}]

    # 响应 model 为空回退配置 model
    class Resp:
        model = ""
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: Resp())
    assert admin_service.test_model_connection(admin)["model"] == "m1"

    # 各类 LLMError 映射
    for cat in (llm_client.CATEGORY_AUTH, llm_client.CATEGORY_RATE_LIMIT,
                llm_client.CATEGORY_BAD_REQUEST, llm_client.CATEGORY_NETWORK,
                llm_client.CATEGORY_TIMEOUT, llm_client.CATEGORY_UPSTREAM,
                llm_client.CATEGORY_BAD_RESPONSE, "other"):
        exc = llm_client.LLMError(cat, "user msg", detail="d")
        monkeypatch.setattr(llm_client, "chat", lambda *a, _exc=exc, **k: (_ for _ in ()).throw(_exc))
        r = admin_service.test_model_connection(admin)
        assert r["ok"] is False and r["category"] == cat
        expected = admin_service._TEST_ERROR_MESSAGES.get(cat, "连接失败：未知错误，请检查模型配置")
        assert r["message"] == expected and "sk-conn-12345678" not in r["message"]

    # 未知异常
    monkeypatch.setattr(llm_client, "chat", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    r = admin_service.test_model_connection(admin)
    assert r["ok"] is False and r["category"] == "unknown"
    assert r["message"] == "连接失败：发生未知错误，请检查模型配置"


# ══════════════════════════════════════════════════════════════════════════
# 提示词与日志
# ══════════════════════════════════════════════════════════════════════════
def test_admin_prompts(app):
    admin = _admin()
    data = admin_service.list_prompts()
    assert data["active"]["version"] == 1 and data["active"]["is_active"] == 1
    assert [v["version"] for v in data["versions"]] == [1]
    pid1 = data["active"]["id"]
    assert admin_service.get_prompt(pid1)["name"] == DEFAULT_PROMPT_NAME
    with pytest.raises(NotFoundError):
        admin_service.get_prompt(99999)

    with pytest.raises(ValidationError) as ei:
        admin_service.save_prompt_version(admin, " 短 ")
    assert ei.value.field == "content"
    with pytest.raises(ValidationError):
        admin_service.save_prompt_version(admin, "x" * 8001)
    new_content = "新的提示词内容，" * 10  # 80 字
    out = admin_service.save_prompt_version(admin, "  " + new_content + "  ", ip="1.1.1.1")
    assert out["version"] == 2
    row = db.query_one("SELECT * FROM prompt_template WHERE id=?", (out["id"],))
    assert row["content"] == new_content and row["is_active"] == 1 and row["updated_by"] == admin["id"]
    assert db.query_one("SELECT is_active FROM prompt_template WHERE id=?", (pid1,))["is_active"] == 0
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_prompt_save' AND target_id=?",
                       (out["id"],))
    assert "v1 → v2" in log["detail"] and log["ip"] == "1.1.1.1"
    data = admin_service.list_prompts()
    assert data["active"]["version"] == 2 and [v["version"] for v in data["versions"]] == [2, 1]

    # 边界 50 / 8000 字
    assert admin_service.save_prompt_version(admin, "字" * 50)["version"] == 3
    assert admin_service.save_prompt_version(admin, "字" * 8000)["version"] == 4

    # 恢复默认
    out_def = admin_service.restore_default_prompt(admin, ip="2.2.2.2")
    assert out_def["version"] == 5
    row = db.query_one("SELECT * FROM prompt_template WHERE id=?", (out_def["id"],))
    assert row["content"] == DEFAULT_PROMPT_CONTENT and row["is_active"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_prompt_restore_default' "
                       "AND target_id=?", (out_def["id"],))
    assert "恢复默认 v4 → v5" in log["detail"]

    # 启用历史版本（以历史内容发布新版本）
    old = admin_service.get_prompt(pid1)
    out_act = admin_service.activate_prompt(pid1, admin, ip="3.3.3.3")
    assert out_act["version"] == 6
    row = db.query_one("SELECT * FROM prompt_template WHERE id=?", (out_act["id"],))
    assert row["content"] == old["content"] and row["is_active"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='admin_prompt_save' AND target_id=?",
                       (out_act["id"],))
    assert "发布历史版本 v1" in log["detail"]
    with pytest.raises(NotFoundError):
        admin_service.activate_prompt(99999, admin)


def test_admin_list_logs(app):
    uid = create_user(app, "logguy")
    admin = _admin()
    with db.tx() as conn:
        for i in range(25):
            security.log_operation(conn, {"id": uid, "username": "logguy", "role": "user"},
                                   "test_action", "x", i, f"msg{i}", "1.1.1.1")
        security.log_operation(conn, admin, "admin_model_update", "model_config", None, "d",
                               "2.2.2.2")
        conn.execute("UPDATE operation_log SET created_at=? WHERE action='test_action'",
                     ("2026-12-01 10:00:00",))
        conn.execute("UPDATE operation_log SET created_at=? WHERE action='admin_model_update'",
                     ("2026-12-10 10:00:00",))

    rows, info = admin_service.list_logs()
    assert info["per_page"] == 20 and len(rows) == 20 and info["has_next"]
    assert rows[0]["action"] == "admin_model_update"  # id 倒序
    assert info["actions"] == sorted(set(info["actions"]))
    assert "test_action" in info["actions"] and "admin_model_update" in info["actions"]
    rows2, info2 = admin_service.list_logs(page=2)
    assert info2["page"] == 2 and len(rows2) == info["total"] - 20
    # 过滤
    rows, _ = admin_service.list_logs(action="admin_model_update")
    assert len(rows) == 1 and rows[0]["username"] == "admin"
    rows, _ = admin_service.list_logs(username="logguy")
    assert len(rows) == 20 and all(r["username"] == "logguy" for r in rows)
    rows, _ = admin_service.list_logs(username="%")
    assert rows == []
    rows, _ = admin_service.list_logs(username="log_uy")
    assert rows == []
    rows, _ = admin_service.list_logs(date_from="2026-12-10", date_to="2026-12-10")
    assert len(rows) == 1 and rows[0]["action"] == "admin_model_update"
    rows, _ = admin_service.list_logs(date_from="bad", date_to="2026-12-01")
    assert len(rows) == 20 and all(r["action"] == "test_action" for r in rows)
