# llmkit/metrics.py
"""LLM 调用耗时探针 —— 回答「这次调用/这条流水线到底慢在哪」。

用法::

    from llmkit import LLMTimingCallback, ask

    cb = LLMTimingCallback()
    ask("写一段 200 字的摘要", callbacks=[cb])
    print(cb.summary())        # 调用次数、耗时、token、最慢的几次

在 LangGraph 里同样可用（它会把 ``langgraph_node`` 放进 run metadata，
所以 ``summary()["by_node"]`` 能直接按节点归集）::

    graph.invoke(state, config={"callbacks": [cb]})
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)

#: run metadata 里 LangGraph 注入的节点名字段
_NODE_METADATA_KEY = "langgraph_node"
_UNKNOWN_NODE = "unknown"


class LLMTimingCallback(BaseCallbackHandler):
    """按次记录 chat model 调用的耗时、token 与错误。

    线程安全：LangChain 为每次调用传入独立 ``run_id``，不同线程不会复用 key，
    ``dict`` 的单次赋值在 GIL 下是原子的，因此多线程并发调用也能正确归集。
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._starts: dict[Any, dict[str, Any]] = {}

    # ── LangChain 回调 ────────────────────────────────────────────

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: Any,
        parent_run_id: Any | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """记录调用开始：节点名、模型名、消息条数、起始时间。"""
        self._starts[run_id] = {
            "node": _extract_node(metadata, tags),
            "model": _extract_model(serialized, kwargs),
            "start": time.monotonic(),
            # 消息条数持续增长 = 上下文越滚越大，是「每轮越来越慢」的直接证据
            "message_count": len(messages[0]) if messages and messages[0] else 0,
        }

    def on_llm_end(self, response: Any, *, run_id: Any, parent_run_id: Any | None = None, **kwargs: Any) -> None:
        """记录调用结束：耗时 + token 用量。"""
        start = self._starts.pop(run_id, None)
        if start is None:
            return
        prompt_tokens, completion_tokens = _extract_tokens(response)
        self.calls.append(
            {
                "node": start["node"],
                "model": start["model"],
                "duration_ms": round((time.monotonic() - start["start"]) * 1000, 1),
                "status": "ok",
                "message_count": start["message_count"],
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "error": None,
            }
        )

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: Any,
        parent_run_id: Any | None = None,
        **kwargs: Any,
    ) -> None:
        """记录失败调用 —— 超时/限流的耗时往往就是时间黑洞本身。"""
        start = self._starts.pop(run_id, None)
        if start is None:
            return
        self.calls.append(
            {
                "node": start["node"],
                "model": start["model"],
                "duration_ms": round((time.monotonic() - start["start"]) * 1000, 1),
                "status": "error",
                "message_count": start["message_count"],
                "prompt_tokens": None,
                "completion_tokens": None,
                "error": f"{type(error).__name__}: {error!s:.200s}",
            }
        )

    # ── 汇总 ─────────────────────────────────────────────────────

    def summary(self) -> dict[str, Any]:
        """按节点汇总调用次数/耗时/token，并挑出最慢的几次调用。"""
        by_node: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "count": 0,
                "errors": 0,
                "total_ms": 0.0,
                "max_ms": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            }
        )
        for call in self.calls:
            bucket = by_node[call["node"]]
            bucket["count"] += 1
            bucket["total_ms"] += call["duration_ms"]
            bucket["max_ms"] = max(bucket["max_ms"], call["duration_ms"])
            if call["status"] == "error":
                bucket["errors"] += 1
            if isinstance(call["prompt_tokens"], int):
                bucket["prompt_tokens"] += call["prompt_tokens"]
            if isinstance(call["completion_tokens"], int):
                bucket["completion_tokens"] += call["completion_tokens"]

        for bucket in by_node.values():
            bucket["total_ms"] = round(bucket["total_ms"], 1)
            bucket["avg_ms"] = round(bucket["total_ms"] / bucket["count"], 1) if bucket["count"] else 0.0
            bucket["max_ms"] = round(bucket["max_ms"], 1)

        slowest = sorted(self.calls, key=lambda call: call["duration_ms"], reverse=True)[:5]
        return {
            "call_count": len(self.calls),
            "error_count": sum(1 for call in self.calls if call["status"] == "error"),
            # 按总耗时排序：第一个就是「时间都去哪了」
            "by_node": dict(sorted(by_node.items(), key=lambda item: item[1]["total_ms"], reverse=True)),
            "slowest_calls": [
                {
                    "node": call["node"],
                    "duration_ms": call["duration_ms"],
                    "status": call["status"],
                    "message_count": call["message_count"],
                    "error": call["error"],
                }
                for call in slowest
            ],
        }

    def log_summary(self, prefix: str = "LLM 耗时") -> dict[str, Any]:
        """打一条人类可读的 INFO 汇总日志，返回汇总字典。"""
        summary = self.summary()
        if not summary["call_count"]:
            logger.info("%s: 本次没有捕获到 LLM 调用", prefix)
            return summary

        parts = [
            f"{node} {bucket['count']} 次/{bucket['total_ms'] / 1000:.1f}s"
            for node, bucket in summary["by_node"].items()
        ]
        logger.info(
            "%s: %s | 共 %d 次调用，失败 %d 次",
            prefix,
            " | ".join(parts),
            summary["call_count"],
            summary["error_count"],
        )
        for call in summary["slowest_calls"][:3]:
            logger.info(
                "  最慢调用: %s %.1fs（消息 %d 条%s）",
                call["node"],
                call["duration_ms"] / 1000,
                call["message_count"] or 0,
                f"，{call['error']}" if call["error"] else "",
            )
        return summary


def _extract_node(metadata: dict[str, Any] | None, tags: list[str] | None) -> str:
    """从 run metadata / tags 中取节点名，取不到归到 unknown。"""
    if metadata:
        node = metadata.get(_NODE_METADATA_KEY)
        if isinstance(node, str) and node:
            return node
    for tag in tags or []:
        if isinstance(tag, str) and tag:
            return tag
    return _UNKNOWN_NODE


def _extract_model(serialized: dict[str, Any], kwargs: dict[str, Any]) -> str:
    """从序列化信息或调用参数里取模型名（只用于展示）。"""
    if isinstance(serialized, dict):
        model = serialized.get("kwargs", {}).get("model") or serialized.get("name")
        if isinstance(model, str) and model:
            return model
    invocation = kwargs.get("invocation_params")
    if isinstance(invocation, dict):
        model = invocation.get("model") or invocation.get("model_name")
        if isinstance(model, str) and model:
            return model
    return ""


def _extract_tokens(response: Any) -> tuple[int | None, int | None]:
    """尽量从响应里取 prompt/completion token 数，取不到返回 (None, None)。"""
    llm_output = getattr(response, "llm_output", None)
    if isinstance(llm_output, dict):
        usage = llm_output.get("token_usage") or llm_output.get("usage")
        if isinstance(usage, dict):
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")
            if isinstance(prompt, int) or isinstance(completion, int):
                return (
                    prompt if isinstance(prompt, int) else None,
                    completion if isinstance(completion, int) else None,
                )

    generations = getattr(response, "generations", None)
    try:
        message = generations[0][0].message  # type: ignore[index]
    except Exception:
        return None, None
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict):
        prompt = usage.get("input_tokens")
        completion = usage.get("output_tokens")
        return (
            prompt if isinstance(prompt, int) else None,
            completion if isinstance(completion, int) else None,
        )
    return None, None


__all__ = ["LLMTimingCallback"]
