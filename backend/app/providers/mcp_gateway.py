"""Server-only, test-shop MCP boundary. No generic model-accessible call method."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import os
import re
from urllib.parse import urlsplit

ENDPOINT = "https://mcp.yookassa.ru"
IDENTIFIER = re.compile(r"[a-zA-Z0-9_.:-]{1,128}\Z")
CORRELATION = re.compile(r"ops-[0-9a-f]{32}\Z")
PAYMENT_STATES = {"pending", "waiting_for_capture", "succeeded", "canceled"}
REFUND_STATES = {"pending", "succeeded", "canceled"}
SCHEMA_ANNOTATIONS = {"description", "examples", "default", "title", "$comment"}


class GatewayError(Exception):
    """Stable error code safe for user-visible diagnostics."""


class ExecutionUncertain(GatewayError):
    """A send may have taken effect. Never repeat without independent proof."""


@dataclass(frozen=True)
class ClaimedPayment:
    """Projection of an *already consumed* durable, shop-bound approval."""
    shop_id: str
    correlation: str
    amount_minor: int
    currency: str
    expires_at: datetime


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise GatewayError("invalid_identifier")
    return value


def _timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(UTC)
    except (ValueError, TypeError):
        raise GatewayError("invalid_time_window") from None


def _record(raw, *, refund=False):
    if not isinstance(raw, dict):
        raise GatewayError("invalid_record")
    raw_amount = raw.get("amount")
    if not isinstance(raw_amount, dict):
        raise GatewayError("invalid_amount")
    value, currency = raw_amount.get("value"), raw_amount.get("currency")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", value):
        raise GatewayError("invalid_amount")
    if currency != "RUB":
        # Currency exponent and FX settlement cannot be inferred.
        raise GatewayError("unsupported_currency")
    status = raw.get("status")
    if not isinstance(status, str) or status not in (REFUND_STATES if refund else PAYMENT_STATES):
        raise GatewayError("unknown_status")
    if "test" in raw and raw["test"] is not True:
        raise GatewayError("shop_mode_mismatch")
    result = dict(id=_identifier(raw.get("id")), status=status, currency=currency,
                  amount_minor=int(Decimal(value) * 100))
    if refund:
        result["payment_id"] = _identifier(raw.get("payment_id"))
    if "created_at" in raw:
        result["created_at"] = _timestamp(raw["created_at"]).isoformat()
    # Exact system-generated references only. Customer descriptions stay inside the provider.
    desc = raw.get("description")
    if isinstance(desc, str) and CORRELATION.fullmatch(desc):
        result["correlation"] = desc
    link = raw.get("confirmation_url")
    if link is not None:
        if not isinstance(link, str) or len(link) > 2048 or any(ord(c) < 33 for c in link):
            raise GatewayError("invalid_confirmation_origin")
        url = urlsplit(link)
        if (url.scheme != "https" or url.netloc not in {"yoomoney.ru", "yookassa.ru"}
                or "\\" in link):
            raise GatewayError("invalid_confirmation_origin")
        result["confirmation_url"] = link
    return result


def _clean_schema(schema):
    if isinstance(schema, list):
        return [_clean_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned = {}
    for k, v in schema.items():
        if k in {"$ref", "$dynamicRef"} and not (isinstance(v, str) and v.startswith("#")):
            raise GatewayError("unsupported_remote_schema")
        if k not in SCHEMA_ANNOTATIONS:
            # The keys under properties are field names, including 'description'.
            if k in {"properties", "$defs", "definitions"} and isinstance(v, dict):
                cleaned[k] = {name: _clean_schema(field) for name, field in v.items()}
            else:
                cleaned[k] = _clean_schema(v)
    return cleaned


def _body(response):
    if response.isError:
        raise GatewayError("tool_error")
    data = getattr(response, "structuredContent", None)
    if data is None:
        blocks = response.content
        if len(blocks) != 1 or blocks[0].type != "text" or len(blocks[0].text) > 2_000_000:
            raise GatewayError("malformed_response")
        data = json.loads(blocks[0].text)
    if not isinstance(data, dict):
        raise GatewayError("malformed_response")
    return data


class Gateway:
    def __init__(self, session, shop_id, *, write_enabled=False):
        self._session = session
        self.shop_id = _identifier(shop_id)
        self._write_enabled = write_enabled
        self.schemas = {}

    async def discover(self):
        schemas, seen = {}, set()
        cursor = None
        try:
            for _ in range(50):
                page = await self._session.list_tools(cursor=cursor)
                for tool in page.tools:
                    name = _identifier(tool.name)
                    if name in schemas:
                        raise GatewayError("duplicate_tool")
                    schemas[name] = _clean_schema(tool.inputSchema)
                cursor = page.nextCursor
                if cursor is None:
                    self.schemas = schemas
                    return schemas
                if not isinstance(cursor, str) or not cursor or cursor in seen:
                    break
                seen.add(cursor)
            raise GatewayError("incomplete_discovery")
        except GatewayError:
            raise
        except Exception:
            raise GatewayError("discovery_failed") from None

    def _validate(self, name, args):
        from jsonschema import Draft202012Validator
        from referencing import Registry
        schema = self.schemas.get(name)
        if not isinstance(schema, dict):
            raise GatewayError("tool_unavailable")
        allowed = schema.get("properties", {})
        if not set(args).issubset(allowed):
            raise GatewayError("unsupported_arguments")
        try:
            Draft202012Validator(schema, registry=Registry()).validate(args)
        except Exception:
            raise GatewayError("schema_mismatch") from None

    async def _read(self, name, args):
        self._validate(name, args)
        try:
            return _body(await self._session.call_tool(name, args))
        except GatewayError:
            raise
        except Exception:
            raise GatewayError("read_failed") from None

    async def _history(self, start, end, refund):
        if _timestamp(start) >= _timestamp(end):
            raise GatewayError("invalid_time_window")
        name = "get_refunds_list" if refund else "get_payments_list"
        args = {"created_at_gte": start, "created_at_lte": end, "limit": 100}
        seen, records = set(), {}
        for _ in range(200):
            data = await self._read(name, dict(args))
            items = data.get("items")
            if not isinstance(items, list) or len(items) > 100:
                raise GatewayError("malformed_page")
            for item in items:
                record = _record(item, refund=refund)
                if record["id"] in records:
                    raise GatewayError("unstable_page")
                records[record["id"]] = record
            cursor = data.get("next_cursor")
            if cursor is None:
                return list(records.values())
            if not isinstance(cursor, str) or not cursor or len(cursor) > 2048 or cursor in seen:
                break
            seen.add(cursor)
            args["next_cursor"] = cursor
        raise GatewayError("incomplete_history")

    async def payments(self, start, end):
        return await self._history(start, end, False)

    async def refunds(self, start, end):
        return await self._history(start, end, True)

    async def _lookup(self, name, identifier, refund):
        result = _record(await self._read(name, {"id": _identifier(identifier)}), refund=refund)
        if result["id"] != identifier:
            raise GatewayError("identity_mismatch")
        return result

    async def payment(self, identifier):
        return await self._lookup("get_payment", identifier, False)

    async def refund(self, identifier):
        return await self._lookup("get_refund", identifier, True)

    async def create_claimed(self, claim: ClaimedPayment):
        if not self._write_enabled or claim.shop_id != self.shop_id:
            raise GatewayError("write_scope_denied")
        if claim.expires_at.utcoffset() is None or datetime.now(UTC) >= claim.expires_at:
            raise GatewayError("approval_expired")
        if (type(claim.amount_minor) is not int or not 0 < claim.amount_minor <= 10**15
                or claim.currency != "RUB" or not CORRELATION.fullmatch(claim.correlation)):
            raise GatewayError("invalid_claim")
        value = f"{claim.amount_minor // 100}.{claim.amount_minor % 100:02d}"
        args = {"amount": {"value": value, "currency": claim.currency}, "description": claim.correlation}
        self._validate("create_payment", args)
        try:
            result = _record(_body(await self._session.call_tool("create_payment", args)))
            if (result["amount_minor"] != claim.amount_minor or result["currency"] != claim.currency
                    or result.get("correlation") != claim.correlation):
                raise ValueError()
            return result
        except Exception:
            raise ExecutionUncertain("execution_uncertain") from None


@asynccontextmanager
async def yookassa_session(shop_id):
    """Open only following explicit test-shop read permission. Backend caller owns lifetime."""
    if os.getenv("PAYMENTOPS_TEST_SHOP_ID") != _identifier(shop_id) or os.getenv("PAYMENTOPS_TEST_READS") != "1":
        raise GatewayError("test_shop_not_authorized")
    token = os.getenv("YOOKASSA_MCP_TOKEN")
    if not token:
        raise GatewayError("token_missing")
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    # Redirects and ambient proxy configuration could send a bearer token elsewhere.
    try:
        async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
                                     trust_env=False, follow_redirects=False, timeout=20) as http:
            async with streamable_http_client(ENDPOINT, http_client=http) as (read, write, _):
                async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=20)) as session:
                    await session.initialize()
                    gateway = Gateway(session, shop_id, write_enabled=os.getenv("PAYMENTOPS_TEST_WRITES") == "1")
                    await gateway.discover()
                    # Keep the caller's error outside AnyIO task group exception wrapping.
                    failure = None
                    try:
                        yield gateway
                    except Exception as exc:
                        failure = exc
    except Exception:
        raise GatewayError("connection_failed") from None
    if failure is not None:
        raise failure
