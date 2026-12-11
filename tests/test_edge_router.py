"""Unit tests for Edge PII redaction and conservative model routing."""

from edge_router.pii import redact_pii
from edge_router.router import EdgeFastBrain


def test_pii_redaction_masks_phone_email_and_id():
    raw = "客户张三手机 138-0013-8899，邮箱 zhangsan@acme.com，身份证 31010119900101123X"
    res = redact_pii(raw)
    assert res.has_pii is True
    assert res.redaction_count == 3
    assert set(res.pii_types) == {"phone", "email", "id_card"}
    assert "0013-8899" not in res.redacted_text
    assert "zhangsan@" not in res.redacted_text
    assert "19900101" not in res.redacted_text
    assert "138-****-****" in res.redacted_text


def test_conservative_routing_rules():
    brain = EdgeFastBrain(ollama_url="http://127.0.0.1:9")  # unreachable port -> instant local engine

    # Narrow PII summary stays on Edge
    d_edge = brain.classify("请把这段会议记录脱敏（手机号 13800138899）并提炼 3 条待办")
    assert d_edge.route == "EDGE_LOCAL"
    assert d_edge.needs_enterprise_tools is False

    # Enterprise data lookup routes to Cloud ADK (with PII pre-redacted)
    d_cloud = brain.classify("客户李总 139-8877-6655 追问 Acme Q3 订单异常，请查 SLA 并建日程")
    assert d_cloud.route == "CLOUD_ADK"
    assert d_cloud.needs_enterprise_tools is True
    assert "8877" not in d_cloud.redaction.redacted_text

    # Offline mode degrades gracefully to local Gemma 4
    d_offline = brain.classify("查一下 Acme 上季度订单异常", offline=True)
    assert d_offline.route == "OFFLINE_FALLBACK"
    assert d_offline.needs_enterprise_tools is True
