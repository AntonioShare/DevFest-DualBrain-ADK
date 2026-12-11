"""Zero-config local BaseLlm fallback for local development & CI testing.

When `GOOGLE_API_KEY` or `GOOGLE_GENAI_USE_VERTEXAI=TRUE` is configured, ADK uses
the live Gemini 4 model directly. When neither is set (e.g., fresh git clone,
local testing, or pytest), this BaseLlm implementation drives the REAL
ADK Runner + McpToolset tool-calling loop against the live MCP server so every
protocol handshake, tool_filter check, and trace event is 100% genuine.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types


def is_live_gemini_configured() -> bool:
    """Return True if Gemini API key or Vertex AI mode is configured."""
    if os.getenv("DEMO_FORCE_REHEARSAL", "").lower() in {"1", "true", "yes"}:
        return False
    if os.getenv("GOOGLE_API_KEY", "").strip():
        return True
    if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in {"1", "true", "yes"}:
        return True
    return False


def resolve_model() -> str | BaseLlm:
    """Return live Gemini 4 model string if configured, else stage-rehearsal BaseLlm."""
    model_name = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    if is_live_gemini_configured():
        return model_name
    return StageRehearsalGeminiLlm(model=model_name)


class StageRehearsalGeminiLlm(BaseLlm):
    """Deterministic ADK BaseLlm that orchestrates real MCP tool calls step-by-step."""

    model: str = "gemini-4-hydrogen"

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        user_text = ""
        tool_results: dict[str, dict[str, Any]] = {}

        for content in llm_request.contents or []:
            for part in content.parts or []:
                if content.role == "user" and part.text:
                    user_text = part.text
                if part.function_response and part.function_response.name:
                    resp_val = part.function_response.response
                    tool_results[part.function_response.name] = (
                        resp_val if isinstance(resp_val, dict) else {"result": resp_val}
                    )

        customer = "Globex" if "globex" in user_text.lower() else "Acme"
        wants_calendar = any(
            kw in user_text.lower() for kw in ("日程", "会议", "复盘", "calendar", "schedule", "meeting")
        )

        # Turn 1: Call query_customer_orders on the remote MCP server
        if "query_customer_orders" not in tool_results and "query_customer_orders" in (
            llm_request.tools_dict or {}
        ):
            yield LlmResponse(
                model_version=f"{self.model} (rehearsal)",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name="query_customer_orders",
                            args={"customer_name": customer, "quarter": "Q3"},
                        )
                    ],
                ),
                turn_complete=True,
            )
            return

        # Turn 2: Call get_sla_policy based on customer's SLA tier returned by MCP
        order_data = _unwrap_mcp_payload(tool_results.get("query_customer_orders", {}))
        tier = str(order_data.get("sla_tier", "Gold"))
        if "get_sla_policy" not in tool_results and "get_sla_policy" in (
            llm_request.tools_dict or {}
        ):
            yield LlmResponse(
                model_version=f"{self.model} (rehearsal)",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name="get_sla_policy",
                            args={"tier": tier},
                        )
                    ],
                ),
                turn_complete=True,
            )
            return

        # Turn 3: Optionally create calendar draft (requires human confirmation before send)
        if (
            wants_calendar
            and "create_calendar_draft" not in tool_results
            and "create_calendar_draft" in (llm_request.tools_dict or {})
        ):
            slot_match = re.search(r"(明早\s*\d+\s*点|明天[^\s，,。]+|\d{1,2}:\d{2})", user_text)
            time_slot = slot_match.group(1) if slot_match else "明早 10:00"
            yield LlmResponse(
                model_version=f"{self.model} (rehearsal)",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name="create_calendar_draft",
                            args={
                                "title": f"{customer} Q3 订单异常复盘与回访",
                                "time_slot": time_slot,
                                "agenda": f"同步 Q3 仓储网关超时根因与 {tier} SLA 补偿方案",
                            },
                        )
                    ],
                ),
                turn_complete=True,
            )
            return

        # Final Turn: Synthesize grounded response strictly from real MCP outputs
        sla_data = _unwrap_mcp_payload(tool_results.get("get_sla_policy", {}))
        draft_data = _unwrap_mcp_payload(tool_results.get("create_calendar_draft", {}))
        anomalies = order_data.get("anomalies", [])

        if anomalies:
            ids = "、".join(a["order_id"] for a in anomalies)
            max_delay = max(a["delay_hours"] for a in anomalies)
            cause = anomalies[0]["root_cause"]
            finding = (
                f"1. **订单异常核查（MCP 实时查库）**：{order_data.get('customer', customer)} "
                f"在 Q3 共 {order_data.get('total_orders', 0)} 笔订单，发现 {len(anomalies)} 笔延迟异常"
                f"（{ids}，最长延迟 {max_delay}h > SLA 阈值 {sla_data.get('max_fulfillment_delay_hours', 4.0)}h）。"
                f"根因：{cause}"
            )
        else:
            finding = (
                f"1. **订单异常核查（MCP 实时查库）**：{order_data.get('customer', customer)} "
                f"在 Q3 共 {order_data.get('total_orders', 0)} 笔订单，无超时异常记录。"
            )

        credit = sla_data.get("service_credit_percent", 0)
        plan = (
            f"2. **回访与处理方案（匹配 {tier} SLA）**："
            + (
                f"主动提供受影响订单金额 **{credit}% 服务抵扣额度**，并在 48 小时内交付书面 RCA 根因报告与网关连接池扩容说明。"
                if anomalies and credit > 0
                else "按标准 SLA 发送例行月度履约健康报告，无需额外赔付。"
            )
        )

        lines = [finding, plan]
        if draft_data:
            lines.append(
                f"3. **日程草稿已创建（待人工确认）**：`{draft_data.get('draft_id', 'cal-draft')}` "
                f"《{draft_data.get('title', '')}》定于 **{draft_data.get('time_slot', '')}** "
                f"（状态：`{draft_data.get('status', 'PENDING_HUMAN_CONFIRMATION')}`，不会自动外发）。"
            )

        yield LlmResponse(
            model_version=f"{self.model} (rehearsal)",
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text="\n\n".join(lines))],
            ),
            turn_complete=True,
        )


def _unwrap_mcp_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract structured JSON content from an MCP call_tool response envelope."""
    if not raw:
        return {}
    if "structuredContent" in raw and isinstance(raw["structuredContent"], dict):
        sc = raw["structuredContent"]
        return sc.get("result", sc) if isinstance(sc.get("result"), dict) else sc
    if "content" in raw and isinstance(raw["content"], list):
        import json

        for item in raw["content"]:
            text = item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
            if text:
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    pass
    return raw
