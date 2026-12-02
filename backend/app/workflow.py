"""Approval, claim and verification of a single strictly scoped fixture action."""
from datetime import datetime
import hashlib
import json
import time
from uuid import uuid4
from fastapi import HTTPException
from .domain import reconcile
from .storage import audit, encode, transaction, utcnow

OPEN = ("approved", "executing", "uncertain", "pending")
SESSION_TTL = 8 * 3600
APPROVAL_TTL = 5 * 60
CLAIM_TIMEOUT = 60

def conflict(message):
    raise HTTPException(409, message)

def workspace_row(db, profile):
    row = db.execute("SELECT * FROM workspaces WHERE profile=?", (profile,)).fetchone()
    if row is None:
        raise HTTPException(404, "Профиль не найден")
    return row

def action_row(db, profile, action_id):
    row = db.execute("SELECT * FROM actions WHERE profile=? AND id=?", (profile, action_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Действие не найдено")
    return dict(row)

def expire(db, profile):
    now = time.time()
    rows = db.execute("""SELECT id,status FROM actions WHERE profile=? AND
        ((status='approved' AND expires<=?) OR (status='executing' AND claimed_at<=?))""",
        (profile, now, now - CLAIM_TIMEOUT))
    for row in rows.fetchall():
        state = "expired" if row["status"] == "approved" else "uncertain"
        db.execute("UPDATE actions SET status=? WHERE id=?", (state, row["id"]))
        audit(db, profile, state, "Истёк срок согласия." if state == "expired" else
              "Исполнитель не подтвердил результат. Нужна проверка у провайдера.", row["id"])

def investigation_key(case, model_tag):
    facts = [case["id"], case["kind"], case["revision"], case["currency"], case["due_minor"], case["paid_minor"],
             [e for e in case["evidence"] if e["id"] != "coverage:snapshot"],
             case["graph"]["edges"], model_tag]
    return hashlib.sha256(encode(facts).encode()).hexdigest()

def policy(db, profile, case_id, revision, amount_minor, currency, model_tag=None):
    ws = workspace_row(db, profile)
    source = json.loads(ws["source"])
    if source["profile"] != profile or not source.get("merchant_id"):
        conflict("Область источника не подтверждена")
    if source.get("mode") == "LIVE MCP":
        if source.get("unassigned_funds") or "create_payment" not in source.get("tools", []):
            conflict("В магазине есть нераспределённые платежи или недоступен инструмент создания")
        if time.time() - datetime.fromisoformat(source["as_of"]).timestamp() > 45:
            conflict("Требуется свежая полная история тестового магазина")
    result = reconcile(source)
    case = next((c for c in result["cases"] if c["id"] == case_id), None)
    if not case or case["disposition"] != "collect":
        conflict("Сверка не подтверждает основание для нового платежа")
    if ws["mode"] != "assisted":
        conflict("Выбранный режим допускает только наблюдение")
    coverage = source.get("coverage", {})
    if not all(coverage.get(k) is True for k in ("payments_complete", "business_complete", "refunds_complete")):
        conflict("История сверки неполна")
    if (case["revision"], case["balance_minor"], case["currency"]) != (revision, amount_minor, currency):
        conflict("Сумма, валюта или версия обязательства изменились")
    if currency != "RUB" or type(amount_minor) is not int or not 0 < amount_minor <= ws["limit_minor"]:
        conflict("Сумма или валюта вне лимита политики")
    if not case["evidence"]:
        conflict("Недостаточно доказательств")
    if model_tag:
        row = db.execute("""SELECT result FROM investigations WHERE profile=? AND case_id=? AND fingerprint=?
            ORDER BY id DESC LIMIT 1""", (profile,case_id,investigation_key(case,model_tag))).fetchone()
        if not row:
            conflict("Нужно расследование модели по актуальным фактам")
        result = json.loads(row["result"])
        if result.get("failure") or result["investigation"]["proposed_action"] != "request_payment_approval":
            conflict("Модель передала дело на ручную сверку")
    facts = [profile, source["merchant_id"], case_id, case["entity_id"], case["stage"],
             revision, amount_minor, currency, ws["version"], coverage, model_tag,
             [e for e in case["evidence"] if e["id"] != "coverage:snapshot"]]
    digest = hashlib.sha256(encode(facts).encode()).hexdigest()
    return ws, source, case, digest

def approve(db, profile, case_id, body, principal, model_tag=None):
    expire(db, profile)
    ws, source, case, digest = policy(db, profile, case_id, body.revision, body.amount_minor, body.currency, model_tag)
    existing = db.execute("""SELECT * FROM actions WHERE profile=? AND entity_id=?
        AND status IN ('approved','executing','uncertain','pending')""", (profile, case["entity_id"])).fetchone()
    if existing:
        if existing["status"] == "approved" and existing["fingerprint"] == digest and existing["principal"] == principal:
            return
        conflict("У обязательства уже есть действие. Сначала проверьте его результат")
    action_id = "act_" + uuid4().hex
    db.execute("""INSERT INTO actions (id,profile,case_id,entity_id,stage,revision,amount_minor,
        currency,merchant_id,policy_version,fingerprint,principal,created_at,expires,model_tag,status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'approved')""",
        (action_id, profile, case_id, case["entity_id"], case["stage"], body.revision, body.amount_minor,
         body.currency, source["merchant_id"], ws["version"], digest, principal, utcnow(), time.time()+APPROVAL_TTL, model_tag))
    audit(db, profile, "approved", f"Оператор согласовал точную сумму по {case['entity_id']}.", action_id)

def execute(path, ledger, profile, action_id, principal, model_tag=None):
    invalid = False
    with transaction(path, write=True) as db:
        expire(db, profile)
        action = action_row(db, profile, action_id)
        if action["principal"] != principal:
            raise HTTPException(403, "Согласие принадлежит другой сессии оператора")
        if action["status"] in ("executing", "uncertain", "pending", "succeeded", "canceled"):
            return
        if action["status"] != "approved":
            conflict("Срок или статус согласия не допускает исполнения")
        try:
            *_, digest = policy(db, profile, action["case_id"], action["revision"], action["amount_minor"], action["currency"], model_tag)
            invalid = digest != action["fingerprint"] or action["model_tag"] != model_tag
        except HTTPException:
            invalid = True
        if invalid:
            db.execute("UPDATE actions SET status='expired' WHERE id=?", (action_id,))
            audit(db, profile, "expired", "Изменились данные или политика. Требуется новое согласие.", action_id)
        else:
            db.execute("UPDATE actions SET status='executing',claimed_at=? WHERE id=?", (time.time(), action_id))
            audit(db, profile, "executing", "Начат единственный вызов тестового провайдера.", action_id)
    if invalid:
        conflict("Согласие утратило силу после изменения фактов")
    try:
        provider_id = ledger.create(action)
    except Exception:
        with transaction(path, write=True) as db:
            db.execute("UPDATE actions SET status='uncertain' WHERE id=? AND status='executing'", (action_id,))
            audit(db, profile, "uncertain", "Ответ провайдера потерян. Повторная отправка заблокирована.", action_id)
        return
    with transaction(path, write=True) as db:
        db.execute("UPDATE actions SET provider_id=? WHERE id=? AND status IN ('executing','uncertain')", (provider_id, action_id))
    verify(path, ledger, profile, action_id)

def verify(path, ledger, profile, action_id):
    with transaction(path, write=True) as db:
        expire(db, profile)
        action = action_row(db, profile, action_id)
    if action["status"] not in ("executing", "uncertain", "pending", "succeeded", "canceled"):
        conflict("Сначала требуется исполнение согласованного действия")
    # Read outside the local transaction. A stale observation cannot reverse a terminal state.
    try:
        payment = ledger.read(action)
    except Exception:
        payment = None
    if not payment:
        return
    with transaction(path, write=True) as db:
        current = action_row(db, profile, action_id)
        if current["status"] in ("succeeded", "canceled"):
            return
        fields = ("profile", "merchant_id", "entity_id", "stage", "amount_minor", "currency")
        if (any(payment[k] != action[k] for k in fields) or payment["correlation"] != action_id or
                not payment["id"] or (current["provider_id"] and current["provider_id"] != payment["id"]) or
                payment["status"] not in ("pending", "waiting_for_capture", "succeeded", "canceled")):
            db.execute("UPDATE actions SET status='uncertain' WHERE id=?", (action_id,))
            audit(db, profile, "uncertain", "Проверка принадлежности и состояния платежа не пройдена.", action_id)
            return
        ws = workspace_row(db, profile)
        source = json.loads(ws["source"])
        observed = {k: payment[k] for k in (*fields, "id", "status")}
        source["payments"] = [p for p in source["payments"] if p["id"] != payment["id"]] + [observed]
        db.execute("UPDATE workspaces SET source=? WHERE profile=?", (encode(source), profile))
        observed_status = "pending" if payment["status"] == "waiting_for_capture" else payment["status"]
        db.execute("UPDATE actions SET status=?,provider_id=?,verified_at=? WHERE id=?",
                   (observed_status, payment["id"], utcnow(), action_id))
        if current["status"] != observed_status:
            audit(db, profile, "verified", f"Независимое чтение подтвердило состояние {payment['status']}.", action_id)
