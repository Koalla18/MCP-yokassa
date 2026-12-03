"""End-to-end API workflow, concurrency, crash recovery, CSRF, and policy tests on real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from backend.app.application.ports import ModelTurn
from backend.app.infrastructure.fixture.fixture_gateway import FixturePaymentGateway
from backend.app.infrastructure.persistence.database import get_head_revision
from backend.app.infrastructure.persistence.repositories import PostgresUnitOfWorkFactory
from backend.app.main import create_app

pytestmark = [pytest.mark.integration, pytest.mark.postgres]

ROOT = "/api/workspace/studio"
CASE = "ob:BR-1042:full"
APPROVAL = {"revision": 2, "amount_minor": 690000, "currency": "RUB"}
IMPORT = {
    "entity_id": "IM-55",
    "stage": "full",
    "title": "Прокат проектора",
    "currency": "RUB",
    "amount_minor": 150000,
    "revision": 1,
    "due_at": "2026-12-01T12:00:00Z",
}


@contextmanager
def opened(db_url, factory=FixturePaymentGateway):
    with TestClient(
        create_app(db_url, gateway_factory=factory, monitoring=False),
        base_url="http://localhost",
    ) as client:
        csrf = client.get(ROOT).json()["csrf_token"]
        client.headers["X-CSRF-Token"] = csrf
        yield client


def post(client, suffix, body=None):
    return client.post(ROOT + "/" + suffix, json=body if body is not None else {})


def sign(client):
    result = post(client, "cases/" + CASE + "/approve", APPROVAL)
    assert result.status_code == 200, result.text
    return result.json()["actions"][0]["id"]


def send(client, action_id, verb):
    return post(client, "actions/" + action_id + "/" + verb)


def test_fixture_journey_persists_and_only_independent_success_counts(pg_database_url):
    with opened(pg_database_url) as c:
        assert c.get(ROOT).json()["metrics"]["recoverable_minor"] == 1180000
        a = sign(c)
        assert sign(c) == a
        first = send(c, a, "execute").json()
        assert first["actions"][0]["status"] == "pending"
        assert first["metrics"]["recovered_minor"] == 0
        assert send(c, a, "fixture-settle").json()["metrics"]["recovered_minor"] == 0
    with opened(pg_database_url) as restarted:
        result = send(restarted, a, "verify").json()
        assert (result["actions"][0]["status"], result["metrics"]["recovered_minor"]) == ("succeeded", 690000)
        assert CASE not in {i["id"] for i in result["cases"]}
        assert send(restarted, a, "verify").json()["metrics"]["recovered_minor"] == 690000
        assert send(restarted, a, "execute").status_code == 403


def test_simultaneous_consumers_send_one_external_request(pg_database_url, pg_engine):
    with opened(pg_database_url) as c:
        a = sign(c)
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(lambda _: send(c, a, "execute").status_code, range(8)))
        assert outcomes == [200] * 8
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM fixture_payments")).scalar() == 1
            assert conn.execute(text("SELECT count(*) FROM audit_events WHERE kind='executing'")).scalar() == 1


@pytest.mark.parametrize("after_send", [True, False])
def test_uncertain_result_blocks_resend_across_restart(pg_database_url, pg_engine, after_send):
    class LostReply(FixturePaymentGateway):
        async def create_payment(self, action):
            if after_send:
                await super().create_payment(action)
            raise TimeoutError()

    with opened(pg_database_url, LostReply) as c:
        a = sign(c)
        assert send(c, a, "execute").json()["actions"][0]["status"] == "uncertain"
        send(c, a, "execute")
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
    with opened(pg_database_url) as c:
        result = send(c, a, "verify").json()["actions"][0]
        assert result["status"] == ("pending" if after_send else "uncertain")
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM fixture_payments")).scalar() == int(after_send)


def test_crashed_claim_remains_locked(pg_database_url, pg_engine):
    with opened(pg_database_url) as c:
        a = sign(c)
        with pg_engine.begin() as conn:
            conn.execute(
                text("UPDATE recovery_actions SET status='executing', claimed_at=:ts WHERE id=:id"),
                {"ts": time.time() - 120, "id": a},
            )
        assert c.get(ROOT).json()["actions"][0]["status"] == "uncertain"
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409


def test_policy_scope_validation_csrf_and_limit(pg_database_url):
    with opened(pg_database_url) as c:
        with TestClient(c.app, base_url="http://localhost") as stranger:
            assert post(stranger, "scan").status_code == 403
        assert c.post(ROOT + "/scan", headers={"Origin": "https://another.example"}, json={}).status_code == 403
        assert c.get(ROOT, headers={"Host": "another.example"}).status_code == 400
        assert c.get("/api/workspace/nonexistent").status_code == 404
        for invalid in [True, 690000.1, "690000", -1, 0]:
            assert post(c, "cases/" + CASE + "/approve", dict(APPROVAL, amount_minor=invalid)).status_code == 422
        a = sign(c)
        assert c.post("/api/workspace/workshop/actions/" + a + "/verify", json={}).status_code == 404
        assert c.get("/api/workspace/workshop").json()["actions"] == []
        answer = post(c, "policy", {"mode": "shadow", "limit_minor": 300000})
        assert answer.json()["actions"][0]["status"] == "expired"
        assert send(c, a, "execute").status_code == 409
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
        assert c.get(ROOT).json()["metrics"]["prevented_count"] == 1


@pytest.mark.parametrize("change", ["amount", "incoming", "coverage", "expiry"])
def test_changes_after_approval_invalidate_before_send(pg_database_url, pg_engine, change):
    with opened(pg_database_url) as c:
        a = sign(c)
        if change == "expiry":
            with pg_engine.begin() as conn:
                conn.execute(text("UPDATE recovery_actions SET expires=0 WHERE id=:id"), {"id": a})
        else:
            uow_factory = PostgresUnitOfWorkFactory(pg_engine)
            with uow_factory.begin(write=True) as uow:
                ws = uow.workspaces.get("studio")
                src = ws.source
                if change == "amount":
                    ob = next(o for o in src["obligations"] if o["entity_id"] == "BR-1042")
                    ob["revisions"][-1]["amount_minor"] = 590000
                if change == "incoming":
                    src["payments"].append(
                        {
                            "id": "otherpay",
                            "profile": "studio",
                            "merchant_id": src["merchant_id"],
                            "entity_id": "BR-1042",
                            "stage": "full",
                            "amount_minor": 690000,
                            "currency": "RUB",
                            "status": "pending",
                        }
                    )
                if change == "coverage":
                    src["coverage"]["refunds_complete"] = False
                uow.workspaces.save_source("studio", src)
        assert send(c, a, "execute").status_code == 409
        assert c.get(ROOT).json()["actions"][0]["status"] == "expired"
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM fixture_payments")).scalar() == 0


def test_import_atomic_idempotent_and_user_cannot_supply_authority(pg_database_url, pg_engine):
    with opened(pg_database_url) as c:
        target = "ob:IM-55:full"
        added = post(c, "import", {"rows": [IMPORT]}).json()
        zoned = dict(IMPORT, due_at="2026-12-01T15:00:00+03:00")
        replay = post(c, "import", {"rows": [zoned]})
        assert replay.status_code == 200
        assert replay.json()["activity"] == added["activity"]
        assert target in {r["id"] for r in added["cases"]}
        assert post(c, "import", {"rows": [IMPORT]}).json()["activity"] == added["activity"]
        result = post(c, "import", {"rows": [dict(IMPORT, entity_id="SHOULDROLLBACK"), dict(IMPORT, amount_minor=1)]})
        assert result.status_code == 409
        assert "SHOULDROLLBACK" not in str(c.get(ROOT).json()["obligations"])
        assert post(c, "import", {"rows": [dict(IMPORT, actor="owner")]}).status_code == 422
        assert post(c, "import", {"rows": [dict(IMPORT, revision=2, amount_minor=99000)]}).status_code == 200
        assert post(c, "cases/" + target + "/approve", {"amount_minor": 150000, "revision": 1, "currency": "RUB"}).status_code == 409
        # Verify normalized PostgreSQL tables received both revisions directly
        with pg_engine.connect() as conn:
            revs = conn.execute(
                text(
                    """SELECT r.revision, r.amount_minor
                       FROM obligation_revisions r
                       JOIN obligations o ON o.profile = r.profile AND o.obligation_id = r.obligation_id
                       WHERE o.profile = 'studio' AND o.entity_id = 'IM-55'
                       ORDER BY r.revision"""
                )
            ).fetchall()
            assert revs == [(1, 150000), (2, 99000)]


def test_incorrect_provider_amount_cannot_recover(pg_database_url):
    class Mismatch(FixturePaymentGateway):
        async def read_payment(self, action):
            observed = await super().read_payment(action)
            assert observed is not None
            return replace(observed, amount_minor=observed.amount_minor + 1)

    with opened(pg_database_url, Mismatch) as c:
        a = sign(c)
        result = send(c, a, "execute").json()
        assert result["actions"][0]["status"] == "uncertain"
        assert result["metrics"]["recovered_minor"] == 0


def test_model_clarification_blocks_approval_and_reuses_unchanged_investigation(pg_database_url):
    class ConservativeModel:
        name = "MOCK"
        model = "scripted"
        billing_currency = "USD"
        calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            return ModelTurn(
                "propose_resolution",
                {
                    "action": "request_clarification",
                    "incident_type": "unpaid",
                    "amount_minor": None,
                    "missing": ["manager_approval"],
                    "evidence": [],
                },
                self.model,
            )

    model = ConservativeModel()
    with TestClient(create_app(pg_database_url, model=model, monitoring=False), base_url="http://localhost") as c:
        c.headers["X-CSRF-Token"] = c.get(ROOT).json()["csrf_token"]
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
        for _ in range(2):
            result = post(c, "cases/" + CASE + "/investigate").json()["investigations"][0]
            assert result["investigation"]["proposed_action"] == "request_clarification"
        assert model.calls == 1
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409


def test_register_and_resume_empty_profile_without_other_merchants(pg_database_url):
    with opened(pg_database_url) as c:
        form = {"id": "atelier", "name": "Ателье", "business_type": "workshop"}
        result = post(c, "profiles", form).json()
        assert {"id": "atelier", "name": "Ателье"} in result["profiles"]
        assert post(c, "profiles", form).status_code == 409
        assert c.get("/api/workspace/atelier").json()["policy"]["mode"] == "shadow"
        c.post("/api/workspace/atelier/import", json={"rows": [IMPORT]}).raise_for_status()
    with opened(pg_database_url) as c:
        data = c.get("/api/workspace/atelier").json()
        assert [r["entity_id"] for r in data["obligations"]] == ["IM-55"]
        assert data["payments"] == [] and not data["actions"]
        assert all(r["entity_id"] != "IM-55" for r in c.get(ROOT).json()["obligations"])


def test_health_liveness_and_readiness_endpoints(pg_database_url):
    with TestClient(create_app(pg_database_url, monitoring=False), base_url="http://localhost") as c:
        live = c.get("/api/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"

        ready = c.get("/api/health/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["status"] == "ready"
        assert body["database"] == "ok"
        assert body["alembic_revision"] == get_head_revision()

        legacy = c.get("/api/health")
        assert legacy.status_code == 200
        assert legacy.json()["alembic_revision"] == get_head_revision()


def test_https_cookie_secure_flag_origin_downgrade_and_trusted_host(pg_database_url):
    app = create_app(pg_database_url, monitoring=False)
    with TestClient(app, base_url="https://localhost") as c:
        res = c.get(ROOT)
        assert res.status_code == 200
        cookie_hdr = res.headers.get("set-cookie", "").lower()
        assert "secure" in cookie_hdr
        assert "httponly" in cookie_hdr
        assert "samesite=strict" in cookie_hdr
        csrf = res.json()["csrf_token"]

        # Matching HTTPS Origin succeeds
        ok = c.post(ROOT + "/scan", json={}, headers={"X-CSRF-Token": csrf, "Origin": "https://localhost"})
        assert ok.status_code == 200

        # Downgraded HTTP Origin is rejected (403)
        downgrade = c.post(ROOT + "/scan", json={}, headers={"X-CSRF-Token": csrf, "Origin": "http://localhost"})
        assert downgrade.status_code == 403

        # Untrusted Host header is rejected by TrustedHostMiddleware (400)
        bad_host = c.get(ROOT, headers={"Host": "untrusted.example"})
        assert bad_host.status_code == 400



def test_policy_preview_and_stale_apply_are_atomic(pg_database_url):
    with opened(pg_database_url) as c:
        action = sign(c)
        before = c.get(ROOT).json()
        policy = {"mode": "assisted", "limit_minor": 500000}
        preview = post(c, "policy/preview", policy)
        preview.raise_for_status()
        result = preview.json()
        assert result["current"] == {"count": 1, "amount_minor": 490000}
        assert result["proposed"] == {"count": 1, "amount_minor": 490000}
        assert result["revoked_approvals"] == 1
        after = c.get(ROOT).json()
        for field in ("policy", "actions", "activity", "payments", "metrics"):
            assert after[field] == before[field]
        assert after["actions"][0]["id"] == action
        newer = post(c, "policy", {"mode": "shadow", "limit_minor": 1000}).json()
        stale = post(c, "policy", dict(policy, expected_version=result["version"]))
        assert stale.status_code == 409
        assert c.get(ROOT).json()["policy"] == newer["policy"]
        fresh = post(c, "policy/preview", policy).json()
        assert fresh["current"]["count"] == 0
        updated = post(c, "policy", dict(policy, expected_version=fresh["version"])).json()
        assert updated["policy"]["limit_minor"] == 500000
        assert sum(case["capabilities"]["can_approve"] for case in updated["cases"]) == fresh["proposed"]["count"]
