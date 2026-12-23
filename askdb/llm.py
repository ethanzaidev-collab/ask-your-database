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

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-6")

    def complete(self, system: str, user: str) -> str:
        message = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in message.content if getattr(b, "type", "") == "text")


class OpenAILLM:
    def __init__(self, model: str | None = None) -> None:
        from openai import OpenAI

        self.client = OpenAI()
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


_REVENUE = "oi.quantity * oi.unit_price * (1 - oi.discount)"
_OFFLINE_ANSWERS = [
    (
        ("month", "revenue"),
        f"SELECT DATE_TRUNC('month', o.order_date) AS month, ROUND(SUM({_REVENUE}), 2) AS revenue "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "WHERE o.status = 'completed' AND YEAR(o.order_date) = 2025 GROUP BY 1 ORDER BY 1",
        {"type": "line", "x": "month", "y": "revenue"},
    ),
    (
        ("product",),
        f"SELECT p.name AS product, ROUND(SUM({_REVENUE}), 2) AS revenue "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "JOIN products p ON p.product_id = oi.product_id "
        "WHERE o.status = 'completed' GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
        {"type": "bar", "x": "product", "y": "revenue"},
    ),
    (
        ("country",),
        "SELECT c.country, COUNT(*) AS completed_orders "
        "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
        "WHERE o.status = 'completed' GROUP BY 1 ORDER BY 2 DESC",
        {"type": "bar", "x": "country", "y": "completed_orders"},
    ),
    (
        ("channel",),
        f"SELECT o.channel, ROUND(SUM({_REVENUE}), 2) AS revenue "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "WHERE o.status = 'completed' GROUP BY 1 ORDER BY 2 DESC",
        {"type": "bar", "x": "channel", "y": "revenue"},
    ),
]


class OfflineDemoLLM:
    """No API key needed. Answers a handful of sample questions with fixed SQL.

    This is a stand-in for trying the app and for tests. It is not a model.
    """

    def complete(self, system: str, user: str) -> str:
        if system.startswith(SUMMARY_MARKER):
            return "Offline demo mode: showing the query result without an AI-written summary."
        question = user.rsplit("Question:", 1)[-1].lower()
        for keywords, sql, chart in _OFFLINE_ANSWERS:
            if all(k in question for k in keywords):
                return json.dumps({"sql": sql, "chart": chart})
        return json.dumps(
            {
                "sql": None,
                "reason": "Offline demo mode only knows a few sample questions. "
                "Set an API key to ask anything.",
            }
        )


def get_llm() -> LLM:
    """Pick a provider from the environment; fall back to offline demo mode."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    provider = os.environ.get("LLM_PROVIDER", "").lower()
    if not provider:
        if os.environ.get("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        elif os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        else:
            provider = "offline"
    if provider == "anthropic":
        return AnthropicLLM()
    if provider == "openai":
        return OpenAILLM()
    if provider == "offline":
        return OfflineDemoLLM()
    raise RuntimeError(f"Unknown LLM_PROVIDER: {provider}")
