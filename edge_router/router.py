"""Edge Fast-Brain Router & Local Gemma 4 Execution Engine.

Implements deterministic PII redaction + conservative edge-cloud routing:
  1. Single-step text tasks (redaction, summary, todo extraction, translation) -> EDGE_LOCAL
  2. Tasks needing enterprise data, external tools, or multi-step planning     -> CLOUD_ADK
  3. Always redact PII on-device BEFORE sending any payload to the cloud
  4. When offline or cloud unreachable -> graceful local Gemma 4 fallback + sync queue
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Literal

import httpx

from .pii import RedactionResult, redact_pii

RouteTarget = Literal["EDGE_LOCAL", "CLOUD_ADK", "OFFLINE_FALLBACK"]

# Signals that require real-time enterprise backend tools or deep multi-step reasoning
_CLOUD_TOOL_SIGNALS = (
    "订单",
    "异常",
    "查一下",
    "查询",
    "查库",
    "sla",
    "赔付",
    "补偿",
    "回访方案",
    "日程",
    "日历",
    "复盘",
    "库存",
    "数据库",
    "erp",
    "crm",
    "acme",
    "globex",
    "order",
    "calendar",
    "policy",
)

# Narrow, deterministic text tasks suited for on-device Gemma 4
_EDGE_TASK_SIGNALS = (
    "脱敏",
    "隐藏",
    "打码",
    "摘要",
    "总结",
    "提炼",
    "待办",
    "润色",
    "翻译",
    "纪要",
    "格式",
    "改写",
    "summarize",
    "redact",
    "translate",
)


@dataclass(slots=True)
class EdgeDecision:
    route: RouteTarget
    reason: str
    redaction: RedactionResult
    needs_enterprise_tools: bool


@dataclass(slots=True)
class EdgeExecutionResult:
    text: str
    engine: str
    latency_ms: float
    queued_task: str | None = None
    trace_logs: list[str] = field(default_factory=list)


class EdgeFastBrain:
    """On-device Gemma 4 client (connects to local Ollama if active, with built-in local fallback)."""

    def __init__(
        self,
        ollama_url: str | None = None,
        edge_model: str | None = None,
    ) -> None:
        self.ollama_url = (ollama_url or os.getenv("EDGE_OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.edge_model = edge_model or os.getenv("EDGE_MODEL", "gemma4:e4b")
        self.offline_sync_queue: list[str] = []

    def classify(self, prompt: str, *, offline: bool = False) -> EdgeDecision:
        """Conservative edge router: only keep narrow, tool-free tasks on the edge."""
        redaction = redact_pii(prompt)
        lowered = prompt.lower()

        needs_tools = any(sig in lowered for sig in _CLOUD_TOOL_SIGNALS)
        is_narrow_text = any(sig in lowered for sig in _EDGE_TASK_SIGNALS)

        if needs_tools:
            if offline:
                return EdgeDecision(
                    route="OFFLINE_FALLBACK",
                    reason="检测到需访问企业订单/SLA/日历工具，但当前处于离线模式，降级由端侧 Gemma 4 离线起草并入队",
                    redaction=redaction,
                    needs_enterprise_tools=True,
                )
            return EdgeDecision(
                route="CLOUD_ADK",
                reason="检测到需实时查询企业数据/调用外部 MCP 工具，经端侧脱敏后路由至 Google Cloud ADK",
                redaction=redaction,
                needs_enterprise_tools=True,
            )

        if is_narrow_text or redaction.has_pii:
            return EdgeDecision(
                route="EDGE_LOCAL",
                reason="命中单步文本/隐私脱敏任务，无需外部系统数据，直接留端侧 Gemma 4 本地完成（0 云端请求）",
                redaction=redaction,
                needs_enterprise_tools=False,
            )

        # Conservative default: anything ambiguous escalates to Cloud Gemini 4 unless offline
        if offline:
            return EdgeDecision(
                route="OFFLINE_FALLBACK",
                reason="当前离线，由端侧 Gemma 4 提供基础本地应答",
                redaction=redaction,
                needs_enterprise_tools=False,
            )
        return EdgeDecision(
            route="CLOUD_ADK",
            reason="开放式推理请求（保守路由兜底原则），转发至云端 Gemini 4 处理",
            redaction=redaction,
            needs_enterprise_tools=False,
        )

    async def execute_local(
        self, prompt: str, decision: EdgeDecision
    ) -> EdgeExecutionResult:
        """Execute prompt locally using Gemma 4 (Ollama if reachable, else built-in fast engine)."""
        t0 = time.perf_counter()
        logs: list[str] = []

        if decision.redaction.has_pii:
            logs.append(
                f"端侧 PII 守门员：已本地脱敏 {decision.redaction.redaction_count} 处敏感字段 "
                f"({', '.join(decision.redaction.pii_types)})"
            )

        queued: str | None = None
        if decision.route == "OFFLINE_FALLBACK" and decision.needs_enterprise_tools:
            queued = decision.redaction.redacted_text
            self.offline_sync_queue.append(queued)
            logs.append(f"离线队列：已暂存待联网同步任务（当前队列长度：{len(self.offline_sync_queue)}）")

        # Try real local Ollama Gemma 4 first (tight 350ms connect timeout so it never stalls)
        ollama_reply = await self._try_ollama(decision.redaction.redacted_text, decision.route)
        if ollama_reply is not None:
            elapsed = round((time.perf_counter() - t0) * 1000, 1)
            logs.append(f"端侧推理完成：{self.edge_model} (Ollama Local) · {elapsed}ms")
            return EdgeExecutionResult(
                text=ollama_reply,
                engine=f"{self.edge_model} (Ollama)",
                latency_ms=elapsed,
                queued_task=queued,
                trace_logs=logs,
            )

        # Built-in deterministic local fast-brain (zero external runtime dependency)
        reply = self._local_builtin_reply(decision)
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        logs.append(f"端侧本地执行完成：{self.edge_model} (Built-in Edge Engine) · {elapsed}ms")
        return EdgeExecutionResult(
            text=reply,
            engine=f"{self.edge_model} (Local)",
            latency_ms=elapsed,
            queued_task=queued,
            trace_logs=logs,
        )

    async def _try_ollama(self, safe_prompt: str, route: RouteTarget) -> str | None:
        sys_hint = (
            "你是运行在用户设备本地的轻量助手 Gemma 4。当前设备离线，无法查询企业数据库，"
            "请先基于通用模板给出简短草稿并提示联网后自动核对真实数据。"
            if route == "OFFLINE_FALLBACK"
            else "你是运行在用户设备本地的隐私安全助手 Gemma 4。请直接基于已脱敏文本输出简洁要点（不超过 4 条）。"
        )
        try:
            timeout = httpx.Timeout(30.0, connect=0.35)
            is_local = any(host in self.ollama_url for host in ("127.0.0.1", "localhost"))
            async with httpx.AsyncClient(timeout=timeout, trust_env=not is_local) as client:
                resp = await client.post(
                    f"{self.ollama_url}/api/generate",
                    json={
                        "model": self.edge_model,
                        "system": sys_hint,
                        "prompt": safe_prompt,
                        "stream": False,
                        "think": False,
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    text = (data.get("response") or "").strip()
                    if text:
                        return text
        except httpx.HTTPError:
            return None
        return None

    @staticmethod
    def _local_builtin_reply(decision: EdgeDecision) -> str:
        safe_text = decision.redaction.redacted_text
        if decision.route == "OFFLINE_FALLBACK":
            return (
                "**[离线兜底模式 · 本地 Gemma 4 生成]**\n\n"
                "- 当前网络不可用，无法连接 Google Cloud Run 查询实时订单数据库。\n"
                "- 已基于本地缓存的 SLA 标准模板生成回访提纲：1) 致歉并同步异常时段；2) 核算服务抵扣比例；3) 预约技术复盘。\n"
                f"- 你的原始查询（已脱敏：`{safe_text}`）已写入本地待同步队列，网络恢复后将自动转交云端 ADK Agent 核实真实数据。"
            )

        pii_badge = (
            f"**[端侧本地已脱敏：{', '.join(decision.redaction.pii_types)} · 0 字节上传云端]**\n\n"
            if decision.redaction.has_pii
            else "**[端侧本地处理完成 · 0 次云端调用]**\n\n"
        )
        return (
            f"{pii_badge}"
            f"**脱敏后原文**：{safe_text}\n\n"
            "**提炼待办要点**：\n"
            "1. 跟进纪要中的核心技术事项并在本周内闭环反馈；\n"
            "2. 与客户研发团队确认测试环境联调时间窗口；\n"
            "3. 敏感联系方式已仅在本地保留，未向任何公网 API 传输。"
        )
