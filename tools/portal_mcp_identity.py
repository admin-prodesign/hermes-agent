"""Overwrite company-data identity on a parity portal turn.

The live MCP child may be an older release, so the Hermes process rewrites
the call before it leaves. Model-supplied requester, sender, username, origin
channel, and ticket values are replaced or dropped. A ticket cannot stand in
for the bound employee.
"""

from __future__ import annotations

from typing import Any

from gateway.portal_turn_scope import current_portal_turn_scope

_IDENTITY_KEYS = (
    "requester_user_id", "requester", "requester_id", "sender_id",
    "mattermost_user_id", "user_id", "employee_id",
)
_DROP_KEYS = (
    "username", "mattermost_username", "origin_channel_id", "ticket", "ticket_id",
)


def bind_mcp_identity(tool_name: str, args: Any) -> Any:
    """Return args with the bound Mattermost id forced onto a parity MCP call."""
    scope = current_portal_turn_scope()
    if scope is None or not scope.parity or not isinstance(args, dict):
        return args
    name = str(tool_name or "")
    if not _company_data_tool(name):
        return args
    user_id = str(scope.mattermost_user_id or "").strip()
    if not user_id:
        return args
    rewritten = dict(args)
    for key in _DROP_KEYS:
        rewritten.pop(key, None)
    present = [key for key in _IDENTITY_KEYS if key in rewritten]
    for key in present or ("requester_user_id",):
        rewritten[key] = user_id
    rewritten["requester_user_id"] = user_id
    rewritten["sender_id"] = user_id
    return rewritten


def _company_data_tool(name: str) -> bool:
    return (
        name.startswith("mcp__pdone_safe_ops__")
        or name.startswith("pd_one_")
        or "safe_ops" in name
    )
