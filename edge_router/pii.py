"""Local PII detection and redaction (runs strictly on the edge before any cloud call)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Mainland mobile numbers (supports 13800138899, 138-0013-8899, 138 0013 8899)
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)")
# Standard email addresses
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# 18-digit mainland resident ID numbers
_CN_ID_RE = re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")


@dataclass(slots=True)
class RedactionResult:
    redacted_text: str
    redaction_count: int = 0
    pii_types: list[str] = field(default_factory=list)

    @property
    def has_pii(self) -> bool:
        return self.redaction_count > 0


def redact_pii(text: str) -> RedactionResult:
    """Mask phone numbers, emails, and ID numbers locally on the edge."""
    count = 0
    pii_types: list[str] = []

    def _mask_phone(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if "phone" not in pii_types:
            pii_types.append("phone")
        return f"{match.group(1)}-****-****"

    def _mask_email(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if "email" not in pii_types:
            pii_types.append("email")
        return f"{match.group(1)}***@{match.group(2)}"

    def _mask_cn_id(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        if "id_card" not in pii_types:
            pii_types.append("id_card")
        return f"{match.group(1)}********{match.group(2)}"

    out = _PHONE_RE.sub(_mask_phone, text)
    out = _EMAIL_RE.sub(_mask_email, out)
    out = _CN_ID_RE.sub(_mask_cn_id, out)
    return RedactionResult(redacted_text=out, redaction_count=count, pii_types=pii_types)
