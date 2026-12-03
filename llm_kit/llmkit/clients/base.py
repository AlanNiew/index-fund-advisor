# llmkit/clients/base.py
"""LLM 客户端基类与内容规范化。"""

from __future__ import annotations

import warnings
from abc import ABC, abstractmethod
from typing import Any


def normalize_content(response: Any) -> Any:
    """把可能是「分块列表」的 ``response.content`` 统一成字符串。

    背景：Responses API / 带 reasoning 的模型会返回
    ``[{"type": "text", "text": ...}, ...]`` 形式的 content。下游若直接做字符串
    比较或拼接会炸，所以统一在客户端层拍平。
    """
    content = response.content
    if isinstance(content, list):
        texts = [
            item.get("text", "")
            if isinstance(item, dict) and item.get("type") == "text"
            else item
            if isinstance(item, str)
            else ""
            for item in content
        ]
        response.content = "\n".join(text for text in texts if text)
    return response


class BaseLLMClient(ABC):
    """所有提供方客户端的统一接口：``get_llm()`` 返回一个 LangChain chat model。"""

    def __init__(self, model: str, base_url: str | None = None, **kwargs: Any):
        self.model = model
        self.base_url = base_url
        self.kwargs = kwargs

    def get_provider_name(self) -> str:
        provider = getattr(self, "provider", None)
        if provider:
            return str(provider)
        return self.__class__.__name__.removesuffix("Client").lower()

    def warn_if_unknown_model(self) -> None:
        """模型名不在内置目录里时发一条 RuntimeWarning，但不阻断。

        模型清单本质上由服务端决定（自建网关、别名、新发布的模型都不在目录里），
        因此这里只提示「可能打错字了」，绝不因为校验失败而拒绝调用。
        """
        if self.validate_model():
            return
        warnings.warn(
            f"Model '{self.model}' is not in the known model list for "
            f"provider '{self.get_provider_name()}'. Continuing anyway.",
            RuntimeWarning,
            stacklevel=2,
        )

    @abstractmethod
    def get_llm(self) -> Any:
        """返回配置好的 LangChain chat model 实例。"""
        raise NotImplementedError

    @abstractmethod
    def validate_model(self) -> bool:
        """模型名是否在已知目录内（仅用于告警）。"""
        raise NotImplementedError
