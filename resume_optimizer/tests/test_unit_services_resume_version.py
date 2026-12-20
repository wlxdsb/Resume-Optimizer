# -*- coding: utf-8 -*-
"""单元测试：services/resume_service 与 services/version_service。"""
import json
import re

import pytest

from core import db, structure_parser
from core.utils import BusinessError, NotFoundError, ValidationError, now_str
from services import resume_service, version_service
from tests.conftest import create_resume, create_user, make_result


CONTENT_V1 = (
    "姓名：测试用户\n求职意向：数据分析\n电话：13800000000\n\n"
    "教育背景\n某大学 计算机专业 本科\n主修课程：数据库、操作系统\n\n"
    "实习经历\n负责整理部门数据，做了一些报表，参与了数据清洗工作。\n"
    "负责整理部门数据，做了一些报表，参与了数据清洗工作。\n\n"
    "技能\n熟悉 Python、SQL 与常用数据分析工具，具备良好的沟通协作能力。"
)


def _insert_analysis(uid, rid, vid, status="success", result=None, result_json=None,
                     job="数据分析", created=None, finished=None, is_deleted=0):
    now = created or now_str()
    if result_json is None:
        result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
    cur = db.execute(
        "INSERT INTO analysis(user_id,resume_id,version_id,target_job,jd_text,status,score,"
        "result_json,is_deleted,created_at,finished_at) VALUES (?,?,?,?,'',?,?,?,?,?,?)",
        (uid, rid, vid, job, status,
         result.get("score") if isinstance(result, dict) else None,
         result_json, is_deleted, now, finished or now),
    )
    return cur.lastrowid


# ══════════════════════════════════════════════════════════════════════════
# resume_service
# ══════════════════════════════════════════════════════════════════════════
def test_resume_title_helpers_and_upload(app, tmp_path, monkeypatch):
    rs = resume_service
    assert rs._validate_title(None) == ""
    assert rs._validate_title(" 标题 ") == "标题"
    with pytest.raises(ValidationError) as ei:
        rs._validate_title("  ", required=True)
    assert ei.value.field == "title"
    with pytest.raises(ValidationError) as ei:
        rs._validate_title("x" * 51)
    assert ei.value.field == "title"
    assert rs._validate_title("x" * 50) == "x" * 50
    assert rs._default_title_from_filename("C:\\dir/我的简历.txt") == "我的简历"
    assert rs._default_title_from_filename("") == "我的简历"
    assert rs._default_title_from_filename("a" * 60 + ".pdf") == "a" * 50

    # _save_upload_file 成功 / 失败
    orig_upload_dir = rs.UPLOAD_DIR
    up2 = tmp_path / "up2"
    monkeypatch.setattr(rs, "UPLOAD_DIR", up2)
    p = rs._save_upload_file(".txt", b"abc")
    assert p is not None and p.exists() and p.parent == up2
    assert re.fullmatch(r"[0-9a-f]{32}\.txt", p.name)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(rs, "UPLOAD_DIR", blocker / "sub")
    assert rs._save_upload_file(".txt", b"abc") is None
    monkeypatch.setattr(rs, "UPLOAD_DIR", orig_upload_dir)

    # 上传创建：默认标题取文件名、内容解析、落盘与日志
    uid = create_user(app, "uploaduser")
    data = CONTENT_V1.encode("utf-8")
    before_count = db.query_one("SELECT COUNT(*) AS c FROM resume")["c"]
    with pytest.raises(ValidationError):
        rs.create_from_upload(uid, "a.txt", data, title="x" * 51)
    assert db.query_one("SELECT COUNT(*) AS c FROM resume")["c"] == before_count
    with pytest.raises(BusinessError):
        rs.create_from_upload(uid, "a.exe", data)
    with pytest.raises(BusinessError):
        rs.create_from_upload(uid, "a.txt", b"")
    with pytest.raises(BusinessError):
        rs.create_from_upload(uid, "a.pdf", b"not a pdf")
    with pytest.raises(BusinessError):
        rs.create_from_upload(uid, "a.txt", b"short")

    rid = rs.create_from_upload(uid, "C:\\fake/我的简历.txt", data, ip="1.2.3.4")
    resume = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert resume["title"] == "我的简历" and resume["source_type"] == "upload"
    assert resume["source_filename"] == "我的简历.txt"
    v = db.query_one("SELECT * FROM resume_version WHERE id=?", (resume["current_version_id"],))
    assert v["version_no"] == 1 and v["source"] == "upload"
    assert v["change_note"] == "上传自 我的简历.txt"
    assert v["content"] == CONTENT_V1.strip()
    assert v["structured_json"] and isinstance(json.loads(v["structured_json"]), dict)
    log = db.query_one("SELECT * FROM operation_log WHERE action='resume_create' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert log["username"] == "uploaduser" and "上传创建，txt" in log["detail"]
    saved = list(orig_upload_dir.glob("*.txt"))
    assert len(saved) == 1 and saved[0].read_bytes() == data

    # 指定标题覆盖默认标题
    rid2 = rs.create_from_upload(uid, "另一个.txt", data, title=" 自定义标题 ")
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid2,))["title"] == "自定义标题"

    # 落盘失败不影响入库
    monkeypatch.setattr(rs, "UPLOAD_DIR", blocker / "sub")
    rid3 = rs.create_from_upload(uid, "fallback.txt", data)
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid3,))["title"] == "fallback"


def test_resume_paste_boundaries_and_settings(app):
    rs = resume_service
    uid = create_user(app, "pasteuser")
    with pytest.raises(ValidationError) as ei:
        rs.create_from_paste(uid, "短" * 19)
    assert ei.value.field == "resume_text"
    with pytest.raises(ValidationError) as ei:
        rs.create_from_paste(uid, "字" * 20001)
    assert ei.value.field == "resume_text"
    with pytest.raises(ValidationError):
        rs.create_from_paste(uid, "字" * 20, title="x" * 51)

    rid = rs.create_from_paste(uid, "  " + "字" * 20 + "  ")
    r = db.query_one("SELECT * FROM resume WHERE id=?", (rid,))
    assert r["title"] == "我的简历" and r["source_type"] == "paste" and r["source_filename"] is None
    v = db.query_one("SELECT * FROM resume_version WHERE id=?", (r["current_version_id"],))
    assert v["content"] == "字" * 20 and v["source"] == "paste"
    assert v["change_note"] == "粘贴文本创建" and v["structured_json"] is None
    log = db.query_one("SELECT * FROM operation_log WHERE action='resume_create' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert "粘贴创建，20 字" in log["detail"]

    # 上限 20000 字可接受；空白标题回落默认
    rid2 = rs.create_from_paste(uid, "字" * 20000, title="   ")
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid2,))["title"] == "我的简历"

    # == 未指定标题时直接指定 50 字边界标题
    rid3 = rs.create_from_paste(uid, "a" * 20, title="标" * 50)
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid3,))["title"] == "标" * 50


def test_resume_detail_versions_rename_delete(app):
    rs = resume_service
    uid = create_user(app, "detailuser")
    other = create_user(app, "detailuser2")
    rid, vid = create_resume(app, uid, title="旧标题", content=CONTENT_V1)
    # 编辑出 v2
    res = version_service.edit_to_new_version(rid, uid, CONTENT_V1 + "\n新增项目经历内容。", "补充经历")
    vid2 = res["version_id"]
    resume = rs.get_owned(rid, uid)
    assert resume["current_version_id"] == vid2
    assert rs.get_current_version(resume)["id"] == vid2

    versions = rs.get_versions(rid, uid)
    assert [v["version_no"] for v in versions] == [2, 1]
    assert versions[0]["char_count"] == len(CONTENT_V1 + "\n新增项目经历内容。")
    assert "content" not in versions[0].keys()
    assert rs.get_version(rid, vid, uid)["version_no"] == 1
    with pytest.raises(NotFoundError):
        rs.get_version(rid, vid, other)
    with pytest.raises(NotFoundError):
        rs.get_version(rid, 99999, uid)
    with pytest.raises(NotFoundError):
        rs.get_owned(rid, other)

    # 最近 5 条分析（倒序，排除软删除）
    for i in range(6):
        _insert_analysis(uid, rid, vid, status="success", result={"score": 60 + i}, job=f"J{i}")
    _insert_analysis(uid, rid, vid, status="failed", result=None, job="DEL", is_deleted=1)
    detail = rs.get_detail_view(rid, uid)
    assert detail["resume"]["id"] == rid and detail["current_version"]["id"] == vid2
    assert len(detail["analyses"]) == 5
    assert [a["target_job"] for a in detail["analyses"]] == ["J5", "J4", "J3", "J2", "J1"]
    brief = rs.list_analysis_brief(rid, uid)
    assert len(brief) == 5 and brief[0]["target_job"] == "J5"

    # 重命名
    with pytest.raises(ValidationError):
        rs.rename(rid, uid, "   ")
    with pytest.raises(ValidationError):
        rs.rename(rid, uid, "x" * 51)
    with pytest.raises(NotFoundError):
        rs.rename(rid, other, "新标题")
    assert rs.rename(rid, uid, " 新标题 ", ip="2.3.4.5") == "新标题"
    assert db.query_one("SELECT title FROM resume WHERE id=?", (rid,))["title"] == "新标题"
    log = db.query_one("SELECT * FROM operation_log WHERE action='resume_rename' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert "《旧标题》→《新标题》" in log["detail"] and log["ip"] == "2.3.4.5"

    # 软删除
    with pytest.raises(NotFoundError):
        rs.soft_delete(rid, other)
    out = rs.soft_delete(rid, uid, ip="4.4.4.4")
    assert out == {"id": rid, "title": "新标题"}
    assert db.query_one("SELECT is_deleted FROM resume WHERE id=?", (rid,))["is_deleted"] == 1
    log = db.query_one("SELECT * FROM operation_log WHERE action='resume_delete' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert "《新标题》" in log["detail"] and log["ip"] == "4.4.4.4"
    with pytest.raises(NotFoundError):
        rs.get_owned(rid, uid)
    with pytest.raises(NotFoundError):
        rs.soft_delete(rid, uid)
    with pytest.raises(NotFoundError):
        rs.get_versions(rid, uid)


def test_resume_list_own_sort_filter_pagination(app):
    rs = resume_service
    uid = create_user(app, "listuser")
    other = create_user(app, "listuser2")
    r1, v1 = create_resume(app, uid, title="100%通过简历")
    r2, v2 = create_resume(app, uid, title="100_通过简历")
    r3, v3 = create_resume(app, uid, title="普通简历")
    create_resume(app, other, title="100%通过简历")
    for rid, ts in ((r1, "2026-01-01 00:00:00"), (r2, "2026-01-02 00:00:00"),
                    (r3, "2026-01-03 00:00:00")):
        db.execute("UPDATE resume SET updated_at=? WHERE id=?", (ts, rid))
    _insert_analysis(uid, r1, v1, status="success", result={"score": 85})
    _insert_analysis(uid, r2, v2, status="pending", result=None)
    _insert_analysis(uid, r3, v3, status="success", result={"score": 70})
    _insert_analysis(uid, r1, v1, status="success", result={"score": 99}, is_deleted=1)

    rows, info = rs.list_own(uid)
    assert [r["id"] for r in rows] == [r3, r2, r1] and info["total"] == 3
    assert [r["current_version_no"] for r in rows] == [1, 1, 1]
    assert rows[2]["analysis_count"] == 1  # 排除软删除分析
    assert rows[2]["best_score"] == 85
    assert rows[1]["best_score"] is None

    rows, _ = rs.list_own(uid, sort="updated_asc")
    assert [r["id"] for r in rows] == [r1, r2, r3]
    rows, _ = rs.list_own(uid, sort="score_desc")
    assert [r["id"] for r in rows] == [r1, r3, r2]  # NULL 置后
    rows, _ = rs.list_own(uid, sort="invalid_sort")
    assert [r["id"] for r in rows] == [r3, r2, r1]

    rows, info = rs.list_own(uid, q="100%")
    assert [r["id"] for r in rows] == [r1] and info["total"] == 1 and info["pages"] == 1
    rows, info = rs.list_own(uid, q="100_")
    assert [r["id"] for r in rows] == [r2] and info["total"] == 1
    rows, info = rs.list_own(uid, q="  普通 ")
    assert [r["id"] for r in rows] == [r3]
    rows, info = rs.list_own(uid, q="%")
    assert len(rows) == 1 and rows[0]["id"] == r1

    rows, info = rs.list_own(uid, page="bad")
    assert info["page"] == 1 and len(rows) == 3
    rows, info = rs.list_own(uid, page=99)
    assert info["page"] == 1 and info["pages"] == 1 and len(rows) == 3


def test_resume_previous_version_and_analysis_helpers(app):
    rs = resume_service
    uid = create_user(app, "prevuser")
    rid, vid1 = create_resume(app, uid, content=CONTENT_V1)
    assert rs.get_previous_version(rid, vid1) is None
    assert rs.get_previous_version(rid, 99999) is None
    res = version_service.edit_to_new_version(rid, uid, CONTENT_V1 + "\n第二版内容。")
    assert rs.get_previous_version(rid, res["version_id"])["id"] == vid1

    # _latest_success_for_version
    assert rs._latest_success_for_version(uid, rid, vid1) is None
    result = make_result(score=81)
    a1 = _insert_analysis(uid, rid, vid1, result=result, finished="2026-12-01 10:00:00")
    got = rs._latest_success_for_version(uid, rid, vid1)
    assert got["analysis_id"] == a1 and got["score"] == 81 and got["target_job"] == "数据分析"
    assert got["dimensions"]["岗位匹配度"] == result["dimensions"][0]["score"]
    assert got["time"] == "2026-12-01 10:00:00"
    # 更晚的成功分析优先
    a2 = _insert_analysis(uid, rid, vid1, result=make_result(score=90),
                          finished="2026-12-02 10:00:00", job="岗位B")
    got = rs._latest_success_for_version(uid, rid, vid1)
    assert got["analysis_id"] == a2 and got["score"] == 90 and got["target_job"] == "岗位B"
    # row.score 为 NULL 时从 result_json 取；result_json 损坏时容错
    a3 = _insert_analysis(uid, rid, vid1, result=None,
                          result_json=json.dumps({"score": 77, "dimensions": [{"name": "岗位匹配度", "score": 66}]}),
                          finished="2026-12-03 10:00:00")
    got = rs._latest_success_for_version(uid, rid, vid1)
    assert got["analysis_id"] == a3 and got["score"] == 77
    assert got["dimensions"]["岗位匹配度"] == 66 and got["dimensions"]["经历表述"] is None
    a4 = _insert_analysis(uid, rid, vid1, result=None, result_json="{bad",
                          finished="2026-12-04 10:00:00")
    got = rs._latest_success_for_version(uid, rid, vid1)
    assert got["analysis_id"] == a4 and got["score"] is None
    # 非成功 / 已删除不计入
    _insert_analysis(uid, rid, vid1, status="failed", result=None, finished="2026-12-05 10:00:00")
    _insert_analysis(uid, rid, vid1, result=make_result(score=99),
                     finished="2026-12-06 10:00:00", is_deleted=1)
    assert rs._latest_success_for_version(uid, rid, vid1)["analysis_id"] == a4
    # 简历软删除后返回 None
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    assert rs._latest_success_for_version(uid, rid, vid1) is None


def test_resume_diff_items_and_compare_data(app):
    rs = resume_service
    # _build_diff_items
    same8 = ["L%d" % i for i in range(8)]
    items = rs._build_diff_items(same8, same8)
    assert len(items) == 1 and items[0]["kind"] == "fold"
    assert items[0]["hidden_count"] == 4 and len(items[0]["head"]) == 2 and len(items[0]["tail"]) == 2
    same6 = same8[:6]
    items6 = rs._build_diff_items(same6, same6)
    assert len(items6) == 6 and all(i["kind"] == "row" and i["tag"] == "equal" for i in items6)
    items2 = rs._build_diff_items(["a", "b", "c"], ["a", "x", "c"])
    assert [i["tag"] for i in items2] == ["equal", "delete", "insert", "equal"]
    assert items2[1]["left"] == "b" and items2[1]["right"] == ""
    assert items2[2]["left"] == "" and items2[2]["right"] == "x"
    assert rs._build_diff_items([], ["a", "b"]) == [
        {"kind": "row", "tag": "insert", "left": "", "right": "a"},
        {"kind": "row", "tag": "insert", "left": "", "right": "b"},
    ]
    assert rs._build_diff_items(["a"], []) == [{"kind": "row", "tag": "delete", "left": "a", "right": ""}]

    uid = create_user(app, "compareuser")
    other = create_user(app, "compareuser2")
    rid, vid1 = create_resume(app, uid, title="对比简历", content=CONTENT_V1)
    # 单版本：空状态；显式非法版本仍 404
    single = rs.build_compare_data(rid, uid)
    assert single["empty"] is True and len(single["versions"]) == 1
    assert rs.build_compare_data(rid, uid, a_raw="abc")["empty"] is True
    with pytest.raises(NotFoundError):
        rs.build_compare_data(rid, uid, a_raw="99999")
    with pytest.raises(NotFoundError):
        rs.build_compare_data(rid, uid, b_raw="99999")

    content2 = CONTENT_V1.replace("做了一些报表", "独立完成自动化报表") + "\n新增项目经历。"
    edit = version_service.edit_to_new_version(rid, uid, content2)
    vid2 = edit["version_id"]
    # 仅 v1 有分析；v2 未分析
    res1 = make_result(score=60)
    _insert_analysis(uid, rid, vid1, result=res1, finished="2026-12-01 10:00:00")
    data = rs.build_compare_data(rid, uid)
    assert data["empty"] is False
    assert data["version_a"]["id"] == vid2 and data["version_b"]["id"] == vid1
    assert data["ana_a"] is None and data["ana_b"]["score"] == 60
    assert data["score_delta"] is None
    assert all(row["a"] is None and row["b"] is not None and row["delta"] is None
               for row in data["dim_rows"])
    assert data["chart_data"]["a"]["score"] is None
    assert data["chart_data"]["b"]["score"] == 60
    assert data["chart_data"]["a"]["dimensions"] == [None, None, None, None]
    assert data["chart_data"]["a"]["label"] == "v2" and data["chart_data"]["b"]["label"] == "v1"
    assert any(i["kind"] == "row" and i["tag"] in ("delete", "insert") for i in data["diff_items"])
    assert data["dimensions"] == ("岗位匹配度", "经历表述", "技能呈现", "结构规范")

    # v2 添加分析后：默认 a=v2 b=v1，delta = b - a
    res2 = make_result(score=80)
    _insert_analysis(uid, rid, vid2, result=res2, finished="2026-12-02 10:00:00")
    data = rs.build_compare_data(rid, uid)
    assert data["score_delta"] == 60 - 80
    dim_v2 = {d["name"]: d["score"] for d in res2["dimensions"]}
    dim_v1 = {d["name"]: d["score"] for d in res1["dimensions"]}
    for row in data["dim_rows"]:
        assert row["a"] == dim_v2[row["name"]]
        assert row["b"] == dim_v1[row["name"]]
        assert row["delta"] == dim_v1[row["name"]] - dim_v2[row["name"]]
    # 显式 a=v1 b=v2 -> delta = v2 - v1
    data2 = rs.build_compare_data(rid, uid, a_raw=str(vid1), b_raw=str(vid2))
    assert data2["version_a"]["id"] == vid1 and data2["version_b"]["id"] == vid2
    assert data2["score_delta"] == 80 - 60
    # 显式 a=v1 且不传 b：v1 无上一版本，默认与当前版本比较
    data3 = rs.build_compare_data(rid, uid, a_raw=str(vid1))
    assert data3["version_a"]["id"] == vid1 and data3["version_b"]["id"] == vid2
    # a == b 重定向到另一个版本
    red = rs.build_compare_data(rid, uid, a_raw=str(vid1), b_raw=str(vid1))
    assert red["redirect"] == {"a": vid1, "b": vid2}
    red2 = rs.build_compare_data(rid, uid, a_raw=str(vid2), b_raw=str(vid2))
    assert red2["redirect"] == {"a": vid2, "b": vid1}
    # 非本人 / 已删除
    with pytest.raises(NotFoundError):
        rs.build_compare_data(rid, other)
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    with pytest.raises(NotFoundError):
        rs.build_compare_data(rid, uid)


def test_resume_trend_data(app):
    rs = resume_service
    uid = create_user(app, "trenduser")
    other = create_user(app, "trenduser2")
    rid, vid1 = create_resume(app, uid, content=CONTENT_V1)
    empty = rs.build_trend_data(rid, uid)
    assert empty["job"] == "" and empty["jobs"] == []
    assert empty["has_data"] is False and empty["data"] == {"job": "", "jobs": [], "points": []}

    edit = version_service.edit_to_new_version(rid, uid, CONTENT_V1 + "\n项目经历补充。")
    vid2 = edit["version_id"]
    r1 = make_result(score=60)
    r2 = make_result(score=80)
    a1 = _insert_analysis(uid, rid, vid1, result=r1, job="岗位A", finished="2026-12-01 10:00:00")
    a2 = _insert_analysis(uid, rid, vid2, result=r2, job="岗位A", finished="2026-12-03 10:00:00")
    a3 = _insert_analysis(uid, rid, vid2, result=None,
                          result_json=json.dumps({"score": 70, "dimensions": [{"name": "岗位匹配度", "score": 72}]}),
                          job="岗位B", finished="2026-12-04 10:00:00")
    a4 = _insert_analysis(uid, rid, vid1, result=None, result_json="{bad", job="岗位B",
                          finished="2026-12-02 10:00:00")
    _insert_analysis(uid, rid, vid2, result=make_result(score=99), job="岗位C",
                     finished="2026-12-05 10:00:00", is_deleted=1)

    data = rs.build_trend_data(rid, uid)
    points = data["data"]["points"]
    assert data["jobs"] == ["岗位B", "岗位A"]
    assert data["job"] == "岗位B" and data["has_data"] is True
    assert [p["analysis_id"] for p in points] == [a4, a3]
    assert points[0]["dimensions"] == {n: None for n in
                                       ("岗位匹配度", "经历表述", "技能呈现", "结构规范")}
    assert points[1]["score"] is None and points[1]["dimensions"]["岗位匹配度"] == 72
    assert points[1]["version_no"] == 2
    assert data["data"]["job"] == "岗位B" and data["data"]["jobs"] == data["jobs"]

    data_a = rs.build_trend_data(rid, uid, job="岗位A")
    points_a = data_a["data"]["points"]
    assert data_a["job"] == "岗位A" and data_a["has_data"] is True
    assert [p["analysis_id"] for p in points_a] == [a1, a2]
    assert [p["score"] for p in points_a] == [60, 80]
    assert [p["version_no"] for p in points_a] == [1, 2]
    assert points_a[0]["dimensions"]["岗位匹配度"] == 80
    assert data_a["data"]["job"] == "岗位A" and data_a["data"]["jobs"] == data["jobs"]
    assert [p["time"] for p in points_a] == ["2026-12-01 10:00:00", "2026-12-03 10:00:00"]
    # 不存在岗位回退到第一个岗位
    assert rs.build_trend_data(rid, uid, job="不存在")["job"] == "岗位B"
    with pytest.raises(NotFoundError):
        rs.build_trend_data(rid, other)
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    with pytest.raises(NotFoundError):
        rs.build_trend_data(rid, uid)


# ══════════════════════════════════════════════════════════════════════════
# version_service
# ══════════════════════════════════════════════════════════════════════════
def test_version_edit_restore_edges(app):
    vs = version_service
    uid = create_user(app, "veruser")
    other = create_user(app, "veruser2")
    rid, vid1 = create_resume(app, uid, content=CONTENT_V1)

    with pytest.raises(ValidationError) as ei:
        vs.edit_to_new_version(rid, uid, "短" * 19)
    assert ei.value.field == "content"
    with pytest.raises(ValidationError):
        vs.edit_to_new_version(rid, uid, "字" * 20001)
    with pytest.raises(ValidationError) as ei:
        vs.edit_to_new_version(rid, uid, CONTENT_V1 + "\n新内容。", change_note="x" * 101)
    assert ei.value.field == "change_note"
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 1
    # 相同内容（含首尾空白）不生成新版本
    assert vs.edit_to_new_version(rid, uid, "  " + CONTENT_V1 + "\n") == \
        {"created": False, "reason": "unchanged"}
    with pytest.raises(NotFoundError):
        vs.edit_to_new_version(rid, other, CONTENT_V1 + "\n新内容。")
    with pytest.raises(NotFoundError):
        vs.edit_to_new_version(99999, uid, CONTENT_V1 + "\n新内容。")

    # 空白说明回落“手动编辑”
    res = vs.edit_to_new_version(rid, uid, CONTENT_V1 + "\n新内容。", change_note="   ", ip="9.9.9.9")
    assert res["created"] is True and res["version_no"] == 2
    v2 = db.query_one("SELECT * FROM resume_version WHERE id=?", (res["version_id"],))
    assert v2["source"] == "manual" and v2["change_note"] == "手动编辑"
    assert v2["structured_json"] and v2["created_at"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='version_edit' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert f"v2，{len(CONTENT_V1 + chr(10) + '新内容。')} 字" == log["detail"]
    assert log["ip"] == "9.9.9.9"
    assert db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid,))["current_version_id"] == v2["id"]

    # 恢复版本
    with pytest.raises(NotFoundError):
        vs.restore_version(rid, 99999, uid)
    with pytest.raises(NotFoundError):
        vs.restore_version(rid, vid1, other)
    with pytest.raises(BusinessError):
        vs.restore_version(rid, v2["id"], uid)
    r = vs.restore_version(rid, vid1, uid, ip="8.8.8.8")
    assert r["created"] and r["version_no"] == 3
    v3 = db.query_one("SELECT * FROM resume_version WHERE id=?", (r["version_id"],))
    assert v3["source"] == "restore" and v3["change_note"] == "恢复自 v1"
    assert v3["content"] == CONTENT_V1
    log = db.query_one("SELECT * FROM operation_log WHERE action='version_restore' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert "v1 → v3" in log["detail"]
    # 已删除简历不可编辑/恢复
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid,))
    with pytest.raises(NotFoundError):
        vs.edit_to_new_version(rid, uid, CONTENT_V1 + "\n更多内容。")
    with pytest.raises(NotFoundError):
        vs.restore_version(rid, vid1, uid)


def test_version_structured_parse_helper():
    vs = version_service
    content = CONTENT_V1
    parsed = structure_parser.parse_structure(content)
    assert vs.get_structured_or_parse(content, json.dumps({"a": 1})) == {"a": 1}
    assert vs.get_structured_or_parse(content, "[1,2]") == parsed
    assert vs.get_structured_or_parse(content, "{bad") == parsed
    assert vs.get_structured_or_parse(content, None) == parsed
    assert vs.get_structured_or_parse(content, "") == parsed


def test_version_apply_rewrites_edges(app):
    vs = version_service
    uid = create_user(app, "rwuser")
    other = create_user(app, "rwuser2")
    rid, vid = create_resume(app, uid, content=CONTENT_V1)
    _insert_analysis(uid, rid, vid, status="failed", result=None)
    failed_id = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    _insert_analysis(uid, rid, vid, status="success", result=None, result_json=None)
    null_result_id = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    _insert_analysis(uid, rid, vid, status="success", result=None, result_json="{bad")
    bad_json_id = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]
    _insert_analysis(uid, rid, vid, status="success", result=None, result_json="[1,2]")
    list_json_id = db.query_one("SELECT MAX(id) AS id FROM analysis")["id"]

    with pytest.raises(ValidationError) as ei:
        vs.apply_rewrites(failed_id, uid, [])
    assert ei.value.field == "rewrite_indices"
    with pytest.raises(ValidationError):
        vs.apply_rewrites(failed_id, uid, ["abc"])
    with pytest.raises(NotFoundError):
        vs.apply_rewrites(99999, uid, [0])
    with pytest.raises(BusinessError):
        vs.apply_rewrites(failed_id, uid, [0])
    with pytest.raises(BusinessError):
        vs.apply_rewrites(null_result_id, uid, [0])
    with pytest.raises(BusinessError):
        vs.apply_rewrites(bad_json_id, uid, [0])
    with pytest.raises(ValidationError):
        vs.apply_rewrites(list_json_id, uid, [0])  # rewrites 为空列表 -> 越界

    result = make_result(rewrites=[
        {"original": "负责整理部门数据", "rewritten": "主导数据自动化整理"},
        {"original": "不存在片段", "rewritten": "不会命中"},
        {"original": "参与了数据清洗工作", "rewritten": "独立完成数据清洗流程搭建"},
    ])
    aid = _insert_analysis(uid, rid, vid, status="success", result=result)
    with pytest.raises(NotFoundError):
        vs.apply_rewrites(aid, other, [0])
    with pytest.raises(ValidationError):
        vs.apply_rewrites(aid, uid, [-1])
    with pytest.raises(ValidationError):
        vs.apply_rewrites(aid, uid, [3])

    # 全部未命中
    out = vs.apply_rewrites(aid, uid, [1])
    assert out == {"created": False, "reason": "no_match",
                   "skipped": [{"index": 1, "original": "不存在片段"}]}
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 1

    # 部分命中 + 全局替换（“负责整理部门数据”出现 2 次）
    out = vs.apply_rewrites(aid, uid, [2, "0", 1, 0])
    assert out["created"] is True and out["version_no"] == 2
    assert out["replaced_total"] == 4
    assert out["applied"] == [{"index": 0, "count": 2}, {"index": 2, "count": 2}]
    assert out["skipped"] == [{"index": 1, "original": "不存在片段"}]
    v2 = db.query_one("SELECT * FROM resume_version WHERE id=?", (out["version_id"],))
    assert v2["source"] == "rewrite" and v2["source_analysis_id"] == aid
    assert v2["change_note"] == "采纳改写 2 条（替换 4 处，跳过 1 条）"
    assert v2["content"].count("主导数据自动化整理") == 2
    assert "负责整理部门数据" not in v2["content"]
    assert "独立完成数据清洗流程搭建" in v2["content"]
    assert db.query_one("SELECT current_version_id FROM resume WHERE id=?", (rid,))["current_version_id"] == v2["id"]
    log = db.query_one("SELECT * FROM operation_log WHERE action='version_adopt' AND target_id=? "
                       "ORDER BY id DESC", (rid,))
    assert f"来自分析#{aid}" in log["detail"]
    # 幂等重复采纳
    dup = vs.apply_rewrites(aid, uid, [0, 1, 2])
    assert dup == {"created": False, "reason": "duplicate", "existing_version_no": 2,
                   "resume_id": rid}
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid,))["c"] == 2

    # 源版本缺失 / 简历已删除
    uid2 = create_user(app, "rwuser3")
    rid2, vid2 = create_resume(app, uid2, content=CONTENT_V1)
    result2 = make_result(rewrites=[
        {"original": "负责整理部门数据", "rewritten": "主导数据自动化整理"},
        {"original": "参与了数据清洗工作", "rewritten": "独立完成数据清洗流程搭建"},
    ])
    aid2 = _insert_analysis(uid2, rid2, vid2, status="success", result=result2)
    db.execute("UPDATE resume SET is_deleted=1 WHERE id=?", (rid2,))
    with pytest.raises(NotFoundError):
        vs.apply_rewrites(aid2, uid2, [0])
    db.execute("UPDATE resume SET is_deleted=0 WHERE id=?", (rid2,))
    # 改写项非 dict 被跳过
    aid3 = _insert_analysis(uid2, rid2, vid2, status="success",
                            result=None, result_json=json.dumps(
                                {"rewrites": ["bad", {}, {"original": "负责整理部门数据",
                                                         "rewritten": "主导整理"}]},
                                ensure_ascii=False))
    out3 = vs.apply_rewrites(aid3, uid2, [0, 1, 2])
    assert out3["created"] is True and out3["replaced_total"] == 2
    assert [s["index"] for s in out3["skipped"]] == [0, 1]

    # 采纳后内容长度不足 / 超长
    uid3 = create_user(app, "rwuser4")
    short_base = "负责整理部门数据并完成报表的其他内容ABCDE"
    assert len(short_base) >= 20
    rid3, vid3 = create_resume(app, uid3, content=short_base)
    long_orig = short_base[:16]
    aid4 = _insert_analysis(uid3, rid3, vid3, status="success", result=None,
                            result_json=json.dumps({
                                "rewrites": [
                                    {"original": long_orig, "rewritten": "短"},
                                    {"original": "完成报表", "rewritten": "X" * 20001},
                                ]}, ensure_ascii=False))
    with pytest.raises(BusinessError) as ei:
        vs.apply_rewrites(aid4, uid3, [0])
    assert "长度超出限制" in ei.value.message
    with pytest.raises(BusinessError):
        vs.apply_rewrites(aid4, uid3, [1])
    assert db.query_one("SELECT COUNT(*) AS c FROM resume_version WHERE resume_id=?", (rid3,))["c"] == 1
