#!/usr/bin/env bash
# ============================================================================
# Deploy Enterprise MCP Server + ADK 2.0 Agent to Google Cloud Run
# Dedicated Least-Privilege Agent IAM Identity + Serverless Cloud Run MCP
# ============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT_ID="${GOOGLE_CLOUD_PROJECT:?Set GOOGLE_CLOUD_PROJECT first}"
REGION="${GOOGLE_CLOUD_LOCATION:-asia-east1}"
GEMINI_MODEL="${GEMINI_MODEL:-gemini-4-hydrogen}"
AGENT_SA_NAME="sa-customer-ops-agent"
AGENT_SA_EMAIL="${AGENT_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

echo "1/4 Ensuring dedicated Agent Service Account (${AGENT_SA_EMAIL})..."
gcloud iam service-accounts describe "$AGENT_SA_EMAIL" --project="$PROJECT_ID" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$AGENT_SA_NAME" \
    --display-name="Customer Ops ADK Agent Identity" \
    --project="$PROJECT_ID"

# Least-privilege: Vertex AI user + Cloud Trace writer only
for ROLE in roles/aiplatform.user roles/cloudtrace.agent; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${AGENT_SA_EMAIL}" \
    --role="$ROLE" \
    --quiet >/dev/null
done

# NOTE: `--allow-unauthenticated` is used here for frictionless workshop/demo reproduction.
# In production, switch `enterprise-mcp` to `--no-allow-unauthenticated`, grant
# `roles/run.invoker` to `$AGENT_SA_EMAIL`, and pass an Identity Token header in `StreamableHTTPConnectionParams`.
echo "2/4 Deploying Enterprise MCP Server to Cloud Run..."
STAGE_MCP="$(mktemp -d)"
trap 'rm -rf "$STAGE_MCP" "${STAGE_AGENT:-}"' EXIT
cp "$ROOT_DIR/Dockerfile.mcp" "$STAGE_MCP/Dockerfile"
cp "$ROOT_DIR/requirements.txt" "$STAGE_MCP/requirements.txt"
cp -R "$ROOT_DIR/mcp_server" "$STAGE_MCP/mcp_server"
gcloud run deploy enterprise-mcp \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --source="$STAGE_MCP" \
  --allow-unauthenticated \
  --quiet

MCP_BASE_URL="$(gcloud run services describe enterprise-mcp --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')"
REMOTE_MCP_URL="${MCP_BASE_URL}/mcp"
echo "    MCP Endpoint: ${REMOTE_MCP_URL}"

echo "3/4 Deploying Dual-Brain ADK 2.0 Agent Service to Cloud Run..."
STAGE_AGENT="$(mktemp -d)"
cp "$ROOT_DIR/Dockerfile.agent" "$STAGE_AGENT/Dockerfile"
cp "$ROOT_DIR/requirements.txt" "$STAGE_AGENT/requirements.txt"
cp -R "$ROOT_DIR/customer_agent" "$ROOT_DIR/edge_router" "$ROOT_DIR/app" "$STAGE_AGENT/"
gcloud run deploy dual-brain-agent \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --source="$STAGE_AGENT" \
  --service-account="$AGENT_SA_EMAIL" \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION},GOOGLE_GENAI_USE_VERTEXAI=TRUE,GEMINI_MODEL=${GEMINI_MODEL},REMOTE_MCP_URL=${REMOTE_MCP_URL}" \
  --allow-unauthenticated \
  --quiet

AGENT_URL="$(gcloud run services describe dual-brain-agent --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')"
echo "4/4 Done! Dual-Brain Console URL: ${AGENT_URL}"
