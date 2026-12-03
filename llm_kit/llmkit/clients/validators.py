# llmkit/clients/validators.py
"""模型名校验（仅用于「是不是打错字了」的提示，不阻断调用）。"""

from __future__ import annotations

#: 内置已知模型清单。**不是白名单**：不在里面的模型照常可用，只会打一条告警。
#: 想避免告警可以显式传 ``warn_if_unknown_model=False``（或忽略该 RuntimeWarning）。
KNOWN_MODELS: dict[str, frozenset[str]] = {
    "openai": frozenset({"gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-4.1", "o3", "o4-mini"}),
    "anthropic": frozenset(
        {"claude-opus-4-6", "claude-opus-4-5", "claude-sonnet-4-6", "claude-sonnet-4-5", "claude-haiku-4-5"}
    ),
    "google": frozenset(
        {
            "gemini-3.1-pro-preview",
            "gemini-3-flash-preview",
            "gemini-3.1-flash-lite-preview",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
        }
    ),
    "xai": frozenset(
        {"grok-4-0709", "grok-4-1-fast-reasoning", "grok-4-fast-reasoning", "grok-4-1-fast-non-reasoning"}
    ),
    "deepseek": frozenset({"deepseek-chat", "deepseek-reasoner"}),
    "zhipu": frozenset({"glm-5.2", "glm-5.1", "glm-5-turbo"}),
    "opencode": frozenset({"deepseek-v4.1-flash", "deepseek-v4-flash"}),
}

#: 模型清单由用户/服务端决定，本地无从校验的提供方一律放行。
_UNVALIDATED_PROVIDERS = frozenset({"ollama", "openrouter", "azure", "custom", "qwen"})


def validate_model(provider: str, model: str) -> bool:
    """检查模型名是否适用于指定提供方。"""
    provider_lower = provider.lower()
    if provider_lower in _UNVALIDATED_PROVIDERS:
        return True
    known = KNOWN_MODELS.get(provider_lower)
    if known is None:
        return True
    return model in known
