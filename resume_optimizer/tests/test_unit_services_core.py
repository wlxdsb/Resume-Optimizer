# -*- coding: utf-8 -*-
"""单元测试：services/auth_service、job_service、main_service。"""
import pytest

from core import db, security
from core.utils import BusinessError, NotFoundError, ValidationError
from services import auth_service, job_service, main_service
from tests.conftest import create_resume, create_user


# ══════════════════════════════════════════════════════════════════════════
# auth_service
# ══════════════════════════════════════════════════════════════════════════
def test_auth_validate_fields():
    assert auth_service.validate_username("  abc_123 ") == "abc_123"
    assert auth_service.validate_username("中文用户名") == "中文用户名"
    for bad in ("ab", "a" * 21, "a b", "a-b", "", None, "a.b"):
        with pytest.raises(ValidationError) as ei:
            auth_service.validate_username(bad)
        assert ei.value.field == "username"
    assert auth_service.validate_email(" a@b.com ") == "a@b.com"
    for bad in ("a@b", "a b@c.com", "@b.com", "a@.com", "", None, "a" * 250 + "@b.com"):
        with pytest.raises(ValidationError) as ei:
            auth_service.validate_email(bad)
        assert ei.value.field == "email"
    auth_service.validate_password("Passw0rd1")
    for bad in ("short1A", "a" * 33 + "1", "abcdefgh", "12345678", "abcd 1234", "", None):
        with pytest.raises(ValidationError) as ei:
            auth_service.validate_password(bad)
        assert ei.value.field == "password"
    assert auth_service.validate_nickname(" 小明 ") == "小明"
    with pytest.raises(ValidationError) as ei:
        auth_service.validate_nickname("字" * 31)
    assert ei.value.field == "nickname"
    assert auth_service.validate_nickname(None) == ""


def test_auth_register_and_get_user(app):
    uid = auth_service.register("alice", "alice@example.com", "Passw0rd1", "Passw0rd1",
                                nickname="爱丽丝", ip="1.2.3.4")
    assert uid > 0
    row = db.query_one("SELECT * FROM user WHERE id=?", (uid,))
    assert row["username"] == "alice" and row["email"] == "alice@example.com"
    assert row["nickname"] == "爱丽丝" and row["role"] == "user" and row["status"] == 1
    assert security.verify_password(row["password_hash"], "Passw0rd1")
    log = db.query_one("SELECT * FROM operation_log WHERE action='register' AND user_id=?", (uid,))
    assert log is not None and log["ip"] == "1.2.3.4" and log["username"] == "alice"

    user = auth_service.get_user(uid)
    assert set(user.keys()) == {"id", "username", "email", "nickname", "role", "status",
                                "job_intention", "created_at", "last_login_at"}
    assert auth_service.get_user(99999) is None

    with pytest.raises(BusinessError) as ei:
        auth_service.register("alice", "other@example.com", "Passw0rd1", "Passw0rd1")
    assert "用户名已被注册" in ei.value.message
    with pytest.raises(BusinessError) as ei:
        auth_service.register("bob", "alice@example.com", "Passw0rd1", "Passw0rd1")
    assert "邮箱已被注册" in ei.value.message
    with pytest.raises(ValidationError) as ei:
        auth_service.register("bob", "bob@example.com", "Passw0rd1", "Passw0rd2")
    assert ei.value.field == "confirm_password"
    # 昵称为空存 NULL
    uid2 = auth_service.register("bob", "bob@example.com", "Passw0rd1", "Passw0rd1")
    assert db.query_one("SELECT nickname FROM user WHERE id=?", (uid2,))["nickname"] is None


def test_auth_authenticate_branches(app, monkeypatch):
    uid = create_user(app, "loginuser", password="Passw0rd1")
    other = create_user(app, "disableduser", password="Passw0rd1")
    db.execute("UPDATE user SET status=0 WHERE id=?", (other,))

    # 用户名登录成功 + 更新时间 + 日志
    code, row = auth_service.authenticate("loginuser", "Passw0rd1", ip="8.8.8.8")
    assert code == "ok" and row["id"] == uid
    assert db.query_one("SELECT last_login_at FROM user WHERE id=?", (uid,))["last_login_at"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='login' AND user_id=? ORDER BY id DESC", (uid,))
    assert log is not None and log["ip"] == "8.8.8.8"

    # 邮箱登录成功
    code, row = auth_service.authenticate("loginuser@example.com", "Passw0rd1")
    assert code == "ok" and row["id"] == uid

    # 密码错误
    code, row = auth_service.authenticate("loginuser", "Wrong1234")
    assert code == "invalid" and row["id"] == uid
    log = db.query_one("SELECT * FROM operation_log WHERE action='login_failed' AND user_id=? "
                       "ORDER BY id DESC", (uid,))
    assert log["detail"] == "密码错误"

    # 账号不存在：调用 dummy_verify 防时序差异并写日志
    dummy_calls = []
    monkeypatch.setattr(security, "dummy_verify", lambda pw: dummy_calls.append(pw))
    code, row = auth_service.authenticate("nobody_xyz", "Passw0rd1")
    assert code == "invalid" and row is None
    assert dummy_calls == ["Passw0rd1"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='login_failed' AND username='nobody_xyz'")
    assert log is not None and log["detail"] == "账号不存在" and log["user_id"] is None

    # 禁用账号（密码正确时返回 disabled；密码错误仍返回 invalid）
    code, row = auth_service.authenticate("disableduser", "Passw0rd1")
    assert code == "disabled" and row["id"] == other
    log = db.query_one("SELECT * FROM operation_log WHERE action='login_failed' AND user_id=? "
                       "ORDER BY id DESC", (other,))
    assert log["detail"] == "账号已禁用"
    code, _ = auth_service.authenticate("disableduser", "Wrong1234")
    assert code == "invalid"
    # 空密码 / 空账号
    assert auth_service.authenticate("", "")[0] == "invalid"


def test_auth_update_profile_change_password_logout_display(app):
    uid = create_user(app, "profileuser")
    auth_service.update_profile(uid, " 新昵称 ", "new@example.com", " 后端开发 ", ip="1.1.1.1")
    row = db.query_one("SELECT * FROM user WHERE id=?", (uid,))
    assert row["nickname"] == "新昵称" and row["email"] == "new@example.com"
    assert row["job_intention"] == "后端开发"
    log = db.query_one("SELECT * FROM operation_log WHERE action='profile_update' AND user_id=? "
                       "ORDER BY id DESC", (uid,))
    assert "nickname" in log["detail"] and "email" in log["detail"] and "job_intention" in log["detail"]

    auth_service.update_profile(uid, "新昵称", "new@example.com", "后端开发")
    log2 = db.query_one("SELECT * FROM operation_log WHERE action='profile_update' AND user_id=? "
                        "ORDER BY id DESC", (uid,))
    assert log2["detail"] == "未变更字段"

    # 清空昵称与求职意向存 NULL
    auth_service.update_profile(uid, "", "new@example.com", "   ")
    row = db.query_one("SELECT * FROM user WHERE id=?", (uid,))
    assert row["nickname"] is None and row["job_intention"] is None

    other = create_user(app, "otherprofile")
    with pytest.raises(ValidationError) as ei:
        auth_service.update_profile(uid, "x", "otherprofile@example.com", "")
    assert ei.value.field == "email" and "邮箱已被注册" in ei.value.message
    with pytest.raises(ValidationError) as ei:
        auth_service.update_profile(uid, "x", "new@example.com", "字" * 101)
    assert ei.value.field == "job_intention"
    with pytest.raises(ValidationError):
        auth_service.update_profile(uid, "字" * 31, "new@example.com", "")
    with pytest.raises(BusinessError):
        auth_service.update_profile(99999, "x", "x@example.com", "")
    # 保留自己的邮箱可以更新
    auth_service.update_profile(uid, "ok", "new@example.com", "")

    # 修改密码
    with pytest.raises(BusinessError):
        auth_service.change_password(99999, "Passw0rd1", "NewPass123", "NewPass123")
    with pytest.raises(BusinessError):
        auth_service.change_password(uid, "Wrong123", "NewPass123", "NewPass123")
    with pytest.raises(ValidationError):
        auth_service.change_password(uid, "Passw0rd1", "weak", "weak")
    with pytest.raises(ValidationError) as ei:
        auth_service.change_password(uid, "Passw0rd1", "NewPass123", "NewPass456")
    assert ei.value.field == "confirm_password"
    with pytest.raises(BusinessError):
        auth_service.change_password(uid, "Passw0rd1", "Passw0rd1", "Passw0rd1")
    new_hash = auth_service.change_password(uid, "Passw0rd1", "NewPass123", "NewPass123")
    assert new_hash != "NewPass123"
    stored = db.query_one("SELECT password_hash FROM user WHERE id=?", (uid,))["password_hash"]
    assert stored == new_hash and security.verify_password(stored, "NewPass123")
    assert not security.verify_password(stored, "Passw0rd1")
    log = db.query_one("SELECT * FROM operation_log WHERE action='password_change' AND user_id=? "
                       "ORDER BY id DESC", (uid,))
    assert log is not None

    user = auth_service.get_user(uid)
    auth_service.logout({"id": uid, "username": user["username"], "role": user["role"]}, "2.2.2.2")
    lg = db.query_one("SELECT * FROM operation_log WHERE action='logout' AND user_id=? ORDER BY id DESC", (uid,))
    assert lg is not None and lg["ip"] == "2.2.2.2"

    assert auth_service.get_display_name({"nickname": "昵称", "username": "u"}) == "昵称"
    assert auth_service.get_display_name({"nickname": None, "username": "u"}) == "u"
    assert auth_service.get_display_name({"username": "u"}) == "u"
    assert auth_service.get_display_name({}) == ""
    assert auth_service.get_display_name(None) == ""


# ══════════════════════════════════════════════════════════════════════════
# job_service
# ══════════════════════════════════════════════════════════════════════════
def test_job_validate_and_crud(app):
    uid = create_user(app, "jobuser")
    other = create_user(app, "jobuser2")
    title, jd = job_service._validate_job_fields("  后端  ", " JD ")
    assert (title, jd) == ("后端", "JD")
    with pytest.raises(ValidationError) as ei:
        job_service._validate_job_fields("   ", "")
    assert ei.value.field == "title"
    with pytest.raises(ValidationError):
        job_service._validate_job_fields("x" * 101, "")
    with pytest.raises(ValidationError) as ei:
        job_service._validate_job_fields("ok", "x" * 5001)
    assert ei.value.field == "jd_text"
    assert job_service._validate_job_fields("ok", None) == ("ok", "")

    jid = job_service.create_my_job(uid, "我的岗位A", "JD A")
    row = db.query_one("SELECT * FROM job_template WHERE id=?", (jid,))
    assert row["owner_user_id"] == uid and row["is_builtin"] == 0 and row["status"] == 1
    assert row["sort_order"] == 0 and row["category"] is None
    with pytest.raises(BusinessError) as ei:
        job_service.create_my_job(uid, "我的岗位A", "")
    assert "同名" in ei.value.message
    # 不同用户可同名
    jid_other = job_service.create_my_job(other, "我的岗位A", "")
    assert jid_other != jid

    # 查询与分组
    my = job_service.list_my(uid)
    assert [r["id"] for r in my] == [jid]
    assert [r["id"] for r in job_service.list_my(other)] == [jid_other]
    grouped = job_service.list_available_grouped(uid)
    assert len(grouped["builtin"]) == 6
    assert [r["id"] for r in grouped["mine"]] == [jid]
    assert job_service.get_my_job(jid, uid)["title"] == "我的岗位A"
    with pytest.raises(NotFoundError):
        job_service.get_my_job(jid, other)
    with pytest.raises(NotFoundError):
        job_service.get_my_job(99999, uid)

    # 更新：校验 / 归属 / 同名冲突 / 成功
    with pytest.raises(ValidationError):
        job_service.update_my_job(jid, uid, "", "")
    with pytest.raises(NotFoundError):
        job_service.update_my_job(jid, other, "改名", "")
    with pytest.raises(NotFoundError):
        job_service.update_my_job(99999, uid, "改名", "")
    job_service.update_my_job(jid, uid, "我的岗位A2", "JD2")
    assert db.query_one("SELECT title,jd_text FROM job_template WHERE id=?", (jid,))["title"] == "我的岗位A2"
    jid2 = job_service.create_my_job(uid, "岗位B", "")
    with pytest.raises(BusinessError):
        job_service.update_my_job(jid2, uid, "我的岗位A2", "")
    # 保持自身原名可更新
    job_service.update_my_job(jid, uid, "我的岗位A2", "JD3")
    assert db.query_one("SELECT jd_text FROM job_template WHERE id=?", (jid,))["jd_text"] == "JD3"

    # 删除
    with pytest.raises(NotFoundError):
        job_service.delete_my_job(jid, other)
    job_service.delete_my_job(jid, uid)
    with pytest.raises(NotFoundError):
        job_service.get_my_job(jid, uid)


def test_job_attribution_scopes(app):
    uid = create_user(app, "attruser1")
    other = create_user(app, "attruser2")
    builtin = job_service.list_builtin_enabled()[0]
    assert job_service.get_for_attribution("builtin", builtin["id"], uid)["id"] == builtin["id"]
    assert job_service.get_for_attribution("builtin", str(builtin["id"]), uid)["id"] == builtin["id"]
    assert job_service.get_for_attribution("mine", builtin["id"], uid) is None
    # 无效参数
    for scope, tid in [("builtin", None), ("builtin", "abc"), ("builtin", 0), ("builtin", -1),
                       ("", builtin["id"]), ("unknown", builtin["id"]), ("mine", "x")]:
        assert job_service.get_for_attribution(scope, tid, uid) is None
    # 我的岗位：归属校验
    jid = job_service.create_my_job(uid, "私有岗位", "")
    assert job_service.get_for_attribution("mine", jid, uid)["id"] == jid
    assert job_service.get_for_attribution("mine", jid, other) is None
    # 停用后内置岗不可归属
    db.execute("UPDATE job_template SET status=0 WHERE id=?", (builtin["id"],))
    assert job_service.get_for_attribution("builtin", builtin["id"], uid) is None
    assert all(r["id"] != builtin["id"] for r in job_service.list_builtin_enabled())
    assert all(r["id"] != builtin["id"] for r in job_service.list_available_grouped(uid)["builtin"])


# ══════════════════════════════════════════════════════════════════════════
# main_service
# ══════════════════════════════════════════════════════════════════════════
def _insert_analysis(uid, rid, vid, status, score=None, job="岗位", result_json=None,
                     created="2026-12-01 10:00:00", finished=None, is_deleted=0):
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,status,score,"
        "result_json,is_deleted,created_at,finished_at) VALUES (?,?,?,?,'',?,?,?,?,?,?)",
        (uid, rid, vid, job, status, score, result_json, is_deleted, created, finished),
    )
    return cur.lastrowid


def test_main_dashboard_empty_and_full(app):
    uid = create_user(app, "dashuser")
    empty = main_service.build_dashboard(uid)
    assert empty["stats"] == {"resume_count": 0, "analysis_count": 0, "success_count": 0,
                              "avg_score": None, "max_score": None}
    assert empty["recent"] == [] and empty["latest_resume"] is None
    assert empty["mini_points"] == [] and empty["mini_data"] == {"points": []}

    rid1, vid1 = create_resume(app, uid, title="简历1")
    rid2, vid2 = create_resume(app, uid, title="简历2")
    rid3, vid3 = create_resume(app, uid, title="已删简历")
    db.execute("UPDATE resume SET updated_at=? WHERE id=?", ("2026-01-01 00:00:00", rid1))
    db.execute("UPDATE resume SET updated_at=? WHERE id=?", ("2026-06-01 00:00:00", rid2))
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid3,))

    _insert_analysis(uid, rid1, vid1, "success", 80, "岗位A", finished="2026-12-01 10:00:00")
    _insert_analysis(uid, rid1, vid1, "success", 90, "岗位A", finished="2026-12-02 10:00:00")
    _insert_analysis(uid, rid1, vid1, "success", 70, "岗位B", finished="2026-12-03 10:00:00")
    _insert_analysis(uid, rid1, vid1, "failed", None, "岗位A", finished="2026-12-04 10:00:00")
    _insert_analysis(uid, rid1, vid1, "pending", None, "岗位A")
    _insert_analysis(uid, rid2, vid2, "success", 60, "岗位C", finished="2026-12-05 10:00:00")
    _insert_analysis(uid, rid2, vid2, "success", 100, "岗位C", finished="2026-12-06 10:00:00")
    # 已删除简历 / 已删除分析不计入
    _insert_analysis(uid, rid3, vid3, "success", 50, "岗位D", finished="2026-12-07 10:00:00")
    _insert_analysis(uid, rid2, vid2, "success", 99, "岗位C", finished="2026-12-08 10:00:00",
                     is_deleted=1)

    data = main_service.build_dashboard(uid)
    st = data["stats"]
    assert st["resume_count"] == 2
    assert st["analysis_count"] == 7
    assert st["success_count"] == 5
    assert st["avg_score"] == 80.0
    assert st["max_score"] == 100
    # 最近 5 条按 id 倒序，排除软删除
    assert len(data["recent"]) == 5
    assert data["recent"][0]["target_job"] == "岗位C"
    assert data["recent"][0]["resume_title"] == "简历2"
    assert [r["score"] for r in data["recent"]] == [100, 60, None, None, 70]
    # 最近简历按 updated_at 倒序
    assert data["latest_resume"]["id"] == rid2
    # 迷你图取最近简历 + 最近成功分析岗位（岗位C），按时间升序
    pts = data["mini_points"]
    assert [p["score"] for p in pts] == [60, 100]
    assert all(p["label"] == "v1" for p in pts)
    assert data["mini_data"] == {"points": pts}

    # 迷你图最多 8 个点：取时间升序尾部 8 条
    rid4, vid4 = create_resume(app, uid, title="趋势简历")
    db.execute("UPDATE resume SET updated_at=? WHERE id=?", ("2026-12-31 00:00:00", rid4))
    for i in range(10):
        _insert_analysis(uid, rid4, vid4, "success", 50 + i, "岗位T",
                         created="2026-12-%02d 10:00:00" % (i + 1),
                         finished="2026-12-%02d 11:00:00" % (i + 1))
    data2 = main_service.build_dashboard(uid)
    assert data2["latest_resume"]["id"] == rid4
    assert [p["score"] for p in data2["mini_points"]] == list(range(52, 60))
