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


def function(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}, "strict": True}}


class BudgetLedger:
    """Amounts in micro-USD. Keep reservations on ambiguous or unmetered responses."""
    def __init__(self, path, allocation, limit):
        if limit <= 0 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", allocation):
            raise ModelError("invalid_budget")
        self.path, self.allocation, self.limit = Path(path), allocation, limit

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

    def __init__(self, *, model, api_key, ledger, input_rate, output_rate, context_limit, transport=None):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", model) or not api_key:
            raise ModelError("invalid_provider_config")
        self.model, self._key, self.ledger = model, api_key, ledger
        # USD / million tokens is numerically equal to micro-USD / token.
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
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", model):
                raise ValueError()
            result = Turn(call["name"], args, model)
            usage = data.get("usage") or {}
            i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if type(i) is int and type(o) is int and 0 <= i <= self.context_limit and 0 <= o <= 512:
                result.input_tokens, result.output_tokens = i, o
                result.estimated_microusd = self._price(i, o)
                self.ledger.release(reserve - result.estimated_microusd)
            return result
        except Exception:
            raise ModelError("model_response_unavailable") from None


class DeepSeekProvider(OpenAIProvider):
    name = "DEEPSEEK"
    endpoint = "https://api.deepseek.com/chat/completions"

    def __init__(self, *, api_key, ledger, transport=None):
        super().__init__(model="deepseek-flash", api_key=api_key, ledger=ledger, input_rate="0.30",
                         output_rate="1.20", context_limit=1_048_576, transport=transport)

    def _body(self, messages, tools):
        # Provider strict mode requires the separate beta endpoint. Validate locally on stable API.
        definitions = [{"type": "function", "function": {k: v for k, v in t["function"].items() if k != "strict"}}
                       for t in tools]
        return {"model": self.model, "messages": messages, "tools": definitions, "tool_choice": "required",
                "thinking": {"type": "disabled"}, "max_tokens": 512}


def authorized_model():
    """Disabled unless the server operator explicitly configured cost and data authorization."""
    if os.getenv("PAYMENTOPS_ALLOW_PAID_AI") != "1":
        return None
    try:
        ledger = BudgetLedger(os.environ["PAYMENTOPS_AI_LEDGER"], os.environ["PAYMENTOPS_AI_ALLOCATION"],
                              int(os.environ["PAYMENTOPS_AI_LIMIT_MICROUSD"]))
        selected = os.environ["PAYMENTOPS_AI_PROVIDER"]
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
