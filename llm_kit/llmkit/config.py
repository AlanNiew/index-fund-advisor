# llmkit/config.py
"""LLM 运行时配置 —— 环境变量优先，显式参数最高。

设计原则：
- **默认值即可用**：默认提供方是 OpenCode Go（订阅制、OpenAI 兼容），
  只需 `.env` 里一个 ``OPENCODE_API_KEY``。
- **不静默降级**：配置非法（未知提供方、custom 缺 backend_url、超时 <= 0）
  直接抛 ``ValueError``，而不是带着坏配置去请求。
- **两层重试要能分开控制**：``max_retries``（本包的重试层）与
  ``sdk_max_retries``（OpenAI SDK 自带重试）默认是 2 和 0。两者是相乘关系，
  同时开 2 就是最坏 9 次尝试 —— 这是「一次调用卡 18 分钟」的经典成因。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

from .providers import PROVIDER_CONFIG, canonical_base_urls, default_base_url

# ── 默认值 ────────────────────────────────────────────────────────────
DEFAULT_PROVIDER = "opencode"
DEFAULT_MODEL = "deepseek-v4.1-flash"
#: quick 档超时（工具循环/常规问答），秒
DEFAULT_TIMEOUT = 120.0
#: deep 档超时（报告生成/关键裁决），秒 —— 给长输出留余量
DEFAULT_DEEP_TIMEOUT = 180.0
#: 本包重试层的重试次数（总尝试次数 = 重试次数 + 1）
DEFAULT_MAX_RETRIES = 2
#: OpenAI SDK 自带重试次数。默认 0：重试只留本包一层，最坏 3 次、可观测。
DEFAULT_SDK_MAX_RETRIES = 0


def _env(name: str, default: str | None = None) -> str | None:
    """读取环境变量；空白字符串视为未设置。"""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 需要整数，收到 {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 需要数字，收到 {raw!r}") from exc


@dataclass(frozen=True)
class LLMConfig:
    """一次 LLM 调用的完整配置。

    所有字段都可以显式传参（优先级最高），未传时由 ``from_env()`` 从环境变量取值，
    再回落到上面的模块级默认常量。
    """

    provider: str = DEFAULT_PROVIDER
    model: str = DEFAULT_MODEL
    #: deep 档模型；None 表示与 model 相同（小工具通常不需要分档）
    deep_model: str | None = None
    #: 显式端点；None 时用提供方内置端点。custom 必须提供。
    backend_url: str | None = None
    #: 显式 API Key；None 时按提供方的标准环境变量取值
    api_key: str | None = None
    #: quick 档超时（秒）
    timeout: float = DEFAULT_TIMEOUT
    #: deep 档超时（秒）
    deep_timeout: float = DEFAULT_DEEP_TIMEOUT
    #: 本包重试次数
    max_retries: int = DEFAULT_MAX_RETRIES
    #: OpenAI SDK 重试次数（默认 0，见模块注释）
    sdk_max_retries: int = DEFAULT_SDK_MAX_RETRIES

    def __post_init__(self) -> None:
        # frozen dataclass 用 object.__setattr__ 做归一化（去空格、小写、端点回填）
        object.__setattr__(self, "provider", str(self.provider).strip().lower())
        if self.deep_model is not None:
            object.__setattr__(self, "deep_model", str(self.deep_model).strip() or None)
        if self.backend_url is not None:
            object.__setattr__(self, "backend_url", str(self.backend_url).strip() or None)
        object.__setattr__(self, "backend_url", self._normalized_base_url())

    # ── 构造与派生 ────────────────────────────────────────────────

    @classmethod
    def from_env(cls) -> LLMConfig:
        """从环境变量构建（缺失项用默认值）。

        变量表：
            LLMKIT_PROVIDER / LLMKIT_MODEL / LLMKIT_DEEP_MODEL / LLMKIT_BACKEND_URL /
            LLMKIT_API_KEY / LLMKIT_TIMEOUT / LLMKIT_DEEP_TIMEOUT /
            LLMKIT_MAX_RETRIES / LLMKIT_SDK_MAX_RETRIES
        """
        return cls(
            provider=_env("LLMKIT_PROVIDER", DEFAULT_PROVIDER) or DEFAULT_PROVIDER,
            model=_env("LLMKIT_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL,
            deep_model=_env("LLMKIT_DEEP_MODEL"),
            backend_url=_env("LLMKIT_BACKEND_URL"),
            api_key=_env("LLMKIT_API_KEY"),
            timeout=_env_float("LLMKIT_TIMEOUT", DEFAULT_TIMEOUT),
            deep_timeout=_env_float("LLMKIT_DEEP_TIMEOUT", DEFAULT_DEEP_TIMEOUT),
            max_retries=_env_int("LLMKIT_MAX_RETRIES", DEFAULT_MAX_RETRIES),
            sdk_max_retries=_env_int("LLMKIT_SDK_MAX_RETRIES", DEFAULT_SDK_MAX_RETRIES),
        )

    def merge(self, **overrides: Any) -> LLMConfig:
        """返回覆盖若干字段后的新配置（None 值表示不覆盖）。"""
        clean = {key: value for key, value in overrides.items() if value is not None}
        return replace(self, **clean) if clean else self

    def for_tier(self, tier: str) -> LLMConfig:
        """返回指定档位的配置：``quick`` 或 ``deep``。

        deep 档使用 ``deep_model``（未设置则复用 model）与 ``deep_timeout``。
        """
        tier = (tier or "quick").strip().lower()
        if tier == "quick":
            return self
        if tier != "deep":
            raise ValueError(f"未知档位: {tier!r}（可选: quick / deep）")
        return replace(
            self,
            model=self.deep_model or self.model,
            timeout=self.deep_timeout,
        )

    # ── 校验 ──────────────────────────────────────────────────────

    def validate(self) -> None:
        """配置不合法时抛 ValueError（宁可启动失败，也不要带坏配置去请求）。"""
        errors: list[str] = []
        if self.provider not in PROVIDER_CONFIG:
            errors.append(f"未知提供方 {self.provider!r}（可选: {', '.join(sorted(PROVIDER_CONFIG))}）")
        elif self.provider == "custom" and not self.backend_url:
            errors.append(
                "provider='custom' 必须提供 backend_url（任意 OpenAI 兼容端点，形如 https://your-gateway/v1）"
            )
        if self.timeout <= 0:
            errors.append(f"timeout 必须 > 0，当前 {self.timeout}")
        if self.deep_timeout <= 0:
            errors.append(f"deep_timeout 必须 > 0，当前 {self.deep_timeout}")
        if self.max_retries < 0:
            errors.append(f"max_retries 必须 >= 0，当前 {self.max_retries}")
        if self.sdk_max_retries < 0:
            errors.append(f"sdk_max_retries 必须 >= 0，当前 {self.sdk_max_retries}")
        if errors:
            raise ValueError("LLM 配置校验失败:\n" + "\n".join(f"  - {error}" for error in errors))

    # ── 内部 ──────────────────────────────────────────────────────

    def resolved_base_url(self) -> str | None:
        """实际使用的端点：显式配置优先，其次提供方内置端点。"""
        return self.backend_url or default_base_url(self.provider)

    def resolved_api_key(self) -> str | None:
        """实际使用的 API Key：显式配置 > LLMKIT_API_KEY > 提供方标准环境变量。"""
        if self.api_key:
            return self.api_key
        spec = PROVIDER_CONFIG.get(self.provider)
        if spec is None or not spec.api_key_env:
            return None
        return _env(spec.api_key_env)

    def _normalized_base_url(self) -> str | None:
        """丢弃「指向别家内置端点」的陈旧 backend_url。

        典型历史故障：改了 provider 却没清 backend_url，于是请求被发到上一个
        提供方的地址，报错看起来像鉴权失败。用户自定义地址（自建网关）原样保留。
        """
        stored = self.backend_url
        if not stored:
            return None
        others = canonical_base_urls() - {default_base_url(self.provider) or ""}
        return None if stored in others else stored


# ── 进程级默认配置（可被 configure() 覆盖）─────────────────────────────
_default_config: LLMConfig | None = None


def get_default_config() -> LLMConfig:
    """取当前进程的默认配置；首次调用时自动加载 .env 并从环境变量构建。"""
    global _default_config
    if _default_config is None:
        # 首次构建前补一次 .env 加载：库里自动做掉，调用方不必记得先 load_env()。
        try:
            from .env_loader import load_env_files

            load_env_files()
        except Exception:  # pragma: no cover - .env 只是便利，不应阻断配置构建
            pass
        _default_config = LLMConfig.from_env()
    return _default_config


def configure(config: LLMConfig | None = None, **overrides: Any) -> LLMConfig:
    """覆盖进程级默认配置，返回生效后的配置。

    常用法：在脚本启动时一次性设定 provider/模型，之后 ``ask()`` 等都沿用。
    ``configure(provider="deepseek")`` 与 ``configure(LLMConfig.from_env())`` 都行。
    """
    global _default_config
    base = config if config is not None else get_default_config()
    _default_config = base.merge(**overrides)
    return _default_config


def reset_config() -> None:
    """清空进程级默认配置（主要给测试用）。"""
    global _default_config
    _default_config = None
