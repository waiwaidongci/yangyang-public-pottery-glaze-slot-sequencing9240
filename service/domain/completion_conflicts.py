"""Compatibility alias for the completion-conflict review module.

The implementation lives in :mod:`service.domain.conflicts`; this module
keeps the longer descriptive import path working for operators and tests.
"""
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
