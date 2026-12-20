# -*- coding: utf-8 -*-
"""
模型输出校验与规范化：剥离代码块/噪声 → JSON 解析 → 字段规范化与纠错。
"""
import json
import logging
import re
from dataclasses import dataclass, field

from core.utils import clamp

logger = logging.getLogger(__name__)

FIXED_DIMENSIONS = ("岗位匹配度", "经历表述", "技能呈现", "结构规范")


@dataclass
class ValidationResult:
    ok: bool
    data: dict = None
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _parse_number(value):
    """接受 int/float/数字字符串（含前缀数字），不接受 bool/None/其他。返回 (ok, number)"""
    if isinstance(value, bool) or value is None:
        return False, None
    if isinstance(value, (int, float)):
        return True, value
    if isinstance(value, str):
        m = re.search(r"-?\d+(?:\.\d+)?", value.strip())
        if m:
            return True, float(m.group(0))
    return False, None


def _to_score(value, warnings, label):
    ok, num = _parse_number(value)
    if not ok:
        return None, False
    try:
        rounded = int(round(num))
    except (ValueError, OverflowError):
        return None, False
    clamped = clamp(rounded, 0, 100)
    if clamped != num:
        warnings.append(f"{label} 越界已夹取到 {clamped}")
    return clamped, True


def validate(raw_text: str) -> ValidationResult:
    result = ValidationResult(ok=False)
    # 1. 输入预检
    if not isinstance(raw_text, str) or not raw_text.strip():
        result.errors.append("响应内容为空")
        return result

    text = raw_text
    # 2. 去代码块
    m = re.search(r"```(?:json|JSON)?\s*(.*?)\s*```", text, re.S)
    if m:
        text = m.group(1)
    else:
        text = text.strip()

    # 3. 截取对象
    first = text.find("{")
    last = text.rfind("}")
    if first == -1 or last == -1 or last <= first:
        result.errors.append("未找到 JSON 对象")
        return result
    text = text[first:last + 1]

    # 4. 解析
    try:
        obj = json.loads(text)
    except Exception as exc:
        reason = str(exc)[:120]
        result.errors.append("JSON 解析失败: " + reason)
        return result
    if not isinstance(obj, dict):
        result.errors.append("JSON 解析失败: 顶层不是对象")
        return result

    warnings = result.warnings
    errors = result.errors

    # 5. 字段规范化与校验
    # score
    score, ok = _to_score(obj.get("score"), warnings, "score")
    if not ok:
        errors.append("score 缺失或非数值")

    # summary
    summary_raw = obj.get("summary")
    summary = None
    if isinstance(summary_raw, str) and summary_raw.strip():
        summary = summary_raw.strip()
        if len(summary) > 200:
            summary = summary[:200]
            warnings.append("summary 超过 200 字符已截断")
    else:
        errors.append("summary 缺失或为空")

    # dimensions
    dims_raw = obj.get("dimensions")
    dimensions = []
    if not isinstance(dims_raw, list):
        errors.append("dimensions 缺失或不是数组")
    else:
        found = {}
        for item in dims_raw:
            if not isinstance(item, dict):
                warnings.append("忽略非对象维度项")
                continue
            raw_name = item.get("name")
            name = str(raw_name).strip() if isinstance(raw_name, str) else ""
            if name not in FIXED_DIMENSIONS:
                warnings.append(f"忽略未知维度: {name or '空'}")
                continue
            if name in found:
                warnings.append(f"重复维度已忽略: {name}")
                continue
            dscore, dok = _to_score(item.get("score"), warnings, f"维度「{name}」score")
            if not dok:
                dscore = 0
                warnings.append(f"维度「{name}」score 缺失/非法，补 0")
            comment = item.get("comment")
            if not isinstance(comment, str) or not comment.strip():
                comment = "未评价"
                warnings.append(f"维度「{name}」comment 缺失，补「未评价」")
            else:
                comment = comment.strip()
            found[name] = {"name": name, "score": dscore, "comment": comment}
        for fixed in FIXED_DIMENSIONS:
            if fixed in found:
                dimensions.append(found[fixed])
            else:
                dimensions.append({"name": fixed, "score": 0, "comment": "未评价"})
                warnings.append(f"缺失维度已补全: {fixed}")

    # suggestions
    sugg_raw = obj.get("suggestions")
    suggestions = []
    if not isinstance(sugg_raw, list):
        errors.append("suggestions 缺失或不是数组")
    else:
        for item in sugg_raw:
            if not isinstance(item, dict):
                continue
            problem = item.get("problem")
            advice = item.get("advice")
            if not isinstance(problem, str) or not problem.strip():
                continue
            if not isinstance(advice, str) or not advice.strip():
                continue
            problem = problem.strip()
            advice = advice.strip()
            if len(problem) > 200:
                problem = problem[:200]
                warnings.append("suggestions.problem 超长已截断")
            if len(advice) > 500:
                advice = advice[:500]
                warnings.append("suggestions.advice 超长已截断")
            suggestions.append({"problem": problem, "advice": advice})
        if len(suggestions) > 6:
            suggestions = suggestions[:6]
            warnings.append("suggestions 超过 6 条已截取前 6 条")
        if len(suggestions) < 3:
            errors.append(f"suggestions 不足 3 条（有效 {len(suggestions)} 条）")

    # rewrites
    rw_raw = obj.get("rewrites")
    rewrites = []
    if not isinstance(rw_raw, list):
        errors.append("rewrites 缺失或不是数组")
    else:
        for item in rw_raw:
            if not isinstance(item, dict):
                continue
            original = item.get("original")
            rewritten = item.get("rewritten")
            if not isinstance(original, str) or not original.strip():
                continue
            if not isinstance(rewritten, str) or not rewritten.strip():
                continue
            original = original.strip()
            rewritten = rewritten.strip()
            if rewritten == original:
                warnings.append("rewrites 存在 rewritten==original 的项已丢弃")
                continue
            rewrites.append({"original": original, "rewritten": rewritten})
        if len(rewrites) > 3:
            rewrites = rewrites[:3]
            warnings.append("rewrites 超过 3 条已截取前 3 条")
        if len(rewrites) < 2:
            errors.append(f"rewrites 不足 2 条（有效 {len(rewrites)} 条）")

    # 6. 聚合
    if errors:
        result.ok = False
        result.data = None
        return result

    result.ok = True
    result.data = {
        "score": int(score),
        "summary": summary,
        "dimensions": dimensions,
        "suggestions": suggestions,
        "rewrites": rewrites,
    }
    # 7. 修正记录
    if warnings:
        logger.warning("result_validator 修正: %s", "；".join(warnings)[:500])
    return result


def build_correction_message(errors):
    joined = "；".join(str(e) for e in (errors or []))
    return (
        f"上一次输出未通过格式校验，问题：{joined}。\n"
        "请重新输出一个严格的 JSON 对象，包含 score、summary、dimensions（恰好包含\n"
        "岗位匹配度、经历表述、技能呈现、结构规范 四个维度）、suggestions（3~6 条）、\n"
        "rewrites（2~3 条）；不要输出解释文字或 Markdown 代码块。"
    )
