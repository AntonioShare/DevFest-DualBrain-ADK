"""Edge Fast-Brain package: local PII redaction, conservative routing, and Gemma 4 client."""

from .pii import RedactionResult, redact_pii
from .router import EdgeDecision, EdgeFastBrain

__all__ = ["EdgeDecision", "EdgeFastBrain", "RedactionResult", "redact_pii"]
