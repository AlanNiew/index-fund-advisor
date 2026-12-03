"""最小可用示例：一行调用 + 显式构建模型。

运行：
    python llmkit/examples/quickstart.py
需要 .env 里有 OPENCODE_API_KEY（默认提供方），或设 LLMKIT_PROVIDER 换一家。
"""

import sys
from pathlib import Path

# 让「未安装本包、直接跑脚本」也能 import（安装后这行可以删掉）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmkit import LLMTimingCallback, ask, build_llm, build_llm_pair, invoke_llm_safely


def main() -> None:
    # ── 1. 最省事：一行拿到文本 ──
    print("[1] ask()")
    print(ask("用一句话解释什么是跟踪误差。"))

    # ── 2. 带 system prompt ──
    print("\n[2] ask(system=...)")
    print(
        ask(
            "把这句话改写成更专业的中文：这基金跌得有点狠。",
            system="你是资深的基金研究员，用词克制、不用感叹号。",
        )
    )

    # ── 3. 自己建模型，完全控制 ──
    print("\n[3] build_llm() + invoke_llm_safely()")
    llm = build_llm()  # 可传 provider= / model= / tier= 覆盖
    cb = LLMTimingCallback()
    message = invoke_llm_safely(
        llm,
        [("system", "你是一个简洁的分析助手。"), ("human", "列出 ETF 相比场外联接基金的 2 个优势。")],
        callbacks=[cb],
    )
    print(message.content)
    print("本次调用：", cb.summary()["by_node"])

    # ── 4. 两档模型（工具调用用快档、报告生成用强档）──
    print("\n[4] build_llm_pair()")
    quick, deep = build_llm_pair()
    print("quick:", quick.model_name, "超时", quick.request_timeout if hasattr(quick, "request_timeout") else "见配置")
    print("deep :", deep.model_name, "超时", deep.request_timeout if hasattr(deep, "request_timeout") else "见配置")


if __name__ == "__main__":
    main()
