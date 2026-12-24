"""Mattermost outbound send guard: strip leaked internals, then apply the HR filter."""

from __future__ import annotations

from typing import Any

from plugins.platforms.mattermost.hr_private_output import (
    guard_adapter_outbound as _guard_hr_adapter,
    guard_standalone_outbound as _guard_hr_standalone,
)
from plugins.platforms.mattermost.outbound_sanitize import sanitize_mattermost_outbound


async def guard_adapter_outbound(adapter: Any, chat_id: str, text: str) -> str:
    """Sanitize a live adapter send/edit, then apply the HR destination filter."""
    return await _guard_hr_adapter(adapter, chat_id, sanitize_mattermost_outbound(text))


async def guard_standalone_outbound(
    pconfig: Any,
    chat_id: str,
    text: str,
    session: Any,
    base_url: str,
    headers: dict,
    request_kwargs: dict | None = None,
) -> str:
    """Sanitize cron/script delivery, then apply the HR destination filter."""
    cleaned = sanitize_mattermost_outbound(text)
    return await _guard_hr_standalone(
        pconfig, chat_id, cleaned, session, base_url, headers, request_kwargs,
    )
