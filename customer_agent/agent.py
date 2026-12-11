"""Cloud Deep-Brain Agent built with Google ADK 2.0 + Remote MCP.

Key engineering points:
  - Synchronous `McpToolset` definition (required for Cloud Run / Agent Engine deploy)
  - `StreamableHTTPConnectionParams` pointing at the Enterprise MCP Server
  - `tool_filter` enforcing least-privilege tool exposure (blocks `purge_legacy_orders`)
"""

from __future__ import annotations

import os

from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

from .rehearsal_llm import resolve_model

MCP_URL = os.getenv("REMOTE_MCP_URL", "http://127.0.0.1:8001/mcp")
MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()
_mcp_headers = {"Authorization": f"Bearer {MCP_AUTH_TOKEN}"} if MCP_AUTH_TOKEN else None

# 1. Connect to Enterprise MCP Server over Streamable HTTP (defined synchronously)
enterprise_mcp = McpToolset(
    connection_params=StreamableHTTPConnectionParams(
        url=MCP_URL,
        headers=_mcp_headers,
        timeout=15.0,
    ),
    # Least-privilege whitelist: `purge_legacy_orders` on the MCP server is NEVER exposed
    tool_filter=[
        "query_customer_orders",
        "get_sla_policy",
        "create_calendar_draft",
    ],
)

# 2. Define the Cloud ADK Agent (Gemini 4 Hydrogen by default; Neon/Carbon via GEMINI_MODEL)
root_agent = LlmAgent(
    name="customer_ops_agent",
    model=resolve_model(),
    description="Enterprise Customer Operations specialist backed by real-time MCP tools.",
    instruction=(
        "你是企业客户成功与履约专家。收到客户问题后：\n"
        "1. 必须先调用 `query_customer_orders` 查询真实订单与异常记录，严禁猜测数据；\n"
        "2. 调用 `get_sla_policy` 核对对应等级的 SLA 赔付标准；\n"
        "3. 若用户要求安排复盘/日程，调用 `create_calendar_draft` 创建待确认草稿；\n"
        "4. 输出简洁、结构化的中文结论与可执行回访方案。"
    ),
    tools=[enterprise_mcp],
)
