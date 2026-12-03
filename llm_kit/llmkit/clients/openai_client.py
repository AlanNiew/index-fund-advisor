# llmkit/clients/openai_client.py
"""OpenAI 兼容客户端 —— 覆盖 openai / ollama / openrouter / xai / qwen / zhipu /
deepseek / opencode / custom。

这个文件是整个包里最「有故事」的部分，两处非显然的处理都是为了 OpenCode Go 网关：

1. **``reasoning_content`` 双向保留**（仅在 provider == "opencode" 时开启）。
   OpenCode Go 在思考模式下会以 400 拒绝「历史 assistant 消息缺少 reasoning_content」
   的请求（原文：``The reasoning_content in the thinking mode must be passed back to
   the API``），而 ``langchain_openai`` 的 ``_convert_message_to_dict`` /
   ``_convert_dict_to_message`` 两个方向都会丢弃该字段。这里覆写两个方法显式保留。
   **不能全局打开**：DeepSeek 官方 API 的规则相反，回传 reasoning_content 会 400。

2. **SDK 重试默认关闭**。不传 ``max_retries`` 时 openai SDK 默认重试 2 次，与上层的
   ``invoke_llm_safely()`` 是相乘关系（最坏 9 次尝试）。这里 ``setdefault(0)``，
   让重试只留一层、可观测。
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any

from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr

from ..providers import PROVIDER_CONFIG
from .base import BaseLLMClient, normalize_content
from .validators import validate_model

logger = logging.getLogger(__name__)


class NormalizedChatOpenAI(ChatOpenAI):
    """ChatOpenAI 封装：内容规范化 + OpenCode 的 reasoning_content 往返。"""

    def invoke(self, input, config=None, **kwargs):
        """执行调用，并把可能的列表型 content 拍平成字符串。"""
        return normalize_content(super().invoke(input, config, **kwargs))

    # 默认关闭：只有 OpenCode Go 需要，DeepSeek 官方 API 回传会 400。
    _preserve_reasoning_content: bool = PrivateAttr(default=False)

    def _create_chat_result(self, response: Any, generation_info: dict | None = None) -> ChatResult:
        """构建结果，并把网关返回的 reasoning_content 存进 additional_kwargs。

        存下来是为了下一轮请求时能原样回传（见 ``_get_request_payload``）。
        """
        result = super()._create_chat_result(response, generation_info)
        if not self._preserve_reasoning_content:
            return result
        try:
            choices = response.get("choices") if isinstance(response, dict) else getattr(response, "choices", None)
            for choice, generations in zip(choices or [], result.generations, strict=False):
                reasoning = _extract_reasoning_content(choice)
                if not reasoning:
                    continue
                for generation in generations if isinstance(generations, list) else [generations]:
                    message = getattr(generation, "message", None)
                    if message is not None:
                        message.additional_kwargs.setdefault("reasoning_content", reasoning)
        except Exception:  # 保护层：提取失败不得影响正常返回
            logger.debug("提取 reasoning_content 失败", exc_info=True)
        return result

    def _get_request_payload(self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
        """构造请求体，并按需回填历史 assistant 消息的 reasoning_content。"""
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if not self._preserve_reasoning_content:
            return payload
        try:
            messages = self._convert_input(input_).to_messages()
            converted = payload.get("messages")
            if not isinstance(converted, list) or len(converted) != len(messages):
                return payload
            for message, out in zip(messages, converted, strict=False):
                if not isinstance(out, dict) or out.get("role") != "assistant":
                    continue
                reasoning = getattr(message, "additional_kwargs", {}).get("reasoning_content")
                if isinstance(reasoning, str) and reasoning:
                    out["reasoning_content"] = reasoning
        except Exception:  # 保护层：回传失败不得影响正常请求
            logger.debug("回传 reasoning_content 失败", exc_info=True)
        return payload


def _extract_reasoning_content(choice: Any) -> str | None:
    """从一条 choice 中取出 reasoning_content（兼容 dict 与 SDK 对象两种形态）。"""
    message = choice.get("message") if isinstance(choice, dict) else getattr(choice, "message", None)
    if isinstance(message, dict):
        value = message.get("reasoning_content")
    elif message is None:
        value = None
    else:
        value = getattr(message, "reasoning_content", None)
        if not value:
            extra = getattr(message, "model_extra", None)
            value = extra.get("reasoning_content") if isinstance(extra, dict) else None
    return value if isinstance(value, str) and value else None


#: 允许从构造参数透传给 ChatOpenAI 的键。
_PASSTHROUGH_KWARGS = (
    "timeout",
    "max_retries",
    "reasoning_effort",
    "api_key",
    "callbacks",
    "http_client",
    "http_async_client",
    "default_headers",
    "extra_body",
    "max_tokens",
    "temperature",
    "top_p",
)

# OpenCode Go：订阅制聚合端点，要求客户端「自报身份」并携带稳定会话 ID：
#   - 用通用 SDK 名（如 openai-python）发请求会被视为非典型客户端；
#   - x-opencode-session 用于服务端优化路由与提示缓存。
_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/v1"
_OPENCODE_USER_AGENT = "llm-kit/0.1.0"
# 进程级会话 ID：一次运行 = 一个会话。可用环境变量 OPENCODE_SESSION_ID 覆盖
# （例如由外层编排器为每次真实对话注入不同 ID）。
_OPENCODE_SESSION_ID = uuid.uuid4().hex


def _opencode_session_id() -> str:
    """返回本次会话标识，供 OpenCode Go 优化路由与提示缓存。"""
    return os.environ.get("OPENCODE_SESSION_ID") or _OPENCODE_SESSION_ID


class OpenAIClient(BaseLLMClient):
    """面向 OpenAI 及所有 OpenAI 兼容端点的客户端。

    原生 OpenAI 默认走 ``/v1/responses``（支持统一 reasoning_effort 与工具调用行为）；
    兼容提供方（含 opencode 与 custom）走标准 Chat Completions。
    """

    def __init__(self, model: str, base_url: str | None = None, provider: str = "openai", **kwargs: Any):
        super().__init__(model, base_url, **kwargs)
        self.provider = provider.lower()

    def get_llm(self) -> Any:
        self.warn_if_unknown_model()
        llm_kwargs: dict[str, Any] = {"model": self.model}

        # 端点：显式配置 > 内置端点；custom 没有内置端点，必须显式给。
        spec = PROVIDER_CONFIG.get(self.provider)
        base_url = self.base_url or (spec.base_url if spec else None)
        if base_url:
            llm_kwargs["base_url"] = base_url

        if self.provider == "custom" and not base_url:
            raise ValueError(
                "provider='custom' 必须提供 backend_url（自定义端点的 OpenAI 兼容地址，形如 https://your-gateway/v1）"
            )

        if spec is not None and spec.api_key_env:
            api_key = self.kwargs.get("api_key") or os.environ.get(spec.api_key_env)
            if api_key:
                llm_kwargs["api_key"] = api_key
        elif spec is not None:
            # 本地 Ollama 不校验 Key，但底层 SDK 要求非空值
            llm_kwargs["api_key"] = "ollama"

        for key in _PASSTHROUGH_KWARGS:
            if key in self.kwargs:
                llm_kwargs[key] = self.kwargs[key]

        # 重试只留一层：未显式配置时关掉 openai SDK 自身的重试（见模块注释 2）。
        # 注意必须显式 0；传 None 会被 SDK 当成「用默认的 2 次」。
        llm_kwargs.setdefault("max_retries", 0)

        # 原生 OpenAI 使用 Responses API，以在不同模型家族间保持一致行为。
        if self.provider == "openai":
            llm_kwargs.setdefault("use_responses_api", True)

        # OpenCode Go 的身份与会话头。
        if self.provider == "opencode":
            headers: dict[str, str] = {"User-Agent": _OPENCODE_USER_AGENT}
            user_headers = self.kwargs.get("default_headers")
            if isinstance(user_headers, dict):
                headers.update(user_headers)
            headers["x-opencode-session"] = self.kwargs.get("opencode_session_id") or _opencode_session_id()
            llm_kwargs["default_headers"] = headers

        llm = NormalizedChatOpenAI(**llm_kwargs)

        # 思考模式下必须回传历史 assistant 的 reasoning_content，只对 opencode 打开。
        if self.provider == "opencode":
            llm._preserve_reasoning_content = True

        return llm

    def validate_model(self) -> bool:
        return validate_model(self.provider, self.model)
