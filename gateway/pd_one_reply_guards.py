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
    if _platform_value(platform) != "mattermost":
        return body
    return guard_file_delivery_claim(body, messages, history_offset)
