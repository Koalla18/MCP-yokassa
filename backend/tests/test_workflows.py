from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json
import time

from fastapi.testclient import TestClient
import pytest

from backend.app.application.ports import ModelTurn
from backend.app.domain.policy import canonical_encode as encode
from backend.app.infrastructure.fixture.fixture_gateway import FixturePaymentGateway
from backend.app.infrastructure.persistence.sqlite import sqlite_transaction as transaction
from backend.app.main import create_app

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
def opened(path, factory=FixturePaymentGateway):
    with TestClient(
        create_app(path, gateway_factory=factory, monitoring=False),
        base_url="http://localhost",
    ) as client:
        csrf = client.get(ROOT).json()["csrf_token"]
        client.headers["X-CSRF-Token"] = csrf
        yield client


@pytest.fixture
def path(tmp_path):
    return tmp_path / "ops.sqlite"


def post(client, suffix, body=None):
    return client.post(ROOT + "/" + suffix, json=body if body is not None else {})


def sign(client):
    result = post(client, "cases/" + CASE + "/approve", APPROVAL)
    assert result.status_code == 200, result.text
    return result.json()["actions"][0]["id"]


def send(client, action_id, verb):
    return post(client, "actions/" + action_id + "/" + verb)


def test_fixture_journey_persists_and_only_independent_success_counts(path):
    with opened(path) as c:
        assert c.get(ROOT).json()["metrics"]["recoverable_minor"] == 1180000
        a = sign(c)
        assert sign(c) == a
        first = send(c, a, "execute").json()
        assert first["actions"][0]["status"] == "pending"
        assert first["metrics"]["recovered_minor"] == 0
        assert send(c, a, "fixture-settle").json()["metrics"]["recovered_minor"] == 0
    with opened(path) as restarted:
        result = send(restarted, a, "verify").json()
        assert (result["actions"][0]["status"], result["metrics"]["recovered_minor"]) == ("succeeded", 690000)
        assert CASE not in {i["id"] for i in result["cases"]}
        assert send(restarted, a, "verify").json()["metrics"]["recovered_minor"] == 690000
        assert send(restarted, a, "execute").status_code == 403


def test_simultaneous_consumers_send_one_external_request(path):
    with opened(path) as c:
        a = sign(c)
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(lambda _: send(c, a, "execute").status_code, range(8)))
        assert outcomes == [200] * 8
        with transaction(path) as db:
            assert db.execute("SELECT count(*) FROM fixture_provider").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM activity WHERE kind='executing'").fetchone()[0] == 1


@pytest.mark.parametrize("after_send", [True, False])
def test_uncertain_result_blocks_resend_across_restart(path, after_send):
    class LostReply(FixturePaymentGateway):
        async def create_payment(self, action):
            if after_send:
                await super().create_payment(action)
            raise TimeoutError()

    with opened(path, LostReply) as c:
        a = sign(c)
        assert send(c, a, "execute").json()["actions"][0]["status"] == "uncertain"
        send(c, a, "execute")
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
    with opened(path) as c:
        result = send(c, a, "verify").json()["actions"][0]
        assert result["status"] == ("pending" if after_send else "uncertain")
        with transaction(path) as db:
            assert db.execute("SELECT count(*) FROM fixture_provider").fetchone()[0] == int(after_send)


def test_crashed_claim_remains_locked(path):
    with opened(path) as c:
        a = sign(c)
        with transaction(path, write=True) as db:
            db.execute("UPDATE actions SET status='executing',claimed_at=? WHERE id=?", (time.time() - 120, a))
        assert c.get(ROOT).json()["actions"][0]["status"] == "uncertain"
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409


def test_policy_scope_validation_csrf_and_limit(path):
    with opened(path) as c:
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
def test_changes_after_approval_invalidate_before_send(path, change):
    with opened(path) as c:
        a = sign(c)
        with transaction(path, write=True) as db:
            src = json.loads(db.execute("SELECT source FROM workspaces WHERE profile='studio'").fetchone()[0])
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
            if change == "expiry":
                db.execute("UPDATE actions SET expires=0 WHERE id=?", (a,))
            db.execute("UPDATE workspaces SET source=? WHERE profile='studio'", (encode(src),))
        assert send(c, a, "execute").status_code == 409
        assert c.get(ROOT).json()["actions"][0]["status"] == "expired"
        with transaction(path) as db:
            assert db.execute("SELECT count(*) FROM fixture_provider").fetchone()[0] == 0


def test_import_atomic_idempotent_and_user_cannot_supply_authority(path):
    with opened(path) as c:
        target = "ob:IM-55:full"
        added = post(c, "import", {"rows": [IMPORT]}).json()
        assert target in {r["id"] for r in added["cases"]}
        assert post(c, "import", {"rows": [IMPORT]}).json()["activity"] == added["activity"]
        result = post(c, "import", {"rows": [dict(IMPORT, entity_id="SHOULDROLLBACK"), dict(IMPORT, amount_minor=1)]})
        assert result.status_code == 409
        assert "SHOULDROLLBACK" not in str(c.get(ROOT).json()["obligations"])
        assert post(c, "import", {"rows": [dict(IMPORT, actor="owner")]}).status_code == 422
        assert post(c, "import", {"rows": [dict(IMPORT, revision=2, amount_minor=99000)]}).status_code == 200
        assert post(c, "cases/" + target + "/approve", {"amount_minor": 150000, "revision": 1, "currency": "RUB"}).status_code == 409


def test_incorrect_provider_amount_cannot_recover(path):
    class Mismatch(FixturePaymentGateway):
        async def read_payment(self, action):
            observed = await super().read_payment(action)
            assert observed is not None
            return replace(observed, amount_minor=observed.amount_minor + 1)

    with opened(path, Mismatch) as c:
        a = sign(c)
        result = send(c, a, "execute").json()
        assert result["actions"][0]["status"] == "uncertain"
        assert result["metrics"]["recovered_minor"] == 0


def test_model_clarification_blocks_approval_and_reuses_unchanged_investigation(path):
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
    with TestClient(create_app(path, model=model, monitoring=False), base_url="http://localhost") as c:
        c.headers["X-CSRF-Token"] = c.get(ROOT).json()["csrf_token"]
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409
        for _ in range(2):
            result = post(c, "cases/" + CASE + "/investigate").json()["investigations"][0]
            assert result["investigation"]["proposed_action"] == "request_clarification"
        assert model.calls == 1
        assert post(c, "cases/" + CASE + "/approve", APPROVAL).status_code == 409


def test_register_and_resume_empty_profile_without_other_merchants(path):
    with opened(path) as c:
        form = {"id": "atelier", "name": "Ателье", "business_type": "workshop"}
        result = post(c, "profiles", form).json()
        assert {"id": "atelier", "name": "Ателье"} in result["profiles"]
        assert post(c, "profiles", form).status_code == 409
        assert c.get("/api/workspace/atelier").json()["policy"]["mode"] == "shadow"
        c.post("/api/workspace/atelier/import", json={"rows": [IMPORT]}).raise_for_status()
    with opened(path) as c:
        data = c.get("/api/workspace/atelier").json()
        assert [r["entity_id"] for r in data["obligations"]] == ["IM-55"]
        assert data["payments"] == [] and not data["actions"]
        assert all(r["entity_id"] != "IM-55" for r in c.get(ROOT).json()["obligations"])
