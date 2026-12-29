"""One portal turn scope for every scoped gateway turn.

The scope is derived from the stored session marker and the served profile's
policy cache. It is bound for the whole turn, including a reused cached agent,
and cleared with the session environment so it cannot leak into a later turn.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from gateway.platforms.api_server_artifacts import ensure_session_artifact_root
from gateway.platforms.api_server_portal_identity import (
    CallerIdentity, PortalTurnRefused, artifact_session_id_for, load_user_policy,
    load_portal_settings_from_config, portal_owner_marker, resolve_and_authorize,
    restore_caller, scoped_portal_toolsets)
from gateway.session_context import get_session_env
from hermes_constants import get_hermes_home
from tools.portal_allowlist import (
    _active, activate_portal_allowlist, clear_portal_allowlist, portal_tool_allowlist)
from tools.session_search_portal import (
    config_scoping_on, employee_for_session, session_row_missing)
from tools.toolsets import resolve_toolset

logger = logging.getLogger(__name__)

_SCOPE: ContextVar[Optional[PortalTurnScope]] = ContextVar(
    "portal_turn_scope", default=None)
_DISPATCH_REBOUND: ContextVar[bool] = ContextVar(
    "portal_turn_scope_dispatch_rebound", default=False)
_DISPATCH_AGENT: ContextVar[Any] = ContextVar("portal_dispatch_agent", default=None)


class PortalScopeMissing(RuntimeError):
    """A stamped portal agent has no scope on this thread."""


@dataclass(frozen=True)
class PortalTurnScope:
    employee_id: str
    mattermost_user_id: str
    artifact_session_id: str
    artifact_root: Path
    allowlist: frozenset[str]
    parity: bool = False
    scratch_root: Path = Path(".")


def current_portal_turn_scope() -> Optional[PortalTurnScope]:
    return _SCOPE.get()


def active_portal_scope(agent: Any = None) -> Optional[PortalTurnScope]:
    """Scope for this enforcement point: the turn binding, else the agent's stamp.

    A stamped agent whose stamp is missing fails closed.
    """
    if agent is None:
        agent = _DISPATCH_AGENT.get()
    scope = _SCOPE.get()
    if agent is not None and getattr(agent, "_portal_turn_stamped", False) is True:
        stamped = getattr(agent, "_portal_turn_scope", None)
        if not isinstance(stamped, PortalTurnScope):
            raise PortalScopeMissing("stamped portal agent has no scope")
        if scope is not None and scope != stamped:
            raise PortalScopeMissing("portal turn scope does not match the agent stamp")
        return scope if scope is not None else stamped
    return scope


def stamp_portal_agent(agent: Any, parent: Any = None) -> Any:
    """Record the bound scope on *agent*. An ordinary agent is left untouched."""
    if agent is None:
        return agent
    scope = current_portal_turn_scope()
    if scope is None and parent is not None:
        stamped = getattr(parent, "_portal_turn_scope", None)
        scope = stamped if isinstance(stamped, PortalTurnScope) else None
    if scope is None:
        if parent is not None and getattr(parent, "_portal_turn_stamped", False) is True:
            agent._portal_turn_stamped = True
            agent._portal_turn_scope = None
        return agent
    agent._portal_allowlist = scope.allowlist
    agent._portal_turn_scope = scope
    agent._portal_turn_stamped = True
    return agent


def note_portal_dispatch_agent(agent: Any) -> None:
    """Remember the dispatch agent and rebind its stamp when this thread has no scope."""
    _DISPATCH_AGENT.set(agent)
    if agent is None:
        return
    if getattr(agent, "_portal_turn_stamped", False) is True and not isinstance(
            getattr(agent, "_portal_turn_scope", None), PortalTurnScope):
        return
    stamped = getattr(agent, "_portal_turn_scope", None)
    if isinstance(stamped, PortalTurnScope):
        if current_portal_turn_scope() is None:
            _bind_scope(stamped)
            _DISPATCH_REBOUND.set(True)
        return
    if stamped is None and _DISPATCH_REBOUND.get():
        release_portal_dispatch_rebind()


def release_portal_dispatch_rebind() -> None:
    """Drop a scope that dispatch rebound for one tool call."""
    _DISPATCH_AGENT.set(None)
    if not _DISPATCH_REBOUND.get():
        return
    _DISPATCH_REBOUND.set(False)
    reset_portal_turn_scope()


@contextmanager
def using_portal_scope(scope: Optional[PortalTurnScope]) -> Iterator[None]:
    """Bind *scope* for a child turn, then restore the previous binding."""
    if scope is None:
        yield
        return
    previous = _SCOPE.get()
    _bind_scope(scope)
    try:
        yield
    finally:
        if previous is None:
            reset_portal_turn_scope()
        else:
            _bind_scope(previous)


def portal_scratch_root(employee_id: str, artifact_session_id: str) -> Path:
    """Scratch directory under the profile tmp root the document tools already allow."""
    root = Path(get_hermes_home()) / "tmp" / "portal-scratch" / employee_id / artifact_session_id
    root.mkdir(parents=True, exist_ok=True)
    return root


def read_portal_session(persistence: Any, session_id: Optional[str], scoped_api: bool):
    """Session row facts for a portal bind. Safe to call off the owner loop.

    Returns ``(row, employee, unresolved, lookup_failed)``. A failed lookup is
    reported rather than raised so the caller can refuse on the turn task.
    """
    sid = str(session_id or "").strip()
    if persistence is None or not sid:
        return None, "", bool(scoped_api), False
    row = None
    try:
        row = persistence.sessions.get(sid)
        employee = employee_for_session(persistence, sid)
        unresolved = bool(scoped_api and session_row_missing(persistence, sid))
    except Exception:
        logger.debug("portal turn scope session lookup failed", exc_info=True)
        return row, "", False, True
    return row, employee, unresolved, False


def bind_portal_turn_scope(
    persistence: Any, session_id: Optional[str], user_config: Any, *, platform: str = "",
    preloaded: Any = None,
) -> Optional[PortalTurnScope]:
    """Bind owner, Mattermost id, artifact root, and narrowed allowlist.

    A marked session, or an api_server turn on a scoped profile that cannot
    prove the row is unmarked, must establish the scope or the turn is refused.
    Unmarked Mattermost, cron, and CLI turns stay unbound.
    *preloaded* is ``read_portal_session``'s result when the caller already read
    the store off the owner loop.
    """
    reset_portal_turn_scope()
    platform_name = str(platform or get_session_env("HERMES_SESSION_PLATFORM", "") or "").strip().lower()
    sid = str(session_id or "").strip()
    scoped_api = platform_name == "api_server" and config_scoping_on(user_config)
    employee = ""
    row = None
    unresolved = False
    if preloaded is None and persistence is not None and sid:
        preloaded = read_portal_session(persistence, sid, scoped_api)
    if preloaded is not None:
        row, employee, unresolved, lookup_failed = preloaded
        if lookup_failed:
            if scoped_api or _marked_hint(row):
                raise PortalTurnRefused("portal session owner could not be resolved")
            return None
    elif scoped_api:
        unresolved = True
    if not employee:
        if scoped_api and unresolved:
            raise PortalTurnRefused("portal session owner could not be resolved")
        return None
    settings = load_portal_settings_from_config(user_config if isinstance(user_config, dict) else {})
    mattermost_id = _resolve_mattermost_id(employee, row, settings)
    from gateway.portal_dm_parity import parity_enabled, parity_gates_ready
    parity = parity_enabled(user_config if isinstance(user_config, dict) else {})
    if parity and not mattermost_id:
        raise PortalTurnRefused("portal session owner is not authorized")
    if settings.policy_bridge and not mattermost_id:
        raise PortalTurnRefused("portal session owner is not authorized")
    if parity and not parity_gates_ready():
        raise PortalTurnRefused("portal parity host gates are not loaded")
    artifact_id = _artifact_id(row, sid)
    try:
        root = ensure_session_artifact_root(employee, artifact_id)
        scratch = portal_scratch_root(employee, artifact_id) if parity else root
    except (OSError, ValueError) as exc:
        raise PortalTurnRefused("portal artifact root is unavailable") from exc
    allowlist = frozenset() if parity else narrowed_portal_allowlist(
        user_config if isinstance(user_config, dict) else {})
    if not parity and not allowlist:
        raise PortalTurnRefused("portal tool allowlist is empty")
    scope = PortalTurnScope(
        employee_id=employee, mattermost_user_id=mattermost_id,
        artifact_session_id=artifact_id, artifact_root=root, allowlist=allowlist,
        parity=parity, scratch_root=scratch)
    _bind_scope(scope)
    if parity:
        # Stream controls import the DM rule, which reads this scope.
        from gateway.portal_stream_controls import remember_portal_stream_hr_rule
        remember_portal_stream_hr_rule(sid)
    return scope


def reset_portal_turn_scope() -> None:
    """Clear the turn scope, caller, and allowlist. Safe to call more than once."""
    _DISPATCH_REBOUND.set(False)
    _DISPATCH_AGENT.set(None)
    try:
        from gateway.portal_dm_parity import _STREAM_SEEN, _STREAM_SENT
        _STREAM_SEEN.set("")
        _STREAM_SENT.set("")
    except Exception:
        logger.debug("portal stream reset failed", exc_info=True)
    try:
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
    names = set(portal_tool_allowlist(user_config))
    toolsets = scoped_portal_toolsets(user_config, activate=False)
    allowed: set[str] = set()
    for toolset in toolsets:
        allowed.update(resolve_toolset(toolset))
    kept = names & allowed
    if toolsets:
        kept.update({"tool_search", "tool_describe", "tool_call"} & names)
    return frozenset(kept)


def _bind_scope(scope: PortalTurnScope) -> None:
    restore_caller(CallerIdentity(
        employee_id=scope.employee_id, mattermost_user_id=scope.mattermost_user_id))
    if scope.parity:
        clear_portal_allowlist()
    else:
        activate_portal_allowlist()
        _active.set(scope.allowlist)
    _SCOPE.set(scope)


def _marked_hint(row: Any) -> bool:
    config = getattr(row, "model_config", None) or {}
    return isinstance(config, dict) and isinstance(config.get("_pd_portal_owner"), dict)


def _artifact_id(row: Any, session_id: str) -> str:
    if row is None:
        return session_id
    payload = {"model_config": dict(getattr(row, "model_config", None) or {})}
    return artifact_session_id_for(payload, session_id)


def _resolve_mattermost_id(employee_id: str, row: Any, settings: Any) -> str:
    """Return a genuine policy-cache Mattermost id, or ``""``.

    The stored marker id is re-authorized. A lookup by employee id is only a
    fallback for markers written before the id was stored. The employee id is
    never substituted when the cache has no match.
    """
    marker = portal_owner_marker({"model_config": dict(getattr(row, "model_config", None) or {})})
    stored = str(marker.get("mattermost_user_id") or "").strip()
    if stored:
        return stored if _authorized_mattermost_id(stored, settings) else ""
    resolved, err = resolve_and_authorize(
        CallerIdentity(employee_id=employee_id), settings, authorize=settings.policy_bridge)
    if err is not None or not resolved:
        return ""
    if not load_user_policy(settings, resolved).get("found"):
        return ""
    return str(resolved)


def _authorized_mattermost_id(user_id: str, settings: Any) -> bool:
    policy = load_user_policy(settings, user_id)
    if not policy.get("found"):
        return False
    if settings.policy_bridge and (
            policy.get("active") is False or str(policy.get("decision") or "").startswith("deny")):
        return False
    return True
