"""Loopback operator application. Production and external customer data are outside this desk."""
import asyncio
import base64
import binascii
from contextlib import asynccontextmanager, suppress
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import time

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .desk import INTERVAL, PROFILES, desk, import_rows
from .domain import reconcile
from .inputs import Approval, Body, BusinessImport, NewProfile, PolicyChange
from .ledger import FixtureLedger
from .live import TestShopLedger, TestStore
from .sample_data import dataset
from .storage import audit, encode, migrate, transaction, utcnow
from .workflow import SESSION_TTL, action_row, approve, conflict, execute, expire, investigation_key, verify, workspace_row

ROOT = Path(__file__).resolve().parents[2]
COOKIE = "paymentops_operator"

def create_app(db_path=None, *, ledger_factory=None, model=None, monitoring=True, live=None):
    profiles = {live.profile:PROFILES[live.profile]} if live else PROFILES
    path = str(db_path or os.getenv("PAYMENTOPS_DB", ROOT / "var" / ("test-shop.sqlite" if live else "paymentops.sqlite")))
    ledger = ledger_factory(path) if ledger_factory else (TestShopLedger(path,live) if live else FixtureLedger(path))

    model_tag = f"{model.name}/{model.model}/investigator-v1" if model else None
    analysis_lock = asyncio.Lock()

    def refresh(profile):
        if live:
            ledger.refresh(profile)

    def poll_actions(profile):
        with transaction(path,write=True) as db:
            workspace_row(db, profile)
            pending = db.execute("""SELECT id FROM actions WHERE profile=?
                AND status IN ('pending','executing','uncertain') ORDER BY last_polled,created_at LIMIT 10""", (profile,)).fetchall()
            db.executemany("UPDATE actions SET last_polled=? WHERE id=?",[(time.time(),r["id"]) for r in pending])
        for row in pending:
            verify(path, ledger, profile, row["id"])

    def scan(profile, *, automatic=False):
        poll_actions(profile)
        refresh(profile)
        with transaction(path, write=True) as db:
            expire(db, profile)
            result = reconcile(json.loads(workspace_row(db,profile)["source"]))
            db.execute("UPDATE workspaces SET scanned_at=? WHERE profile=?", (utcnow(),profile))
            audit(db, profile, "scan", ("Мониторинг" if automatic else "Оператор") +
                  f" запустил сверку. Проверено этапов: {len(result['obligations'])}; дел: {len(result['cases'])}.")

    async def watch():
        while True:
            await asyncio.sleep(INTERVAL)
            try:
                with transaction(path) as db:
                    modes = list(db.execute("SELECT profile,mode FROM workspaces"))
                for row in modes:
                    if row["mode"] == "monitor":
                        await asyncio.to_thread(scan, row["profile"], automatic=True)
                    else:
                        await asyncio.to_thread(poll_actions, row["profile"])
            except Exception:
                logging.getLogger(__name__).error("Scheduled scan incomplete")

    @asynccontextmanager
    async def lifespan(app):
        migrate(path, profiles, live.seed if live else dataset)
        task = asyncio.create_task(watch()) if monitoring else None
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="PaymentOps Autopilot", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost","127.0.0.1","[::1]"])

    @app.middleware("http")
    async def headers(request, call_next):
        if live:
            scheme, _, payload = request.headers.get("authorization","").partition(" ")
            try:
                supplied = base64.b64decode(payload,validate=True) if scheme.lower() == "basic" else b""
            except (ValueError,binascii.Error):
                supplied = b""
            if not secrets.compare_digest(supplied, ("operator:"+live.password).encode()):
                return Response(status_code=401,headers={"WWW-Authenticate":'Basic realm="PaymentOps test shop"'})
        # Bound JSON bodies before Starlette parses them, including chunked requests.
        if request.method == "POST":
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 256_000:
                    return JSONResponse({"detail":"Слишком большой запрос"}, status_code=413)
                body.extend(chunk)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                      "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(status_code=422,content={"detail":"Проверьте формат, валюту, сумму и обязательные поля запроса"})

    def session(request: Request, response: Response):
        token = request.cookies.get(COOKIE, "")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with transaction(path, write=True) as db:
            now = time.time()
            row = db.execute("SELECT csrf FROM sessions WHERE digest=? AND expires>?", (digest, now)).fetchone()
            if request.method != "GET":
                if not row or not secrets.compare_digest(row["csrf"].encode(), request.headers.get("X-CSRF-Token", "").encode()):
                    raise HTTPException(403, "Сессия истекла или отсутствует подтверждение запроса")
                origin = request.headers.get("Origin")
                if origin and origin != str(request.base_url).rstrip("/"):
                    raise HTTPException(403, "Источник запроса не совпадает с приложением")
            if row:
                return digest, row["csrf"]
            token = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(24)
            digest = hashlib.sha256(token.encode()).hexdigest()
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("INSERT INTO sessions VALUES (?,?,?)",(digest,csrf,now+SESSION_TTL))
            response.set_cookie(COOKIE,token,httponly=True,samesite="strict",max_age=SESSION_TTL,path="/api/")
            return digest, csrf

    def snapshot(profile, actor):
        with transaction(path, write=True) as db:
            expire(db,profile)
            return desk(db,profile,actor[1],ai_enabled=model is not None,profiles=profiles)

    @app.get("/api/health")
    def health():
        with transaction(path) as db:
            revision = db.execute("PRAGMA user_version").fetchone()[0]
        return {"status":"ok","database_version":revision,"mode":"LIVE MCP" if live else "FIXTURE"}

    @app.get("/api/config")
    def config():
        return {"default_profile":next(iter(profiles)),"mode":"LIVE MCP" if live else "FIXTURE"}

    base = "/api/workspace/{profile}"

    @app.get(base)
    def workspace(profile: str, actor=Depends(session)):
        return snapshot(profile, actor)

    @app.post(base+"/scan")
    def run_scan(profile: str, body: Body, actor=Depends(session)):
        scan(profile)
        return snapshot(profile, actor)

    @app.post(base+"/policy")
    def set_policy(profile: str, body: PolicyChange, actor=Depends(session)):
        with transaction(path,write=True) as db:
            ws = workspace_row(db,profile)
            if (ws["mode"],ws["limit_minor"]) != (body.mode,body.limit_minor):
                db.execute("UPDATE workspaces SET mode=?,limit_minor=?,version=version+1 WHERE profile=?",
                           (body.mode,body.limit_minor,profile))
                db.execute("UPDATE actions SET status='expired' WHERE profile=? AND status='approved'", (profile,))
                audit(db,profile,"policy","Оператор изменил политику. Прежние согласия отозваны.")
        return snapshot(profile,actor)

    @app.post(base+"/profiles")
    def add_profile(profile: str, body: NewProfile, actor=Depends(session)):
        if live:
            raise HTTPException(403,"Профиль тестового магазина закреплён серверной конфигурацией")
        with transaction(path,write=True) as db:
            workspace_row(db,profile)
            if db.execute("SELECT 1 FROM workspaces WHERE profile=?", (body.id,)).fetchone():
                conflict("Такой профиль уже существует")
            seed = {"profile":body.id,"display_name":body.name,"business_type":body.business_type,
                    "custom_profile":True,"mode":"FIXTURE","merchant_id":"fixture-"+body.id,
                    "as_of":utcnow(),"coverage":{"payments_complete":True,"refunds_complete":True,
                    "business_complete":True},"obligations":[],"payments":[],"refunds":[]}
            db.execute("INSERT INTO workspaces(profile,source,mode) VALUES (?,?,'shadow')", (body.id,encode(seed)))
            audit(db,body.id,"onboarding","Создан профиль с пустым синтетическим реестром.")
        return snapshot(profile,actor)

    @app.post(base+"/import")
    def business_import(profile: str, body: BusinessImport, actor=Depends(session)):
        with transaction(path,write=True) as db:
            import_rows(db,profile,body.rows,actor[0])
        return snapshot(profile,actor)

    @app.post(base+"/cases/{case_id}/approve")
    def sign(profile: str, case_id: str, body: Approval, actor=Depends(session)):
        refresh(profile)
        if live and os.getenv("PAYMENTOPS_TEST_WRITES") != "1":
            raise HTTPException(403, "Подключение тестового магазина разрешает только чтения")
        try:
            with transaction(path,write=True) as db:
                approve(db,profile,case_id,body,actor[0],model_tag)
        except HTTPException as exc:
            if exc.status_code == 409:
                with transaction(path,write=True) as db:
                    ws = workspace_row(db,profile)
                    if any(c["id"] == case_id for c in reconcile(json.loads(ws["source"]))["cases"]):
                        audit(db,profile,"blocked",exc.detail,case_id)
            raise
        return snapshot(profile,actor)

    @app.post(base+"/actions/{action_id}/execute")
    def send(profile: str, action_id: str, body: Body, actor=Depends(session)):
        if live:
            with transaction(path) as db:
                action = action_row(db,profile,action_id)
            if action["status"] == "approved":
                if os.getenv("PAYMENTOPS_TEST_WRITES") != "1":
                    raise HTTPException(403, "Исполнение в тестовом магазине отключено")
                refresh(profile)
        execute(path,ledger,profile,action_id,actor[0],model_tag)
        return snapshot(profile,actor)

    @app.post(base+"/actions/{action_id}/verify")
    def check(profile: str, action_id: str, body: Body, actor=Depends(session)):
        verify(path,ledger,profile,action_id)
        return snapshot(profile,actor)

    @app.post(base+"/actions/{action_id}/reject")
    def reject(profile: str, action_id: str, body: Body, actor=Depends(session)):
        with transaction(path,write=True) as db:
            action = action_row(db,profile,action_id)
            if action["principal"] != actor[0]:
                raise HTTPException(403, "Согласие принадлежит другой сессии оператора")
            if action["status"] != "approved":
                conflict("Можно отозвать только неисполненное согласие")
            db.execute("UPDATE actions SET status='expired' WHERE id=?", (action_id,))
            audit(db,profile,"rejected","Оператор отозвал согласие.",action_id)
        return snapshot(profile,actor)

    @app.post(base+"/actions/{action_id}/fixture-settle")
    def buyer(profile: str, action_id: str, body: Body, actor=Depends(session)):
        if live:
            raise HTTPException(404, "Доступно только в синтетическом реестре")
        with transaction(path) as db:
            action = action_row(db,profile,action_id)
        if action["status"] != "pending" or not ledger.settle(action):
            conflict("Оплата покупателем возможна для ожидающего тестового платежа")
        with transaction(path,write=True) as db:
            audit(db,profile,"fixture_buyer","Смоделирована оплата покупателем. Требуется независимое чтение.",action_id)
        return snapshot(profile,actor)

    @app.post(base+"/cases/{case_id}/investigate")
    async def investigate_case(profile: str, case_id: str, body: Body, actor=Depends(session)):
        from .providers.intelligence import investigate
        async with analysis_lock:
            with transaction(path) as db:
                src = json.loads(workspace_row(db,profile)["source"])
                case = next((c for c in reconcile(src)["cases"] if c["id"] == case_id),None)
                if case is None:
                    raise HTTPException(404,"Открытое дело не найдено")
                key = investigation_key(case,model_tag)
                existing = db.execute("""SELECT result FROM investigations WHERE profile=? AND case_id=?
                    AND fingerprint=? ORDER BY id DESC LIMIT 1""", (profile,case_id,key)).fetchone()
            if not existing or json.loads(existing["result"]).get("failure"):
                result = await investigate(case,provider=model)
                with transaction(path,write=True) as db:
                    db.execute("INSERT INTO investigations(profile,case_id,at,result,fingerprint) VALUES (?,?,?,?,?)",
                               (profile,case_id,utcnow(),encode(result),key))
                    audit(db,profile,"investigation","Завершено расследование по доказательствам дела.",case_id)
        return snapshot(profile,actor)

    static = ROOT / "frontend" / "dist"
    if static.joinpath("index.html").is_file():
        app.mount("/",StaticFiles(directory=static,html=True),name="operator")
    return app

def configured_app():
    live = TestStore.configured()
    model = None
    if os.getenv("PAYMENTOPS_ALLOW_PAID_AI") == "1":
        from .providers.model import authorized_model
        model = authorized_model()
    return create_app(model=model,live=live)

app = configured_app()
