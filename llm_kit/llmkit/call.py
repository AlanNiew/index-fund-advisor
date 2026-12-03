# llmkit/call.py
"""带重试的安全调用 + 一行式快捷入口。

为什么必须包一层：直接 ``llm.invoke()`` 在间歇性网络错误/限流下会让整个脚本失败；
而只靠 SDK 自带重试又不可观测（且与上层重试相乘）。这里的约定是：

- **重试只有这一层**：指数退避（1s / 2s / 4s …），次数由 ``LLMConfig.max_retries``
  决定（默认 2，即最多 3 次尝试）；SDK 层重试默认关闭。
- **失败可诊断**：每次重试记 warning，最终抛 ``LLMCallError`` 并保留原始异常。
- **可选 callbacks**：传入 ``LLMTimingCallback`` 就能拿到每次调用的耗时/token。
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from .config import get_default_config

logger = logging.getLogger(__name__)


class LLMCallError(RuntimeError):
    """LLM 调用在重试耗尽后仍然失败。"""


# ══════════════════════════════════════════════════════════════════════
#  底层：带重试的调用
# ══════════════════════════════════════════════════════════════════════


def _resolve_retries(retries: int | None) -> int:
    """重试次数：显式参数优先，否则读进程级配置 ``max_retries``。"""
    if retries is not None:
        return max(0, int(retries))
    return max(0, int(get_default_config().max_retries))


def _call_config(callbacks: list | None) -> dict[str, Any] | None:
    return {"callbacks": callbacks} if callbacks else None


def _warn_if_empty_content(response: Any) -> None:
    """content 为空且没有 tool_calls 时告警。

    典型成因（OpenCode/DeepSeek 等思考模式）：``max_tokens`` 上限把推理 token 先吃光，
    留给正文的额度为 0 —— 于是拿到一个「成功但空」的响应。没有这条告警时，
    调用方只会看到莫名其妙的空字符串。有 tool_calls 时 content 本来就常为空，不告警。
    """
    try:
        content = getattr(response, "content", "")
        tool_calls = getattr(response, "tool_calls", None)
    except Exception:  # pragma: no cover - 防御性
        return
    if (not content) and not tool_calls:
        logger.warning(
            "LLM 返回空 content（且没有 tool_calls）。常见原因：max_tokens 太小，"
            "被思考模式的推理 token 吃光；可调大 max_tokens 或去掉该参数。"
        )


def invoke_llm_safely(
    llm: Any,
    prompt: Any,
    *,
    retries: int | None = None,
    base_delay: float = 1.0,
    callbacks: list | None = None,
) -> Any:
    """带指数退避重试地调用一个 chat model。

    参数：
        llm: LangChain chat model（``build_llm()`` 的返回值）。
        prompt: 字符串，或 ``[("system", ...), ("human", ...)]`` 形式的消息列表。
        retries: 重试次数（总尝试次数 = retries + 1）；None 读配置。
        base_delay: 首次重试前等待秒数，之后翻倍。
        callbacks: 可选 LangChain callback（如 ``LLMTimingCallback()``）。

    返回：
        ``AIMessage``（``.content`` 是字符串）。

    异常：
        LLMCallError: 重试耗尽。
    """
    attempts = _resolve_retries(retries)
    config = _call_config(callbacks)
    last_exc: BaseException | None = None

    for attempt in range(attempts + 1):
        try:
            result = llm.invoke(prompt) if config is None else llm.invoke(prompt, config=config)
            _warn_if_empty_content(result)
            return result
        except Exception as exc:  # noqa: BLE001 - 需要把任意供应商异常统一重试
            last_exc = exc
            if attempt < attempts:
                delay = base_delay * (2**attempt)
                logger.warning(
                    "LLM 调用失败（第 %d/%d 次重试，%s），%.1f 秒后重试: %s",
                    attempt + 1,
                    attempts,
                    type(exc).__name__,
                    delay,
                    exc,
                )
                time.sleep(delay)
            else:
                logger.error("LLM 调用在 %d 次重试后仍然失败: %s", attempts, exc)

    raise LLMCallError(f"LLM 调用失败，已重试 {attempts} 次: {last_exc}") from last_exc


def invoke_chain_safely(
    chain: Any,
    input_data: Any,
    *,
    retries: int | None = None,
    base_delay: float = 1.0,
    callbacks: list | None = None,
) -> Any:
    """同 ``invoke_llm_safely``，但调用对象是 LangChain 链（如 ``prompt | llm.bind_tools(...)``）。"""
    attempts = _resolve_retries(retries)
    config = _call_config(callbacks)
    last_exc: BaseException | None = None

    for attempt in range(attempts + 1):
        try:
            if config is None:
                return chain.invoke(input_data)
            return chain.invoke(input_data, config=config)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < attempts:
                delay = base_delay * (2**attempt)
                logger.warning(
                    "Chain 调用失败（第 %d/%d 次重试，%s），%.1f 秒后重试: %s",
                    attempt + 1,
                    attempts,
                    type(exc).__name__,
                    delay,
                    exc,
                )
                time.sleep(delay)
            else:
                logger.error("Chain 调用在 %d 次重试后仍然失败: %s", attempts, exc)

    raise LLMCallError(f"Chain 调用失败，已重试 {attempts} 次: {last_exc}") from last_exc


# ══════════════════════════════════════════════════════════════════════
#  上层：一行拿到文本 / JSON
# ══════════════════════════════════════════════════════════════════════

# 进程内缓存的默认模型：同配置复用同一个 chat model 实例（建对象不联网，但没必要反复建）
_llm_cache: dict[tuple, Any] = {}


def get_default_llm(tier: str = "quick", *, config: Any = None, **kwargs: Any) -> Any:
    """取（并缓存）一个默认模型；参数相同时复用。"""
    from .builder import build_llm
    from .config import get_default_config as _get

    base = config or _get()
    key = (tier, base, repr(sorted(kwargs.items())))
    cached = _llm_cache.get(key)
    if cached is None:
        cached = build_llm(tier=tier, config=base, **kwargs)
        _llm_cache[key] = cached
    return cached


def clear_llm_cache() -> None:
    """清空默认模型缓存（改了环境变量/配置后调用）。"""
    _llm_cache.clear()


def ask(
    prompt: str,
    *,
    system: str | None = None,
    tier: str = "quick",
    config: Any = None,
    retries: int | None = None,
    callbacks: list | None = None,
    return_message: bool = False,
    **llm_kwargs: Any,
) -> Any:
    """一行调用：构建默认模型 → 发一条消息 → 返回文本。

    参数：
        prompt: 用户消息。
        system: 可选系统提示词。
        tier: ``"quick"``（默认）或 ``"deep"``。
        config: 覆盖默认配置。
        retries: 重试次数（None 读配置）。
        callbacks: 例如 ``[LLMTimingCallback()]``。
        return_message: True 时返回完整 ``AIMessage``（可拿 ``.tool_calls``、``.usage_metadata``）。
        **llm_kwargs: 透传给 ``build_llm``（如 ``max_tokens=800``）。

    返回：
        默认返回 ``str``（``AIMessage.content``）；``return_message=True`` 时返回 ``AIMessage``。
    """
    llm = get_default_llm(tier, config=config, **llm_kwargs)
    message: Any = prompt
    if system:
        message = [("system", system), ("human", prompt)]
    response = invoke_llm_safely(llm, message, retries=retries, callbacks=callbacks)
    return response if return_message else response.content


def extract_json(text: str) -> Any:
    """从模型输出里抠出 JSON（容忍 ```json 围栏与前后废话）。

    参数：
        text: 模型原始输出。

    返回：
        解析后的 Python 对象（dict / list / ...）。

    异常：
        ValueError: 找不到可解析的 JSON。
    """
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("模型输出为空，无法解析 JSON")

    fence = re.search(r"```(?:json|JSON)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 退一步：找第一个配对完整的 {...} / [...]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        if start == -1:
            continue
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(cleaned)):
            char = cleaned[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == open_ch:
                depth += 1
            elif char == close_ch:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(cleaned[start : index + 1])
                    except json.JSONDecodeError:
                        break

    raise ValueError(f"无法从模型输出中解析出 JSON：{text[:200]!r}")


def ask_json(
    prompt: str,
    *,
    system: str | None = None,
    tier: str = "quick",
    config: Any = None,
    retries: int | None = None,
    callbacks: list | None = None,
    **llm_kwargs: Any,
) -> Any:
    """让模型输出 JSON 并解析。

    提示词里请明确要求「只输出 JSON」；本函数只负责容错解析。
    例::

        data = ask_json("把这句话里的日期和金额抽成 JSON：2026-11-14 买入 500 元")
        # {"date": "2026-11-14", "amount": 500}
    """
    text = ask(
        prompt,
        system=system,
        tier=tier,
        config=config,
        retries=retries,
        callbacks=callbacks,
        **llm_kwargs,
    )
    return extract_json(str(text))


__all__ = [
    "LLMCallError",
    "ask",
    "ask_json",
    "clear_llm_cache",
    "extract_json",
    "get_default_llm",
    "invoke_chain_safely",
    "invoke_llm_safely",
]
