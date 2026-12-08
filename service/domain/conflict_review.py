"""Compatibility alias for the completion-conflict review module."""
from .conflicts import (
    FIELD_ROLE,
    RECEIPT_ROLE,
    TIMELINE_KEYS,
    VERDICT_AGREE,
    VERDICT_PROCEED,
    VERDICT_RESCHEDULE,
    analyze,
    check,
    configure,
    detail,
    inspect,
    list_cases,
    list_conflicts,
    open_review,
    reconcile,
    resolve,
    review,
)

__all__ = [
    "FIELD_ROLE", "RECEIPT_ROLE", "TIMELINE_KEYS", "VERDICT_AGREE",
    "VERDICT_PROCEED", "VERDICT_RESCHEDULE", "analyze", "check", "configure",
    "detail", "inspect", "list_cases", "list_conflicts", "open_review",
    "reconcile", "resolve", "review",
]
