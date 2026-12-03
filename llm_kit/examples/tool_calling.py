"""工具调用示例：定义一个本地函数并交给模型决定何时调用。

运行：
    python llmkit/examples/tool_calling.py

要点：
- ``llm.bind_tools([...])`` 让模型可以返回 ``tool_calls``；
- 用 ``invoke_chain_safely`` 包住调用（重试 + 可观测）；
- 工具执行后把结果作为 ``ToolMessage`` 回填，再调用一次让模型总结。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool

from llmkit import LLMTimingCallback, build_llm, invoke_chain_safely


@tool
def get_fund_fee(fund_code: str) -> str:
    """查询基金费率（示例用，返回硬编码数据）。"""
    table = {
        "110020": "管理费 0.15%/年，托管费 0.05%/年，申购费 0.12%，赎回费 <7天 1.5%",
        "012761": "管理费 0.50%/年，托管费 0.10%/年，赎回费 <7天 1.5%",
    }
    return table.get(fund_code, "未找到该基金")


def main() -> None:
    llm = build_llm()
    llm_with_tools = llm.bind_tools([get_fund_fee])
    cb = LLMTimingCallback()

    messages = [HumanMessage("帮我查一下 110020 和 012761 的费率，并对费率高低做个结论。")]

    # 第一轮：模型决定调用哪些工具
    first = invoke_chain_safely(llm_with_tools, messages, callbacks=[cb])
    print("模型请求的工具调用：", [(call["name"], call["args"]) for call in first.tool_calls])
    if not first.tool_calls:
        print("模型没有调用工具，直接回答：", first.content)
        return
    messages.append(first)

    # 执行工具（真实项目里可用 LangGraph 的 ToolNode 自动完成）
    for call in first.tool_calls:
        result = get_fund_fee.invoke(call["args"])
        messages.append(ToolMessage(content=str(result), tool_call_id=call["id"]))

    # 第二轮：模型基于工具结果给出结论
    final = invoke_chain_safely(llm_with_tools, messages, callbacks=[cb])
    print("\n最终回答：\n", final.content)
    print("\n耗时汇总：", cb.summary()["by_node"])


if __name__ == "__main__":
    main()
