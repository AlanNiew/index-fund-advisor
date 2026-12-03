"""llmkit 单元测试（全部离线，不请求任何 API）。

覆盖点是那些「踩过坑」的行为：
- 提供方清单与端点/Key 环境变量；
- 配置优先级、校验、陈旧 backend_url 归一化；
- OpenCode 的 reasoning_content 双向往返（且只对它开启）；
- SDK 重试默认关闭（单层重试）；
- 重试耗尽抛 LLMCallError；
- JSON 容错解析；
- 耗时探针按节点归集。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage

from llmkit import LLMConfig, LLMTimingCallback, ask_json, build_llm, extract_json, invoke_llm_safely
from llmkit.call import LLMCallError
from llmkit.config import DEFAULT_DEEP_TIMEOUT, DEFAULT_MAX_RETRIES, DEFAULT_SDK_MAX_RETRIES, configure, reset_config
from llmkit.providers import PROVIDER_CONFIG, default_base_url


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """每个测试都从干净的环境/配置开始，并塞一个假 Key（构建不联网，但 SDK 要求非空）。"""
    for name in ("LLMKIT_PROVIDER", "LLMKIT_MODEL", "LLMKIT_DEEP_MODEL", "LLMKIT_BACKEND_URL", "LLMKIT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_API_KEY", "test-opencode-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    reset_config()
    yield
    reset_config()


# ══════════════════════════════════════════════════════════════════════
#  提供方清单
# ══════════════════════════════════════════════════════════════════════


class TestProviders:
    def test_opencode_endpoint_and_key_env(self):
        assert default_base_url("opencode") == "https://opencode.ai/inference/go/v1"
        assert PROVIDER_CONFIG["opencode"].api_key_env == "OPENCODE_API_KEY"

    def test_custom_has_no_builtin_endpoint(self):
        assert PROVIDER_CONFIG["custom"].base_url is None


# ══════════════════════════════════════════════════════════════════════
#  配置
# ══════════════════════════════════════════════════════════════════════


class TestConfig:
    def test_defaults(self):
        config = LLMConfig()
        assert config.provider == "opencode"
        assert config.max_retries == DEFAULT_MAX_RETRIES
        assert config.sdk_max_retries == DEFAULT_SDK_MAX_RETRIES == 0
        assert config.deep_timeout == DEFAULT_DEEP_TIMEOUT

    def test_from_env_overrides(self, monkeypatch):
        monkeypatch.setenv("LLMKIT_PROVIDER", "deepseek")
        monkeypatch.setenv("LLMKIT_MODEL", "deepseek-chat")
        monkeypatch.setenv("LLMKIT_MAX_RETRIES", "5")
        monkeypatch.setenv("LLMKIT_TIMEOUT", "30")

        config = LLMConfig.from_env()

        assert (config.provider, config.model) == ("deepseek", "deepseek-chat")
        assert config.max_retries == 5
        assert config.timeout == 30

    def test_invalid_env_raises(self, monkeypatch):
        monkeypatch.setenv("LLMKIT_MAX_RETRIES", "abc")
        with pytest.raises(ValueError, match="LLMKIT_MAX_RETRIES"):
            LLMConfig.from_env()

    def test_tier_deep_uses_deep_timeout_and_model(self):
        config = LLMConfig(deep_model="strong-model", deep_timeout=300)
        deep = config.for_tier("deep")
        assert deep.model == "strong-model"
        assert deep.timeout == 300

    def test_custom_requires_backend_url(self):
        with pytest.raises(ValueError, match="backend_url"):
            LLMConfig(provider="custom").validate()

    def test_unknown_provider_rejected(self):
        with pytest.raises(ValueError, match="未知提供方"):
            LLMConfig(provider="nope").validate()

    def test_stale_backend_url_from_other_provider_is_dropped(self):
        """历史坑：改了 provider 却没清 backend_url，请求被发到上一家。"""
        config = LLMConfig(provider="deepseek", backend_url="https://open.bigmodel.cn/api/coding/paas/v4")
        assert config.resolved_base_url() == "https://api.deepseek.com/v1"

    def test_custom_backend_url_preserved(self):
        config = LLMConfig(provider="custom", backend_url="https://my-gateway/v1")
        assert config.resolved_base_url() == "https://my-gateway/v1"

    def test_configure_overrides_process_default(self):
        configure(provider="deepseek", model="deepseek-chat")
        from llmkit import get_default_config

        assert get_default_config().provider == "deepseek"


# ══════════════════════════════════════════════════════════════════════
#  客户端构建（离线）
# ══════════════════════════════════════════════════════════════════════


class TestBuildLlm:
    def test_opencode_headers_and_single_retry_layer(self):
        llm = build_llm(provider="opencode")
        headers = llm.default_headers or {}
        assert headers.get("x-opencode-session")
        assert headers.get("User-Agent", "").startswith("llm-kit/")
        # SDK 重试必须显式 0：None 会被当成 SDK 默认的 2 次
        assert llm.max_retries == 0

    def test_tier_timeouts(self):
        quick = build_llm(tier="quick", provider="opencode")
        deep = build_llm(tier="deep", provider="opencode")
        assert quick.request_timeout < deep.request_timeout

    def test_deepseek_does_not_preserve_reasoning(self):
        """DeepSeek 官方 API 回传 reasoning_content 会 400，必须保持关闭。"""
        llm = build_llm(provider="deepseek", model="deepseek-chat")
        assert llm._preserve_reasoning_content is False

    def test_unknown_provider_raises(self):
        with pytest.raises(ValueError, match="未知提供方"):
            build_llm(provider="nope")


# ══════════════════════════════════════════════════════════════════════
#  OpenCode reasoning_content 双向往返
# ══════════════════════════════════════════════════════════════════════


class TestReasoningContentRoundTrip:
    def test_opencode_preserves_flag(self):
        llm = build_llm(provider="opencode")
        assert llm._preserve_reasoning_content is True

    def test_request_payload_carries_history_reasoning(self):
        """历史 assistant 消息的 reasoning_content 必须原样回传，否则网关 400。"""
        llm = build_llm(provider="opencode")
        messages = [
            ("system", "你是助手"),
            ("human", "第一问"),
            AIMessage(content="第一答", additional_kwargs={"reasoning_content": "我这样想"}),
            ("human", "第二问"),
        ]

        payload = llm._get_request_payload(messages)

        assistant = [item for item in payload["messages"] if item.get("role") == "assistant"]
        assert assistant and assistant[-1]["reasoning_content"] == "我这样想"

    def test_response_extracts_reasoning_into_additional_kwargs(self):
        llm = build_llm(provider="opencode")
        response = {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "答", "reasoning_content": "推理过程"},
                    "finish_reason": "stop",
                    "index": 0,
                }
            ]
        }

        result = llm._create_chat_result(response)

        message = result.generations[0].message
        assert message.additional_kwargs["reasoning_content"] == "推理过程"


# ══════════════════════════════════════════════════════════════════════
#  重试
# ══════════════════════════════════════════════════════════════════════


class _FlakyLLM:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    def invoke(self, prompt, config=None):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("connection reset")
        return SimpleNamespace(content="ok")


class TestRetry:
    def test_retries_until_success(self):
        llm = _FlakyLLM(failures=2)
        message = invoke_llm_safely(llm, "hi", retries=2, base_delay=0)
        assert message.content == "ok"
        assert llm.calls == 3

    def test_exhausted_raises_llm_call_error(self):
        llm = _FlakyLLM(failures=5)
        with pytest.raises(LLMCallError):
            invoke_llm_safely(llm, "hi", retries=1, base_delay=0)
        assert llm.calls == 2

    def test_retries_default_from_config(self):
        configure(max_retries=0)
        llm = _FlakyLLM(failures=5)
        with pytest.raises(LLMCallError):
            invoke_llm_safely(llm, "hi", base_delay=0)
        assert llm.calls == 1


# ══════════════════════════════════════════════════════════════════════
#  JSON 解析
# ══════════════════════════════════════════════════════════════════════


class TestExtractJson:
    def test_plain(self):
        assert extract_json('{"a": 1}') == {"a": 1}

    def test_markdown_fence(self):
        assert extract_json('说明如下：\n```json\n{"a": 2}\n```\n以上。') == {"a": 2}

    def test_surrounded_by_prose(self):
        assert extract_json('好的：{"a": [1, 2]} 请查收') == {"a": [1, 2]}

    def test_nested_braces_inside_string(self):
        assert extract_json('前缀 {"a": "含有 } 的字符串"} 后缀') == {"a": "含有 } 的字符串"}

    def test_invalid_raises(self):
        with pytest.raises(ValueError, match="JSON"):
            extract_json("完全没有 JSON")

    def test_ask_json_uses_llm_output(self, monkeypatch):
        import llmkit.call as call_module

        monkeypatch.setattr(call_module, "ask", lambda *a, **k: '```json\n{"ok": true}\n```')
        assert ask_json("任意提示") == {"ok": True}


# ══════════════════════════════════════════════════════════════════════
#  耗时探针
# ══════════════════════════════════════════════════════════════════════


class TestMetrics:
    def test_groups_by_node_and_records_tokens(self):
        cb = LLMTimingCallback()
        cb.on_chat_model_start(
            {"kwargs": {"model": "m"}},
            [[object()] * 4],
            run_id="r1",
            metadata={"langgraph_node": "Fund Analyst"},
        )
        cb.on_llm_end(
            SimpleNamespace(
                llm_output={"token_usage": {"prompt_tokens": 100, "completion_tokens": 20}}, generations=[]
            ),
            run_id="r1",
        )

        summary = cb.summary()
        assert summary["call_count"] == 1
        assert summary["by_node"]["Fund Analyst"]["completion_tokens"] == 20
        assert cb.calls[0]["message_count"] == 4

    def test_error_recorded(self):
        cb = LLMTimingCallback()
        cb.on_chat_model_start({"kwargs": {"model": "m"}}, [[object()]], run_id="r2", metadata={"langgraph_node": "X"})
        cb.on_llm_error(RuntimeError("timeout"), run_id="r2")

        assert cb.summary()["error_count"] == 1
        assert "timeout" in cb.calls[0]["error"]

    def test_empty_summary(self):
        assert LLMTimingCallback().summary()["call_count"] == 0
