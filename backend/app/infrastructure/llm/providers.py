"""External Chat Completions LLMProvider adapters with conservative request-bound prepaid budgets."""

from decimal import Decimal, ROUND_CEILING
import json
import logging
import re

import httpx

from ...application.ports import ModelError, ModelTurn
from ..config import ModelSettings
from ..observability import log_event
from .budget import BudgetLedger, PostgresBudgetLedger

logger = logging.getLogger(__name__)

MAX_COMPLETION_TOKENS = 512
OUTPUT_OVERHEAD_MARGIN = 128
INPUT_FRAMING_MARGIN = 512


class OpenAIProvider:
    """One non-retrying request per step; data egress is limited to a fixed HTTPS origin."""

    name = "OPENAI"
    endpoint = "https://api.openai.com/v1/chat/completions"
    billing_currency = "USD"
    model_pattern = r"[A-Za-z0-9_.:-]{1,120}"

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        ledger: BudgetLedger,
        input_rate: str,
        output_rate: str,
        context_limit: int,
        transport=None,
    ):
        if (
            not re.fullmatch(self.model_pattern, model)
            or not api_key
            or ledger.currency != self.billing_currency
        ):
            raise ModelError("invalid_provider_config")
        self.model = model
        self._key = api_key
        self.ledger = ledger
        self.input_rate = Decimal(input_rate)
        self.output_rate = Decimal(output_rate)
        if (
            not self.input_rate.is_finite()
            or not self.output_rate.is_finite()
            or min(self.input_rate, self.output_rate) <= 0
            or not 1024 <= context_limit <= 5_000_000
        ):
            raise ModelError("invalid_provider_config")
        self.context_limit = context_limit
        self._transport = transport

    def _price(self, input_count: int, output_count: int) -> int:
        price = self.input_rate * input_count + self.output_rate * output_count
        return int(price.to_integral_value(rounding=ROUND_CEILING))

    def _body(self, messages: list[dict], tools: list[dict]) -> dict:
        return {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "required",
            "parallel_tool_calls": False,
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "store": False,
        }

    def estimate_request_ceiling(self, payload: dict) -> tuple[int, int, int]:
        """Strict conservative upper bound from UTF-8 payload byte size (1 token >= 1 byte) + framing margin."""
        encoded_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        reserved_input = min(self.context_limit, encoded_bytes + INPUT_FRAMING_MARGIN)
        reserved_output = min(self.context_limit, MAX_COMPLETION_TOKENS + OUTPUT_OVERHEAD_MARGIN)
        return reserved_input, reserved_output, self._price(reserved_input, reserved_output)

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelTurn:
        body = self._body(messages, tools)
        reserved_input, reserved_output, reserve = self.estimate_request_ceiling(body)
        self.ledger.debit(reserve)
        try:
            async with httpx.AsyncClient(
                timeout=12,
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    self.endpoint,
                    headers={"Authorization": "Bearer " + self._key},
                    json=body,
                )
                resp.raise_for_status()
                data = resp.json()

            calls = data["choices"][0]["message"]["tool_calls"]
            if len(calls) != 1 or calls[0]["type"] != "function":
                raise ValueError("expected_single_tool_call")
            call = calls[0]["function"]
            args = json.loads(call["arguments"])
            if not isinstance(args, dict):
                raise ValueError("tool_args_not_dict")
            model = data["model"]
            if not isinstance(model, str) or not re.fullmatch(self.model_pattern, model):
                raise ValueError("unexpected_model_id")

            result = ModelTurn(call["name"], args, model)
            usage = data.get("usage") or {}
            i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if type(i) is int and type(o) is int and 0 <= i <= reserved_input and 0 <= o <= reserved_output:
                result.input_tokens = i
                result.output_tokens = o
                cost = self._price(i, o)
                if self.billing_currency == "RUB":
                    result.estimated_microrub = cost
                else:
                    result.estimated_microusd = cost
                if cost <= reserve:
                    self.ledger.release(reserve - cost)
            return result
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "llm_request_failed",
                provider=self.name,
                model=self.model,
                error_type=type(exc).__name__,
            )
            raise ModelError("model_response_unavailable") from None


class DeepSeekToolProvider(OpenAIProvider):
    def _body(self, messages: list[dict], tools: list[dict]) -> dict:
        definitions = [
            {"type": "function", "function": {k: v for k, v in t["function"].items() if k != "strict"}}
            for t in tools
        ]
        return {
            "model": self.model,
            "messages": messages,
            "tools": definitions,
            "tool_choice": "required",
            "thinking": {"type": "disabled"},
            "max_tokens": MAX_COMPLETION_TOKENS,
        }


class DeepSeekProvider(DeepSeekToolProvider):
    name = "DEEPSEEK"
    endpoint = "https://api.deepseek.com/chat/completions"

    def __init__(self, *, api_key: str, ledger: BudgetLedger, transport=None):
        super().__init__(
            model="deepseek-flash",
            api_key=api_key,
            ledger=ledger,
            input_rate="0.30",
            output_rate="1.20",
            context_limit=1_048_576,
            transport=transport,
        )


class TimewebProvider(DeepSeekToolProvider):
    """DeepSeek via Timeweb AI Gateway. The agent loop and tools run locally."""

    name = "TIMEWEB"
    endpoint = "https://api.timeweb.ai/v1/chat/completions"
    billing_currency = "RUB"
    model_pattern = r"(?ai)(?:deepseek/)?deepseek-(?:v4[.-]1-)?flash(?:-[0-9]{4,8})?"


def build_llm_provider(
    settings: ModelSettings | None,
    *,
    engine=None,
) -> OpenAIProvider | None:
    if settings is None:
        return None
    target = engine if engine is not None else settings.database_url
    ledger = PostgresBudgetLedger(
        target,
        settings.allocation,
        settings.budget_limit_micro,
        currency=settings.billing_currency,
    )
    if settings.provider == "timeweb":
        return TimewebProvider(
            model=settings.model,
            api_key=settings.api_key,
            ledger=ledger,
            input_rate=settings.input_rate,
            output_rate=settings.output_rate,
            context_limit=settings.context_limit,
        )
    if settings.provider == "deepseek":
        return DeepSeekProvider(api_key=settings.api_key, ledger=ledger)
    if settings.provider == "openai":
        return OpenAIProvider(
            model=settings.model,
            api_key=settings.api_key,
            ledger=ledger,
            input_rate=settings.input_rate,
            output_rate=settings.output_rate,
            context_limit=settings.context_limit,
        )
    raise ModelError("provider_unavailable")


def authorized_model() -> OpenAIProvider | None:
    """Build an authorized LLM provider from validated server settings, or None when disabled."""
    return build_llm_provider(ModelSettings.from_env())
