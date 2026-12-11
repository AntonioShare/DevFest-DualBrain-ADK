"""Dual-Brain Hybrid AI Agent Gateway (FastAPI + ADK 2.0 Runner + Edge Router).

Orchestrates:
  1. Edge Fast-Brain (Gemma 4 / local PII redaction / offline fallback)
  2. Cloud Deep-Brain (Google ADK 2.0 `LlmAgent` + Gemini 4 + Remote MCP over Streamable HTTP)
  3. OpenTelemetry trace spans formatted for Google Cloud Trace
"""

from __future__ import annotations

import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

load_dotenv()

from customer_agent.agent import MCP_URL, enterprise_mcp, root_agent
from customer_agent.rehearsal_llm import is_live_gemini_configured
from edge_router.router import EdgeFastBrain

APP_NAME = "dual_brain_hybrid_agent"
GCP_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "devfest-dual-brain-demo")
STATIC_DIR = Path(__file__).parent / "static"

# Configure OpenTelemetry TracerProvider (and optional Google Cloud Trace exporter)
_CLOUD_TRACE_ENABLED = os.getenv("ENABLE_CLOUD_TRACE", "").lower() in {"1", "true", "yes"}
_tracer_provider = trace.get_tracer_provider()
if not isinstance(_tracer_provider, TracerProvider):
    _tracer_provider = TracerProvider()
    trace.set_tracer_provider(_tracer_provider)
if _CLOUD_TRACE_ENABLED and GCP_PROJECT:
    try:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        _tracer_provider.add_span_processor(
            BatchSpanProcessor(CloudTraceSpanExporter(project_id=GCP_PROJECT))
        )
    except Exception:
        pass
tracer = trace.get_tracer(APP_NAME)

session_service = InMemorySessionService()
runner = Runner(
    app_name=APP_NAME,
    agent=root_agent,
    session_service=session_service,
)
edge_brain = EdgeFastBrain()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    # ADK 2.0 production rule: explicitly close McpToolset outside `adk web`
    await enterprise_mcp.close()


app = FastAPI(
    title="Dual-Brain Hybrid AI Agent (ADK 2.0 + MCP)",
    version="0.1.0",
    lifespan=lifespan,
)


class AskRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    offline: bool = False
    session_id: str | None = None


class ToolCallStep(BaseModel):
    tool_name: str
    args: dict[str, Any]
    elapsed_ms: float


class AskResponse(BaseModel):
    route: str
    route_reason: str
    model_used: str
    cloud_requests: int
    latency_ms: float
    pii_redacted_count: int
    pii_types: list[str]
    wire_prompt: str
    tool_calls: list[ToolCallStep]
    trace_logs: list[str]
    cloud_trace: str | None = None
    answer: str
    session_id: str


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "app": APP_NAME}


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    """Inspect live Edge + Cloud ADK + MCP health and filtered tool list."""
    mcp_healthy = False
    exposed_tools: list[str] = []
    try:
        # Probe MCP directly via get_tools() (note: Cloud Run GFE reserves `/healthz`)
        tools = await enterprise_mcp.get_tools()
        exposed_tools = [t.name for t in tools]
        mcp_healthy = len(exposed_tools) > 0
    except Exception:
        mcp_healthy = False

    cloud_model = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    live_mode = is_live_gemini_configured()
    return {
        "edge_model": edge_brain.edge_model,
        "cloud_model": cloud_model if live_mode else f"{cloud_model} (stage-rehearsal)",
        "live_gemini_credentials": live_mode,
        "mcp_url": MCP_URL,
        "mcp_healthy": mcp_healthy,
        "exposed_mcp_tools": exposed_tools,
        "offline_queue_size": len(edge_brain.offline_sync_queue),
    }


@app.post("/api/ask", response_model=AskResponse)
async def api_ask(req: AskRequest) -> AskResponse:
    """Dual-Brain entrypoint: Edge Router -> Local Gemma 4 OR Cloud ADK 2.0 + MCP."""
    t_start = time.perf_counter()
    session_id = req.session_id or f"sess-{uuid.uuid4().hex[:10]}"
    user_id = "devfest-demo-user"

    # Step 1: Edge Fast-Brain classification + mandatory local PII redaction
    decision = edge_brain.classify(req.prompt, offline=req.offline)
    classify_ms = round((time.perf_counter() - t_start) * 1000, 1)

    trace_logs: list[str] = [
        f"[{classify_ms}ms] 端侧路由判定 -> {decision.route}（{decision.reason}）"
    ]
    if decision.redaction.has_pii:
        trace_logs.append(
            f"[{classify_ms}ms] 端侧本地 PII 脱敏：{decision.redaction.redaction_count} 处 "
            f"({', '.join(decision.redaction.pii_types)}) 已在设备端打码"
        )

    # Step 2A: Handle on Edge (EDGE_LOCAL or OFFLINE_FALLBACK)
    if decision.route in ("EDGE_LOCAL", "OFFLINE_FALLBACK"):
        edge_res = await edge_brain.execute_local(req.prompt, decision)
        total_ms = round((time.perf_counter() - t_start) * 1000, 1)
        return AskResponse(
            route=decision.route,
            route_reason=decision.reason,
            model_used=edge_res.engine,
            cloud_requests=0,
            latency_ms=total_ms,
            pii_redacted_count=decision.redaction.redaction_count,
            pii_types=decision.redaction.pii_types,
            wire_prompt="(未发送云端 · 数据 100% 留在端侧)",
            tool_calls=[],
            trace_logs=trace_logs + edge_res.trace_logs,
            cloud_trace=None,
            answer=edge_res.text,
            session_id=session_id,
        )

    # Step 2B: Route PII-redacted prompt to Google Cloud ADK 2.0 Runner + Remote MCP
    safe_wire_prompt = decision.redaction.redacted_text
    tool_steps: list[ToolCallStep] = []

    try:
        # Verify remote MCP toolset is reachable before invoking Cloud Gemini
        await enterprise_mcp.get_tools()

        existing = await session_service.get_session(
            app_name=APP_NAME, user_id=user_id, session_id=session_id
        )
        if existing is None:
            await session_service.create_session(
                app_name=APP_NAME, user_id=user_id, session_id=session_id
            )

        with tracer.start_as_current_span("adk.customer_ops_agent.run") as span:
            span.set_attribute("dual_brain.model", os.getenv("GEMINI_MODEL", "gemini-4-hydrogen"))
            span.set_attribute("dual_brain.mcp_url", MCP_URL)
            span.set_attribute("dual_brain.pii_redacted_count", decision.redaction.redaction_count)
            span_ctx = span.get_span_context()
            trace_hex = f"{span_ctx.trace_id:032x}" if span_ctx.trace_id else uuid.uuid4().hex
            cloud_trace_ref = f"projects/{GCP_PROJECT}/traces/{trace_hex}"

            user_msg = types.Content(
                role="user",
                parts=[types.Part.from_text(text=safe_wire_prompt)],
            )

            final_chunks: list[str] = []
            async for event in runner.run_async(
                user_id=user_id,
                session_id=session_id,
                new_message=user_msg,
            ):
                now_ms = round((time.perf_counter() - t_start) * 1000, 1)
                for fc in event.get_function_calls():
                    fc_args = dict(fc.args) if fc.args else {}
                    tool_steps.append(
                        ToolCallStep(
                            tool_name=fc.name or "mcp_tool",
                            args=fc_args,
                            elapsed_ms=now_ms,
                        )
                    )
                    span.add_event(f"mcp.call.{fc.name}", {"args": str(fc_args)})
                    trace_logs.append(f"[{now_ms}ms] MCP 调用 -> {fc.name}({fc_args})")

                for fr in event.get_function_responses():
                    span.add_event(f"mcp.response.{fr.name}")
                    trace_logs.append(f"[{now_ms}ms] MCP 返回 <- {fr.name} OK")

                if event.is_final_response() and event.content and event.content.parts:
                    for part in event.content.parts:
                        if part.text:
                            final_chunks.append(part.text)

            total_ms = round((time.perf_counter() - t_start) * 1000, 1)
            trace_logs.append(f"[{total_ms}ms] Cloud ADK 执行完毕 · Trace 已记录")
            cloud_model_label = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
            if not is_live_gemini_configured():
                cloud_model_label = f"{cloud_model_label} (ADK+MCP Rehearsal)"

        if _CLOUD_TRACE_ENABLED and isinstance(_tracer_provider, TracerProvider):
            try:
                _tracer_provider.force_flush(timeout_millis=3000)
            except Exception:
                pass

        return AskResponse(
                route="CLOUD_ADK",
                route_reason=decision.reason,
                model_used=cloud_model_label,
                cloud_requests=1,
                latency_ms=total_ms,
                pii_redacted_count=decision.redaction.redaction_count,
                pii_types=decision.redaction.pii_types,
                wire_prompt=safe_wire_prompt,
                tool_calls=tool_steps,
                trace_logs=trace_logs,
                cloud_trace=cloud_trace_ref,
                answer="\n\n".join(final_chunks) or "已完成操作。",
                session_id=session_id,
            )
    except Exception as exc:
        # Resilient stage safety net: if Cloud/MCP is down, degrade gracefully to Edge!
        fallback_decision = edge_brain.classify(req.prompt, offline=True)
        edge_res = await edge_brain.execute_local(req.prompt, fallback_decision)
        total_ms = round((time.perf_counter() - t_start) * 1000, 1)
        trace_logs.append(f"[{total_ms}ms] 云端不可达 ({type(exc).__name__})，已自动触发端侧 Gemma 4 兜底")
        return AskResponse(
            route="OFFLINE_FALLBACK",
            route_reason=f"云端连接异常自动降级：{exc}",
            model_used=edge_res.engine,
            cloud_requests=1,
            latency_ms=total_ms,
            pii_redacted_count=decision.redaction.redaction_count,
            pii_types=decision.redaction.pii_types,
            wire_prompt=safe_wire_prompt,
            tool_calls=tool_steps,
            trace_logs=trace_logs + edge_res.trace_logs,
            cloud_trace=None,
            answer=edge_res.text,
            session_id=session_id,
        )


if __name__ == "__main__":
    port = int(os.getenv("PORT", os.getenv("APP_PORT", "8080")))
    host = "0.0.0.0" if os.getenv("K_SERVICE") else "127.0.0.1"
    uvicorn.run(app, host=host, port=port, log_level="info")
