"""Mattermost final-reply guard: block false file-delivery claims after failed writes."""

from __future__ import annotations

from typing import Any

from agent.file_delivery_claim_guard import guard_file_delivery_claim


def _platform_value(platform: Any) -> str:
    return str(getattr(platform, "value", platform) or "").strip().lower()


def guard_mattermost_final_reply(
    platform: Any,
    text: str,
    messages: list[dict[str, Any]] | None = None,
    history_offset: int = 0,
) -> str:
    """Rewrite a Mattermost reply that claims delivery after an unresolved failed write."""
    body = str(text or "")
    if _platform_value(platform) != "mattermost" and not _parity_portal_turn():
        return body
    return guard_file_delivery_claim(body, messages, history_offset)


def _parity_portal_turn() -> bool:
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        return True
    return scope is not None and bool(scope.parity)
