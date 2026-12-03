# llmkit/clients/anthropic_client.py
"""Anthropic Claude 客户端（需要 ``pip install llm-kit[anthropic]``）。"""

from __future__ import annotations

from typing import Any

from langchain_anthropic import ChatAnthropic

from .base import BaseLLMClient, normalize_content
from .validators import validate_model

_PASSTHROUGH_KWARGS = (
    "timeout",
    "max_retries",
    "api_key",
    "max_tokens",
    "callbacks",
    "http_client",
    "http_async_client",
    "effort",
)


class NormalizedChatAnthropic(ChatAnthropic):
    """ChatAnthropic 封装：扩展思考/工具调用时可能返回分块 content，统一拍平。"""

    def invoke(self, input, config=None, **kwargs):
        return normalize_content(super().invoke(input, config, **kwargs))


class AnthropicClient(BaseLLMClient):
    """Anthropic Claude 客户端封装。"""

    def __init__(self, model: str, base_url: str | None = None, **kwargs: Any):
        super().__init__(model, base_url, **kwargs)

    def get_llm(self) -> Any:
        self.warn_if_unknown_model()
        llm_kwargs: dict[str, Any] = {"model": self.model}
        if self.base_url:
            llm_kwargs["base_url"] = self.base_url
        for key in _PASSTHROUGH_KWARGS:
            if key in self.kwargs:
                llm_kwargs[key] = self.kwargs[key]
        llm_kwargs.setdefault("max_retries", 0)
        return NormalizedChatAnthropic(**llm_kwargs)

    def validate_model(self) -> bool:
        return validate_model("anthropic", self.model)
