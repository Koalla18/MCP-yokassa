"""Case-scoped tool loop. Model output may narrow the server disposition only."""
import asyncio
from collections import defaultdict
from copy import deepcopy
import json
import re
from time import monotonic

from .model import ModelError, function

READS = {
    "read_obligation": ("obligation", "estimate", "price-review", "related"),
    "read_payments": ("payment", "refund", "candidate"),
    "read_coverage": ("coverage",),
}
INCIDENTS = {"history_incomplete", "revision_conflict", "price_confirmation", "link_conflict", "ambiguous",
             "currency_conflict", "refund_review", "overpayment", "active_attempt", "status_mismatch", "inactive",
             "inactive_payment", "not_due", "paid", "partial", "unpaid", "related_stage_review", "unallocated"}
ACTIONS = {"request_payment_approval", "request_clarification", "monitor", "none"}
MISSING = {"stage_allocation", "manager_approval", "payment_status", "complete_history", "commercial_basis"}
MISSING_LABELS = {"stage_allocation": "Уточнить этап распределения", "manager_approval": "Проверить согласование",
                  "payment_status": "Проверить состояние платежа", "complete_history": "Дочитать историю",
                  "commercial_basis": "Запросить коммерческое основание"}
FALLBACK = {"collect": "request_payment_approval", "review": "request_clarification",
            "observe": "monitor", "clear": "none"}
FINISH = "propose_resolution"
INSTRUCTION = (
    "Investigate the scoped payment obligation. Use available read tools to obtain evidence before proposing "
    "a resolution. Reference only observed evidence handles. Prefer operator clarification under ambiguity. "
    "Monetary amounts are minor units. Distinguish terminal success from an active attempt. A refund never "
    "proves new debt. A customer request does not approve a price revision. For request_payment_approval "
    "report the positive outstanding amount_minor and cite every source. For all other actions use null amount. "
    "Every proposal is advisory."
)


def _packet(case):
    """Only canonical structured financial signals leave the server; arbitrary text and IDs stay local."""
    groups, refs = defaultdict(list), {}
    edges = {edge["target"]: edge["relation"] for edge in case.get("graph", {}).get("edges", [])}
    for evidence in case.get("evidence", []):
        kind = evidence["id"].partition(":")[0]
        for name, kinds in READS.items():
            if kind not in kinds:
                continue
            handle = f"e{len(refs) + 1}"
            refs[handle] = evidence["id"]
            detail = evidence["detail"]
            record = {"ref": handle, "source": kind}
            if match := re.search(r"(?:^| · )(\d{1,16}) мин\. ед\. ([A-Z]{3})\b", detail):
                record.update(amount_minor=int(match[1]), currency=match[2])
            if kind == "payment" and edges.get(evidence["id"]) in {"allocated_payment", "observed_payment"}:
                record["link"] = edges[evidence["id"]]
            if kind in {"payment", "refund"}:
                state = detail.rpartition(" · ")[2]
                if state in {"succeeded", "pending", "canceled", "waiting_for_capture"}:
                    record["status"] = state
            if kind == "estimate" and (v := re.fullmatch(r"Утверждена редакция (\d{1,8})", evidence["label"])):
                record["approved_revision"] = int(v[1])
            if kind == "coverage":
                record["complete"] = detail.endswith(" · полный")
            if kind == "obligation":
                tokens = set(detail.split(" · "))
                record["basis"] = sorted(tokens & {"active", "canceled", "completed", "full", "deposit",
                                                    "balance", "stage", "supplement"})
            groups[name].append(record)
    return groups, refs


def _basis(case):
    inv = deepcopy(case.get("investigation", {}))
    base = {
        "incident_type": case["kind"], "obligation_id": case.get("obligation_id"),
        "obligation_revision": case["revision"], "candidate_payment_ids": [], "confirmed_payment_ids": [],
        "evidence_ids": [e["id"] for e in case["evidence"]], "conflicting_evidence_ids": [],
        "missing_information": [], "current_obligation_amount_minor": case["due_minor"],
        "confirmed_allocated_amount_minor": case["paid_minor"], "outstanding_amount_minor": case["balance_minor"],
        "currency": case["currency"], "proposed_action": FALLBACK[case["disposition"]], "risk_flags": [],
        "confidence_label": "review" if case["disposition"] == "review" else "verified",
        "requires_human_review": case["disposition"] in {"collect", "review"}, "concise_explanation": case["explanation"],
    }
    return {key: inv.get(key, value) for key, value in base.items()}


def _tools(groups):
    tools = [function(name, "Read scoped " + name.removeprefix("read_") + " evidence.", {}, [])
             for name in groups]
    return tools + [function(FINISH, "Propose a non-executing disposition with observed evidence.", {
        "incident_type": {"type": "string", "enum": sorted(INCIDENTS)},
        "action": {"type": "string", "enum": sorted(ACTIONS)},
        "amount_minor": {"type": ["integer", "null"]},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "missing": {"type": "array", "items": {"type": "string", "enum": sorted(MISSING)}},
    }, ["incident_type", "action", "amount_minor", "evidence", "missing"])]


def _suggestion(args, refs, observed):
    if not isinstance(args, dict) or set(args) != {"incident_type", "action", "amount_minor", "evidence", "missing"}:
        raise ModelError("invalid_proposal")
    action, evidence, missing = args["action"], args["evidence"], args["missing"]
    kind = args["incident_type"]
    if (not isinstance(kind, str) or kind not in INCIDENTS
            or not isinstance(action, str) or action not in ACTIONS
            or not isinstance(evidence, list) or not all(isinstance(x, str) and x in observed for x in evidence)
            or not isinstance(missing, list) or not all(isinstance(x, str) and x in MISSING for x in missing)):
        raise ModelError("invalid_reference")
    amount = args["amount_minor"]
    if action == "request_payment_approval":
        if type(amount) is not int or not 0 < amount <= 10**15:
            raise ModelError("invalid_proposed_amount")
    elif amount is not None:
        raise ModelError("invalid_proposed_amount")
    return {"incident_type": kind, "proposed_action": action, "amount_minor": amount,
            "evidence_ids": [refs[x] for x in dict.fromkeys(evidence)],
            "missing_information": [MISSING_LABELS[x] for x in dict.fromkeys(missing)]}


def _proposal(inv, suggestion, refs):
    action = suggestion["proposed_action"]
    evidence, missing = suggestion["evidence_ids"], suggestion["missing_information"]
    if action != "request_clarification":
        if (action != inv["proposed_action"] or suggestion["incident_type"] != inv["incident_type"]
                or not evidence or missing):
            raise ModelError("policy_conflict")
        if action == "request_payment_approval":
            if set(evidence) != set(refs.values()):
                raise ModelError("incomplete_evidence")
            if suggestion["amount_minor"] != inv["outstanding_amount_minor"]:
                raise ModelError("amount_mismatch")
    inv["proposed_action"] = action
    inv["requires_human_review"] = action in {"request_clarification", "request_payment_approval"}
    inv["evidence_ids"] = evidence
    inv["conflicting_evidence_ids"] = [x for x in inv["conflicting_evidence_ids"] if x in inv["evidence_ids"]]
    if missing:
        inv["missing_information"] = missing
    if action == "request_clarification":
        inv["concise_explanation"] = "Требуется уточнение. " + " ".join(inv["missing_information"])
    return inv


async def investigate(case, provider=None, *, single_pass=False):
    start = monotonic()
    inv = _basis(case)
    trace = []
    usage = {"calls": 0, "input_tokens": None, "output_tokens": None,
             "estimated_microusd": None, "estimated_microrub": None, "model": None,
             "billing_currency": getattr(provider, "billing_currency", "USD") if provider else None}
    mode = "RULES"
    failure, suggestion = None, None
    if provider is not None:
        mode = "LLM_SINGLE_PASS" if single_pass else "LLM_TOOL_LOOP"
        groups, refs = _packet(case)
        observed, used = set(), set()
        # Cap the context before any paid request or tool execution.
        try:
            if len(refs) > 48:
                raise ModelError("context_limit")
            compact = {"currency": case["currency"] if re.fullmatch(r"[A-Z]{3}", case["currency"]) else None,
                       "has_obligation": case.get("obligation_id") is not None}
            if single_pass:
                compact["source_evidence"] = dict(groups)
                observed.update(refs)
            messages = [{"role": "system", "content": INSTRUCTION},
                        {"role": "user", "content": json.dumps(compact)}]
            tools = _tools({} if single_pass else groups)
            totals = dict.fromkeys(("input_tokens", "output_tokens", "estimated_microusd", "estimated_microrub"), 0)
            async with asyncio.timeout(30):
                for step in range(1 if single_pass else 4):
                    usage["calls"] += 1
                    turn = await provider.complete(deepcopy(messages), tools)
                    usage["model"] = turn.model
                    for key, previous in totals.items():
                        value = getattr(turn, key, None)
                        totals[key] = previous + value if previous is not None and value is not None else None
                    usage.update(totals)
                    if turn.name == FINISH:
                        suggestion = _suggestion(turn.args, refs, observed)
                        _proposal(inv, suggestion, refs)
                        trace.append({"tool": FINISH, "origin": "internal", "effect": "proposal_only"})
                        break
                    if single_pass or turn.name not in groups or turn.name in used or turn.args != {}:
                        raise ModelError("tool_denied")
                    used.add(turn.name)
                    reply = groups[turn.name]
                    observed.update(x["ref"] for x in reply)
                    trace.append({"tool": turn.name, "origin": "internal", "count": len(reply)})
                    call_id = f"read_{step}"
                    messages.extend([{"role": "assistant", "tool_calls": [{"id": call_id, "type": "function",
                        "function": {"name": turn.name, "arguments": "{}"}}]},
                        {"role": "tool", "tool_call_id": call_id, "content": json.dumps(reply)}])
                else:
                    raise ModelError("step_limit")
        except (ModelError, TimeoutError) as exc:
            failure = str(exc) if isinstance(exc, ModelError) else "investigation_timeout"
            if failure == "budget_exhausted":
                usage["calls"] -= 1
            elif failure in {"model_response_unavailable", "investigation_timeout"}:
                usage.update(input_tokens=None, output_tokens=None, estimated_microusd=None, estimated_microrub=None)
            inv.update(proposed_action="request_clarification", requires_human_review=True,
                       concise_explanation="Расследование передано оператору для проверки доказательств.",
                       missing_information=["Проверить доказательства по делу"])
    usage["duration_ms"] = round((monotonic() - start) * 1000)
    return {"mode": mode, "investigation": inv, "suggestion": suggestion, "trace": trace, "usage": usage, "failure": failure}
