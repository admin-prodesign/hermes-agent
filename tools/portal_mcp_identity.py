"""Bind company-data identity on a parity portal turn from the tool schema.

Only parameters the schema declares are set, and only after the registry entry
is known. A ticket stays only when the ledger names the bound requester.
Origin and authorization-context channel fields are bound to the employee's
real Mattermost DM. A channel id that is merely an action target is left alone.
"""

from __future__ import annotations

from typing import Any, Optional

from gateway.portal_pdapp_bridge import ensure_portal_anchor, ticket_belongs_to
from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
from tools.pd_one_safe_ops_class import (
    CONTEXT_CHANNEL_TOOLS, IDENTITY_PARAMS, ORIGIN_PARAMS, TICKET_PARAMS,
    UNVERIFIED_CLAIM_PARAMS, bare_tool_name, mcp_server_name)

_CALLER_USERNAME_TOOLS = frozenset({"pd_one_drive_acl_authorize"})


def schema_properties(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    params = schema.get("parameters")
    if isinstance(params, dict) and isinstance(params.get("properties"), dict):
        return params["properties"]
    if isinstance(schema.get("properties"), dict):
        return schema["properties"]
    return {}


def bind_mcp_identity(
    tool_name: str, args: Any, schema: Any = None, agent: Any = None,
) -> tuple[Any, Optional[str]]:
    """Rewrite declared identity fields. Returns ``(args, refusal)``."""
    try:
        scope = active_portal_scope(agent)
    except PortalScopeMissing:
        return args, "portal turn scope is not available"
    if scope is None or not scope.parity or not isinstance(args, dict):
        return args, None
    if not _company_data_tool(tool_name):
        return args, None
    user_id = str(scope.mattermost_user_id or "").strip()
    if not user_id:
        return args, "portal turn has no Mattermost identity"
    props = schema_properties(schema)
    rewritten = _identity_fields(dict(args), props, user_id, bare_tool_name(tool_name))
    refusal = _claim_or_ticket_refusal(rewritten, props, user_id)
    if refusal:
        return rewritten, refusal
    return _bind_origin(rewritten, props, bare_tool_name(tool_name), user_id, scope)


def _identity_fields(rewritten: dict[str, Any], props: dict[str, Any], user_id: str, bare: str) -> dict[str, Any]:
    for key in IDENTITY_PARAMS:
        if key in props:
            rewritten[key] = user_id
        else:
            rewritten.pop(key, None)
    if bare in _CALLER_USERNAME_TOOLS and "username" in props:
        rewritten.pop("username", None)
    return rewritten


def _claim_or_ticket_refusal(rewritten: dict[str, Any], props: dict[str, Any], user_id: str) -> Optional[str]:
    for key in UNVERIFIED_CLAIM_PARAMS:
        if key in props and str(rewritten.get(key) or "").strip():
            return "authorization post claims cannot be verified on this portal turn"
    for key in TICKET_PARAMS:
        if key not in props:
            continue
        ticket = str(rewritten.get(key) or "").strip()
        if ticket and not ticket_belongs_to(ticket, user_id):
            return "ticket is not available on this portal turn"
    return None


def _bind_origin(
    rewritten: dict[str, Any], props: dict[str, Any], bare: str, user_id: str, scope: Any,
) -> tuple[Any, Optional[str]]:
    origin_keys = [key for key in ORIGIN_PARAMS if key in props]
    context_channel = bare in CONTEXT_CHANNEL_TOOLS and "channel_id" in props
    context_root = bare in CONTEXT_CHANNEL_TOOLS and "root_id" in props
    if not (origin_keys or context_channel or context_root):
        return rewritten, None
    anchor = ensure_portal_anchor(user_id, scope.artifact_session_id, "portal origin")
    if not anchor.get("ok"):
        return rewritten, "portal Mattermost origin is unavailable"
    channel_id = str(anchor.get("channel_id") or "")
    post_id = str(anchor.get("post_id") or "")
    for key in origin_keys:
        if key == "origin_channel_name":
            rewritten[key] = "direct"
        elif key.endswith("channel_id"):
            rewritten[key] = channel_id
        else:
            rewritten[key] = post_id
    if context_channel:
        rewritten["channel_id"] = channel_id
    if context_root:
        rewritten["root_id"] = post_id
    return rewritten, None


def _company_data_tool(name: str) -> bool:
    text = str(name or "")
    return (
        mcp_server_name(text) == "pdone_safe_ops"
        or text.startswith("pd_one_")
        or bare_tool_name(text) in {"apps_script_project_ops", "appsheet_record_ops", "call_function_twin"}
    )
