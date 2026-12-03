"""LLM 调用探针测试 —— 按节点归集耗时/token/错误。

这层数据是「日报为什么慢」的唯一判据（trace 里此前只有一个总时长），
所以归集口径必须钉住：节点名来自 LangGraph 注入的 metadata，
调用次数必须真实反映重试（每次重试都是独立的一次 chat model 往返）。
"""

from __future__ import annotations

import time
from types import SimpleNamespace

from ifa.observability.llm_metrics import LLMTimingCallback


def _response_with_usage(prompt_tokens: int, completion_tokens: int):
    """构造一个带 OpenAI 风格 token_usage 的假响应。"""
    return SimpleNamespace(
        llm_output={"token_usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}},
        generations=[],
    )


def _start(cb: LLMTimingCallback, run_id, node="Fund Analyst", message_count=3):
    cb.on_chat_model_start(
        {"kwargs": {"model": "deepseek-v4.1-flash"}},
        [[object()] * message_count],
        run_id=run_id,
        metadata={"langgraph_node": node},
    )


def test_records_duration_node_and_tokens():
    cb = LLMTimingCallback()
    _start(cb, "run-1", node="Bull Researcher")
    time.sleep(0.02)
    cb.on_llm_end(_response_with_usage(1200, 300), run_id="run-1")

    assert len(cb.calls) == 1
    call = cb.calls[0]
    assert call["node"] == "Bull Researcher"
    assert call["status"] == "ok"
    assert call["duration_ms"] >= 20
    assert call["prompt_tokens"] == 1200
    assert call["completion_tokens"] == 300
    assert call["message_count"] == 3


def test_error_is_recorded_with_reason():
    """失败调用必须留下耗时与原因——超时/连接错误正是时间黑洞本身。"""
    cb = LLMTimingCallback()
    _start(cb, "run-2", node="Report Generator")
    cb.on_llm_error(RuntimeError("timeout"), run_id="run-2")

    assert cb.calls[0]["status"] == "error"
    assert "timeout" in cb.calls[0]["error"]


def test_summary_groups_by_node_and_sorts_by_total():
    cb = LLMTimingCallback()
    for index in range(3):
        _start(cb, f"fast-{index}", node="Fund Analyst", message_count=5)
        cb.on_llm_end(_response_with_usage(100, 10), run_id=f"fast-{index}")

    _start(cb, "slow-0", node="Report Generator")
    time.sleep(0.03)
    cb.on_llm_end(_response_with_usage(200, 400), run_id="slow-0")

    summary = cb.summary()
    assert summary["call_count"] == 4
    # 总耗时最高的节点排在最前：这就是「时间去哪了」的排序
    assert next(iter(summary["by_node"])) == "Report Generator"
    assert summary["by_node"]["Fund Analyst"]["count"] == 3
    assert summary["by_node"]["Fund Analyst"]["completion_tokens"] == 30
    assert summary["slowest_calls"][0]["node"] == "Report Generator"


def test_retry_shows_up_as_extra_calls_on_same_node():
    """同一节点的调用次数 > 节点实际执行次数时，多出来的就是重试。"""
    cb = LLMTimingCallback()
    _start(cb, "a", node="Research Manager")
    cb.on_llm_error(RuntimeError("connection reset"), run_id="a")
    _start(cb, "b", node="Research Manager")
    cb.on_llm_end(_response_with_usage(10, 10), run_id="b")

    summary = cb.summary()
    assert summary["by_node"]["Research Manager"]["count"] == 2
    assert summary["by_node"]["Research Manager"]["errors"] == 1
    assert summary["error_count"] == 1


def test_log_summary_handles_no_calls():
    """没捕获到调用时只打一条说明，不能抛异常。"""
    cb = LLMTimingCallback()
    assert cb.log_summary()["call_count"] == 0


def test_unknown_node_metadata_does_not_crash():
    cb = LLMTimingCallback()
    cb.on_chat_model_start({"kwargs": {"model": "m"}}, [[object()]], run_id="x")
    cb.on_llm_end(_response_with_usage(1, 1), run_id="x")
    assert cb.calls[0]["node"] == "unknown"
