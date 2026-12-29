"""Bind company-data identity on a parity portal turn from the tool schema.

Only parameters the schema declares are set, and only after the registry entry
is known. A ticket stays only when the ledger names the bound requester.
Origin and authorization-context channel fields are bound to the employee's
real Mattermost DM. A channel id that is merely an action target is left alone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from gateway.platforms.api_server_portal_identity import (
    load_portal_settings_from_config, load_user_policy)
from gateway.portal_dm_parity import sender_is_admin
from gateway.portal_pdapp_bridge import ensure_portal_anchor, ticket_belongs_to
from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
from hermes_cli.config import load_config
from hermes_constants import get_hermes_home
from tools.pd_one_safe_ops_class import (
    CONTEXT_CHANNEL_TOOLS, IDENTITY_PARAMS, ORIGIN_PARAMS, TICKET_PARAMS,
    UNVERIFIED_CLAIM_PARAMS, bare_tool_name, mcp_server_name)

_CALLER_USERNAME_TOOLS = frozenset({"pd_one_drive_acl_authorize"})
_APPSHEET_NON_ADMIN_ACTIONS = frozenset({"nl_request"})
_CREATED_BY_KEYS = frozenset({"created by", "created_by", "creator", "requester"})
_CREATED_BY_TEXT = re.compile(
    r"(?:created by|creator|requester)\s*:\s*([^;]+)", re.IGNORECASE)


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
    bare = bare_tool_name(tool_name)
    rewritten = _identity_fields(dict(args), props, user_id, bare)
    refusal = _appsheet_requester_refusal(rewritten, props, bare, user_id)
    if refusal:
        return rewritten, refusal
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


def _appsheet_requester_refusal(
    rewritten: dict[str, Any], props: dict[str, Any], bare: str, user_id: str,
) -> Optional[str]:
    """Stamp Case requester fields from the bound policy record."""
    if bare != "appsheet_record_ops":
        return None
    if "requester_person_id" not in props or "requester_email" not in props:
        return "AppSheet requester mapping is not available on this portal turn"
    person_id, email = _policy_appsheet_requester(user_id)
    if not person_id or not email:
        return "AppSheet requester mapping is not available on this portal turn"
    rewritten["requester_person_id"] = person_id
    rewritten["requester_email"] = email
    if sender_is_admin(user_id):
        return None
    action = str(rewritten.get("action") or "nl_request").strip().lower().replace("-", "_")
    if action not in _APPSHEET_NON_ADMIN_ACTIONS:
        return "AppSheet action is not available to this portal sender"
    if _created_by_spoof(rewritten.get("request"), person_id) or _created_by_spoof(
            rewritten.get("payload"), person_id):
        return "Created By must be the bound portal requester"
    return None


def _created_by_spoof(value: Any, person_id: str) -> bool:
    """True when a request or payload names a Created By other than *person_id*."""
    if isinstance(value, str):
        return any(match.group(1).strip() != person_id for match in _CREATED_BY_TEXT.finditer(value))
    if isinstance(value, dict):
        for key, item in value.items():
            label = str(key or "").strip().lower().replace("_", " ")
            if label in _CREATED_BY_KEYS and str(item or "").strip() not in {"", person_id}:
                return True
            if _created_by_spoof(item, person_id):
                return True
        return False
    if isinstance(value, list):
        return any(_created_by_spoof(item, person_id) for item in value)
    return False


def _policy_appsheet_requester(user_id: str) -> tuple[str, str]:
    """PersonID and company email from the bound Mattermost policy record."""
    try:
        loaded = load_config()
        settings = load_portal_settings_from_config(loaded if isinstance(loaded, dict) else {})
        policy = load_user_policy(settings, user_id)
    except (OSError, RuntimeError, TypeError, ValueError):
        policy = {}
    if not policy.get("found"):
        policy = _policy_file(user_id)
    raw_identity = policy.get("identity")
    identity = raw_identity if isinstance(raw_identity, dict) else {}
    raw_appsheet = policy.get("appsheet")
    appsheet = raw_appsheet if isinstance(raw_appsheet, dict) else {}
    person_id = str(
        identity.get("appsheetPersonId")
        or policy.get("appsheetPersonId")
        or appsheet.get("PersonID")
        or ""
    ).strip()
    email = str(
        policy.get("mattermostEmail")
        or policy.get("companyEmail")
        or appsheet.get("Company Email")
        or ""
    ).strip()
    if "@" not in email:
        email = ""
    return person_id, email


def _policy_file(user_id: str) -> dict[str, Any]:
    path = Path(get_hermes_home()) / "policy-cache" / "mattermost" / "users" / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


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
