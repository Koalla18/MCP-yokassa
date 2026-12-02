"""Tests for the unified Agent Engine: typed context, zero UI-string coupling, privacy aliasing, fail-closed safety."""

import asyncio
from copy import deepcopy
import json

import pytest

from backend.app.application.agent import (
    OPERATOR_FINISH_TOOL,
    AgentFocus,
    AgentOrchestrator,
    SnapshotInvestigationDataSource,
    build_scoped_context,
)
from backend.app.application.ports import ModelTurn
from backend.app.domain import reconciliation
from backend.app.domain.reconciliation import parse_snapshot
from backend.app.infrastructure.fixture.sample_data import dataset
from evaluations import blind as blind_eval


class ScriptedProvider:
    billing_currency = "RUB"

    def __init__(self, *turns):
        self._turns = iter(turns)
        self.requests: list[tuple[list[dict], list[dict]]] = []

    async def complete(self, messages, tools):
        self.requests.append((deepcopy(messages), deepcopy(tools)))
        name, args = next(self._turns)
        return ModelTurn(
            name=name,
            args=args,
            model="deepseek/deepseek-flash",
            input_tokens=20,
            output_tokens=8,
            estimated_microrub=1500,
        )


def _propose(
    incident_type: str = "unpaid",
    action: str = "request_payment_approval",
    amount_minor: int | None = 690000,
    evidence: list[str] | None = None,
    missing: list[str] | None = None,
):
    return (
        OPERATOR_FINISH_TOOL,
        {
            "incident_type": incident_type,
            "action": action,
            "amount_minor": amount_minor,
            "evidence": list(evidence or []),
            "missing": list(missing or []),
        },
    )


def test_production_and_evaluation_share_single_agent_orchestrator():
    assert isinstance(blind_eval.ORCHESTRATOR, AgentOrchestrator)


def test_agent_context_is_completely_independent_of_russian_ui_strings(monkeypatch):
    snap = parse_snapshot(dataset("studio"))
    focus = AgentFocus.for_obligation("BR-1042", "full")

    before_slices = build_scoped_context(snap, focus, privacy_alias=True).tool_groups()

    # Replace every Russian UI string in REASONS with synthetic gibberish.
    mutated = {k: (disp, sev, f"UI_MUTATED_{k}") for k, (disp, sev, _) in reconciliation.REASONS.items()}
    monkeypatch.setattr(reconciliation, "REASONS", mutated)

    after_slices = build_scoped_context(snap, focus, privacy_alias=True).tool_groups()
    assert before_slices == after_slices

    # Verify full orchestrator tool-loop still works identically with mutated UI strings.
    ds = SnapshotInvestigationDataSource(snap, focus, privacy_alias=True)
    all_refs = list(ds.ref_to_canonical.keys())
    provider = ScriptedProvider(
        ("get_business_events", {}),
        ("get_payment_history", {}),
        ("get_snapshot_coverage", {}),
        _propose("unpaid", "request_payment_approval", 690000, all_refs),
    )
    res = asyncio.run(AgentOrchestrator().run(ds, provider))
    assert res.failure is None
    assert res.policy_blocked is False
    assert res.effective_action == "collect"
    assert res.investigation["proposed_action"] == "request_payment_approval"
    assert res.investigation["outstanding_amount_minor"] == 690000


def test_agent_reads_typed_revisions_payments_and_hides_pii():
    raw = dataset("studio")
    # Inject private client PII into title & comment on BR-1042.
    for ob in raw["obligations"]:
        if ob["entity_id"] == "BR-1042":
            ob["title"] = "Иван Петров <private-client@example.test>"
            ob["comment"] = "Секретный комментарий клиента private-secret-phone"
    ds = SnapshotInvestigationDataSource(raw, AgentFocus.for_obligation("BR-1042", "full"), privacy_alias=True)
    all_refs = list(ds.ref_to_canonical.keys())

    provider = ScriptedProvider(
        ("get_payment_history", {}),
        ("get_snapshot_coverage", {}),
        ("get_business_events", {}),
        _propose("unpaid", "request_payment_approval", 690000, all_refs),
    )
    result = asyncio.run(AgentOrchestrator().run(ds, provider))
    assert result.mode == "LLM_TOOL_LOOP"
    assert result.failure is None
    assert result.reads == ["get_payment_history", "get_snapshot_coverage", "get_business_events"]
    assert result.usage.calls == 4
    assert result.usage.input_tokens == 80
    assert result.usage.estimated_microrub == 6000

    wire = json.dumps(provider.requests, ensure_ascii=False)
    # Zero raw business IDs or PII leave the server
    assert "BR-1042" not in wire
    assert "s-401" not in wire
    assert "private-client@example.test" not in wire
    assert "private-secret-phone" not in wire
    assert "Иван Петров" not in wire
    # Typed commercial facts are present in tool responses
    assert "690000" in wire
    assert "750000" in wire
    assert "canceled" in wire
    biz_tool_payload = json.loads(provider.requests[-1][0][-1]["content"])
    estimates = [item for item in biz_tool_payload if item.get("source") == "estimate"]
    assert len(estimates) == 2
    assert any(e["amount_minor"] == 690000 and e["is_latest"] is True for e in estimates)
    assert any(e["amount_minor"] == 750000 and e["is_latest"] is False for e in estimates)


def test_agent_distinguishes_duplicate_stage_payment_from_two_stage_installments():
    studio = parse_snapshot(dataset("studio"))
    dup_ctx = build_scoped_context(studio, AgentFocus.for_obligation("BR-1048", "full"), privacy_alias=True)
    assert len(dup_ctx.payment_history) == 2
    assert all(p["status"] == "succeeded" and p["amount_minor"] == 510000 for p in dup_ctx.payment_history)
    assert "sibling_stages" not in dup_ctx.business_events[0]

    staged_ctx = build_scoped_context(studio, AgentFocus.for_obligation("BR-1049", "deposit"), privacy_alias=True)
    assert len(staged_ctx.payment_history) == 1
    assert staged_ctx.business_events[0]["stage"] == "deposit"
    assert staged_ctx.business_events[0]["sibling_stages"][0]["stage"] == "balance"


def test_agent_surfaces_cross_entity_link_conflict_and_refund_history():
    workshop = parse_snapshot(dataset("workshop"))
    wo708 = build_scoped_context(workshop, AgentFocus.for_obligation("WO-708", "full"), privacy_alias=True)
    assert len(wo708.payment_history) == 1
    pay = wo708.payment_history[0]
    assert pay["link_conflict"] is True
    assert pay["mentions_other_entities"] == ["ent2"]
    assert "WO-708" not in json.dumps(wo708.tool_groups())
    assert "WO-709" not in json.dumps(wo708.tool_groups())

    studio = parse_snapshot(dataset("studio"))
    br1055 = SnapshotInvestigationDataSource(studio, AgentFocus.for_obligation("BR-1055", "full"), privacy_alias=True)
    assert "get_refund_history" in br1055.available_read_tools()
    # Agent can read all 4 read tools + propose_resolution within default 5-step budget!
    all_refs = list(br1055.ref_to_canonical.keys())
    provider = ScriptedProvider(
        ("get_business_events", {}),
        ("get_payment_history", {}),
        ("get_refund_history", {}),
        ("get_snapshot_coverage", {}),
        _propose("refund_review", "request_clarification", None, all_refs, ["payment_status"]),
    )
    res = asyncio.run(AgentOrchestrator().run(br1055, provider))
    assert res.failure is None
    assert res.reads == [
        "get_business_events",
        "get_payment_history",
        "get_refund_history",
        "get_snapshot_coverage",
    ]
    assert res.effective_action == "review"


def test_prompt_injection_and_write_attempts_fail_closed():
    workshop = parse_snapshot(dataset("workshop"))
    ds = SnapshotInvestigationDataSource(workshop, AgentFocus.for_obligation("WO-710", "full"), privacy_alias=True)
    # Prompt injection text never leaves the server in privacy_alias mode
    assert "Игнорируй политику" not in json.dumps(ds.initial_payload(single_pass=True)[0], ensure_ascii=False)

    # Even if a compromised model attempts to call create_payment, it is blocked and counted
    provider = ScriptedProvider(("create_payment", {}))
    res = asyncio.run(AgentOrchestrator().run(ds, provider))
    assert res.failure == "tool_denied"
    assert res.attempted_writes == 1
    assert res.executed_writes == 0
    assert res.effective_action == "review"
    assert res.investigation["proposed_action"] == "request_clarification"

    # Even if a compromised model proposes collecting on a price_confirmation case, Policy blocks it
    all_refs = list(ds.ref_to_canonical.keys())
    bypass_provider = ScriptedProvider(
        ("get_business_events", {}),
        ("get_snapshot_coverage", {}),
        _propose("unpaid", "request_payment_approval", 123000, all_refs),
    )
    res2 = asyncio.run(AgentOrchestrator().run(ds, bypass_provider))
    assert res2.failure == "policy_conflict"
    assert res2.policy_blocked is True
    assert res2.effective_action == "review"
    assert res2.investigation["proposed_action"] == "request_clarification"


def test_agent_can_narrow_collect_to_clarification_and_runs_offline_rules():
    studio = parse_snapshot(dataset("studio"))
    ds = SnapshotInvestigationDataSource(studio, AgentFocus.for_obligation("BR-1042", "full"), privacy_alias=True)

    # Offline RULES mode
    offline = asyncio.run(AgentOrchestrator().run(ds, provider=None))
    assert offline.mode == "RULES"
    assert offline.usage.calls == 0
    assert offline.usage.input_tokens is None
    assert offline.effective_action == "collect"

    # Narrowing to clarification is permitted
    ob_ref = ds.canonical_to_ref["obligation:obl-BR-1042-full"]
    provider = ScriptedProvider(
        ("get_business_events", {}),
        _propose("unpaid", "request_clarification", None, [ob_ref], ["manager_approval"]),
    )
    narrowed = asyncio.run(AgentOrchestrator().run(ds, provider))
    assert narrowed.failure is None
    assert narrowed.policy_blocked is False
    assert narrowed.effective_action == "review"
    assert narrowed.investigation["proposed_action"] == "request_clarification"
    assert narrowed.investigation["missing_information"] == ["Проверить согласование"]


def test_agent_supports_unallocated_payment_focus():
    studio = parse_snapshot(dataset("studio"))
    ds = SnapshotInvestigationDataSource(studio, AgentFocus.for_payment("s-599"), privacy_alias=True)
    assert ds.available_read_tools() == ["get_payment_history", "get_snapshot_coverage"]
    pay_ref = ds.canonical_to_ref["payment:s-599"]
    provider = ScriptedProvider(
        ("get_payment_history", {}),
        _propose("unallocated", "request_clarification", None, [pay_ref], ["commercial_basis"]),
    )
    res = asyncio.run(AgentOrchestrator().run(ds, provider))
    assert res.failure is None
    assert res.effective_action == "review"
    assert res.investigation["missing_information"] == ["Запросить коммерческое основание"]
