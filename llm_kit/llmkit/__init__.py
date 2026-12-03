# llmkit/__init__.py
"""llmkit —— 可直接复用的大模型调用层。

一行上手::

    from llmkit import ask
    print(ask("用一句话解释夏普比率"))

需要更多控制时::

    from llmkit import build_llm, build_llm_pair, invoke_llm_safely, LLMTimingCallback

    llm = build_llm(provider="opencode", model="deepseek-v4.1-flash")
    cb = LLMTimingCallback()
    msg = invoke_llm_safely(llm, "写一段 200 字摘要", callbacks=[cb])
    print(msg.content, cb.summary())

覆盖的能力：
- 12 个提供方（OpenAI 兼容 / Azure / Anthropic / Google / 本地 Ollama / 自定义端点）
- **OpenCode Go 网关的坑位已处理**（reasoning_content 往返、会话头、重试分层）
- 两档延迟预算（quick/deep）与单层指数退避重试
- 按节点/按次的可观测性（耗时、token、错误）
"""

from __future__ import annotations

from .builder import build_llm, build_llm_pair
from .call import (
    LLMCallError,
    ask,
    ask_json,
    clear_llm_cache,
    extract_json,
    get_default_llm,
    invoke_chain_safely,
    invoke_llm_safely,
)
from .clients import BaseLLMClient, create_llm_client
from .config import (
    DEFAULT_DEEP_TIMEOUT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER,
    DEFAULT_SDK_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    LLMConfig,
    configure,
    get_default_config,
    reset_config,
)
from .env_loader import load_env_files
from .metrics import LLMTimingCallback
from .providers import (
    OPENAI_COMPATIBLE_PROVIDERS,
    PROVIDER_CONFIG,
    api_key_env,
    provider_label,
)

__version__ = "0.1.0"


def load_env() -> list:
    """加载 `.env`（当前目录向上 + 用户级），返回实际加载的文件列表。

    ``build_llm()`` / ``ask()`` 首次调用时也会自动执行一次，一般不用手动调。
    """
    return load_env_files()


__all__ = [
    "DEFAULT_DEEP_TIMEOUT",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MODEL",
    "DEFAULT_PROVIDER",
    "DEFAULT_SDK_MAX_RETRIES",
    "DEFAULT_TIMEOUT",
    "OPENAI_COMPATIBLE_PROVIDERS",
    "PROVIDER_CONFIG",
    "BaseLLMClient",
    "LLMCallError",
    "LLMConfig",
    "LLMTimingCallback",
    "__version__",
    "api_key_env",
    "ask",
    "ask_json",
    "build_llm",
    "build_llm_pair",
    "clear_llm_cache",
    "configure",
    "create_llm_client",
    "extract_json",
    "get_default_config",
    "get_default_llm",
    "invoke_chain_safely",
    "invoke_llm_safely",
    "load_env",
    "provider_label",
    "reset_config",
]
