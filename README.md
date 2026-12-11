# 双脑智能体 — 基于 ADK 构建端云协同 AI Agent

DevFest 演讲《**双脑智能体-基于ADK构建端云协同 AI Agent**》配套完整可运行代码仓库。

一条链路跑通 **端侧快脑（Gemma 4 + 本地 PII 脱敏）** + **云端深脑（Google Cloud + Gemini 4 + ADK 2.0）** + **远程工具（Streamable HTTP MCP）**。

---

## 架构与目录结构

```text
DevFest-DualBrain-ADK/
├── edge_router/              # [端侧快脑] 本地 PII 脱敏 + 保守分级路由 + Gemma 4 (Ollama / 内置离线引擎)
│   ├── pii.py                # 手机号 / 邮箱 / 身份证端侧打码，原始隐私不出端
│   └── router.py             # EDGE_LOCAL / CLOUD_ADK / OFFLINE_FALLBACK 三路调度
├── customer_agent/           # [云端深脑] 标准 ADK 2.0 Python 包（支持 adk web 与一键上云）
│   ├── __init__.py           # 暴露 root_agent 供 ADK CLI 自动发现
│   ├── agent.py              # 核心 20 行：LlmAgent + McpToolset(Streamable HTTP) + tool_filter
│   └── rehearsal_llm.py      # 本地零配置调试 BaseLlm（同样走真实 ADK Runner + 真实 MCP 协议）
├── mcp_server/
│   └── server.py             # 企业 MCP Server（MCP Python SDK v2 · Stateless Streamable HTTP）
├── app/
│   ├── main.py               # FastAPI 端云协同网关 + ADK Runner + OpenTelemetry Trace
│   └── static/index.html     # DevFest 风格实时演示控制台（含 Wire Inspector 与断网开关）
├── scripts/dev.sh            # 本地一键同时拉起 MCP (:8001) 与双脑控制台 (:8080)
├── deploy/cloud_run_deploy.sh# 最小权限 Agent IAM 身份创建 + Cloud Run 双服务一键部署
└── tests/                    # pytest 端到端测试（真实拉起 MCPServer + ADK McpToolset 联调）
```

---

## 1. 本地 30 秒跑起来（零配置即可演示）

仓库内置**双模式**：
* **本地开箱即跑模式（默认）**：不填任何 API Key 也能直接跑通 **真实 FastAPI 路由 → 真实 ADK 2.0 `Runner` → 真实 Streamable HTTP `MCPServer` 工具调用 → OpenTelemetry Trace**，克隆仓库即可直接验证完整链路。
* **真实大模型模式**：配置 `GOOGLE_API_KEY`（或开启 `GOOGLE_GENAI_USE_VERTEXAI=TRUE`）自动切换至线上 **Gemini 4**；本地如果启动了 Ollama（`ollama run gemma4:e4b`），端侧自动接入本地真实 **Gemma 4**。

```bash
chmod +x scripts/dev.sh
./scripts/dev.sh
```

浏览器打开 `http://127.0.0.1:8080`，依次点击页面上的三个预设场景：

1. **Case A · 纯端侧快路径**：含手机号的会议纪要总结 → `EDGE_LOCAL`，**0 次云端请求**，敏感号码本地打码。
2. **Case B · 云端 ADK + MCP**：查询 Acme Q3 订单异常 → `CLOUD_ADK`，自动调用 `query_customer_orders`、`get_sla_policy`、`create_calendar_draft` 三个远程 MCP 工具并返回 Cloud Trace ID。
3. **Case C · 端云接力**：输入同时带客户手机/邮箱和订单查询 → **端侧先在本地抹去隐私**（可在页面 Wire Inspector 验证），再把安全文本发给云端 ADK 调 MCP。
4. 勾选右上角 **模拟断网 (Offline)** 再点 Case B → 观察端侧 Gemma 4 自动降级兜底并写入待同步队列。

---

## 2. 使用 ADK 官方可视化调试器 (`adk web`)

因为 `customer_agent/` 完全遵循 ADK 2.0 包规范，你也可以直接启动官方调试界面：

```bash
# 终端 1：启动企业 MCP Server
.venv/bin/python -m mcp_server.server

# 终端 2：启动 ADK Web UI
.venv/bin/adk web .
```

在下拉框选择 `customer_ops_agent`，你会看到 `McpToolset` 中的 `tool_filter` 只放行了 3 个业务工具，而 MCP 服务里故意放置的高危工具 `purge_legacy_orders` 被严格挡在模型上下文之外。

---

## 3. 接入真实 Gemini 4 & 本地 Gemma 4

复制 `.env.example` 为 `.env`：

```bash
cp .env.example .env
```

按需填入：
* **Gemini API**：`GOOGLE_API_KEY=AIza...`
* **Vertex AI / Gemini Enterprise Agent Platform**：
  ```ini
  GOOGLE_GENAI_USE_VERTEXAI=TRUE
  GOOGLE_CLOUD_PROJECT=your-gcp-project-id
  GOOGLE_CLOUD_LOCATION=us-central1
  GEMINI_MODEL=gemini-4-hydrogen
  ```
* **端侧本地 Gemma 4（可选）**：安装 Ollama 后执行 `ollama pull gemma4:e4b`，`edge_router` 检测到 `127.0.0.1:11434` 在线会自动走真实端侧模型推理。

---

## 4. 一键部署到 Google Cloud Run（含独立 Agent IAM 身份）

```bash
export GOOGLE_CLOUD_PROJECT="your-gcp-project-id"
export GOOGLE_CLOUD_LOCATION="asia-east1"
chmod +x deploy/cloud_run_deploy.sh
./deploy/cloud_run_deploy.sh
```

脚本会自动创建独立服务账号 `sa-customer-ops-agent`（仅授予 `roles/aiplatform.user` 与 `roles/cloudtrace.agent` 最小权限），并依次部署 `enterprise-mcp` 与 `dual-brain-agent`。

---

## 5. 运行自动化测试

```bash
.venv/bin/pytest -v
```
