"""Thin async FastAPI routes delegating all work to Application Use Cases."""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ...application.dto import (
    ApproveActionCommand,
    CreateProfileCommand,
    ExecuteActionCommand,
    ImportBusinessDataCommand,
    ImportObligationRow,
    RejectActionCommand,
    UpdatePolicyCommand,
)
from .auth import ActorSession
from .schemas import Approval, Body, BusinessImport, NewProfile, PolicyChange, PolicyPreview


def build_router(container, session_dep) -> APIRouter:
    router = APIRouter()
    base = "/api/workspace/{profile}"

    @router.get("/api/health/live")
    def health_live():
        return container.liveness()

    @router.get("/api/health/ready")
    def health_ready():
        ready, payload = container.readiness()
        return JSONResponse(status_code=200 if ready else 503, content=payload)

    @router.get("/api/health")
    def health():
        return container.health()

    @router.get("/api/config")
    def config():
        return container.config()

    @router.get(base)
    def workspace(profile: str, actor: ActorSession = Depends(session_dep)):
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/scan")
    async def run_scan(profile: str, body: Body, actor: ActorSession = Depends(session_dep)):
        await container.scan_business_payments.execute(profile, automatic=False)
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/policy/preview")
    def preview_policy(profile: str, body: PolicyPreview, actor: ActorSession = Depends(session_dep)):
        return container.get_overview.preview_policy(UpdatePolicyCommand(profile, body.mode, body.limit_minor))

    @router.post(base + "/policy")
    def set_policy(profile: str, body: PolicyChange, actor: ActorSession = Depends(session_dep)):
        container.update_policy.execute(
            UpdatePolicyCommand(profile, body.mode, body.limit_minor, body.expected_version)
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/profiles")
    def add_profile(profile: str, body: NewProfile, actor: ActorSession = Depends(session_dep)):
        container.create_profile.execute(
            CreateProfileCommand(
                current_profile=profile,
                profile_id=body.id,
                display_name=body.name,
                business_type=body.business_type,
            )
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/import")
    def business_import(profile: str, body: BusinessImport, actor: ActorSession = Depends(session_dep)):
        rows = tuple(
            ImportObligationRow(
                entity_id=r.entity_id,
                title=r.title,
                stage=r.stage,
                amount_minor=r.amount_minor,
                currency=r.currency,
                due_at=r.due_at,
                earliest_payment_at=r.earliest_payment_at,
                revision=r.revision,
            )
            for r in body.rows
        )
        container.import_business_data.execute(
            ImportBusinessDataCommand(profile=profile, rows=rows, principal=actor.principal)
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/cases/{case_id}/approve")
    async def sign(profile: str, case_id: str, body: Approval, actor: ActorSession = Depends(session_dep)):
        await container.approve_action.execute(
            ApproveActionCommand(
                profile=profile,
                case_id=case_id,
                revision=body.revision,
                amount_minor=body.amount_minor,
                currency=body.currency,
                principal=actor.principal,
            )
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/actions/{action_id}/execute")
    async def send(profile: str, action_id: str, body: Body, actor: ActorSession = Depends(session_dep)):
        await container.execute_action.execute(
            ExecuteActionCommand(profile=profile, action_id=action_id, principal=actor.principal)
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/actions/{action_id}/verify")
    async def check(profile: str, action_id: str, body: Body, actor: ActorSession = Depends(session_dep)):
        await container.verify_payment.execute(profile, action_id)
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/actions/{action_id}/reject")
    def reject(profile: str, action_id: str, body: Body, actor: ActorSession = Depends(session_dep)):
        container.reject_action.execute(
            RejectActionCommand(profile=profile, action_id=action_id, principal=actor.principal)
        )
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/actions/{action_id}/fixture-settle")
    async def buyer(profile: str, action_id: str, body: Body, actor: ActorSession = Depends(session_dep)):
        await container.settle_fixture_payment.execute(profile, action_id)
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    @router.post(base + "/cases/{case_id}/investigate")
    async def investigate_case(profile: str, case_id: str, body: Body, actor: ActorSession = Depends(session_dep)):
        await container.investigate_incident.execute(profile, case_id)
        return container.get_overview.execute(profile, csrf_token=actor.csrf_token)

    return router
