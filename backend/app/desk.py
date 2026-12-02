from datetime import datetime
import hashlib
import json
from .domain import reconcile
from .storage import audit, encode, utcnow
from .workflow import conflict, workspace_row

PROFILES = {"studio": "Студия бронирования", "workshop": "Сервисная мастерская"}
INTERVAL = 60

def desk(db, profile, csrf, *, ai_model=None, profiles=None):
    ws = workspace_row(db, profile)
    source = json.loads(ws["source"])
    result = reconcile(source)
    cases = result["cases"]
    actions = [dict(r) for r in db.execute("""SELECT id,case_id,entity_id,stage,revision,
        amount_minor,currency,status,provider_id,verified_at,created_at,expires,policy_version,confirmation_url
        FROM actions WHERE profile=? ORDER BY created_at DESC""", (profile,))]
    for action in actions:
        if action["status"] != "pending":
            action.pop("confirmation_url", None)
    live = source.get("mode") == "LIVE MCP"
    activity = [dict(r) for r in db.execute("""SELECT id,at,kind,message,subject FROM activity
        WHERE profile=? ORDER BY id DESC LIMIT 200""", (profile,))]
    investigations = [dict(json.loads(r["result"]), case_id=r["case_id"], at=r["at"]) for r in db.execute(
        "SELECT case_id,at,result FROM investigations WHERE profile=? ORDER BY id DESC LIMIT 100", (profile,))]
    verified = [a for a in actions if a["currency"] == "RUB" and a["status"] == "succeeded" and a["verified_at"]]
    profiles = dict(profiles or PROFILES)
    for record in db.execute("SELECT profile,json_extract(source,'$.display_name') AS name FROM workspaces"):
        if record["name"]:
            profiles[record["profile"]] = record["name"]
    # Rows written before multi-currency billing belong to USD.
    metering = db.execute("""SELECT coalesce(json_extract(result,'$.usage.billing_currency'),'USD') AS currency,
        count(*) AS runs, sum(json_extract(result,'$.usage.estimated_microusd')) AS usd,
        sum(json_extract(result,'$.usage.estimated_microrub')) AS rub,
        count(json_extract(result,'$.usage.estimated_microusd')) AS usd_measured,
        count(json_extract(result,'$.usage.estimated_microrub')) AS rub_measured
        FROM investigations WHERE profile=? AND json_extract(result,'$.usage.calls')>0 GROUP BY currency""",
        (profile,)).fetchall()
    estimates = {}
    for row in metering:
        column = row["currency"].lower()
        if column in ("usd", "rub"):
            estimates[row["currency"]] = row[column] if row[column + "_measured"] == row["runs"] else None
    usd = estimates.get("USD")
    obligations = result["obligations"]
    open_stages = {(c["entity_id"], c["stage"]) for c in cases}
    # Only trusted positive balances of existing stages enter the exposure calculation.
    # Ambiguous incoming funds and overpayments are never inferred to be new debt.
    exposed = [o for o in obligations if (o["entity_id"], o["stage"]) in open_stages
               and o["currency"] == "RUB" and o.get("status","active") == "active"
               and o.get("kind") in {"unpaid", "partial", "active_attempt"}
               and type(o.get("due_minor")) is int and type(o.get("paid_minor")) is int]
    collectible = [c for c in cases if c["disposition"] == "collect" and c["currency"] == "RUB"
                   and ws["mode"] == "assisted" and not source.get("unassigned_funds")
                   and (not live or ("create_payment" in source.get("tools",[]) and source.get("writes_enabled")))
                   and not any(a["entity_id"] == c["entity_id"] and a["status"] in ("executing","uncertain","pending") for a in actions)
                   and 0 < c["balance_minor"] <= ws["limit_minor"]]
    blocked = db.execute("""SELECT count(DISTINCT subject) FROM activity
        WHERE profile=? AND kind='blocked'""", (profile,)).fetchone()[0]
    return {
        "profiles": [{"id": p, "name": name} for p, name in (profiles or PROFILES).items()],
        "profile": profile, "mode": source.get("mode","FIXTURE"), **result, "actions": actions, "activity": activity,
        "payments":[{k:p.get(k) for k in ("id","status","amount_minor","currency","entity_id","stage")}
                    for p in source["payments"] if p["profile"] == profile and p["merchant_id"] == source["merchant_id"]],
        "investigations": investigations, "as_of": source["as_of"], "scanned_at": ws["scanned_at"],
        "metrics": {"currency":"RUB", "exposure_minor":sum(max(0,o["due_minor"]-o["paid_minor"]) for o in exposed),
                    "recoverable_minor":sum(c["balance_minor"] for c in collectible),
                    "recovered_minor":sum(a["amount_minor"] for a in verified), "recovered_count":len(verified),
                    "prevented_count":blocked, "model_cost":usd / 1_000_000 if usd is not None else None,
                    "model_cost_microusd":usd, "model_cost_by_currency":estimates,
                    "model_cost_unit":"USD (верхняя оценка)", "model_runs":sum(r["runs"] for r in metering)},
        "policy":{"mode":ws["mode"],"limit_minor":ws["limit_minor"],"currency":"RUB",
                  "version":ws["version"],"monitor_interval_seconds":INTERVAL},
        "integrations":[{"name":"Бизнес-реестр","status":"FIXTURE","detail":"Локальные синтетические обязательства и версии смет."},
                        {"name":"Платёжный реестр","status":("TEST SHOP" if live else "FIXTURE"),"detail":"История выделенного тестового магазина." if live else "Тестовый журнал. Создание, проверка и оплата изолированы от магазина."},
                        {"name":"ЮKassa MCP","status":("LIVE MCP" if source["coverage"]["payments_complete"] else "AWAITING SCAN") if live else "OFFLINE","detail":("Инструменты: " + ", ".join(source.get("tools",[]))) if live else "В этом профиле нет подключения к официальному магазину."},
                        {"name":"Модель расследований","status":"CONFIGURED" if ai_model else "RULES",
                         "detail":f"{ai_model.name} · {ai_model.model}" if ai_model else "Локальные правила. Внешний вызов модели не выполнялся."}],
        "csrf_token":csrf}

def import_rows(db, profile, rows, principal):
    ws = workspace_row(db, profile)
    source = json.loads(ws["source"])
    entries = {(o["entity_id"], o["stage"]): o for o in source["obligations"]}
    changed = 0
    for row in rows:
        key = row.entity_id, row.stage
        record_id = hashlib.sha256(encode(key).encode()).hexdigest()[:32]
        current = entries.get(key)
        due = row.due_at.isoformat()
        if source.get("mode") == "LIVE MCP":
            start = datetime.fromisoformat(source["history_start"])
            if (row.earliest_payment_at is None or row.earliest_payment_at < start or
                    row.earliest_payment_at > row.due_at or row.earliest_payment_at > datetime.fromisoformat(utcnow())):
                conflict("Подтвердите начало платёжной истории этапа в пределах полного окна магазина")
            if current and current.get("earliest_payment_at") != row.earliest_payment_at.isoformat():
                conflict("Начало истории этапа расходится с исходной записью")

        if current:
            rev = max(current["revisions"], key=lambda r:r["revision"])
            if (rev["revision"],rev["amount_minor"],current["currency"],current["title"],current["due_at"]) == (
                    row.revision,row.amount_minor,row.currency,row.title,due):
                continue
            if row.revision <= rev["revision"]:
                conflict("Импорт содержит устаревшую или противоречивую версию")
            if current["currency"] != row.currency:
                conflict("Смена валюты требует отдельной сверки")
        else:
            current = {"id": f"import-{record_id}", "profile":profile,
                       "merchant_id":source["merchant_id"],"entity_id":row.entity_id,"stage":row.stage,
                       "status":"active","revisions":[]}
            entries[key] = current
            source["obligations"].append(current)
        current.update(title=row.title, due_at=due, currency=row.currency)
        if row.earliest_payment_at:
            current["earliest_payment_at"] = row.earliest_payment_at.isoformat()
        current["revisions"].append({"revision":row.revision, "amount_minor":row.amount_minor,
            "effective_at":utcnow() if source.get("mode") == "LIVE MCP" else source["as_of"], "source":"approved_estimate","actor":"manager",
            "attested_by":principal,"evidence_id":f"operator-{record_id}-{row.revision}"})
        changed += 1
    if changed:
        db.execute("UPDATE workspaces SET source=? WHERE profile=?", (encode(source), profile))
        audit(db, profile, "import", f"Оператор подтвердил синтетические записи бизнес-источника: {changed}.")
    return changed
