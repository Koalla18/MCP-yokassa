"""Server-only YooKassa official MCP client adapter (Streamable HTTP, mcp==1.30.0)."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import logging
import re
from urllib.parse import urlsplit

from ...domain.models import ClaimedPayment, ProviderPayment, ProviderRefund
from ..config import read_mcp_env_authorization
from ..observability import log_event

logger = logging.getLogger(__name__)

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


def _identifier(value) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise GatewayError("invalid_identifier")
    return value


def _timestamp(value) -> datetime:
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(UTC)
    except (ValueError, TypeError):
        raise GatewayError("invalid_time_window") from None


def _parse_payment(raw) -> ProviderPayment:
    if not isinstance(raw, dict):
        raise GatewayError("invalid_record")
    raw_amount = raw.get("amount")
    if not isinstance(raw_amount, dict):
        raise GatewayError("invalid_amount")
    value, currency = raw_amount.get("value"), raw_amount.get("currency")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", value):
        raise GatewayError("invalid_amount")
    if currency != "RUB":
        raise GatewayError("unsupported_currency")
    status = raw.get("status")
    if not isinstance(status, str) or status not in PAYMENT_STATES:
        raise GatewayError("unknown_status")
    if "test" in raw and raw["test"] is not True:
        raise GatewayError("shop_mode_mismatch")

    created_at = _timestamp(raw["created_at"]).isoformat() if "created_at" in raw else None
    desc = raw.get("description")
    correlation = desc if isinstance(desc, str) and CORRELATION.fullmatch(desc) else None

    confirmation_url = None
    link = raw.get("confirmation_url")
    if link is not None:
        if not isinstance(link, str) or len(link) > 2048 or any(ord(c) < 33 for c in link):
            raise GatewayError("invalid_confirmation_origin")
        url = urlsplit(link)
        if url.scheme != "https" or url.netloc not in {"yoomoney.ru", "yookassa.ru"} or "\\" in link:
            raise GatewayError("invalid_confirmation_origin")
        confirmation_url = link

    return ProviderPayment(
        id=_identifier(raw.get("id")),
        status=status,  # type: ignore[arg-type]
        currency=currency,
        amount_minor=int(Decimal(value) * 100),
        correlation=correlation,
        created_at=created_at,
        confirmation_url=confirmation_url,
    )


def _parse_refund(raw) -> ProviderRefund:
    if not isinstance(raw, dict):
        raise GatewayError("invalid_record")
    raw_amount = raw.get("amount")
    if not isinstance(raw_amount, dict):
        raise GatewayError("invalid_amount")
    value, currency = raw_amount.get("value"), raw_amount.get("currency")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", value):
        raise GatewayError("invalid_amount")
    if currency != "RUB":
        raise GatewayError("unsupported_currency")
    status = raw.get("status")
    if not isinstance(status, str) or status not in REFUND_STATES:
        raise GatewayError("unknown_status")
    if "test" in raw and raw["test"] is not True:
        raise GatewayError("shop_mode_mismatch")
    created_at = _timestamp(raw["created_at"]).isoformat() if "created_at" in raw else None
    return ProviderRefund(
        id=_identifier(raw.get("id")),
        payment_id=_identifier(raw.get("payment_id")),
        status=status,  # type: ignore[arg-type]
        currency=currency,
        amount_minor=int(Decimal(value) * 100),
        created_at=created_at,
    )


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
            if k in {"properties", "$defs", "definitions"} and isinstance(v, dict):
                cleaned[k] = {name: _clean_schema(field) for name, field in v.items()}
            else:
                cleaned[k] = _clean_schema(v)
    return cleaned


def _body(response) -> dict:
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
    """Schema-discovered, fail-closed MCP client wrapper for YooKassa test-shop tools."""

    def __init__(self, session, shop_id: str, *, write_enabled: bool = False):
        self._session = session
        self.shop_id = _identifier(shop_id)
        self._write_enabled = write_enabled
        self.schemas: dict[str, dict] = {}

    async def discover(self) -> dict[str, dict]:
        schemas: dict[str, dict] = {}
        seen: set[str] = set()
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
        except Exception as exc:
            log_event(logger, logging.WARNING, "mcp_discovery_failed", error_type=type(exc).__name__)
            raise GatewayError("discovery_failed") from None

    def _validate(self, name: str, args: dict) -> None:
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

    async def _read(self, name: str, args: dict) -> dict:
        self._validate(name, args)
        try:
            return _body(await self._session.call_tool(name, args))
        except GatewayError:
            raise
        except Exception as exc:
            log_event(logger, logging.WARNING, "mcp_read_failed", tool=name, error_type=type(exc).__name__)
            raise GatewayError("read_failed") from None

    async def _history_typed(self, start: str, end: str, *, refund: bool):
        if _timestamp(start) >= _timestamp(end):
            raise GatewayError("invalid_time_window")
        name = "get_refunds_list" if refund else "get_payments_list"
        args = {"created_at_gte": start, "created_at_lte": end, "limit": 100}
        seen: set[str] = set()
        records: dict[str, ProviderPayment | ProviderRefund] = {}
        for _ in range(200):
            data = await self._read(name, dict(args))
            items = data.get("items")
            if not isinstance(items, list) or len(items) > 100:
                raise GatewayError("malformed_page")
            for item in items:
                record = _parse_refund(item) if refund else _parse_payment(item)
                if record.id in records:
                    raise GatewayError("unstable_page")
                records[record.id] = record
            cursor = data.get("next_cursor")
            if cursor is None:
                return list(records.values())
            if not isinstance(cursor, str) or not cursor or len(cursor) > 2048 or cursor in seen:
                break
            seen.add(cursor)
            args["next_cursor"] = cursor
        raise GatewayError("incomplete_history")

    async def payments_typed(self, start: str, end: str) -> list[ProviderPayment]:
        return await self._history_typed(start, end, refund=False)

    async def refunds_typed(self, start: str, end: str) -> list[ProviderRefund]:
        return await self._history_typed(start, end, refund=True)

    async def payments(self, start: str, end: str) -> list[dict]:
        return [p.to_dict() for p in await self.payments_typed(start, end)]

    async def refunds(self, start: str, end: str) -> list[dict]:
        return [r.to_dict() for r in await self.refunds_typed(start, end)]

    async def payment_typed(self, identifier: str) -> ProviderPayment:
        raw = await self._read("get_payment", {"id": _identifier(identifier)})
        result = _parse_payment(raw)
        if result.id != identifier:
            raise GatewayError("identity_mismatch")
        return result

    async def refund_typed(self, identifier: str) -> ProviderRefund:
        raw = await self._read("get_refund", {"id": _identifier(identifier)})
        result = _parse_refund(raw)
        if result.id != identifier:
            raise GatewayError("identity_mismatch")
        return result

    async def payment(self, identifier: str) -> dict:
        return (await self.payment_typed(identifier)).to_dict()

    async def refund(self, identifier: str) -> dict:
        return (await self.refund_typed(identifier)).to_dict()

    async def create_claimed_typed(self, claim: ClaimedPayment) -> ProviderPayment:
        if not self._write_enabled or claim.shop_id != self.shop_id:
            raise GatewayError("write_scope_denied")
        if claim.expires_at.utcoffset() is None or datetime.now(UTC) >= claim.expires_at:
            raise GatewayError("approval_expired")
        if (
            type(claim.amount_minor) is not int
            or not 0 < claim.amount_minor <= 10**15
            or claim.currency != "RUB"
            or not CORRELATION.fullmatch(claim.correlation)
        ):
            raise GatewayError("invalid_claim")
        value = f"{claim.amount_minor // 100}.{claim.amount_minor % 100:02d}"
        args = {"amount": {"value": value, "currency": claim.currency}, "description": claim.correlation}
        self._validate("create_payment", args)
        try:
            result = _parse_payment(_body(await self._session.call_tool("create_payment", args)))
            if (
                result.amount_minor != claim.amount_minor
                or result.currency != claim.currency
                or result.correlation != claim.correlation
            ):
                raise ValueError()
            return result
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "mcp_create_payment_uncertain",
                shop_id=self.shop_id,
                error_type=type(exc).__name__,
            )
            raise ExecutionUncertain("execution_uncertain") from None

    async def create_claimed(self, claim: ClaimedPayment) -> dict:
        return (await self.create_claimed_typed(claim)).to_dict()


@asynccontextmanager
async def yookassa_session(
    shop_id: str,
    *,
    token: str | None = None,
    write_enabled: bool | None = None,
):
    """Open an authenticated MCP session to https://mcp.yookassa.ru for an authorized test shop."""
    validated_shop = _identifier(shop_id)
    if token is None:
        try:
            resolved_token, env_writes = read_mcp_env_authorization(validated_shop)
        except PermissionError as exc:
            raise GatewayError(str(exc)) from None
        resolved_writes = env_writes if write_enabled is None else write_enabled
    else:
        resolved_token = token
        if not resolved_token:
            raise GatewayError("token_missing")
        resolved_writes = bool(write_enabled)

    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    failure: Exception | None = None
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer " + resolved_token},
            trust_env=False,
            follow_redirects=False,
            timeout=20,
        ) as http:
            async with streamable_http_client(ENDPOINT, http_client=http) as (read, write, _):
                async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=20)) as session:
                    await session.initialize()
                    gateway = Gateway(session, validated_shop, write_enabled=resolved_writes)
                    await gateway.discover()
                    try:
                        yield gateway
                    except Exception as exc:
                        failure = exc
    except GatewayError:
        raise
    except Exception as exc:
        log_event(logger, logging.WARNING, "mcp_connection_failed", shop_id=validated_shop, error_type=type(exc).__name__)
        raise GatewayError("connection_failed") from None
    if failure is not None:
        raise failure
