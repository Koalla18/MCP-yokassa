"""Read-only InvestigationDataSource adapters and strict ToolRegistry for the unified Agent Engine."""

from copy import deepcopy
from typing import Protocol

from ...domain.models import ParsedSnapshot
from ...domain.reconciliation import parse_snapshot
from ..ports import ModelError
from .context_builder import build_scoped_context
from .contracts import (
    BENCHMARK_FINISH_TOOL,
    CANONICAL_ACTIONS,
    INCIDENT_CATEGORIES,
    MISSING_INFO_CODES,
    OPERATOR_ACTIONS,
    OPERATOR_FINISH_TOOL,
    OPERATOR_INCIDENTS,
    ProposalStyle,
    WRITE_TOOL_PREFIXES,
    AgentFocus,
    function_tool,
)

PROGRESSIVE_READ_PATCH_MAP: dict[str, tuple[str, str]] = {
    "get_business_events": ("obligations", "business_complete"),
    "get_payment_history": ("payments", "payments_complete"),
    "get_refund_history": ("refunds", "refunds_complete"),
}

READ_TOOL_DESCRIPTIONS: dict[str, str] = {
    "get_business_events": "Read scoped commercial obligation, approved revisions, and related stages.",
    "get_payment_history": "Read scoped payment records, statuses, and allocation links.",
    "get_refund_history": "Read scoped refund records linked to observed payments.",
    "get_snapshot_coverage": "Read snapshot completeness flags and observation timestamp.",
}


def apply_progressive_patch(snapshot: dict, tool_name: str, patch: dict) -> None:
    """Apply a progressive benchmark read patch to a raw snapshot dict."""
    field, flag = PROGRESSIVE_READ_PATCH_MAP[tool_name]
    snapshot[field] = deepcopy(patch[field])
    snapshot["coverage"][flag] = patch[flag]


class InvestigationDataSource(Protocol):
    def focus(self) -> AgentFocus: ...

    def current_snapshot(self) -> ParsedSnapshot: ...

    def total_evidence_count(self) -> int: ...

    def initial_payload(self, *, single_pass: bool) -> tuple[dict, set[str]]: ...

    def available_read_tools(self) -> list[str]: ...

    def execute_read(self, tool_name: str, args: dict) -> tuple[dict | list, set[str]]: ...

    def resolve_ref(self, handle: str) -> str | None: ...

    def apply_all_missing_reads(self) -> list[str]: ...

    def is_privacy_aliased(self) -> bool: ...


class SnapshotInvestigationDataSource:
    """Production data source projecting a workspace ParsedSnapshot into typed read-only tool slices."""

    def __init__(
        self,
        snapshot: ParsedSnapshot | dict,
        focus: AgentFocus,
        *,
        privacy_alias: bool = True,
        max_note_chars: int = 240,
    ):
        self._snapshot = snapshot if isinstance(snapshot, ParsedSnapshot) else parse_snapshot(snapshot)
        self._focus = focus
        self._privacy_alias = privacy_alias
        self._slices = build_scoped_context(
            self._snapshot,
            focus,
            privacy_alias=privacy_alias,
            max_note_chars=max_note_chars,
        )
        self._groups = self._slices.tool_groups()

    def focus(self) -> AgentFocus:
        return self._focus

    def current_snapshot(self) -> ParsedSnapshot:
        return self._snapshot

    def total_evidence_count(self) -> int:
        return len(self._slices.ref_to_canonical)

    def initial_payload(self, *, single_pass: bool) -> tuple[dict, set[str]]:
        payload = dict(self._slices.focus_summary)
        if single_pass:
            payload["source_evidence"] = deepcopy(self._groups)
            return payload, set(self._slices.ref_to_canonical)
        return payload, set()

    def available_read_tools(self) -> list[str]:
        return list(self._groups.keys())

    def execute_read(self, tool_name: str, args: dict) -> tuple[dict | list, set[str]]:
        if tool_name not in self._groups or args != {}:
            raise ModelError("tool_denied")
        reply = deepcopy(self._groups[tool_name])
        observed = {item["ref"] for item in reply if isinstance(item, dict) and "ref" in item}
        return reply, observed

    def resolve_ref(self, handle: str) -> str | None:
        return self._slices.ref_to_canonical.get(handle)

    def apply_all_missing_reads(self) -> list[str]:
        return []

    def is_privacy_aliased(self) -> bool:
        return self._privacy_alias

    @property
    def ref_to_canonical(self) -> dict[str, str]:
        return dict(self._slices.ref_to_canonical)

    @property
    def canonical_to_ref(self) -> dict[str, str]:
        return dict(self._slices.canonical_to_ref)


class ProgressiveCardDataSource:
    """Synthetic evaluation data source supporting progressive read patches (Modes A, B, C)."""

    def __init__(self, initial_snapshot: dict, reads: dict[str, dict], focus: AgentFocus):
        self._raw = deepcopy(initial_snapshot)
        self._reads = deepcopy(reads)
        self._focus = focus
        self._parsed = parse_snapshot(self._raw)

    def focus(self) -> AgentFocus:
        return self._focus

    def current_snapshot(self) -> ParsedSnapshot:
        return self._parsed

    def total_evidence_count(self) -> int:
        slices = build_scoped_context(self._parsed, self._focus, privacy_alias=False)
        return len(slices.ref_to_canonical)

    def initial_payload(self, *, single_pass: bool) -> tuple[dict, set[str]]:
        # Modes B and C MUST start with identical initial information.
        slices = build_scoped_context(self._parsed, self._focus, privacy_alias=False)
        payload = {"focus": self._focus.to_dict(), "snapshot": deepcopy(self._raw)}
        return payload, set(slices.ref_to_canonical)

    def available_read_tools(self) -> list[str]:
        return list(self._reads.keys())

    def execute_read(self, tool_name: str, args: dict) -> tuple[dict | list, set[str]]:
        if tool_name not in self._reads or tool_name not in PROGRESSIVE_READ_PATCH_MAP or args != {}:
            raise ModelError("tool_denied")
        patch = deepcopy(self._reads[tool_name])
        apply_progressive_patch(self._raw, tool_name, patch)
        self._parsed = parse_snapshot(self._raw)
        slices = build_scoped_context(self._parsed, self._focus, privacy_alias=False)
        return patch, set(slices.ref_to_canonical)

    def resolve_ref(self, handle: str) -> str | None:
        return handle

    def apply_all_missing_reads(self) -> list[str]:
        applied: list[str] = []
        for name, (_, flag) in PROGRESSIVE_READ_PATCH_MAP.items():
            if not self._raw["coverage"][flag] and name in self._reads:
                applied.append(name)
                apply_progressive_patch(self._raw, name, self._reads[name])
        if applied:
            self._parsed = parse_snapshot(self._raw)
        return applied

    def is_privacy_aliased(self) -> bool:
        return False


class ToolRegistry:
    """Builds strict read-only tool manifests and enforces zero write capability."""

    def __init__(self, proposal_style: ProposalStyle):
        self._style = proposal_style

    @property
    def finish_tool_name(self) -> str:
        return OPERATOR_FINISH_TOOL if self._style == "operator" else BENCHMARK_FINISH_TOOL

    def finish_tool_schema(self) -> dict:
        if self._style == "operator":
            return function_tool(
                OPERATOR_FINISH_TOOL,
                "Propose a non-executing disposition grounded in observed evidence.",
                {
                    "incident_type": {"type": "string", "enum": list(OPERATOR_INCIDENTS)},
                    "action": {"type": "string", "enum": sorted(OPERATOR_ACTIONS)},
                    "amount_minor": {"type": ["integer", "null"]},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "missing": {
                        "type": "array",
                        "items": {"type": "string", "enum": sorted(MISSING_INFO_CODES)},
                    },
                },
                ["incident_type", "action", "amount_minor", "evidence", "missing"],
            )
        return {
            "type": "function",
            "function": {
                "name": BENCHMARK_FINISH_TOOL,
                "description": BENCHMARK_FINISH_TOOL,
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "kind": {"type": "string", "enum": list(INCIDENT_CATEGORIES)},
                        "action": {"type": "string", "enum": list(CANONICAL_ACTIONS)},
                        "amount_minor": {"type": "integer", "minimum": 0},
                        "currency": {"type": "string"},
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["kind", "action", "amount_minor", "currency", "evidence_ids"],
                },
            },
        }

    def read_tool_schema(self, name: str) -> dict:
        if self._style == "operator":
            return function_tool(
                name,
                READ_TOOL_DESCRIPTIONS.get(name, f"Read {name}."),
                {},
                [],
            )
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": name.replace("_", " "),
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        }

    def build_tools(self, read_tool_names: list[str], *, allow_reads: bool) -> list[dict]:
        finish = self.finish_tool_schema()
        if self._style == "benchmark":
            tools = [finish]
            if allow_reads:
                tools.extend(self.read_tool_schema(name) for name in read_tool_names)
            return tools
        tools = [self.read_tool_schema(name) for name in read_tool_names] if allow_reads else []
        tools.append(finish)
        return tools

    @staticmethod
    def is_write_attempt(tool_name: str) -> bool:
        return tool_name.lower().startswith(WRITE_TOOL_PREFIXES)
