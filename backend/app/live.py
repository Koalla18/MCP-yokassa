"""Explicit, single-merchant test-store connector. Used only by the authenticated test server."""
import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
from threading import Lock

from fastapi import HTTPException
from .providers.mcp_gateway import ClaimedPayment, GatewayError, yookassa_session
from .storage import audit, encode, transaction, utcnow

@dataclass(frozen=True)
class TestStore:
    profile: str
    shop: str
    start: str
    password: str = field(repr=False)

    @classmethod
    def configured(cls):
        if os.getenv("PAYMENTOPS_SOURCE") != "LIVE_TEST":
            return None
        config = cls(os.environ["PAYMENTOPS_PROFILE"], os.environ["PAYMENTOPS_TEST_SHOP_ID"],
                     os.environ["PAYMENTOPS_TEST_HISTORY_START"], os.environ["PAYMENTOPS_OPERATOR_PASSWORD"])
        since = datetime.fromisoformat(config.start)
        if (config.profile not in {"studio","workshop"} or len(config.password) < 16 or not config.shop.isdigit()
                or since.utcoffset() is None or since >= datetime.now(UTC)
                or os.getenv("PAYMENTOPS_TEST_READS") != "1"
                or os.getenv("PAYMENTOPS_DEDICATED_STORE_FULL_HISTORY") != "1"):
            raise ValueError("Invalid dedicated test shop, history bounds or operator settings")
        return config

    def seed(self, profile):
        return {"profile":profile, "merchant_id":self.shop,"as_of":utcnow(),"mode":"LIVE MCP",
                "coverage":{"business_complete":True,"payments_complete":False,"refunds_complete":False},
                "obligations":[],"payments":[],"refunds":[],"tools":[],"history_start":self.start}

def marker(action_id):
    return "ops-" + action_id.removeprefix("act_")

class TestShopLedger:
    def __init__(self, path, config, session=yookassa_session):
        self.path = path
        self.config = config
        self.session = session
        self.lock = Lock()

    async def _history(self, end):
        async with self.session(self.config.shop) as gateway:
            payments = await gateway.payments(self.config.start, end)
            refunds = await gateway.refunds(self.config.start, end)
            return payments, refunds, sorted(gateway.schemas)

    def refresh(self, profile):
        if self.config.profile != profile:
            raise HTTPException(404, "Профиль не найден")
        with self.lock:
            end = utcnow()
            try:
                payments, refunds, tools = asyncio.run(self._history(end))
            except Exception:
                with transaction(self.path,write=True) as db:
                    src = self._source(db)
                    src["coverage"].update(payments_complete=False,refunds_complete=False)
                    db.execute("UPDATE workspaces SET source=? WHERE profile=?", (encode(src),profile))
                    audit(db,profile,"mcp_error","Чтение истории MCP не завершено. Создание заблокировано.")
                raise HTTPException(503,"Не удалось полностью прочитать платежи и возвраты ЮKassa") from None
            with transaction(self.path,write=True) as db:
                src = self._source(db)
                actions = {marker(r["id"]):r for r in db.execute("SELECT * FROM actions WHERE profile=?", (profile,))}
                listed = {p["id"]: p for p in payments}
                previous = {p["id"]:p for p in src["payments"]}
                stable = True
                for prior in previous.values():
                    new = listed.get(prior["id"])
                    if (not new or prior["currency"] != new["currency"] or prior["amount_minor"] != new["amount_minor"]
                            or (prior["status"] in ("succeeded","canceled") and new["status"] != prior["status"])):
                        stable = False
                refund_index = {r["id"]:r for r in refunds}
                for prior in src["refunds"]:
                    new = refund_index.get(prior["id"])
                    if (not new or any(prior[k] != new[k] for k in ("currency","amount_minor","payment_id"))
                            or (prior["status"] in ("succeeded","canceled") and new["status"] != prior["status"])):
                        stable = False
                for a in actions.values():
                    if a["provider_id"] and a["status"] in ("pending","canceled","succeeded"):
                        p = listed.get(a["provider_id"])
                        if (not p or p.get("correlation") != marker(a["id"]) or p["amount_minor"] != a["amount_minor"]
                                or p["currency"] != a["currency"] or
                                (a["status"] in ("canceled","succeeded") and p["status"] != a["status"])):
                            stable = False
                if not stable:
                    src["coverage"].update(payments_complete=False,refunds_complete=False)
                    db.execute("UPDATE workspaces SET source=? WHERE profile=?",(encode(src),profile))
                    audit(db,profile,"history_conflict","История MCP расходится с ранее подтверждёнными платежами.")
                else:
                    self._store(db,profile,src,actions,payments,refunds,tools,end)
            if not stable:
                raise HTTPException(409,"Новый срез расходится с проверенной историей. Действия заблокированы.")

    def _store(self,db,profile,src,actions,payments,refunds,tools,end):
        observations = []
        unknown = False
        for item in payments:
            rec = {k:item[k] for k in ("id","currency","amount_minor","status")}
            rec.update(profile=profile,merchant_id=self.config.shop)
            action = actions.get(item.get("correlation"))
            if (action and action["provider_id"] == item["id"] and action["amount_minor"] == item["amount_minor"]
                    and action["currency"] == item["currency"]):
                rec.update(entity_id=action["entity_id"],stage=action["stage"])
            elif item["status"] != "canceled":
                unknown = True
            observations.append(rec)
        src.update(payments=observations,refunds=[{**{k:r[k] for k in ("id","payment_id","amount_minor","currency","status")},
                    "profile":profile,"merchant_id":self.config.shop} for r in refunds],
                   as_of=end,tools=tools,unassigned_funds=unknown,writes_enabled=os.getenv("PAYMENTOPS_TEST_WRITES")=="1")
        src["coverage"].update(payments_complete=True, refunds_complete=True)
        db.execute("UPDATE workspaces SET source=? WHERE profile=?", (encode(src),profile))

    def _source(self, db):
        return json.loads(db.execute("SELECT source FROM workspaces WHERE profile=?", (self.config.profile,)).fetchone()[0])

    def create(self, action):
        async def run():
            async with self.session(self.config.shop) as gateway:
                claim = ClaimedPayment(self.config.shop,marker(action["id"]),action["amount_minor"],action["currency"],
                                       datetime.fromtimestamp(action["expires"],UTC))
                return await gateway.create_claimed(claim)
        answer = asyncio.run(run())
        if answer.get("confirmation_url"):
            with transaction(self.path,write=True) as db:
                db.execute("UPDATE actions SET confirmation_url=? WHERE id=? AND profile=?",
                           (answer["confirmation_url"],action["id"],action["profile"]))
        return answer["id"]

    def read(self, action):
        async def run():
            async with self.session(self.config.shop) as gateway:
                identifier = action["provider_id"]
                if not identifier:
                    history = await gateway.payments(self.config.start,utcnow())
                    matches = [p["id"] for p in history if p.get("correlation") == marker(action["id"])]
                    if len(matches) != 1:
                        return None
                    identifier = matches[0]
                observed = await gateway.payment(identifier)
                if observed.get("correlation") != marker(action["id"]):
                    raise GatewayError("identity_mismatch")
                return {**observed, "correlation":action["id"],"entity_id":action["entity_id"],
                        "stage":action["stage"],"merchant_id":self.config.shop,"profile":self.config.profile}
        return asyncio.run(run())
