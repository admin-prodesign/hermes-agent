"""Refuse a PDAPP draft the executor would only be able to block.

The reason codes and the matchers are the same ones hermes-backup
``under_scope_blockers`` uses (PR 9). A leading negation does not count.
This module does not read ``hard_scope_patterns`` and does not write a ledger.
"""
from __future__ import annotations

import re
from typing import Any

_NEGATED_PREFIX = re.compile(
    r"(?i)(?:\b(?:do not|don't|dont|never|not an|not a|no)\b|不是|不要|勿)\W*$"
)
_WRITE_VERB = re.compile(
    r"(?i)\b(write|update|set|put|store|rotate|change|edit|overwrite|patch|reload|修改|寫入|變更)\b"
)
_SECRET_STORE = re.compile(r"(?i)\bsecret[\s-]*store\b")
_DEPLOY = re.compile(
    r"(?i)\b(deploy(?:ment)?|phased[\s-]?rollout|production[\s-]?rollout|public[\s-]?static(?:[\s-]+reload)?)\b"
)
_PERMISSION_CHANGE = re.compile(
    r"(?i)\b(permission[\s-]?changes?|change[\s-]+permissions?|acl[\s-]?change|grant[\s-]+access|修改權限|權限變更)\b"
)
_HOME_PATH = re.compile(
    r"(?:/home/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)+|~/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*)"
)
_REASON_ORDER = (
    "secret_store_write_not_in_grant",
    "deployment_not_in_grant",
    "permission_change_not_in_grant",
    "live_home_change_not_in_grant",
)


def _affirmative_match(pattern: re.Pattern[str], text: str) -> bool:
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 48) : match.start()]
        if _NEGATED_PREFIX.search(prefix) is None:
            return True
    return False


def _flag_granted(scope: dict[str, Any], grant: dict[str, Any], flag: str) -> bool:
    return scope.get(flag) is True or grant.get(flag) is True


def _allowed_write_targets(scope: dict[str, Any], grant: dict[str, Any]) -> list[str]:
    targets: list[str] = []
    for source in (scope.get("allowed_write_targets"), grant.get("allowed_write_targets")):
        for item in source or []:
            text = str(item or "").strip().rstrip("/")
            if text and text not in targets:
                targets.append(text)
    return targets


def _path_in_grant(path: str, allowed: list[str]) -> bool:
    normalized = str(path or "").rstrip("/")
    for item in allowed:
        if normalized == item or normalized.startswith(item + "/") or item.startswith(normalized + "/"):
            return True
    return False


def under_scope_reasons(
    text: str,
    capability_scope: dict[str, Any] | None = None,
    approval_grant: dict[str, Any] | None = None,
) -> list[str]:
    """Reason codes the executor would block. Empty when the grant covers the text."""
    scope = capability_scope or {}
    grant = approval_grant or {}
    reasons: list[str] = []
    if _affirmative_match(_SECRET_STORE, text) and _WRITE_VERB.search(text):
        if not _flag_granted(scope, grant, "credential_changes_allowed"):
            reasons.append("secret_store_write_not_in_grant")
    if _affirmative_match(_DEPLOY, text) and not _flag_granted(scope, grant, "deployment_allowed"):
        reasons.append("deployment_not_in_grant")
    if _affirmative_match(_PERMISSION_CHANGE, text) and not _flag_granted(scope, grant, "permission_changes_allowed"):
        reasons.append("permission_change_not_in_grant")
    if _WRITE_VERB.search(text):
        allowed = _allowed_write_targets(scope, grant)
        outside = False
        for raw in _HOME_PATH.findall(text):
            path = raw.rstrip(".,;:)]}\"'")
            if path and not _path_in_grant(path, allowed):
                outside = True
                break
        if outside:
            reasons.append("live_home_change_not_in_grant")
    return [reason for reason in _REASON_ORDER if reason in reasons]


def draft_scope_refusal(
    *,
    requested_action: str,
    required_capabilities: list[str] | None = None,
    capability_scope: dict[str, Any] | None = None,
    approval_grant: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Tell both sides the draft will not run. Does not open a ticket."""
    text = "\n".join([requested_action or "", *(required_capabilities or [])])
    reasons = under_scope_reasons(text, capability_scope, approval_grant)
    if not reasons:
        return None
    detail = ", ".join(reasons)
    summary = (
        "This request will not run as drafted. The approval grant does not include "
        f"{detail}. Andy and the requester are being told now; no ticket was opened."
    )
    return {
        "status": "blocked",
        "ticket_id": None,
        "retry_allowed": False,
        "blocked_reason": "blocked: grant does not cover requested work: " + detail,
        "blocked_reasons": reasons,
        "employee_visible_summary": summary,
        "employee_message": summary,
        "andy_message": summary,
        "safety": {
            "no_ticket_created": True,
            "no_ledger_write": True,
            "will_not_run_as_drafted": True,
        },
    }
