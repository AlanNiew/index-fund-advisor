# llmkit/clients/factory.py
"""客户端工厂 —— 按提供方返回对应的客户端实例。

Anthropic / Google 的 LangChain 集成包是**可选依赖**，因此这里用延迟导入：
只装 ``llm-kit``（+openai 兼容）的用户不会因为缺 ``langchain-anthropic`` 而
在 ``import llmkit`` 阶段就失败。
"""

from __future__ import annotations

from typing import Any

from ..providers import OPENAI_COMPATIBLE_PROVIDERS
from .base import BaseLLMClient


def create_llm_client(
    provider: str,
    model: str,
    base_url: str | None = None,
    **kwargs: Any,
) -> BaseLLMClient:
    """为指定提供方创建 LLM 客户端。

    参数：
        provider: 提供方名（见 ``llmkit.providers.PROVIDER_CONFIG``）。
        model: 模型名或 Azure deployment 名。
        base_url: 可选端点；None 时用提供方内置端点（custom 必须显式给）。
        **kwargs: 透传给底层 LangChain chat model 的参数，常用：
            ``timeout`` / ``max_retries`` / ``api_key`` /
            ``reasoning_effort`` / ``thinking_level`` / ``effort`` /
            ``max_tokens`` / ``temperature`` / ``extra_body`` /
            ``default_headers`` / ``http_client``。

    返回：
        BaseLLMClient 实例，调用 ``.get_llm()`` 得到 LangChain chat model。

    异常：
        ValueError: 提供方未实现。
    """
    provider_lower = provider.strip().lower()

    if provider_lower in OPENAI_COMPATIBLE_PROVIDERS or provider_lower == "xai":
        from .openai_client import OpenAIClient

        return OpenAIClient(model, base_url, provider=provider_lower, **kwargs)

    if provider_lower == "azure":
        from .azure_client import AzureClient

        return AzureClient(model, base_url, **kwargs)

    if provider_lower == "anthropic":
        try:
            from .anthropic_client import AnthropicClient
        except ImportError as exc:  # pragma: no cover - 取决于安装的 extras
            raise ImportError("使用 anthropic 提供方需要：pip install 'llm-kit[anthropic]'") from exc
        return AnthropicClient(model, base_url, **kwargs)

    if provider_lower == "google":
        try:
            from .google_client import GoogleClient
        except ImportError as exc:  # pragma: no cover - 取决于安装的 extras
            raise ImportError("使用 google 提供方需要：pip install 'llm-kit[google]'") from exc
        return GoogleClient(model, base_url, **kwargs)

    raise ValueError(f"Unsupported LLM provider: {provider}")
