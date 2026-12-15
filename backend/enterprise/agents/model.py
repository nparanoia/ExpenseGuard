"""调查 Agent 使用的聊天模型。

默认是 DeepSeek 的 deepseek-flash（当前由 DeepSeek-V4.1-Flash 提供）。
接口与 OpenAI 兼容，地址是 https://api.deepseek.com。
"""

from __future__ import annotations

import os

MODEL_NAME = "deepseek-flash"
BASE_URL = "https://api.deepseek.com"


def model_api_key() -> str | None:
    return os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("EXPENSE_MODEL_API_KEY")


def model_name() -> str:
    return os.environ.get("EXPENSE_MODEL_NAME", MODEL_NAME)


def base_url() -> str:
    return os.environ.get("DEEPSEEK_BASE_URL", BASE_URL)


def build_chat_model():
    """构造 AgentScope 的 DeepSeek 聊天模型。没装框架或没密钥时由调用方处理。"""
    from agentscope.credential import DeepSeekCredential
    from agentscope.model import DeepSeekChatModel

    key = model_api_key()
    if not key:
        raise RuntimeError("缺少 DEEPSEEK_API_KEY")
    return DeepSeekChatModel(
        credential=DeepSeekCredential(api_key=key, base_url=base_url()),
        model=model_name(),
        stream=False,
        client_kwargs={"default_headers": {"Accept-Encoding": "identity"}},
    )
