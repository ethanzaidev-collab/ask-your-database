"""Model providers behind one small interface: complete(system, user) -> str."""

from __future__ import annotations

import json
import os
from typing import Protocol

SUMMARY_MARKER = "[summary]"


class LLM(Protocol):
    def complete(self, system: str, user: str) -> str: ...


class AnthropicLLM:
    def __init__(self, model: str | None = None) -> None:
        import anthropic

        self.client = anthropic.Anthropic(timeout=60.0, max_retries=2)  # never hang a user's question
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-6")

    def complete(self, system: str, user: str) -> str:
        message = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in message.content if getattr(b, "type", "") == "text")


class OpenAILLM:
    def __init__(self, model: str | None = None) -> None:
        from openai import OpenAI

        self.client = OpenAI(timeout=60.0, max_retries=2)
        self.model = model or os.environ.get("OPENAI_MODEL")
        if not self.model:
            raise RuntimeError("Set OPENAI_MODEL to the model you want to use.")

    def complete(self, system: str, user: str) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return response.choices[0].message.content or ""


_OFFLINE_ANSWERS = [
    (
        ("month", "revenue"),
        {
            "metrics": ["revenue"],
            "dimensions": ["order_month"],
            "filters": [{"dimension": "order_year", "op": "=", "value": 2025}],
            "order_by": [{"field": "order_month", "dir": "asc"}],
        },
        {"type": "line", "x": "order_month", "y": "revenue"},
    ),
    (
        ("product",),
        {
            "metrics": ["revenue"],
            "dimensions": ["product_name"],
            "order_by": [{"field": "revenue", "dir": "desc"}],
            "limit": 5,
        },
        {"type": "bar", "x": "product_name", "y": "revenue"},
    ),
    (
        ("country",),
        {
            "metrics": ["completed_orders"],
            "dimensions": ["country"],
            "order_by": [{"field": "completed_orders", "dir": "desc"}],
        },
        {"type": "bar", "x": "country", "y": "completed_orders"},
    ),
    (
        ("channel",),
        {
            "metrics": ["revenue"],
            "dimensions": ["channel"],
            "order_by": [{"field": "revenue", "dir": "desc"}],
        },
        {"type": "bar", "x": "channel", "y": "revenue"},
    ),
]


class OfflineDemoLLM:
    """No API key needed. Answers a handful of sample questions with fixed requests.

    This is a stand-in for trying the app and for tests. It is not a model.
    """

    def complete(self, system: str, user: str) -> str:
        if system.startswith(SUMMARY_MARKER):
            return "Offline demo mode: showing the query result without an AI-written summary."
        question = user.rsplit("Question:", 1)[-1].lower()
        if "repeat customer" in question:
            return json.dumps({"verified": {"name": "repeat_customer_rate", "params": {"year": 2025}}})
        for keywords, request, chart in _OFFLINE_ANSWERS:
            if all(k in question for k in keywords):
                return json.dumps({"semantic": request, "chart": chart})
        return json.dumps(
            {
                "sql": None,
                "reason": "Offline demo mode only knows a few sample questions. "
                "Set an API key or sign in with ChatGPT to ask anything.",
            }
        )


def get_llm() -> LLM:
    """Pick a provider from the environment: an API key, else a ChatGPT sign-in, else offline demo mode."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    from . import chatgpt_plan

    provider = os.environ.get("LLM_PROVIDER", "").lower()
    if not provider:
        if os.environ.get("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        elif os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        elif chatgpt_plan.signed_in():  # python -m askdb.chatgpt_plan login
            provider = "chatgpt"
        else:
            provider = "offline"
    if provider == "anthropic":
        return AnthropicLLM()
    if provider == "openai":
        return OpenAILLM()
    if provider == "chatgpt":
        return chatgpt_plan.ChatGPTPlanLLM()
    if provider == "offline":
        return OfflineDemoLLM()
    raise RuntimeError(f"Unknown LLM_PROVIDER: {provider}")
