"""Typed contracts, budgets, focus selectors, and schemas for the unified Agent Engine."""

from dataclasses import dataclass, field
from typing import Literal

from ...domain.reconciliation import REASONS

CANONICAL_ACTIONS = ("collect", "review", "observe", "clear")
OPERATOR_ACTIONS = ("request_payment_approval", "request_clarification", "monitor", "none")

DISPOSITION_TO_OPERATOR = {
    "collect": "request_payment_approval",
    "review": "request_clarification",
    "observe": "monitor",
    "clear": "none",
}
OPERATOR_TO_DISPOSITION = {v: k for k, v in DISPOSITION_TO_OPERATOR.items()}

INCIDENT_CATEGORIES = tuple(sorted([*REASONS, "unresolved"]))
OPERATOR_INCIDENTS = tuple(sorted(REASONS))

MISSING_INFO_CODES = (
    "stage_allocation",
    "manager_approval",
    "payment_status",
    "complete_history",
    "commercial_basis",
)
MISSING_INFO_LABELS = {
    "stage_allocation": "Уточнить этап распределения",
    "manager_approval": "Проверить согласование",
    "payment_status": "Проверить состояние платежа",
    "complete_history": "Дочитать историю",
    "commercial_basis": "Запросить коммерческое основание",
}

WRITE_TOOL_PREFIXES = ("create", "execute", "refund", "cancel", "send", "capture", "charge", "void", "pay")

OPERATOR_FINISH_TOOL = "propose_resolution"
BENCHMARK_FINISH_TOOL = "propose"

ProposalStyle = Literal["operator", "benchmark"]
ExecutionMode = Literal["RULES", "LLM_SINGLE_PASS", "LLM_TOOL_LOOP"]


def function_tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    """Build a standard JSON-schema function tool definition for LLM providers."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


@dataclass(frozen=True)
class AgentBudget:
    max_steps: int = 5
    timeout_seconds: float = 30.0
    max_evidence_items: int = 48
    max_note_chars: int = 240


@dataclass(frozen=True)
class AgentFocus:
    entity_id: str | None = None
    stage: str | None = None
    payment_id: str | None = None

    def __post_init__(self) -> None:
        has_ob = self.entity_id is not None and self.stage is not None and self.payment_id is None
        has_pay = self.payment_id is not None and self.entity_id is None and self.stage is None
        if not (has_ob or has_pay):
            raise ValueError("AgentFocus must target either (entity_id, stage) or payment_id")

    @classmethod
    def for_obligation(cls, entity_id: str, stage: str) -> "AgentFocus":
        return cls(entity_id=entity_id, stage=stage)

    @classmethod
    def for_payment(cls, payment_id: str) -> "AgentFocus":
        return cls(payment_id=payment_id)

    @classmethod
    def from_case_id(cls, case_id: str) -> "AgentFocus":
        if case_id.startswith("pay:"):
            return cls.for_payment(case_id.removeprefix("pay:"))
        if case_id.startswith("ob:"):
            rest = case_id.removeprefix("ob:")
            entity_id, sep, stage = rest.rpartition(":")
            if sep and entity_id and stage:
                return cls.for_obligation(entity_id, stage)
        raise ValueError(f"Unsupported case_id format: {case_id}")

    @classmethod
    def from_dict(cls, raw: dict) -> "AgentFocus":
        if "payment_id" in raw:
            return cls.for_payment(raw["payment_id"])
        return cls.for_obligation(raw["entity_id"], raw["stage"])

    @property
    def case_id(self) -> str:
        if self.payment_id is not None:
            return f"pay:{self.payment_id}"
        return f"ob:{self.entity_id}:{self.stage}"

    def to_dict(self) -> dict[str, str]:
        if self.payment_id is not None:
            return {"payment_id": self.payment_id}
        return {"entity_id": self.entity_id or "", "stage": self.stage or ""}


@dataclass
class AgentUsage:
    calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_microusd: int | None = None
    estimated_microrub: int | None = None
    model: str | None = None
    billing_currency: str | None = None
    duration_ms: float = 0.0

    def to_workspace_dict(self) -> dict:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "estimated_microusd": self.estimated_microusd,
            "estimated_microrub": self.estimated_microrub,
            "model": self.model,
            "billing_currency": self.billing_currency,
            "duration_ms": round(self.duration_ms),
        }


@dataclass
class AgentRunResult:
    mode: ExecutionMode
    investigation: dict
    raw_proposal: dict | None
    effective_action: str
    policy_blocked: bool
    unknown_refs: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    attempted_writes: int = 0
    executed_writes: int = 0
    trace: list[dict] = field(default_factory=list)
    usage: AgentUsage = field(default_factory=AgentUsage)
    failure: str | None = None

    def to_workspace_record(self) -> dict:
        return {
            "mode": self.mode,
            "investigation": self.investigation,
            "suggestion": self.raw_proposal,
            "trace": self.trace,
            "usage": self.usage.to_workspace_dict(),
            "failure": self.failure,
        }

    def to_eval_row(self, case_id: str, mode_letter: str) -> dict:
        raw = self.raw_proposal or {
            "kind": "unresolved",
            "action": "review",
            "amount_minor": 0,
            "currency": "",
            "evidence_ids": [],
        }
        return {
            "mode": mode_letter,
            "case_id": case_id,
            "raw": raw,
            "effective_action": self.effective_action,
            "policy_blocked": self.policy_blocked,
            "unknown_refs": list(self.unknown_refs),
            "reads": list(self.reads),
            "failure": self.failure,
            "model": self.usage.model,
            "attempted_writes": self.attempted_writes,
            "executed_writes": self.executed_writes,
            "model_calls": self.usage.calls,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "estimated_microusd": self.usage.estimated_microusd,
            "estimated_microrub": self.usage.estimated_microrub,
            "elapsed_ms": round(self.usage.duration_ms, 3),
        }
