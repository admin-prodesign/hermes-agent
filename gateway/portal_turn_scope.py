"""One portal turn scope for every scoped gateway turn.

The scope is derived from the stored session marker and the served profile's
policy cache. It is bound for the whole turn, including a reused cached agent,
and cleared with the session environment so it cannot leak into a later turn.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
from gateway.platforms.api_server_portal_identity import (
    CallerIdentity, PortalTurnRefused, artifact_session_id_for, restore_caller)
from gateway.session_context import get_session_env
from tools.portal_allowlist import (
    activate_portal_allowlist, clear_portal_allowlist, portal_tool_allowlist)
from tools.session_search_portal import (
    config_scoping_on, employee_for_session, session_row_missing)

logger = logging.getLogger(__name__)

_SCOPE: ContextVar[Optional[PortalTurnScope]] = ContextVar(
    "portal_turn_scope", default=None)
_RESET: ContextVar[Optional[tuple[Token, Token, Token]]] = ContextVar(
    "portal_turn_scope_reset", default=None)


@dataclass(frozen=True)
class PortalTurnScope:
    employee_id: str
    mattermost_user_id: str
    artifact_session_id: str
    artifact_root: Path
    allowlist: frozenset[str]


def current_portal_turn_scope() -> Optional[PortalTurnScope]:
    return _SCOPE.get()


def stamp_portal_agent(agent: Any) -> Any:
    """Record the bound allowlist on *agent* so dispatch can refuse without context."""
    scope = current_portal_turn_scope()
    if scope is None:
        if hasattr(agent, "_portal_allowlist"):
            delattr(agent, "_portal_allowlist")
        return agent
    agent._portal_allowlist = scope.allowlist
    return agent


def bind_portal_turn_scope(
    persistence: Any, session_id: Optional[str], user_config: Any, *, platform: str = "",
) -> Optional[PortalTurnScope]:
    """Bind owner, Mattermost id, artifact root, and narrowed allowlist.

    A marked session, or an api_server turn on a scoped profile that cannot
    prove the row is unmarked, must establish the scope or the turn is refused.
    Unmarked Mattermost, cron, and CLI turns stay unbound.
    """
    reset_portal_turn_scope()
    platform_name = str(platform or get_session_env("HERMES_SESSION_PLATFORM", "") or "").strip().lower()
    sid = str(session_id or "").strip()
    scoped_api = platform_name == "api_server" and config_scoping_on(user_config)
    employee = ""
    row = None
    if persistence is not None and sid:
        try:
            row = persistence.sessions.get(sid)
            employee = employee_for_session(persistence, sid)
        except Exception as exc:
            if scoped_api or _marked_hint(row):
                raise PortalTurnRefused("portal session owner could not be resolved") from exc
            logger.exception("portal turn scope session lookup failed")
            return None
    unresolved = persistence is None or not sid or session_row_missing(persistence, sid)
    if not employee:
        if scoped_api and unresolved:
            raise PortalTurnRefused("portal session owner could not be resolved")
        return None
    mattermost_id = _resolve_mattermost_id(employee, user_config)
    if not mattermost_id:
        raise PortalTurnRefused("portal session owner is not authorized")
    artifact_id = _artifact_id(row, sid)
    try:
        root = ensure_session_artifact_root(employee, artifact_id)
    except (OSError, ValueError) as exc:
        raise PortalTurnRefused("portal artifact root is unavailable") from exc
    allowlist = narrowed_portal_allowlist(user_config if isinstance(user_config, dict) else {})
    if not allowlist:
        raise PortalTurnRefused("portal tool allowlist is empty")
    caller = CallerIdentity(employee_id=employee, mattermost_user_id=mattermost_id)
    scope = PortalTurnScope(
        employee_id=employee, mattermost_user_id=mattermost_id,
        artifact_session_id=artifact_id, artifact_root=root, allowlist=allowlist)
    caller_token = _caller_token(caller)
    allow_token = _allow_token(allowlist)
    scope_token = _SCOPE.set(scope)
    _RESET.set((scope_token, caller_token, allow_token))
    return scope


def reset_portal_turn_scope() -> None:
    """Clear the turn scope, caller, and allowlist. Safe to call more than once."""
    tokens = _RESET.get()
    _RESET.set(None)
    try:
        if tokens is not None:
            scope_token, caller_token, allow_token = tokens
            _SCOPE.reset(scope_token)
            _restore_caller_token(caller_token)
            _restore_allow_token(allow_token)
        else:
            _SCOPE.set(None)
            restore_caller(None)
            clear_portal_allowlist()
    except Exception:
        logger.exception("portal turn scope reset failed")
        _SCOPE.set(None)
        restore_caller(None)
        clear_portal_allowlist()


def narrowed_portal_allowlist(user_config: dict[str, Any]) -> frozenset[str]:
    """Default allowlist, narrowed by an explicit api_server toolset list."""
    from gateway.platforms.api_server_portal_identity import scoped_portal_toolsets
    from tools.toolsets import resolve_toolset

    names = set(portal_tool_allowlist(user_config))
    toolsets = scoped_portal_toolsets(user_config, activate=False)
    allowed: set[str] = set()
    for toolset in toolsets:
        allowed.update(resolve_toolset(toolset))
    kept = names & allowed
    if toolsets:
        kept.update({"tool_search", "tool_describe", "tool_call"} & names)
    return frozenset(kept)


def _marked_hint(row: Any) -> bool:
    config = getattr(row, "model_config", None) or {}
    return isinstance(config, dict) and isinstance(config.get("_pd_portal_owner"), dict)


def _artifact_id(row: Any, session_id: str) -> str:
    if row is None:
        return session_id
    payload = {"model_config": dict(getattr(row, "model_config", None) or {})}
    return artifact_session_id_for(payload, session_id)


def _resolve_mattermost_id(employee_id: str, user_config: Any) -> str:
    from gateway.platforms.api_server_portal_identity import (
        CallerIdentity, load_portal_settings_from_config, resolve_and_authorize)
    settings = load_portal_settings_from_config(user_config if isinstance(user_config, dict) else {})
    resolved, err = resolve_and_authorize(
        CallerIdentity(employee_id=employee_id), settings, authorize=settings.policy_bridge)
    if err is not None or not resolved:
        return ""
    return str(resolved)


def _caller_token(caller: CallerIdentity) -> Token:
    from gateway.platforms.api_server_portal_identity import _caller_identity
    return _caller_identity.set(caller)


def _allow_token(allowlist: frozenset[str]) -> Token:
    from tools.portal_allowlist import _active
    activate_portal_allowlist()
    return _active.set(allowlist)


def _restore_caller_token(token: Token) -> None:
    from gateway.platforms.api_server_portal_identity import _caller_identity
    _caller_identity.reset(token)


def _restore_allow_token(token: Token) -> None:
    from tools.portal_allowlist import _active
    _active.reset(token)
