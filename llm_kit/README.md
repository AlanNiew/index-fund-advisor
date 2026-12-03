# llm-kit —— 可复用的大模型调用层

把「调大模型」这件事收口到一个包里：**12 个提供方 + 两档超时 + 单层重试 + 调用观测 + OpenCode Go 的全部坑位修复**。
后面写每日任务、小工具、Agent，直接 `from llmkit import ask`，不用再复制粘贴客户端代码。

> 这个包是从 [index-fund-advisor](../) 的 LLM 客户端层抽取、并补上独立配置与文档的版本。
> 抽取时保留了两个「看起来可以简化、一简化就出事」的实现：OpenCode 的 `reasoning_content`
> 双向往返，以及重试分层。原因见 [§7](#7-opencode-go-专项为什么这个包要单独处理它)。

---

## 1. 目录结构

```
llm_kit/
├── README.md                  ← 本文
├── pyproject.toml             ← 可 pip install -e 的独立包（包名 llm-kit，import 名 llmkit）
├── .env.example               ← Key 模板
├── llmkit/
│   ├── __init__.py            ← 公开 API
│   ├── config.py              ← LLMConfig：环境变量 → 配置，含校验与端点归一化
│   ├── builder.py             ← build_llm() / build_llm_pair()：配置 → LangChain chat model
│   ├── call.py                ← invoke_llm_safely / invoke_chain_safely / ask / ask_json
│   ├── metrics.py             ← LLMTimingCallback：按节点/按次记录耗时与 token
│   ├── providers.py           ← 提供方清单（端点 / Key 环境变量 / 展示名）
│   ├── env_loader.py          ← .env 查找与加载（CWD 向上 + 用户级目录）
│   └── clients/               ← 各提供方客户端
│       ├── factory.py         ← 按 provider 分发（Anthropic/Google 延迟导入）
│       ├── openai_client.py   ← ★ OpenAI 兼容 + OpenCode 修复都在这里
│       ├── azure_client.py    ← Azure（含内容过滤容错）
│       ├── anthropic_client.py
│       ├── google_client.py
│       ├── base.py / validators.py
├── examples/
│   ├── quickstart.py          ← 一行调用 / system / 自建模型 / 两档
│   ├── tool_calling.py        ← 工具调用两轮往返（最容易暴露 OpenCode 坑的路径）
│   └── json_and_metrics.py    ← JSON 结构化 + 批量任务 + 耗时汇总
└── tests/test_llm_kit.py      ← 30 个离线单测（不联网）
```

---

## 2. 安装

**方式 A：装在别的项目里（推荐）**

把整个 `llm_kit/` 文件夹拷到任意位置，然后在那个目录执行：

```bash
pip install -e llm_kit/            # 开发式安装；之后 import llmkit 就来自这份源码
# 需要 Anthropic / Google 时：
pip install -e "llm_kit/[all]"
```

**方式 B：不安装，直接放源码**

把 `llm_kit/llmkit/` 放到你的项目里，`import llmkit` 即可（包内全是相对导入，无外部资源依赖）。

**方式 C：打成 wheel 分发**

```bash
pip wheel ./llm_kit -w dist --no-deps
# 得到 dist/llm_kit-0.1.0-py3-none-any.whl，拷给别人 pip install 即可
```

> 依赖只有 `langchain-core`、`langchain-openai`、`openai`、`python-dotenv`。
> Anthropic / Google 的集成包做成了 extras，不装不影响其它提供方。

---

## 3. 30 秒上手

```python
from llmkit import ask

print(ask("用一句话解释什么是跟踪误差。"))
```

就这一行。它会：

1. 自动加载 `.env`（当前目录向上找，再找用户级 `~/.config/llm-kit/.env`）；
2. 默认用 **OpenCode Go**（`opencode`）+ `deepseek-v4.1-flash`；
3. 用 quick 档 120 秒超时、单层指数退避重试（最多 3 次尝试）；
4. 返回纯字符串。

没有 `.env` 也不会崩，只会在真正请求时告诉你缺哪个 Key。

---

## 4. 配置：一个 `.env` 就够了

把 `.env.example` 复制成 `.env`，填你实际用的那个提供方的 Key：

```dotenv
# 默认提供方与模型（不填 = opencode + deepseek-v4.1-flash）
LLMKIT_PROVIDER=opencode
LLMKIT_MODEL=deepseek-v4.1-flash

OPENCODE_API_KEY=sk-...
```

### 提供方对照表

| provider | 内置端点 | Key 环境变量 | 备注 |
|---|---|---|---|
| `opencode` | `https://opencode.ai/inference/go/v1` | `OPENCODE_API_KEY` | 默认；见 §7 |
| `deepseek` | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` | 官方 API，**不要**回传 reasoning_content |
| `openai` | SDK 默认 | `OPENAI_API_KEY` | 走 Responses API |
| `azure` | 需配 `LLMKIT_BACKEND_URL` | `AZURE_OPENAI_API_KEY` | 还要 `api_version`，见 §8 |
| `anthropic` | SDK 默认 | `ANTHROPIC_API_KEY` | 需 `pip install -e "llm_kit/[anthropic]"` |
| `google` | SDK 默认 | `GOOGLE_API_KEY` | 需 `[google]` extra |
| `xai` | `https://api.x.ai/v1` | `XAI_API_KEY` | |
| `qwen` | `https://coding.dashscope.aliyuncs.com/v1` | `QWEN_API_KEY` | |
| `zhipu` | `https://open.bigmodel.cn/api/coding/paas/v4` | `ZHIPUAI_API_KEY` | |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | |
| `ollama` | `http://localhost:11434/v1` | 无需 | 本地模型 |
| `custom` | **必须显式配** | `LLMKIT_CUSTOM_API_KEY` | 任意 OpenAI 兼容端点/自建网关 |

### 环境变量全表

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLMKIT_PROVIDER` | `opencode` | 提供方 |
| `LLMKIT_MODEL` | `deepseek-v4.1-flash` | quick 档模型 |
| `LLMKIT_DEEP_MODEL` | 同 `LLMKIT_MODEL` | deep 档模型 |
| `LLMKIT_BACKEND_URL` | 提供方内置端点 | 自定义/自建网关地址 |
| `LLMKIT_API_KEY` | 按提供方取 | 统一覆盖 Key（优先于 `*_API_KEY`） |
| `LLMKIT_TIMEOUT` | `120` | quick 档超时（秒） |
| `LLMKIT_DEEP_TIMEOUT` | `180` | deep 档超时（秒） |
| `LLMKIT_MAX_RETRIES` | `2` | 本包重试次数（总尝试 = +1） |
| `LLMKIT_SDK_MAX_RETRIES` | `0` | OpenAI SDK 重试次数（见 §7 坑 3） |
| `LLMKIT_CONFIG_DIR` | `~/.config/llm-kit` | 用户级 `.env`/配置目录 |
| `OPENCODE_SESSION_ID` | 进程随机 ID | 覆盖 OpenCode 会话标识 |

优先级：**函数参数 > 进程级 `configure()` > 环境变量 > 默认值**。

---

## 5. 常用姿势

### 5.1 带 system prompt

```python
from llmkit import ask

answer = ask(
    "把这句话改写成更专业的中文：这基金跌得有点狠。",
    system="你是资深基金研究员，用词克制、不用感叹号。",
)
```

### 5.2 自己建模型（需要 bind_tools / 拿完整响应时）

```python
from llmkit import build_llm, invoke_llm_safely

llm = build_llm()                                  # 默认 quick 档
llm = build_llm(tier="deep")                       # deep 档（180s）
llm = build_llm(provider="deepseek", model="deepseek-chat")
llm = build_llm(max_tokens=800, temperature=0.2)   # 其余参数透传给底层

msg = invoke_llm_safely(llm, "写一段 200 字摘要")   # 返回 AIMessage
print(msg.content)
```

`build_llm()` 的返回就是标准 LangChain chat model，可以直接：
`invoke` / `batch` / `stream` / `bind_tools` / 放进 LangGraph 节点。

### 5.3 多轮对话

```python
from llmkit import build_llm, invoke_llm_safely

llm = build_llm()
messages = [
    ("system", "你是基金分析助手。"),
    ("human", "110020 的管理费是多少？"),
]
first = invoke_llm_safely(llm, messages)
messages += [first, ("human", "和 012761 比呢？")]   # 把模型回复放回历史
second = invoke_llm_safely(llm, messages)
```

### 5.4 工具调用

```python
from langchain_core.tools import tool
from llmkit import build_llm, invoke_chain_safely

@tool
def get_fund_fee(fund_code: str) -> str:
    """查询基金费率。"""
    return {"110020": "管理费 0.15%/年"}.get(fund_code, "未找到")

llm = build_llm().bind_tools([get_fund_fee])
msg = invoke_chain_safely(llm, [("human", "查一下 110020 的费率")])
print(msg.tool_calls)      # [{'name': 'get_fund_fee', 'args': {...}, 'id': ...}]
```

完整两轮往返（执行工具 → 回填 `ToolMessage` → 让模型总结）见
[`examples/tool_calling.py`](examples/tool_calling.py)。

### 5.5 结构化输出（JSON）

```python
from llmkit import ask_json

data = ask_json(
    "把这条快讯抽成 JSON，字段 event_type/impact/keywords：央行下调 7 天逆回购利率 10 个基点。",
    system="只输出 JSON，不要解释，不要 Markdown 围栏。",
)
# {'event_type': '宏观', 'impact': '利好', 'keywords': ['央行', '逆回购', ...]}
```

`ask_json` 容忍 ```json 围栏和前后废话；也可以单独用 `extract_json(text)` 解析任意模型输出。

> **注意**：`ask_json` 只是「解析容错」，不是 schema 校验。要严格结构，请自己用
> pydantic 校验一遍，或在提示词里给出完整字段约束。

### 5.6 两档模型（快档干活、强档决策）

```python
from llmkit import build_llm_pair

quick, deep = build_llm_pair()          # 同一模型，超时 120s / 180s
# 需要不同模型时：
# quick, deep = build_llm_pair(model="deepseek-v4-flash", deep_model="deepseek-v4.1-flash")
```

这是 IFA 的做法：工具循环/辩论用 quick，报告生成/关键裁决用 deep。

### 5.7 单次覆盖配置

```python
from llmkit import configure, ask

configure(provider="deepseek", model="deepseek-chat", max_retries=1)  # 进程级
print(ask("你好"))                                                     # 之后都走 deepseek
```

---

## 6. 观测：先量再调

```python
from llmkit import LLMTimingCallback, build_llm, invoke_llm_safely

cb = LLMTimingCallback()
llm = build_llm()
invoke_llm_safely(llm, "写一段 200 字摘要", callbacks=[cb])

summary = cb.summary()
print(summary["call_count"])              # 调用次数（重试会额外计数）
print(summary["by_node"])                 # 按节点：次数 / 总耗时 / 平均 / 最大 / token
print(summary["slowest_calls"][:3])       # 最慢的三次
```

在 LangGraph 里，LangChain 会把 `langgraph_node` 放进 run metadata，所以
`by_node` 能直接按节点归集：

```python
graph.invoke(state, config={"callbacks": [cb]})
```

经验法则：**延迟 ≈ 生成的 completion token 数 ÷ 生成速度**。如果某个节点慢，
先看它的 `completion_tokens`，而不是先调超时。

---

## 7. OpenCode Go 专项：为什么这个包要单独处理它

对接 OpenCode Go（`https://opencode.ai/inference/go/v1`）踩过三个坑，每个都表现为
「偶发、看起来像网络问题」：

### 坑 1：思考模式下必须回传 `reasoning_content`，否则 400

报错原文：

```
The reasoning_content in the thinking mode must be passed back to the API
```

OpenCode Go 在思考模式下，要求历史里的 assistant 消息**原样带回当初的 `reasoning_content`**。
而 `langchain_openai` 在响应解析和请求构造两个方向都会丢掉这个字段。

本包的做法（`clients/openai_client.py` 的 `NormalizedChatOpenAI`）：

- `_create_chat_result`：把响应里的 `reasoning_content` 存进 `additional_kwargs`；
- `_get_request_payload`：构造请求时按索引回填到对应 assistant 消息。

**只在 `provider == "opencode"` 时开启**。DeepSeek 官方 API 的规则相反 —— 回传会 400，
所以千万不要全局打开。

### 坑 2：需要自报身份与稳定会话 ID

该网关要求客户端带自定义 `User-Agent` 和进程级 `x-opencode-session`（用于路由与提示缓存）。
本包自动注入；需要为「不同对话」区分会话时，用 `OPENCODE_SESSION_ID` 覆盖。

### 坑 3：两层重试相乘，一次故障吃掉十几分钟

不传 `max_retries` 时，openai SDK 默认自己重试 **2 次**；上层再重试 2 次，就是
`3 × 3 = 9` 次尝试。120 秒超时下最坏 18 分钟 —— 这正是「某天日报突然跑了半小时」的元凶。

本包的做法：

- SDK 层 `max_retries` 显式设为 **0**（`LLMKIT_SDK_MAX_RETRIES`，可改）；
- 重试只保留 `invoke_llm_safely` 这一层，指数退避、有日志、次数可配。

### 怎么确认没有复发

- 连续两轮工具调用（`examples/tool_calling.py`）能跑通 → 说明 reasoning_content 往返正常；
- `LLMTimingCallback().summary()["error_count"] == 0` → 没有静默失败；
- 日志里没有 `LLM 调用失败（第 N 次重试…）` → 没在反复重试。

> 这类故障是**间歇性**的（上游按请求决定是否进思考模式），所以「复跑一次成功」不能证明修好。
> 建议用 `examples/tool_calling.py` 连续跑 3~5 次作为回归验证。

---

## 8. 其它提供方

### Azure OpenAI

```python
from llmkit import build_llm

llm = build_llm(
    provider="azure",
    model="gpt-4o-deployment-name",       # 这里填 deployment 名，不是模型名
    base_url="https://your-resource.openai.azure.com",
    api_version="2024-02-15-preview",
)
```

Key 读 `AZURE_OPENAI_API_KEY`。命中 Azure 内容过滤时不会抛异常，而是返回一条
占位消息（"Skipped due to Azure content policy filter."），避免整批任务中断。

### Anthropic / Google

```bash
pip install -e "llm_kit/[anthropic]"    # 或 [google] / [all]
```

```python
llm = build_llm(provider="anthropic", model="claude-sonnet-4-6", effort="high")
llm = build_llm(provider="google", model="gemini-3-flash-preview", thinking_level="high")
```

`thinking_level` 会按模型代际自动映射（Gemini 3 用 `thinking_level`，2.5 用 `thinking_budget`）。

### 自建网关 / one-api / vLLM

```python
llm = build_llm(provider="custom", base_url="https://my-gateway/v1", model="qwen3.5-plus")
```

`custom` 没有内置端点，**必须**给 `base_url`，否则构建时直接报错（而不是请求到一半才失败）。

### 本地 Ollama

```python
llm = build_llm(provider="ollama", model="qwen3:latest")
```

---

## 9. 在别的场景里怎么用

### 每日任务（cron）

```python
# daily_digest.py
from llmkit import ask_json

data = ask_json("总结今天的三条要闻，输出 JSON 数组，字段 title/summary。", tier="deep")
# ... 写文件 / 发邮件
```

```cron
0 8 * * * cd /path/to/project && .venv/bin/python daily_digest.py >> logs/digest.log 2>&1
```

要点：
- 脚本里显式 `tier="deep"` 给长输出任务更宽的超时；
- 退出码要能反映失败（`ask` 失败会抛 `LLMCallError`，别吞掉）；
- 批量并行时注意提供方的速率限制（本包不内置并发控制）。

### LangGraph 节点

```python
from llmkit import LLMTimingCallback, build_llm, invoke_llm_safely

llm = build_llm()

def analyst_node(state):
    cb = LLMTimingCallback()
    result = invoke_llm_safely(llm, state["messages"], callbacks=[cb])
    return {"messages": [result], "metrics": cb.summary()}
```

### 小工具里「偶尔调一下」

```python
from llmkit import ask

def summarize(text: str) -> str:
    return ask(f"三句话总结：\n{text}", max_tokens=600).strip()
```

---

## 10. 故障排查速查表

| 现象 | 最可能的原因 | 怎么办 |
|---|---|---|
| `Missing credentials` / 401 | Key 没加载到 | 检查 `.env` 位置；或在脚本里先 `from llmkit import load_env; load_env()` |
| `model='xxx' is not in the known model list`（RuntimeWarning） | 模型名不在内置目录 | 只是告警，可忽略；确认拼写即可 |
| 返回**空 content**、没有报错 | `max_tokens` 太小，被思考模式的推理 token 吃光 | 调大 `max_tokens`（400 起）或去掉该参数；本包会打 warning 提示 |
| 400 `reasoning_content in the thinking mode must be passed back` | 绕过本包直接用了 `ChatOpenAI` | 用 `build_llm(provider="opencode")`，别自己 new |
| 一次调用卡很久 | 两层重试相乘 / 超时太长 | 确认 `LLMKIT_SDK_MAX_RETRIES=0`；用 `LLMTimingCallback` 看是哪次调用 |
| `provider='custom' 必须提供 backend_url` | custom 没配端点 | 传 `base_url=` 或设 `LLMKIT_BACKEND_URL` |
| 请求发到了上一家提供方 | 改了 provider 但 `backend_url` 陈旧 | 本包会自动丢弃「别家的内置端点」；自建地址请显式传 |
| 429 限流 | 打太快 | 重试已覆盖短时限流；批量任务请降低并发或 `time.sleep` |

---

## 11. 和 IFA 的关系

- 本包是 IFA 的 `src/ifa/llm_clients/` + `providers.py` + `common.get_provider_kwargs()`
  的**独立化抽取**，并去掉了基金业务耦合（资产类型、语言指令等）。
- IFA 仍然保留自己的实现，两边可以独立演化；如果 IFA 那边修了新的提供方坑位，
  把对应改动同步到 `llmkit/clients/openai_client.py` 即可。
- 包名用 `llmkit` 而不是 `llm_kit`：PyPI 上已存在同名的 `llm_kit` 包，避免 import 冲突。

---

## 12. API 速查

| 函数 | 用途 |
|---|---|
| `ask(prompt, *, system=None, tier="quick", **llm_kwargs)` | 一行拿到文本 |
| `ask_json(prompt, ...)` | 一行拿到解析后的 JSON |
| `build_llm(*, tier="quick", provider=None, model=None, ...)` | 构建 LangChain chat model |
| `build_llm_pair(...)` | 同时构建 (quick, deep) |
| `invoke_llm_safely(llm, prompt, *, retries=None, callbacks=None)` | 带重试的调用 |
| `invoke_chain_safely(chain, input_data, ...)` | 带重试的链调用 |
| `LLMTimingCallback()` | 记录耗时/token/错误，`summary()` 归集 |
| `LLMConfig.from_env()` / `configure(...)` / `reset_config()` | 配置读取与覆盖 |
| `extract_json(text)` | 容错解析模型输出里的 JSON |
| `load_env()` | 手动加载 `.env`（通常不需要） |
| `create_llm_client(provider, model, base_url, **kwargs)` | 底层工厂，返回客户端对象 |

---

## 13. 测试

```bash
cd llm_kit
pytest -q          # 30 个离线单测，不请求任何 API
```

覆盖：提供方清单、配置优先级与校验、陈旧端点归一化、OpenCode reasoning_content
双向往返（且只对它开启）、SDK 重试关闭、重试耗尽、JSON 容错、耗时归集。
