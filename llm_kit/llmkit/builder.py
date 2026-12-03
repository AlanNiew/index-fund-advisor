# llmkit/builder.py
"""把 ``LLMConfig`` 变成可直接调用的 LangChain chat model。

对外只需要两个函数：
- ``build_llm()``  —— 一个模型（默认 quick 档）
- ``build_llm_pair()`` —— (quick, deep) 两档，适合「工具调用用快模型、最终裁决用强模型」

``ask()`` / ``ask_json()`` 见 ``call.py``：连这一步都省掉，一行拿到文本。
"""

from __future__ import annotations

from typing import Any

from .clients.factory import create_llm_client
from .config import LLMConfig, get_default_config

#: 提供方专属的思考/推理参数键（与 LLMConfig 解耦，统一从 kwargs 覆盖）。
_USAGE_HINT = """
用法示例::

    from llmkit import build_llm, build_llm_pair

    llm = build_llm()                          # 默认 opencode + deepseek-v4.1-flash
    llm = build_llm(provider="deepseek")       # 换提供方（Key 读 DEEPSEEK_API_KEY）
    llm = build_llm(tier="deep")               # deep 档超时/模型
    quick, deep = build_llm_pair()             # 两档同时建
"""


def _provider_kwargs(config: LLMConfig, extra: dict[str, Any]) -> dict[str, Any]:
    """把配置翻译成底层 chat model 的参数。

    - ``timeout``：档位超时（quick / deep）
    - ``max_retries``：**SDK 层**重试，默认 0（本包自带一层重试，见 call.py）
    - 提供方专属：google 的 thinking_level、openai 的 reasoning_effort、
      anthropic 的 effort
    """
    kwargs: dict[str, Any] = {
        "timeout": config.timeout,
        "max_retries": config.sdk_max_retries,
    }

    provider = config.provider
    if provider == "google":
        thinking = extra.pop("thinking_level", None)
        if thinking:
            kwargs["thinking_level"] = thinking
    elif provider in ("openai", "azure"):
        effort = extra.pop("reasoning_effort", None)
        if effort:
            kwargs["reasoning_effort"] = effort
        if provider == "azure":
            api_version = extra.pop("azure_api_version", None)
            if api_version:
                kwargs["azure_api_version"] = api_version
    elif provider == "anthropic":
        effort = extra.pop("effort", None)
        if effort:
            kwargs["effort"] = effort

    # 显式 Key 优先；否则各客户端会回落到提供方标准环境变量。
    if config.api_key:
        kwargs["api_key"] = config.api_key

    # 其余参数（max_tokens / temperature / extra_body / http_client ...）原样透传
    kwargs.update(extra)
    return kwargs


def build_llm(
    *,
    tier: str = "quick",
    config: LLMConfig | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: float | None = None,
    **kwargs: Any,
) -> Any:
    """构建一个 LangChain chat model（已配置好端点/Key/超时/重试）。

    参数：
        tier: ``"quick"``（默认）或 ``"deep"``，决定超时与（若配置了）模型。
        config: 基础配置，默认用进程级 ``get_default_config()``。
        provider / model / base_url / api_key / timeout: 单次覆盖。
        **kwargs: 其余透传（如 ``max_tokens``、``temperature``、``extra_body``）。

    返回：
        LangChain ``BaseChatModel`` 实例，可直接 ``.invoke()`` 或 ``.bind_tools()``。

    异常：
        ValueError: 配置非法（未知提供方、custom 缺端点、超时为负等）。
    """
    base = config or get_default_config()
    merged = base.merge(
        provider=provider,
        model=model,
        backend_url=base_url,
        api_key=api_key,
    )
    if timeout is not None:
        merged = merged.merge(timeout=timeout, deep_timeout=timeout)
    merged = merged.for_tier(tier)
    merged.validate()

    provider_kwargs = _provider_kwargs(merged, kwargs)
    client = create_llm_client(
        provider=merged.provider,
        model=merged.model,
        base_url=merged.resolved_base_url(),
        **provider_kwargs,
    )
    return client.get_llm()


def build_llm_pair(
    *,
    config: LLMConfig | None = None,
    provider: str | None = None,
    model: str | None = None,
    deep_model: str | None = None,
    **kwargs: Any,
) -> tuple[Any, Any]:
    """同时构建 (quick, deep) 两档模型。

    quick 用于工具调用/常规问答；deep 用于报告生成/关键裁决。
    未指定 ``deep_model`` 时两档是同一个模型，只是超时不同。
    """
    base = config or get_default_config()
    merged = base.merge(provider=provider, model=model, deep_model=deep_model)
    quick = build_llm(tier="quick", config=merged)
    deep = build_llm(tier="deep", config=merged)
    return quick, deep


__all__ = ["build_llm", "build_llm_pair"]
