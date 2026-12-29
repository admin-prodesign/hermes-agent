"""Default-deny tool-name allowlist for scoped portal turns.

Mattermost, cron, CLI, and unscoped api_server turns leave this module inert.
A scoped portal turn advertises and dispatches only the names returned here.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any, Iterable, Optional

from hermes_cli.config import load_config
from session_rules.tool_call_entries import LEGACY_TOOL_ALIASES

logger = logging.getLogger(__name__)

_BRIDGE_TOOLS = frozenset({"tool_search", "tool_describe", "tool_call"})
_CORE_TOOLS = frozenset({
    "web_search", "web_extract", "todo_list", "session_search",
})
_ARTIFACT_TOOLS = frozenset({
    "portal_artifact_list", "portal_artifact_read",
    "portal_artifact_write", "portal_artifact_edit",
})
_COMPANY_TOOLS = frozenset({"portal_sheets_get_range"})
_IDENTITY_ARGS = frozenset({
    "requester_user_id", "requester", "username", "mattermost_user_id",
    "mattermost_username", "sender_id", "employee_id", "user_id",
    "origin_channel_id", "ticket", "ticket_id",
})

_active: ContextVar[Optional[frozenset[str]]] = ContextVar(
    "portal_tool_allowlist", default=None)


def portal_artifact_tool_names() -> frozenset[str]:
    return _ARTIFACT_TOOLS


def portal_company_tool_names() -> frozenset[str]:
    return _COMPANY_TOOLS


def company_reads_enabled(user_config: Optional[dict[str, Any]] = None) -> bool:
    """Own opt-in switch. Off unless the served profile sets it."""
    raw = user_config
    if raw is None:
        try:
            loaded = load_config()
            raw = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, TypeError):
            logger.exception("portal company-reads switch unreadable")
            return False
    extra = _api_server_extra(raw if isinstance(raw, dict) else {})
    value = extra.get("pd_one_portal_company_reads")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def portal_tool_allowlist(user_config: Optional[dict[str, Any]] = None) -> frozenset[str]:
    names = set(_CORE_TOOLS) | set(_ARTIFACT_TOOLS) | set(_BRIDGE_TOOLS)
    if company_reads_enabled(user_config):
        names |= set(_COMPANY_TOOLS)
    return frozenset(names)


def activate_portal_allowlist(user_config: Optional[dict[str, Any]] = None) -> frozenset[str]:
    names = portal_tool_allowlist(user_config)
    _active.set(names)
    return names


def clear_portal_allowlist() -> None:
    _active.set(None)


def current_portal_allowlist() -> Optional[frozenset[str]]:
    stored = _active.get()
    if stored is not None:
        return stored
    if _portal_caller_bound():
        return portal_tool_allowlist()
    return None


def portal_allowlist_fingerprint() -> Optional[tuple[str, ...]]:
    names = current_portal_allowlist()
    return None if names is None else tuple(sorted(names))


def canonical_portal_tool_name(name: str) -> str:
    """Final name the allowlist judges, after legacy aliases.

    MCP names stay refused. A host plugin may rewrite a short ``pd_one_*`` name
    to ``mcp__...``; stripping that prefix would let the rewritten call through
    whenever the suffix happened to match an allowed tool.
    """
    text = str(name or "").strip()
    mapped = LEGACY_TOOL_ALIASES.get(text)
    if isinstance(mapped, str) and mapped:
        text = mapped
    return text


def portal_tool_refusal(tool_name: str, agent: Any = None) -> Optional[str]:
    from gateway.portal_dm_parity import parity_tool_refusal  # health: allow PLC0415 -- parity imports the allowlist
    from gateway.portal_turn_scope import current_portal_turn_scope  # health: allow PLC0415 -- turn scope imports the allowlist
    scope = current_portal_turn_scope()
    stamped_scope = getattr(agent, "_portal_turn_scope", None) if agent is not None else None
    if getattr(stamped_scope, "parity", False) and (scope is None or not scope.parity):
        return f"{str(tool_name or '').strip() or 'tool'} is not available on this portal turn"
    if (scope is not None and scope.parity) or getattr(stamped_scope, "parity", False):
        return parity_tool_refusal(tool_name)
    allowed = current_portal_allowlist()
    stamped = getattr(agent, "_portal_allowlist", None) if agent is not None else None
    if isinstance(stamped, (set, frozenset)):
        allowed = frozenset(stamped) if allowed is None else allowed & frozenset(stamped)
    if allowed is None:
        if _portal_turn_active() and _portal_caller_lookup_failed():
            return f"{str(tool_name or '').strip() or 'tool'} is not available on a scoped portal turn"
        return None
    raw = str(tool_name or "").strip()
    if raw.startswith("mcp__") or canonical_portal_tool_name(raw).startswith("mcp__"):
        return f"{raw or 'tool'} is not available on a scoped portal turn"
    canonical = canonical_portal_tool_name(raw)
    if raw in allowed or canonical in allowed:
        return None
    return f"{raw or 'tool'} is not available on a scoped portal turn"


def portal_native_tools_blocked() -> bool:
    return current_portal_allowlist() is not None


def filter_advertised_tools(tools: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = current_portal_allowlist()
    if allowed is None:
        return list(tools)
    kept = []
    for tool in tools:
        name = ""
        if isinstance(tool, dict):
            function = tool.get("function")
            if isinstance(function, dict):
                name = str(function.get("name") or "")
            else:
                name = str(tool.get("name") or "")
        if portal_tool_refusal(name) is None:
            kept.append(tool)
    return kept


def reject_model_identity(args: Any) -> Optional[str]:
    if not isinstance(args, dict):
        return None
    present = sorted(key for key in _IDENTITY_ARGS if str(args.get(key) or "").strip())
    if present:
        return "model-supplied identity is not accepted"
    return None


def _portal_caller_bound() -> bool:
    try:
        from gateway.platforms.api_server_portal_identity import current_caller  # health: allow PLC0415 -- portal identity imports tool modules
        return current_caller() is not None
    except Exception:
        logger.debug("portal caller lookup failed", exc_info=True)
        return False


def _portal_caller_lookup_failed() -> bool:
    try:
        from gateway.platforms.api_server_portal_identity import current_caller  # health: allow PLC0415 -- portal identity imports tool modules
        current_caller()
    except Exception:
        logger.debug("portal caller lookup failed", exc_info=True)
        return True
    return False


def _portal_turn_active() -> bool:
    """True when this context already carries a portal allowlist or turn scope."""
    if _active.get() is not None:
        return True
    try:
        from gateway.portal_turn_scope import current_portal_turn_scope  # health: allow PLC0415 -- turn scope imports the allowlist
        return current_portal_turn_scope() is not None
    except Exception:
        logger.debug("portal turn scope lookup failed", exc_info=True)
        return False


def _api_server_extra(raw: dict[str, Any]) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    gateway_raw = raw.get("gateway")
    platforms_raw = raw.get("platforms")
    gateway = gateway_raw if isinstance(gateway_raw, dict) else {}
    platforms = platforms_raw if isinstance(platforms_raw, dict) else {}
    nested_platforms = gateway.get("platforms")
    gateway_platforms = nested_platforms if isinstance(nested_platforms, dict) else {}
    for section in (
        platforms.get("api_server"),
        gateway.get("api_server"),
        gateway_platforms.get("api_server"),
    ):
        if isinstance(section, dict):
            extra.update({key: section[key] for key in section if key != "extra"})
            nested = section.get("extra")
            if isinstance(nested, dict):
                extra.update(nested)
    return extra
