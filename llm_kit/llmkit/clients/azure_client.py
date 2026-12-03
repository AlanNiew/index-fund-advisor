# llmkit/clients/azure_client.py
"""Azure OpenAI 客户端。

与 OpenAI 的差别：用 deployment 名而非 model 名、需要 ``api_version``、鉴权走
``AZURE_OPENAI_API_KEY``。额外处理 Azure 的「内容过滤」错误：命中
``content_filter`` 时返回占位响应而不是让整条链路失败。
"""

from __future__ import annotations

import os
from typing import Any

from langchain_core.messages import AIMessage
from langchain_openai import AzureChatOpenAI
from openai import BadRequestError

from .base import BaseLLMClient, normalize_content
from .validators import validate_model


class NormalizedAzureChatOpenAI(AzureChatOpenAI):
    """AzureChatOpenAI 封装：内容规范化 + 内容过滤容错。"""

    content_filter_max_retries: int = 2
    content_filter_skip_message: str = "Skipped due to Azure content policy filter."

    def _extract_error_payload(self, exc: BadRequestError) -> str:
        parts = [str(exc)]
        body = getattr(exc, "body", None)
        if body is not None:
            parts.append(str(body))
        response = getattr(exc, "response", None)
        if response is not None:
            try:
                parts.append(str(response.json()))
            except Exception:
                parts.append(str(response))
        return "\n".join(part for part in parts if part)

    def _is_content_filter_error(self, exc: BadRequestError) -> bool:
        payload = self._extract_error_payload(exc)
        markers = ("content_filter", "ResponsibleAIPolicyViolation", "content management policy")
        return any(marker in payload for marker in markers)

    def _build_skip_response(self) -> AIMessage:
        return AIMessage(content=self.content_filter_skip_message)

    def invoke(self, input, config=None, **kwargs):
        """命中内容过滤时重试若干次，仍失败则返回占位响应。"""
        max_attempts = max(1, int(getattr(self, "content_filter_max_retries", 0)) + 1)
        for attempt in range(max_attempts):
            try:
                return normalize_content(super().invoke(input, config, **kwargs))
            except BadRequestError as exc:
                if not self._is_content_filter_error(exc):
                    raise
                if attempt == max_attempts - 1:
                    return normalize_content(self._build_skip_response())
        return normalize_content(self._build_skip_response())


class AzureClient(BaseLLMClient):
    """Azure OpenAI 客户端封装。"""

    def __init__(self, model: str, base_url: str | None = None, **kwargs: Any):
        super().__init__(model, base_url, **kwargs)
        self.provider = "azure"

    def get_llm(self) -> Any:
        self.warn_if_unknown_model()
        llm_kwargs: dict[str, Any] = {"azure_deployment": self.model}

        if self.base_url:
            llm_kwargs["azure_endpoint"] = self.base_url

        api_key = self.kwargs.get("api_key") or os.environ.get("AZURE_OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("未检测到 Azure API Key，请设置环境变量 AZURE_OPENAI_API_KEY。")
        llm_kwargs["api_key"] = api_key

        api_version = self.kwargs.get("azure_api_version") or self.kwargs.get("api_version")
        if api_version:
            llm_kwargs["api_version"] = api_version

        for key in (
            "timeout",
            "max_retries",
            "reasoning_effort",
            "callbacks",
            "http_client",
            "http_async_client",
            "use_responses_api",
        ):
            if key in self.kwargs:
                llm_kwargs[key] = self.kwargs[key]
        llm_kwargs.setdefault("max_retries", 0)

        llm = NormalizedAzureChatOpenAI(**llm_kwargs)
        llm.content_filter_max_retries = int(self.kwargs.get("content_filter_max_retries", 2))
        llm.content_filter_skip_message = self.kwargs.get(
            "content_filter_skip_message",
            "Skipped due to Azure content policy filter.",
        )
        return llm

    def validate_model(self) -> bool:
        return validate_model("azure", self.model)
