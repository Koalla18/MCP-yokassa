"""External chat-completions transport with a persistent, prepaid request ceiling."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
import json
import os
from pathlib import Path
import re
import sqlite3

import httpx


class ModelError(Exception):
    """No provider text or credentials are included in this exception."""


@dataclass
class Turn:
    name: str
    args: dict
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_microusd: int | None = None
    estimated_microrub: int | None = None


def function(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}, "strict": True}}


class BudgetLedger:
    """Amounts in millionths of the billing currency. Legacy allocation keys are USD."""
    def __init__(self, path, allocation, limit, *, currency="USD"):
        if currency not in {"USD", "RUB"} or not 0 < limit < 2**63 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", allocation):
            raise ModelError("invalid_budget")
        self.path = Path(path)
        self.allocation = allocation if currency == "USD" else f"{currency}:{allocation}"
        self.limit = limit
        self.currency = currency

    def debit(self, amount):
        if amount <= 0:
            raise ModelError("invalid_budget")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS ai_spend (allocation TEXT PRIMARY KEY, used INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO ai_spend VALUES (?,0)", (self.allocation,))
            cur = db.execute("UPDATE ai_spend SET used=used+? WHERE allocation=? AND used<=?",
                             (amount, self.allocation, self.limit - amount))
            if cur.rowcount != 1:
                raise ModelError("budget_exhausted")

    def release(self, amount):
        if amount > 0:
            with sqlite3.connect(self.path) as db:
                db.execute("UPDATE ai_spend SET used=used-? WHERE allocation=?", (amount, self.allocation))


class OpenAIProvider:
    """One non-retrying request per step; data egress is limited to a fixed HTTPS origin."""
    name = "OPENAI"
    endpoint = "https://api.openai.com/v1/chat/completions"
    billing_currency = "USD"
    model_pattern = r"[A-Za-z0-9_.:-]{1,120}"

    def __init__(self, *, model, api_key, ledger, input_rate, output_rate, context_limit, transport=None):
        if not re.fullmatch(self.model_pattern, model) or not api_key or ledger.currency != self.billing_currency:
            raise ModelError("invalid_provider_config")
        self.model, self._key, self.ledger = model, api_key, ledger
        # Currency units per million tokens equal millionths of that currency per token.
        self.input_rate, self.output_rate = Decimal(input_rate), Decimal(output_rate)
        if (not self.input_rate.is_finite() or not self.output_rate.is_finite()
                or min(self.input_rate, self.output_rate) <= 0 or not 1024 <= context_limit <= 5_000_000):
            raise ModelError("invalid_provider_config")
        self.context_limit, self._transport = context_limit, transport

    def _price(self, input_count, output_count):
        price = self.input_rate * input_count + self.output_rate * output_count
        return int(price.to_integral_value(rounding=ROUND_CEILING))

    def _body(self, messages, tools):
        return {"model": self.model, "messages": messages, "tools": tools,
                "tool_choice": "required", "parallel_tool_calls": False,
                "max_completion_tokens": 512, "store": False}

    async def complete(self, messages, tools):
        reserve = self._price(self.context_limit, 512)
        self.ledger.debit(reserve)
        try:
            async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False,
                                         transport=self._transport) as client:
                resp = await client.post(self.endpoint,
                    headers={"Authorization": "Bearer " + self._key},
                    json=self._body(messages, tools))
                resp.raise_for_status()
                data = resp.json()
            calls = data["choices"][0]["message"]["tool_calls"]
            if len(calls) != 1 or calls[0]["type"] != "function":
                raise ValueError()
            call = calls[0]["function"]
            args = json.loads(call["arguments"])
            if not isinstance(args, dict):
                raise ValueError()
            model = data["model"]
            if not isinstance(model, str) or not re.fullmatch(self.model_pattern, model):
                raise ValueError()
            result = Turn(call["name"], args, model)
            usage = data.get("usage") or {}
            i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if type(i) is int and type(o) is int and 0 <= i <= self.context_limit and 0 <= o <= 512:
                result.input_tokens, result.output_tokens = i, o
                cost = self._price(i, o)
                if self.billing_currency == "RUB":
                    result.estimated_microrub = cost
                else:
                    result.estimated_microusd = cost
                self.ledger.release(reserve - cost)
            return result
        except Exception:
            raise ModelError("model_response_unavailable") from None


class DeepSeekToolProvider(OpenAIProvider):
    def _body(self, messages, tools):
        definitions = [
            {"type": "function", "function": {k: v for k, v in t["function"].items() if k != "strict"}}
            for t in tools
        ]
        return {"model": self.model, "messages": messages, "tools": definitions,
                "tool_choice": "required", "thinking": {"type": "disabled"}, "max_tokens": 512}


class DeepSeekProvider(DeepSeekToolProvider):
    name = "DEEPSEEK"
    endpoint = "https://api.deepseek.com/chat/completions"

    def __init__(self, *, api_key, ledger, transport=None):
        super().__init__(model="deepseek-flash", api_key=api_key, ledger=ledger, input_rate="0.30",
                         output_rate="1.20", context_limit=1_048_576, transport=transport)


class TimewebProvider(DeepSeekToolProvider):
    """DeepSeek via Timeweb AI Gateway. The agent loop and tools run locally."""
    name = "TIMEWEB"
    endpoint = "https://api.timeweb.ai/v1/chat/completions"
    billing_currency = "RUB"
    model_pattern = r"(?ai)(?:deepseek/)?deepseek-(?:v4[.-]1-)?flash(?:-[0-9]{4,8})?"


def authorized_model():
    """Disabled unless the server operator explicitly configured cost and data authorization."""
    if os.getenv("PAYMENTOPS_ALLOW_PAID_AI") != "1":
        return None
    try:
        selected = os.environ["PAYMENTOPS_AI_PROVIDER"]
        path = os.environ["PAYMENTOPS_AI_LEDGER"]
        allocation = os.environ["PAYMENTOPS_AI_ALLOCATION"]
        if selected == "timeweb":
            rubles = os.environ["PAYMENTOPS_AI_LIMIT_RUB"]
            if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", rubles):
                raise ModelError("invalid_budget")
            ledger = BudgetLedger(path, allocation, int(Decimal(rubles) * 1_000_000), currency="RUB")
            return TimewebProvider(
                model=os.environ["TIMEWEB_MODEL"], api_key=os.environ["TIMEWEB_AI_TOKEN"], ledger=ledger,
                input_rate=os.getenv("PAYMENTOPS_AI_INPUT_RUB_PER_MTOK", "40.50"),
                output_rate=os.getenv("PAYMENTOPS_AI_OUTPUT_RUB_PER_MTOK", "162"),
                context_limit=1_048_576,
            )
        ledger = BudgetLedger(path, allocation, int(os.environ["PAYMENTOPS_AI_LIMIT_MICROUSD"]))
        if selected == "deepseek":
            return DeepSeekProvider(api_key=os.environ["DEEPSEEK_API_KEY"], ledger=ledger)
        if selected != "openai":
            raise ModelError("provider_unavailable")
        return OpenAIProvider(
            model=os.environ["PAYMENTOPS_MODEL"], api_key=os.environ["OPENAI_API_KEY"],
            ledger=ledger,
            input_rate=os.environ["PAYMENTOPS_AI_INPUT_USD_PER_MTOK"],
            output_rate=os.environ["PAYMENTOPS_AI_OUTPUT_USD_PER_MTOK"],
            context_limit=int(os.environ["PAYMENTOPS_MODEL_CONTEXT_LIMIT"]),
        )
    except (KeyError, ArithmeticError, ValueError):
        raise ModelError("invalid_provider_config") from None
