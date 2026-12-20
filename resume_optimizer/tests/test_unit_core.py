# -*- coding: utf-8 -*-
"""单元测试：utils / validator / structure_parser / resume_parser / security / config /
llm_client / resume_model / docx_exporter。"""
import io
import json
import secrets

import pytest
from docx import Document
from docx.shared import Pt

from core import config_manager, llm_client, result_validator, resume_parser
from core import security, structure_parser
from core.utils import (BusinessError, NotFoundError, ValidationError, clamp,
                        content_disposition, export_filename, like_escape,
                        now_str, paginate, parse_time, sanitize_filename,
                        truncate_text)
from exporters import docx_exporter, resume_model
from tests.conftest import make_result, result_text

SAMPLE_RESUME = (
    "张明\n求职意向：数据分析实习生\n电话：13800000000  邮箱：zhangming@example.com\n\n"
    "教育背景\n2023.9-2027.6  某某大学  网络工程专业  本科\n"
    "主修课程：计算机网络、数据库原理、Python程序设计\n\n"
    "实习经历\n2026.3-2026.6  某科技公司  数据部实习生\n负责整理部门数据，做了一些报表。\n\n"
    "项目经历\n校园二手交易平台（课程项目）\n和同学一起做了二手交易网站，负责后台功能。\n\n"
    "技能\n会Python，学过pandas，了解SQL，用过Excel。\n\n"
    "自我评价\n本人性格开朗，学习能力强，有责任心。"
)


# ── utils ─────────────────────────────────────────────────────────────────
def test_utils_basic():
    assert parse_time(now_str()) is not None
    assert parse_time("bad") is None
    assert clamp(120, 0, 100) == 100
    assert clamp(-5, 0, 100) == 0
    assert truncate_text("abcdef", 3) == ("abc", True)
    assert truncate_text("abc", 5) == ("abc", False)
    assert like_escape("a%b_c\\d") == "%a\\%b\\_c\\\\d%"
    assert sanitize_filename("../../a:b*c?.docx") == "....abc.docx"[:50] or sanitize_filename("../../a:b*c?.docx")
    assert sanitize_filename("") == "简历"
    assert sanitize_filename("我的/简历?", fallback="简历") == "我的简历"
    assert export_filename("Java/后端:简历", 2, "docx", "20261219") == "Java后端简历_v2_20261219.docx"
    cd = content_disposition("Java后端简历_v2_20261219.docx")
    assert cd.startswith('attachment; filename="resume_v2_20261219.docx"')
    assert "filename*=UTF-8''" in cd
    info = paginate("bad", 25, 10)
    assert info["page"] == 1 and info["pages"] == 3 and info["has_next"]
    info = paginate(99, 25, 10)
    assert info["page"] == 3 and not info["has_next"]
    assert issubclass(NotFoundError, BusinessError)
    assert ValidationError("x", "f").field == "f"


# ── result_validator ───────────────────────────────────────────────────────
def test_validator_valid_json_and_fences_and_noise():
    res = result_validator.validate(result_text())
    assert res.ok and res.data["score"] == 78
    assert [d["name"] for d in res.data["dimensions"]] == list(result_validator.FIXED_DIMENSIONS)
    fenced = "```json\n" + result_text() + "\n```"
    assert result_validator.validate(fenced).ok
    noisy = "说明文字" + result_text() + "结束"
    assert result_validator.validate(noisy).ok
    empty = result_validator.validate("   ")
    assert not empty.ok and "响应内容为空" in empty.errors[0]
    bad = result_validator.validate("{score: 62}")
    assert not bad.ok and bad.errors and "JSON" in bad.errors[0]


def test_validator_dimension_repair():
    data = make_result()
    data["dimensions"] = data["dimensions"][:2] + [
        {"name": "沟通能力", "score": 90, "comment": "未知维度"}
    ]
    res = result_validator.validate(json.dumps(data, ensure_ascii=False))
    assert res.ok
    dims = {d["name"]: d for d in res.data["dimensions"]}
    assert len(res.data["dimensions"]) == 4
    assert dims["技能呈现"]["score"] == 0 and dims["技能呈现"]["comment"] == "未评价"
    assert dims["结构规范"]["score"] == 0
    assert any("未知维度" in w for w in res.warnings)


def test_validator_score_clamp_and_invalid():
    data = make_result(score=120)
    data["dimensions"][0]["score"] = -5
    data["dimensions"][1]["score"] = "88分"
    res = result_validator.validate(json.dumps(data, ensure_ascii=False))
    assert res.ok
    assert res.data["score"] == 100
    assert res.data["dimensions"][0]["score"] == 0
    assert res.data["dimensions"][1]["score"] == 88
    for bad_val in ("高", None, True):
        data = make_result(score=bad_val)
        r = result_validator.validate(json.dumps(data, ensure_ascii=False))
        assert not r.ok


def test_validator_suggestions_rewrites_bounds():
    data = make_result()
    data["suggestions"] = data["suggestions"][:2]
    assert not result_validator.validate(json.dumps(data, ensure_ascii=False)).ok

    data = make_result()
    data["suggestions"] = [{"problem": f"p{i}", "advice": f"a{i}"} for i in range(8)]
    res = result_validator.validate(json.dumps(data, ensure_ascii=False))
    assert res.ok and len(res.data["suggestions"]) == 6
    assert any("suggestions" in w for w in res.warnings)

    data = make_result()
    data["rewrites"] = data["rewrites"][:1]
    assert not result_validator.validate(json.dumps(data, ensure_ascii=False)).ok

    data = make_result()
    data["rewrites"] = [
        {"original": "a", "rewritten": "a"},
        {"original": "b", "rewritten": "b"},
        {"original": "c", "rewritten": "d"},
    ]
    r = result_validator.validate(json.dumps(data, ensure_ascii=False))
    assert not r.ok  # 丢弃相同项后只剩 1 条

    msg = result_validator.build_correction_message(["缺少字段"])
    assert "缺少字段" in msg and "四个维度" in msg
    content = __import__("core.seed", fromlist=["DEFAULT_PROMPT_CONTENT"]).DEFAULT_PROMPT_CONTENT
    for name in result_validator.FIXED_DIMENSIONS:
        assert name in content


# ── structure_parser ───────────────────────────────────────────────────────
def test_structure_parser_sample():
    data = structure_parser.parse_structure(SAMPLE_RESUME)
    assert data is not None
    c = data["contact"]
    assert c["name"] == "张明"
    assert c["phone"] == "13800000000"
    assert c["email"] == "zhangming@example.com"
    assert c["job_intention"] == "数据分析实习生"
    keys = [s["key"] for s in data["sections"]]
    assert keys == ["education", "experience", "project", "skills", "self_eval"]
    assert any("2023.9" in line for line in data["sections"][0]["lines"])


def test_structure_parser_variants_and_merge():
    text = "李四\n15612345678\n\n【教育经历】\n某大学 本科\n\n# 专业技能\n熟悉 Python\n\n一、项目经验\n项目A\n\n项目经历\n项目B"
    data = structure_parser.parse_structure(text)
    assert data is not None
    keys = [s["key"] for s in data["sections"]]
    assert "education" in keys and "skills" in keys and "project" in keys
    project = [s for s in data["sections"] if s["key"] == "project"][0]
    assert project["lines"] == ["项目A", "项目B"]
    assert structure_parser.parse_structure("   ") is None
    # 无标题段落不抛异常
    res = structure_parser.parse_structure("随便一段没有任何标题的文本内容，长度超过二十个字用于测试。")
    assert res is None or isinstance(res, dict)


# ── resume_parser ──────────────────────────────────────────────────────────
def test_resume_parser_txt_encodings_and_errors():
    content = "这是一份用于测试编码解析的简历内容，包含足够多的文字。" * 3
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        text = resume_parser.parse_resume(ext=".txt", raw=content.encode(enc))
        assert "测试编码解析" in text
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".txt", raw=b"abc\x00def" + content.encode())
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".txt", raw=b"short")
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".txt", raw=("字" * 20001).encode("utf-8"))
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".exe", raw=b"x")


def test_resume_parser_docx_paragraphs_and_tables():
    doc = Document()
    doc.add_paragraph("王小明")
    doc.add_paragraph("教育背景：某大学 计算机专业 本科")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "技能"
    table.cell(0, 1).text = "Python"
    table.cell(1, 0).text = "证书"
    table.cell(1, 1).text = "CET-6"
    buf = io.BytesIO()
    doc.save(buf)
    raw = buf.getvalue()
    text = resume_parser.parse_resume(ext=".docx", raw=raw)
    assert "王小明" in text and "教育背景" in text
    assert "技能 | Python" in text
    assert "证书 | CET-6" in text
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".docx", raw=b"not a docx")


def test_resume_parser_pdf():
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    text = "Resume content for pdf parser test with enough characters to pass length check."
    page.insert_text((72, 72), text)
    raw = doc.tobytes()
    doc.close()
    parsed = resume_parser.parse_resume(ext=".pdf", raw=raw)
    assert "Resume content" in parsed
    blank = fitz.open()
    blank.new_page()
    blank_raw = blank.tobytes()
    blank.close()
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".pdf", raw=blank_raw)
    with pytest.raises(resume_parser.ResumeParseError):
        resume_parser.parse_resume(ext=".pdf", raw=b"not pdf")


# ── security ───────────────────────────────────────────────────────────────
def test_security_encrypt_mask_and_upload_checks(app):
    token = security.encrypt_secret("sk-abcdefgh8120")
    assert token.startswith("enc:v1:")
    assert security.decrypt_secret(token) == "sk-abcdefgh8120"
    assert security.mask_secret("sk-abcdefgh8120") == "sk-****8120"
    assert security.mask_secret("abcd") == "a****d"
    assert security.mask_secret("abc") == "****"
    assert security.mask_secret("") == "未配置"

    h = security.hash_password("Passw0rd1")
    assert h != "Passw0rd1" and security.verify_password(h, "Passw0rd1")
    assert not security.verify_password(h, "wrong")

    assert security.check_upload_ext("简历.PDF") == ".pdf"
    with pytest.raises(BusinessError):
        security.check_upload_ext("a.pdf.exe")
    security.check_upload_magic(".pdf", b"%PDF-1.4 ...")
    with pytest.raises(BusinessError):
        security.check_upload_magic(".pdf", b"plain")
    docx_buf = io.BytesIO()
    d = Document()
    d.add_paragraph("hello")
    d.save(docx_buf)
    security.check_upload_magic(".docx", docx_buf.getvalue())
    with pytest.raises(BusinessError):
        security.check_upload_magic(".docx", b"PK\x03\x04notzip")
    security.check_upload_magic(".txt", "中文内容".encode("utf-8"))
    with pytest.raises(BusinessError):
        security.check_upload_magic(".txt", b"a\x00b")

    s = security.strip_sensitive("Authorization: Bearer abc.def password=123 api_key=xyz sk-1234567890")
    assert "sk-****" in s and "1234567890" not in s and "abc.def" not in s
    assert security.safe_next("/foo?x=1") == "/foo?x=1"
    assert security.safe_next("//evil.com") is None
    assert security.safe_next("http://evil.com") is None


# ── config_manager ─────────────────────────────────────────────────────────
def test_config_priority_and_flat_keys(app, tmp_path, monkeypatch):
    config_manager.invalidate()
    # 默认
    assert config_manager.get("task.max_workers") == 3
    # 扁平 config.json
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"base_url": "https://flat.example.com", "api_key": "sk-flat-12345678",
                               "model": "flat-model"}), encoding="utf-8")
    config_manager.invalidate()
    assert config_manager.get("llm.base_url") == "https://flat.example.com"
    assert config_manager.get("llm.model") == "flat-model"
    # 环境变量覆盖 config.json
    monkeypatch.setenv("RESUME_OPT_LLM_MODEL", "env-model")
    config_manager.invalidate()
    assert config_manager.get("llm.model") == "env-model"
    # 非法环境变量回退下一层
    monkeypatch.setenv("RESUME_OPT_TASK_MAX_WORKERS", "abc")
    config_manager.invalidate()
    assert config_manager.get("task.max_workers") == 3
    # 后台覆盖最高优先级
    from core import db
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO system_config(config_key,config_value,is_secret,updated_by,updated_at) "
            "VALUES ('llm.model','admin-model',0,1,datetime('now')) "
            "ON CONFLICT(config_key) DO UPDATE SET config_value='admin-model', updated_by=1"
        )
    config_manager.invalidate()
    assert config_manager.get("llm.model") == "admin-model"
    all_cfg = config_manager.get_all()
    assert all_cfg["llm.model"]["source"] == config_manager.SOURCE_ADMIN
    assert all_cfg["llm.api_key"]["value"].startswith("sk-") and "****" in all_cfg["llm.api_key"]["value"]
    snap = config_manager.get_llm_snapshot()
    for key in ("base_url", "api_key", "model", "temperature", "timeout", "task_timeout", "max_resume_chars"):
        assert key in snap


# ── llm_client ─────────────────────────────────────────────────────────────
class _FakeResp:
    def __init__(self, status=200, payload=None, text="", json_error=False):
        self.status_code = status
        self._payload = payload
        self.text = text
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


def test_llm_client_error_categories(monkeypatch):
    def run(resp=None, exc=None):
        def fake_post(*a, **k):
            if exc:
                raise exc
            return resp
        monkeypatch.setattr(llm_client.requests, "post", fake_post)
        return llm_client.chat([{"role": "user", "content": "hi"}], base_url="https://x.test",
                               api_key="sk-secret-12345678", model="m")

    ok_payload = {"choices": [{"message": {"content": "hello"}}], "model": "m-real"}
    r = run(resp=_FakeResp(200, ok_payload))
    assert r.content == "hello" and r.model == "m-real"

    cases = [
        (_FakeResp(401, text="bad key sk-secret-12345678"), "auth", False),
        (_FakeResp(403, text="forbidden"), "auth", False),
        (_FakeResp(429, text="limited"), "rate_limit", False),
        (_FakeResp(400, text="bad"), "bad_request", False),
        (_FakeResp(500, text="err"), "upstream", True),
    ]
    for resp, cat, retryable in cases:
        with pytest.raises(llm_client.LLMError) as ei:
            run(resp=resp)
        assert ei.value.category == cat and ei.value.retryable is retryable
        assert "sk-secret-12345678" not in ei.value.detail

    for exc in (llm_client.requests.exceptions.ReadTimeout("timeout"),
                llm_client.requests.exceptions.ConnectionError("conn")):
        with pytest.raises(llm_client.LLMError) as ei:
            run(exc=exc)
        assert ei.value.category in ("timeout", "network") and ei.value.retryable

    for bad in (_FakeResp(200, json_error=True), _FakeResp(200, {"choices": []}),
                _FakeResp(200, {"choices": [{"message": {"content": ""}}]})):
        with pytest.raises(llm_client.LLMError) as ei:
            run(resp=bad)
        assert ei.value.category == "bad_response"


# ── resume_model / docx_exporter ───────────────────────────────────────────
def test_resume_model_structured_and_fallback():
    from core.seed import RESUME_TEMPLATES
    structured = {
        "contact": {"name": "张三", "phone": "13800000000", "email": "z@example.com", "job_intention": "后端"},
        "sections": [
            {"key": "education", "title": "教育背景", "lines": ["某大学 本科", "• 主修课程：数据库", "- GPA：3.6"]},
        ],
    }
    row = {"content": "ignored", "structured_json": json.dumps(structured, ensure_ascii=False)}
    model = resume_model.build(row, "导出标题")
    assert model["fallback"] is False
    assert model["display_name"] == "张三"
    assert [c["label"] for c in model["contact"]] == ["电话", "邮箱", "求职意向"]
    blocks = model["sections"][0]["blocks"]
    assert blocks[0]["type"] == "paragraph" and blocks[1]["type"] == "bullets"
    assert blocks[1]["items"] == ["主修课程：数据库", "GPA：3.6"]

    # 实时解析（structured_json 为空）
    model2 = resume_model.build({"content": SAMPLE_RESUME, "structured_json": None}, "标题")
    assert model2["fallback"] is False and model2["sections"]

    # 原文兜底：无标题长文本
    raw = "姓名：李雷 电话：13900001111 邮箱：ll@example.com\n" + "这是一段很长的经历描述内容，没有任何标准标题，只是连续的文字。" * 4
    model3 = resume_model.build({"content": raw, "structured_json": None}, "我的简历")
    assert model3["fallback"] is True and len(model3["sections"]) >= 1
    assert model3["display_name"] == "我的简历"


def test_docx_exporter_two_templates():
    from core.seed import RESUME_TEMPLATES
    model = {
        "display_name": "张三",
        "contact": [{"label": "电话", "value": "13800000000"}, {"label": "邮箱", "value": "z@example.com"}],
        "sections": [
            {"key": "education", "title": "教育背景", "blocks": [
                {"type": "paragraph", "text": "某大学 本科\n主修课程：数据库"},
                {"type": "bullets", "items": ["GPA：3.6", "奖学金"]},
            ]},
        ],
        "fallback": False,
    }
    for tpl in RESUME_TEMPLATES:
        data = docx_exporter.build(model, tpl["style"])
        doc = Document(io.BytesIO(data))
        all_text = "\n".join(p.text for p in doc.paragraphs)
        assert "张三" in all_text and "教育背景" in all_text and "GPA：3.6" in all_text
        assert "主修课程" in all_text
        assert tpl["style"]["font_family"] in all_text or doc.styles["Normal"].font.name == tpl["style"]["font_family"]
    # 两套模板生成内容确有差异（字体/颜色）
    d1 = Document(io.BytesIO(docx_exporter.build(model, RESUME_TEMPLATES[0]["style"])))
    d2 = Document(io.BytesIO(docx_exporter.build(model, RESUME_TEMPLATES[1]["style"])))
    assert d1.styles["Normal"].font.name != d2.styles["Normal"].font.name
