"""结构化输出 + 批量任务 + 耗时观测。

运行：
    python llmkit/examples/json_and_metrics.py

这个例子最接近「每天跑一批任务」的场景：
- 用 ``ask_json`` 让模型输出 JSON 并解析；
- 用一个 callback 汇总整批任务的耗时/token（找出哪一类任务最慢）；
- 用 ``base_delay``/``retries`` 控制失败重试。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmkit import LLMTimingCallback, ask, ask_json

NEWS = [
    "央行公告：下调 7 天期逆回购利率 10 个基点。",
    "上证红利指数成分股调整，3 只高股息个股纳入。",
    "某基金公司宣布将纳斯达克 100 联接基金单日申购上限调至 1000 元。",
]


def main() -> None:
    # ── 1. 让模型输出 JSON ──
    print("[1] ask_json()")
    item = ask_json(
        f"把下面这条快讯抽成 JSON，字段固定为 event_type(宏观/指数/基金)、impact(利好/利空/中性)、"
        f"keywords(数组)：\n{NEWS[0]}",
        system="只输出 JSON，不要解释，不要 Markdown 围栏。",
    )
    print(item)

    # ── 2. 批量任务 + 统一观测 ──
    print("\n[2] 批量任务 + 耗时汇总")
    cb = LLMTimingCallback()
    results = []
    for index, text in enumerate(NEWS, 1):
        # 注意：思考模式下 max_tokens 包含推理 token，设太小（如 120）会被推理吃光、
        # 拿到空 content。要么不设，要么给足（这里 400 起）。
        summary = ask(
            f"用不超过 20 个字给这条快讯起标题：{text}",
            callbacks=[cb],
            max_tokens=400,
        )
        results.append(summary.strip())
        print(f"  {index}. {summary.strip()}")

    print("\n[3] 汇总（按节点，这里没有节点名所以都归到 unknown）")
    print("调用次数:", cb.summary()["call_count"])
    print("耗时/token:", cb.summary()["by_node"])
    print("最慢的一次:", cb.summary()["slowest_calls"][:1])


if __name__ == "__main__":
    main()
