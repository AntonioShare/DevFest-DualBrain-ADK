"""End-to-end integration tests: Live MCPServer + ADK 2.0 McpToolset + Dual-Brain Gateway."""

from __future__ import annotations

import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_mcp_url():
    """Spin up the real Streamable HTTP MCPServer in a background thread."""
    port = _free_port()
    os.environ["DEMO_FORCE_REHEARSAL"] = "true"
    os.environ["REMOTE_MCP_URL"] = f"http://127.0.0.1:{port}/mcp"

    from mcp_server.server import create_app

    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    for _ in range(40):
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)

    yield f"http://127.0.0.1:{port}/mcp"

    server.should_exit = True
    thread.join(timeout=3)


def test_dual_brain_end_to_end(live_mcp_url: str):
    """Verify Edge fast-path, Cloud ADK+MCP execution, tool_filter, and Offline fallback."""
    import importlib

    import customer_agent.agent as agent_mod
    import app.main as main_mod

    # Reload modules so McpToolset binds to our test MCP port
    importlib.reload(agent_mod)
    importlib.reload(main_mod)

    from fastapi.testclient import TestClient

    with TestClient(main_mod.app) as client:
        # 1. Status endpoint confirms MCP health AND tool_filter blocks `purge_legacy_orders`
        status = client.get("/api/status").json()
        assert status["mcp_healthy"] is True
        assert set(status["exposed_mcp_tools"]) == {
            "query_customer_orders",
            "get_sla_policy",
            "create_calendar_draft",
        }
        assert "purge_legacy_orders" not in status["exposed_mcp_tools"]

        # 2. Case A: Edge Fast-Brain (0 cloud requests, local PII redaction)
        res_a = client.post(
            "/api/ask",
            json={
                "prompt": "请把这段会议记录脱敏（隐藏张三手机 138-0013-8899），帮我提炼 3 条待办。",
                "offline": False,
            },
        ).json()
        assert res_a["route"] == "EDGE_LOCAL"
        assert res_a["cloud_requests"] == 0
        assert res_a["pii_redacted_count"] == 1
        assert "0013-8899" not in res_a["answer"]
        assert "138-****-****" in res_a["answer"]

        # 3. Case C: Hybrid Relay (Edge redacts PII -> Cloud ADK calls 3 real MCP tools)
        res_c = client.post(
            "/api/ask",
            json={
                "prompt": "客户李总（手机 139-8877-6655，邮箱 li@acme.com）追问 Acme Q3 订单异常，请按 SLA 给回访方案并建明早 10 点复盘日程。",
                "offline": False,
            },
        ).json()
        assert res_c["route"] == "CLOUD_ADK"
        assert res_c["cloud_requests"] == 1
        assert res_c["pii_redacted_count"] == 2
        # Verify raw PII never crossed the wire to Cloud ADK!
        assert "8877-6655" not in res_c["wire_prompt"]
        assert "li@acme.com" not in res_c["wire_prompt"]
        # Verify real MCP tools were invoked via ADK Runner
        called_tools = [tc["tool_name"] for tc in res_c["tool_calls"]]
        assert called_tools == [
            "query_customer_orders",
            "get_sla_policy",
            "create_calendar_draft",
        ]
        assert "ORD-2026-8841" in res_c["answer"]
        assert "5%" in res_c["answer"]
        assert "PENDING_HUMAN_CONFIRMATION" in res_c["answer"]
        assert res_c["cloud_trace"].startswith("projects/")

        # 4. Offline mode: graceful Edge fallback + sync queue
        res_off = client.post(
            "/api/ask",
            json={
                "prompt": "查一下 Acme 上季度订单异常原因",
                "offline": True,
            },
        ).json()
        assert res_off["route"] == "OFFLINE_FALLBACK"
        assert res_off["cloud_requests"] == 0
        assert "离线兜底模式" in res_off["answer"]
