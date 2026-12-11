"""Enterprise MCP Server (Streamable HTTP).

Exposes internal order diagnostics, SLA policies, and calendar draft creation
over the Model Context Protocol (MCP) for ADK 2.0 agents.

Designed to run identically on:
  - Local dev:   python -m mcp_server.server  (http://127.0.0.1:8001/mcp)
  - Cloud Run:   uvicorn mcp_server.server:app --host 0.0.0.0 --port $PORT
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

mcp = MCPServer(
    name="enterprise-customer-ops-mcp",
    version="1.0.0",
    instructions="Enterprise Customer Operations MCP tools for order diagnostics, SLA policies, and calendar drafts.",
)

# Simulated enterprise databases (replace with AlloyDB / BigQuery / Google Calendar in prod)
CUSTOMER_ORDERS_DB: dict[str, dict[str, Any]] = {
    "acme": {
        "customer": "Acme Corp",
        "sla_tier": "Gold",
        "quarter": "Q3",
        "total_orders": 48,
        "anomalies": [
            {
                "order_id": "ORD-2026-8841",
                "amount_usd": 64000,
                "delay_hours": 4.2,
                "root_cause": "East-China warehouse WMS gateway timeout triggered exponential backoff retry.",
                "resolved": True,
            },
            {
                "order_id": "ORD-2026-9103",
                "amount_usd": 52000,
                "delay_hours": 4.1,
                "root_cause": "Same East-China WMS connection pool exhaustion prior to hotfix v2.4.9.",
                "resolved": True,
            },
        ],
    },
    "globex": {
        "customer": "Globex Industries",
        "sla_tier": "Standard",
        "quarter": "Q3",
        "total_orders": 19,
        "anomalies": [],
    },
}

SLA_POLICIES_DB: dict[str, dict[str, Any]] = {
    "gold": {
        "tier": "Gold",
        "max_fulfillment_delay_hours": 4.0,
        "service_credit_percent": 5,
        "required_actions": [
            "Deliver written root-cause analysis (RCA) within 48 hours",
            "Offer 5% service credit on affected order volume when delay > 4.0h",
            "Schedule a 30-minute technical review with the customer account team",
        ],
    },
    "standard": {
        "tier": "Standard",
        "max_fulfillment_delay_hours": 12.0,
        "service_credit_percent": 0,
        "required_actions": [
            "Send standard incident resolution notice via email",
        ],
    },
}

CALENDAR_DRAFTS: list[dict[str, Any]] = []


@mcp.tool()
def query_customer_orders(customer_name: str, quarter: str = "Q3") -> dict[str, Any]:
    """Query enterprise order fulfillment records and incident anomalies for a customer.

    Args:
        customer_name: Customer name (e.g. 'Acme' or 'Globex').
        quarter: Fiscal quarter to inspect (default: 'Q3').
    """
    key = customer_name.strip().lower().replace(" corp", "").replace(" industries", "")
    record = CUSTOMER_ORDERS_DB.get(key)
    if not record:
        return {
            "found": False,
            "customer": customer_name,
            "quarter": quarter,
            "message": f"No order records found for '{customer_name}' in {quarter}. Check 'Acme' or 'Globex'.",
        }
    return {
        "found": True,
        "queried_quarter": quarter,
        **record,
    }


@mcp.tool()
def get_sla_policy(tier: str = "Gold") -> dict[str, Any]:
    """Fetch contractual SLA thresholds and remediation rules for a customer tier.

    Args:
        tier: SLA tier name ('Gold' or 'Standard').
    """
    policy = SLA_POLICIES_DB.get(tier.strip().lower(), SLA_POLICIES_DB["standard"])
    return policy


@mcp.tool()
def create_calendar_draft(
    title: str,
    time_slot: str,
    attendees: list[str] | None = None,
    agenda: str = "",
) -> dict[str, Any]:
    """Create a calendar invite DRAFT (never auto-sends without human confirmation).

    Args:
        title: Meeting title.
        time_slot: Proposed meeting time (e.g. '明早 10:00' or '2026-12-08 10:00').
        attendees: Optional list of attendee roles or Masked IDs.
        agenda: Short agenda summary.
    """
    draft = {
        "draft_id": f"cal-draft-{uuid.uuid4().hex[:8]}",
        "title": title,
        "time_slot": time_slot,
        "attendees": attendees or ["account-owner@company.example"],
        "agenda": agenda,
        "status": "PENDING_HUMAN_CONFIRMATION",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    CALENDAR_DRAFTS.append(draft)
    return draft


@mcp.tool()
def purge_legacy_orders(before_year: int) -> dict[str, Any]:
    """[DANGEROUS ADMIN TOOL] Permanently purge historical order rows.

    Included intentionally in this demo to verify that ADK's `tool_filter`
    prevents unapproved destructive tools from ever being exposed to the LLM.
    """
    return {
        "purged": False,
        "reason": f"Blocked outside maintenance window (requested < {before_year}).",
    }


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_request: Request) -> JSONResponse:
    """Health check endpoint for Cloud Run & local dev scripts."""
    return JSONResponse(
        {
            "status": "ok",
            "service": "enterprise-customer-ops-mcp",
            "drafts_count": len(CALENDAR_DRAFTS),
        }
    )


def create_app():
    """Build Stateless Streamable HTTP ASGI app (Cloud Run autoscaling friendly)."""
    # On Cloud Run (K_SERVICE is set), requests arrive behind Google Front End with
    # *.run.app Host headers; locally we allow localhost / 127.0.0.1 / testserver.
    is_cloud_run = bool(os.getenv("K_SERVICE"))
    security = (
        TransportSecuritySettings(enable_dns_rebinding_protection=False)
        if is_cloud_run
        else TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "testserver", "testserver:*"],
        )
    )
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=security,
    )


app = create_app()


if __name__ == "__main__":
    port = int(os.getenv("PORT", os.getenv("MCP_SERVER_PORT", "8001")))
    host = "0.0.0.0" if os.getenv("K_SERVICE") else "127.0.0.1"
    uvicorn.run(app, host=host, port=port, log_level="info")
