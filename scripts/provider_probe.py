"""Read-only, server-side test-shop probe. Run as python -m scripts.provider_probe."""
import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path

from backend.app.infrastructure.yookassa.mcp_client import GatewayError, yookassa_session


async def probe(shop, start, end):
    async with asyncio.timeout(60):
        async with yookassa_session(shop) as gateway:
            payments = await gateway.payments(start, end)
            refunds = await gateway.refunds(start, end) if "get_refunds_list" in gateway.schemas else None
            sample = await gateway.payment(payments[0]["id"]) if payments else None
            refund = await gateway.refund(refunds[0]["id"]) if refunds and "get_refund" in gateway.schemas else None
            return {
                "source": "YOOKASSA_TEST_MCP", "observed_at": datetime.now(UTC).isoformat(),
                "window": [start, end], "tools": gateway.schemas, "payments": len(payments),
                "refunds": len(refunds) if refunds is not None else None,
                "get_payment": sample["status"] if sample else None,
                "get_refund": refund["status"] if refund else None,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shop", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", type=Path, help="New local file for the sanitized observation")
    args = parser.parse_args()
    try:
        result = asyncio.run(probe(args.shop, args.start, args.end))
    except GatewayError as exc:
        parser.exit(1, str(exc) + "\n")
    except TimeoutError:
        parser.exit(1, "probe_timeout\n")
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
    else:
        print(encoded)


if __name__ == "__main__":
    main()
