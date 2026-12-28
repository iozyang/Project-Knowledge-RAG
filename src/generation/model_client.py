"""Shared model configuration and async client for rewriting and answering."""

import os

from dotenv import load_dotenv
from openai import AsyncOpenAI


load_dotenv()


def configured_model():
    model = os.getenv("GENERATOR_MODEL", "").strip()
    if not model:
        raise ValueError("请在 .env 中设置 GENERATOR_MODEL。")
    return model


API_KEY = os.getenv("DASHSCOPE_API_KEY")
BASE_URL = os.getenv(
    "DASHSCOPE_BASE_URL",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
)

if not API_KEY:
    raise RuntimeError("未找到 DASHSCOPE_API_KEY")

client = AsyncOpenAI(api_key=API_KEY, base_url=BASE_URL)
