# -*- coding: utf-8 -*-
"""
OpenAI 兼容大模型接口适配层：统一异常分类、超时控制、敏感信息脱敏。
本模块不做重试，重试编排由 analysis_service.run_task 负责。
"""
import logging
from dataclasses import dataclass

import requests

from core.security import strip_sensitive

logger = logging.getLogger(__name__)

CATEGORY_AUTH = "auth"
CATEGORY_RATE_LIMIT = "rate_limit"
CATEGORY_BAD_REQUEST = "bad_request"
CATEGORY_NETWORK = "network"
CATEGORY_TIMEOUT = "timeout"
CATEGORY_UPSTREAM = "upstream"
CATEGORY_BAD_RESPONSE = "bad_response"

MSG_AUTH = "模型服务鉴权失败，请联系管理员检查配置"
MSG_REJECTED = "模型服务请求被拒绝（限流或参数错误），请稍后重试"
MSG_UPSTREAM = "AI 服务暂时不可用，请稍后重试"
MSG_TIMEOUT = "AI 服务连接失败或超时，请重试"
MSG_BAD_RESPONSE = "AI 返回内容格式异常，请重试"


class LLMError(Exception):
    def __init__(self, category, user_message, retryable=False, detail=""):
        super().__init__(user_message)
        self.category = category
        self.user_message = user_message
        self.retryable = retryable
        self.detail = strip_sensitive(str(detail or ""))[:500]


@dataclass
class LLMResponse:
    content: str
    model: str


def _detail_from_response(resp):
    try:
        text = resp.text or ""
    except Exception:
        text = ""
    return strip_sensitive(text)[:300]


def chat(messages, *, base_url, api_key, model, temperature=0.4, timeout=120) -> LLMResponse:
    """调用 {base_url}/chat/completions，成功返回 LLMResponse，失败抛 LLMError。"""
    url = (base_url or "").rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {"model": model, "messages": messages, "temperature": temperature}
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=(10, timeout), allow_redirects=False)
    except requests.exceptions.Timeout as exc:
        raise LLMError(CATEGORY_TIMEOUT, MSG_TIMEOUT, retryable=True, detail=str(exc)) from exc
    except requests.exceptions.RequestException as exc:
        raise LLMError(CATEGORY_NETWORK, MSG_TIMEOUT, retryable=True, detail=str(exc)) from exc

    status = resp.status_code
    if status in (401, 403):
        logger.error("模型服务鉴权失败 status=%s detail=%s", status, _detail_from_response(resp))
        raise LLMError(CATEGORY_AUTH, MSG_AUTH, retryable=False, detail=f"status={status} {_detail_from_response(resp)}")
    if status == 429:
        logger.error("模型服务限流 status=%s detail=%s", status, _detail_from_response(resp))
        raise LLMError(CATEGORY_RATE_LIMIT, MSG_REJECTED, retryable=False,
                       detail=f"status={status} {_detail_from_response(resp)}")
    if 400 <= status < 500:
        logger.error("模型服务请求被拒绝 status=%s detail=%s", status, _detail_from_response(resp))
        raise LLMError(CATEGORY_BAD_REQUEST, MSG_REJECTED, retryable=False,
                       detail=f"status={status} {_detail_from_response(resp)}")
    if status >= 500:
        logger.warning("模型服务 5xx status=%s detail=%s", status, _detail_from_response(resp))
        raise LLMError(CATEGORY_UPSTREAM, MSG_UPSTREAM, retryable=True,
                       detail=f"status={status} {_detail_from_response(resp)}")
    if status != 200:
        logger.error("模型服务返回非预期状态 status=%s", status)
        raise LLMError(CATEGORY_BAD_REQUEST, MSG_REJECTED, retryable=False, detail=f"status={status}")

    try:
        payload = resp.json()
    except Exception as exc:
        raise LLMError(CATEGORY_BAD_RESPONSE, MSG_BAD_RESPONSE, retryable=False, detail="响应体非 JSON") from exc

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(CATEGORY_BAD_RESPONSE, MSG_BAD_RESPONSE, retryable=False,
                       detail="响应缺少 choices[0].message.content") from exc
    if not isinstance(content, str) or not content.strip():
        raise LLMError(CATEGORY_BAD_RESPONSE, MSG_BAD_RESPONSE, retryable=False, detail="响应 content 为空或非字符串")

    resp_model = payload.get("model") if isinstance(payload, dict) else None
    return LLMResponse(content=content, model=str(resp_model or model))
