"""Required fields before a PDAPP draft is written or Andy is notified.

The request command used to copy the action into ``business_goal`` and a
placeholder sentence into ``data_boundaries``. The portal reviewer then
flagged ``missing_data_boundaries`` on every ticket. This module refuses the
draft until the caller states the goal, the boundaries, and read versus write.
A recurring plan also needs an expiry, an owner, and a destination.
"""
from __future__ import annotations

import re
from typing import Any

DEFAULT_DATA_BOUNDARIES = (
    "Current Mattermost thread/channel and requester-provided context only"
)
READ_OR_WRITE = frozenset({"read", "write"})
_PLACEHOLDERS = frozenset({"tbd", "unknown", "n/a", "na", "none", "null"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RECURRING_RE = re.compile(
    r"(?i)\b(?:recurring|cron|daily|weekly|standing job|every\s+"
    r"(?:day|week|month))\b|每天|每週|每周|定期|排程"
)
_NEGATION_RE = re.compile(r"(?i)\b(?:not|no|don't|do not)\b|不是|不要|非")
_FIELD_LABELS = {
    "business_goal": "the business goal (why this is needed, not a copy of the action)",
    "data_boundaries": "the data boundaries (what may be read or written, and what is out of scope)",
    "read_vs_write": "whether this is a read or a write (read or write)",
    "expiry": "an expiry date (YYYY-MM-DD) because this repeats",
    "owner": "an owner because this repeats",
    "destination": "a destination because this repeats",
}


def _text(value: str | None) -> str:
    return str(value or "").strip()


def _real_text(value: str | None) -> str:
    text = _text(value)
    if text.lower() in _PLACEHOLDERS:
        return ""
    return text


def _is_recurring(*blobs: str) -> bool:
    text = "\n".join(blobs)
    for match in _RECURRING_RE.finditer(text):
        window = text[max(0, match.start() - 16) : match.start()]
        if _NEGATION_RE.search(window):
            continue
        return True
    return False


def _boundaries(data_boundaries: str | None, requested_scope: str | None) -> str:
    explicit = _real_text(data_boundaries) or _real_text(requested_scope)
    if not explicit or explicit == DEFAULT_DATA_BOUNDARIES:
        return ""
    return explicit


def missing_draft_fields(
    *,
    business_goal: str | None,
    data_boundaries: str | None,
    requested_scope: str | None,
    requested_action: str | None,
    read_vs_write: str | None,
    expiry: str | None,
    owner: str | None,
    destination: str | None,
    extra_text: str | None = None,
) -> list[str]:
    """Return the stable field names that must be supplied before a draft."""
    missing: list[str] = []
    action = _text(requested_action)
    goal = _real_text(business_goal)
    if not goal or goal == action:
        missing.append("business_goal")
    if not _boundaries(data_boundaries, requested_scope):
        missing.append("data_boundaries")
    if _text(read_vs_write).lower() not in READ_OR_WRITE:
        missing.append("read_vs_write")
    if _is_recurring(action, _text(extra_text)):
        if not _DATE_RE.match(_text(expiry)):
            missing.append("expiry")
        if not _real_text(owner):
            missing.append("owner")
        if not _real_text(destination):
            missing.append("destination")
    return missing


def draft_intake_refusal(missing: list[str]) -> dict[str, Any] | None:
    """Payload for a draft that must not notify Andy. None when nothing is missing."""
    if not missing:
        return None
    labels = [_FIELD_LABELS[name] for name in missing if name in _FIELD_LABELS]
    listed = "; ".join(labels)
    return {
        "status": "needs_employee_info",
        "capability": "pd_one_admin_approval_request",
        "ticket_id": None,
        "missing_required_fields": list(missing),
        "notified_andy": False,
        "employee_message": (
            "I have not notified Andy and I have not opened a ticket. "
            f"Still needed: {listed}."
        ),
        "safety": {
            "no_ticket_created": True,
            "no_ledger_write": True,
            "andy_not_notified": True,
            "approval_handoff_only": False,
        },
    }
