# -*- coding: utf-8 -*-
"""
种子数据：管理员、6 个内置岗位模板、2 套简历模板、默认提示词 v1、默认配置行、可选演示数据。
全部「不存在才写入」，可重复启动执行。
"""
import json
import logging
from pathlib import Path

from core import config_manager, db, security
from core.utils import now_str

logger = logging.getLogger(__name__)

DEFAULT_PROMPT_NAME = "简历分析默认提示词"

DEFAULT_PROMPT_CONTENT = """你是一名资深的人力资源顾问和简历优化专家。用户会给你一份简历原文、目标岗位名称，
以及可选的岗位描述（JD）。请分析简历与目标岗位的匹配情况，并严格以 JSON 格式返回
分析结果，不要输出 JSON 以外的任何文字、解释或 Markdown 代码块。

输出 JSON 必须且只能包含以下字段：
{
  "score": 0到100的整数，表示简历与该目标岗位的综合匹配评分，
  "summary": "总体评价，100字以内，指出最突出的优势与最主要的短板",
  "dimensions": [
    {"name": "岗位匹配度", "score": 0到100的整数, "comment": "结合岗位要求的具体评价"},
    {"name": "经历表述", "score": 0到100的整数, "comment": "评价经历描述是否具体、是否量化成果"},
    {"name": "技能呈现", "score": 0到100的整数, "comment": "评价技能与岗位要求的对应关系"},
    {"name": "结构规范", "score": 0到100的整数, "comment": "评价简历结构、信息完整性与可读性"}
  ],
  "suggestions": [
    {"problem": "存在的具体问题", "advice": "可执行的修改建议"}
  ],
  "rewrites": [
    {"original": "从简历原文中逐字摘录的一段经历表述", "rewritten": "改写后的表述"}
  ]
}

要求：
1. dimensions 必须包含以上四个维度，名称与顺序保持一致，每个维度都要有具体 comment。
2. suggestions 提供 3 到 6 条，problem 与 advice 均不能为空，建议要具体、可操作、贴合该岗位。
3. rewrites 提供 2 到 3 条，original 必须是简历原文中连续出现的一段文字（逐字摘录、不要改写或省略），
   rewritten 使用 STAR 法则并尽量量化成果，语气贴近真人、不浮夸。
4. 所有分数为 0 到 100 的整数；评分要基于简历与岗位的实际匹配程度，拉开维度间差异。
5. 只输出一个合法 JSON 对象，不要包含注释、尾部逗号或多余字段。"""

BUILTIN_JOBS = [
    {
        "title": "数据分析实习生",
        "category": "数据类",
        "jd_text": (
            "岗位职责：1. 负责业务数据的提取、清洗与整理，使用 SQL、Excel、Python 完成日常数据分析工作；"
            "2. 搭建并维护日常业务报表，监控核心指标波动并及时同步异常；"
            "3. 参与 A/B 实验设计与效果评估，协助完成指标归因分析；"
            "4. 配合业务团队输出分析结论与改进建议。\n"
            "任职要求：1. 本科及以上学历，统计学、数学、计算机等相关专业优先；"
            "2. 熟悉 SQL 查询，掌握 Excel、Python（pandas 等）至少一种分析工具；"
            "3. 具备一定的统计学基础，了解常用统计方法与数据可视化；"
            "4. 逻辑清晰，具备良好的沟通表达能力与团队协作意识，做事细致有责任心。"
        ),
        "sort_order": 1,
    },
    {
        "title": "Java 后端开发工程师",
        "category": "研发类",
        "jd_text": (
            "岗位职责：1. 负责业务服务的设计与开发，基于 Java、Spring Boot 构建高可用后端服务；"
            "2. 编写 RESTful 接口与单元测试，保障代码质量与接口稳定性；"
            "3. 参与数据库设计与优化（MySQL、Redis），参与系统性能优化与线上问题排查；"
            "4. 与产品、前端、测试紧密协作，推动需求高质量交付。\n"
            "任职要求：1. 本科及以上学历，计算机相关专业；"
            "2. 扎实的 Java 基础，掌握数据结构、计算机网络与数据库基础；"
            "3. 熟悉 Spring Boot、MySQL、Redis 等常用技术栈，了解多线程与常用设计模式；"
            "4. 具备良好的编码习惯、问题定位能力与团队沟通能力，有实际项目经验者优先。"
        ),
        "sort_order": 2,
    },
    {
        "title": "前端开发工程师",
        "category": "研发类",
        "jd_text": (
            "岗位职责：1. 负责 Web 页面与组件开发，使用 HTML/CSS/JavaScript 及 Vue 或 React 实现业务需求；"
            "2. 配合后端完成接口联调，保障页面交互体验与数据准确性；"
            "3. 关注前端工程化、浏览器兼容性与页面性能优化；"
            "4. 参与组件库建设与代码评审，持续提升研发效率。\n"
            "任职要求：1. 本科及以上学历，计算机相关专业；"
            "2. 扎实的 HTML/CSS/JavaScript 基础，理解浏览器渲染原理与 HTTP 协议；"
            "3. 熟悉 Vue 或 React 至少一种框架，了解前端构建工具；"
            "4. 具备良好的审美与沟通能力，有响应式布局或性能优化经验者优先。"
        ),
        "sort_order": 3,
    },
    {
        "title": "网络工程师",
        "category": "网络类",
        "jd_text": (
            "岗位职责：1. 负责企业网络的规划、部署与日常运维，完成路由交换设备与防火墙的配置；"
            "2. 执行网络日常巡检，监控网络运行状态，及时处理网络故障与告警；"
            "3. 维护网络拓扑图与相关技术文档，参与网络改造与优化项目；"
            "4. 配合安全团队落实网络安全策略与访问控制。\n"
            "任职要求：1. 本科及以上学历，网络工程、通信、计算机相关专业；"
            "2. 熟悉 TCP/IP 协议栈，掌握 VLAN、OSPF、静态路由等常用网络技术；"
            "3. 具备 Linux 基础，能使用常用命令行工具进行排障；"
            "4. 持有 HCIA/CCNA 等网络认证者优先，具备良好的责任心与文档能力。"
        ),
        "sort_order": 4,
    },
    {
        "title": "测试工程师",
        "category": "质量类",
        "jd_text": (
            "岗位职责：1. 参与需求分析与评审，设计测试方案与测试用例；"
            "2. 执行功能测试、接口测试与回归测试，跟踪并推动缺陷闭环；"
            "3. 参与自动化测试脚本建设，提升测试效率与覆盖率；"
            "4. 输出测试报告，评估上线风险并配合上线验收。\n"
            "任职要求：1. 本科及以上学历，计算机相关专业；"
            "2. 掌握软件测试理论与常用测试方法，了解常见测试管理工具；"
            "3. 了解至少一种编程语言或脚本语言，有接口测试/自动化测试经验者优先；"
            "4. 做事细心、逻辑清晰，具备良好的沟通协调能力与责任心。"
        ),
        "sort_order": 5,
    },
    {
        "title": "产品经理助理",
        "category": "产品类",
        "jd_text": (
            "岗位职责：1. 协助产品经理完成需求调研、竞品分析与用户访谈，整理需求文档；"
            "2. 参与 PRD 与产品原型的撰写，跟进项目迭代进度与上线验收；"
            "3. 整理产品数据报表，跟踪核心指标并辅助输出复盘结论；"
            "4. 协调设计、研发、测试等角色，推动产品需求落地。\n"
            "任职要求：1. 本科及以上学历，专业不限；"
            "2. 逻辑清晰，具备较强的文档撰写与信息整理能力；"
            "3. 熟悉 Axure、Figma 等原型工具者优先，有产品实习或项目经历者优先；"
            "4. 沟通表达良好，学习能力强，工作主动有责任心。"
        ),
        "sort_order": 6,
    },
]

CLASSIC_STYLE = {
    "key": "classic",
    "page": {"width_mm": 210, "height_mm": 297, "margin_top_mm": 18, "margin_bottom_mm": 16,
             "margin_left_mm": 18, "margin_right_mm": 18},
    "font_family": "宋体",
    "title": {"font_size_pt": 20, "bold": True, "color": "#1A1A1A", "align": "center", "space_after_pt": 4},
    "contact": {"font_size_pt": 10.5, "color": "#333333", "align": "center", "separator": "  |  ", "space_after_pt": 10},
    "section_title": {"font_size_pt": 13, "bold": True, "color": "#1A1A1A", "align": "left",
                      "border_bottom": {"size": 6, "color": "#333333"}, "border_left": None,
                      "space_before_pt": 10, "space_after_pt": 4},
    "body": {"font_size_pt": 10.5, "color": "#222222", "line_spacing": 1.4, "space_after_pt": 3},
    "bullet": {"char": "•", "indent_mm": 4},
    "preview_bg": "#EEF1F5",
}

MODERN_STYLE = {
    "key": "modern",
    "page": {"width_mm": 210, "height_mm": 297, "margin_top_mm": 16, "margin_bottom_mm": 16,
             "margin_left_mm": 16, "margin_right_mm": 16},
    "font_family": "微软雅黑",
    "title": {"font_size_pt": 22, "bold": True, "color": "#1F3A60", "align": "left", "space_after_pt": 2},
    "contact": {"font_size_pt": 9.5, "color": "#555555", "align": "left", "separator": "   ·   ", "space_after_pt": 10},
    "section_title": {"font_size_pt": 12.5, "bold": True, "color": "#1F3A60", "align": "left",
                      "border_bottom": None, "border_left": {"size": 24, "color": "#2F6FEB"},
                      "space_before_pt": 12, "space_after_pt": 5},
    "body": {"font_size_pt": 10, "color": "#2B2B2B", "line_spacing": 1.45, "space_after_pt": 3},
    "bullet": {"char": "▸", "indent_mm": 5},
    "preview_bg": "#EEF1F5",
}

RESUME_TEMPLATES = [
    {"name": "经典单栏", "description": "黑白经典排版，标题下边框分隔，适合大多数求职场景",
     "style": CLASSIC_STYLE, "sort_order": 1},
    {"name": "模块化简约", "description": "深蓝标题配左侧色条，信息层次清晰，适合技术与互联网岗位",
     "style": MODERN_STYLE, "sort_order": 2},
]

DEMO_RESUME_CONTENT = """张明
求职意向：数据分析实习生
电话：13800000000  邮箱：zhangming@example.com

教育背景
2023.9-2027.6  某某大学  网络工程专业  本科
主修课程：计算机网络、数据库原理、Python程序设计、数据结构、概率论与数理统计

实习经历
2026.3-2026.6  某科技公司  数据部实习生
负责整理部门数据，做了一些报表，参与了数据清洗工作，协助完成领导安排的其他任务。

项目经历
校园二手交易平台（课程项目）
和同学一起做了一个二手交易网站，我负责后台的一部分功能，用了Python和数据库。

技能
会Python，学过pandas，了解SQL，用过Excel，英语CET-4。

自我评价
本人性格开朗，吃苦耐劳，学习能力强，有责任心，希望能获得实习机会。"""


def _bool_text(v):
    return "true" if v else "false"


def run(config_manager_module=None):
    """执行全部种子项，返回摘要 dict。重复执行不覆盖已有数据。"""
    cm = config_manager_module or config_manager
    summary = {"admin_created": False, "admin_username": None}
    now = now_str()

    # 1) 管理员
    admin_username = cm.get("seed.admin_username")
    admin_password = cm.get("seed.admin_password")
    with db.tx(immediate=True) as conn:
        exists = conn.execute("SELECT 1 FROM user WHERE username=?", (admin_username,)).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO user(username,email,password_hash,nickname,role,status,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (admin_username, f"{admin_username}@local", security.hash_password(admin_password),
                 "系统管理员", "admin", 1, now),
            )
            summary["admin_created"] = True
            summary["admin_username"] = admin_username

    # 2) 内置岗位模板
    with db.tx(immediate=True) as conn:
        for job in BUILTIN_JOBS:
            exists = conn.execute(
                "SELECT 1 FROM job_template WHERE owner_user_id IS NULL AND title=?", (job["title"],)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO job_template(title,category,jd_text,owner_user_id,is_builtin,status,sort_order,"
                    "created_at,updated_at) VALUES (?,?,?,NULL,1,1,?,?,?)",
                    (job["title"], job["category"], job["jd_text"], job["sort_order"], now, now),
                )

    # 3) 简历模板
    with db.tx(immediate=True) as conn:
        for tpl in RESUME_TEMPLATES:
            exists = conn.execute("SELECT 1 FROM resume_template WHERE name=?", (tpl["name"],)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO resume_template(name,description,style_config_json,preview_path,is_builtin,status,"
                    "sort_order,created_at,updated_at) VALUES (?,?,?,NULL,1,1,?,?,?)",
                    (tpl["name"], tpl["description"], json.dumps(tpl["style"], ensure_ascii=False),
                     tpl["sort_order"], now, now),
                )

    # 4) 默认提示词 v1
    with db.tx(immediate=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM prompt_template WHERE name=? AND version=1", (DEFAULT_PROMPT_NAME,)
        ).fetchone()
        if not exists:
            active = conn.execute(
                "SELECT 1 FROM prompt_template WHERE name=? AND is_active=1", (DEFAULT_PROMPT_NAME,)
            ).fetchone()
            conn.execute(
                "INSERT INTO prompt_template(name,content,version,is_active,updated_by,created_at,updated_at) "
                "VALUES (?,?,1,?,NULL,?,?)",
                (DEFAULT_PROMPT_NAME, DEFAULT_PROMPT_CONTENT, 0 if active else 1, now, now),
            )

    # 5) 默认配置行（llm.api_key、seed.admin_password 不入库）
    skip_keys = {"llm.api_key", "seed.admin_password"}
    with db.tx(immediate=True) as conn:
        for key, default in cm.DEFAULTS.items():
            if key in skip_keys:
                continue
            exists = conn.execute("SELECT 1 FROM system_config WHERE config_key=?", (key,)).fetchone()
            if not exists:
                val = _bool_text(default) if isinstance(default, bool) else str(default)
                conn.execute(
                    "INSERT INTO system_config(config_key,config_value,is_secret,updated_by,updated_at) "
                    "VALUES (?,?,0,NULL,?)",
                    (key, val, now),
                )

    # 6) 演示数据（可选）
    if cm.get("seed.demo_resume"):
        ensure_demo_data()

    cm.invalidate()
    return summary


def ensure_demo_data():
    with db.tx(immediate=True) as conn:
        exists = conn.execute("SELECT 1 FROM user WHERE username='demo'").fetchone()
        if exists:
            return
        now = now_str()
        cur = conn.execute(
            "INSERT INTO user(username,email,password_hash,nickname,role,status,created_at) VALUES (?,?,?,?,?,?,?)",
            ("demo", "demo@local", security.hash_password("Demo@12345"), "演示用户", "user", 1, now),
        )
        uid = cur.lastrowid
        content = _load_demo_content()
        cur = conn.execute(
            "INSERT INTO resume(user_id,title,source_filename,source_type,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            (uid, "示例简历（网络工程）", None, "paste", now, now),
        )
        rid = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO resume_version(resume_id,version_no,content,structured_json,source,source_analysis_id,"
            "change_note,created_at) VALUES (?,?,?,?,?,NULL,?,?)",
            (rid, 1, content, None, "paste", "粘贴文本创建", now),
        )
        vid = cur.lastrowid
        conn.execute("UPDATE resume SET current_version_id=? WHERE id=?", (vid, rid))


def _load_demo_content():
    sample = Path(__file__).resolve().parent.parent / "samples" / "示例简历.txt"
    try:
        if sample.exists():
            text = sample.read_text(encoding="utf-8").strip()
            if len(text) >= 20:
                return text
    except Exception:
        pass
    return DEMO_RESUME_CONTENT
