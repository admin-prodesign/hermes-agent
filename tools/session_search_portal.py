"""Portal-owner limit for ``session_search``.

A scoped portal turn is identified by the server-set ``_pd_portal_owner`` marker
on the current session, walking ``parent_session_id`` so a delegated child stays
inside the same employee. A child whose row is not stored yet keeps the owner
carried in-process. A session without that marker cannot read portal-owned
sessions or their descendants. Unmarked sessions otherwise keep today's recall.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator, Optional

from gateway.platforms.api_server_portal_identity import current_caller
from gateway.session_context import get_session_env
from hermes_cli.config_backend import ConfigIgnoredError
from hermes_cli.config_effective import load_user_config_effective
from hermes_constants import get_hermes_home
from ruamel.yaml.error import YAMLError

PORTAL_OWNER_KEY = "_pd_portal_owner"
_WALK_LIMIT = 32
_TRUE = frozenset({"1", "true", "yes", "on"})

_portal_employee: ContextVar[str] = ContextVar("session_search_portal_employee", default="")
_carried_owner: ContextVar[str] = ContextVar("session_search_portal_carried_owner", default="")
_session_owners: dict[str, str] = {}
logger = logging.getLogger(__name__)


def marker_employee(meta: Any) -> str:
    config = getattr(meta, "model_config", None) or {}
    if not isinstance(config, dict):
        return ""
    marker = config.get(PORTAL_OWNER_KEY)
    if not isinstance(marker, dict):
        return ""
    return str(marker.get("employee_id") or "").strip()


def _session_row(persistence: Any, session_id: str) -> Any:
    """``sessions.get``, retrying once so a single transient read does not change recall."""
    try:
        return persistence.sessions.get(session_id)
    except Exception:
        logger.debug("session_search portal owner read failed once for %s", session_id, exc_info=True)
        return persistence.sessions.get(session_id)


def employee_for_session(persistence: Any, session_id: Optional[str]) -> str:
    """Employee id from this session or the nearest marked ancestor, else ``""``."""
    seen: set[str] = set()
    current = str(session_id or "").strip()
    for _ in range(_WALK_LIMIT):
        if not current or current in seen:
            return ""
        seen.add(current)
        meta = _session_row(persistence, current)
        if meta is None:
            return ""
        employee = marker_employee(meta)
        if employee:
            return employee
        parent = getattr(meta, "parent_session_id", None)
        current = str(parent or "").strip()
    return ""


def session_row_missing(persistence: Any, session_id: Optional[str]) -> bool:
    if persistence is None or not session_id:
        return True
    return _session_row(persistence, str(session_id)) is None


def remember_session_owner(session_id: Optional[str], employee_id: str) -> None:
    """Keep *employee_id* for a session whose stored marker is not readable yet."""
    sid = str(session_id or "").strip()
    owner = str(employee_id or "").strip()
    if sid and owner:
        _session_owners[sid] = owner


def remembered_session_owner(session_id: Optional[str]) -> str:
    return _session_owners.get(str(session_id or "").strip(), "")


def session_allowed_for_employee(persistence: Any, session_id: Optional[str], employee_id: str) -> bool:
    if not employee_id:
        return True
    if not session_id:
        return False
    return employee_for_session(persistence, session_id) == employee_id


def bind_portal_recall(employee_id: str):
    return _portal_employee.set(employee_id or "")


def reset_portal_recall(token) -> None:
    _portal_employee.reset(token)


def current_portal_employee() -> str:
    return _portal_employee.get()


def carried_portal_owner() -> str:
    return _carried_owner.get()


@contextmanager
def portal_owner_scope(employee_id: str) -> Iterator[None]:
    """Carry *employee_id* for this turn, including a child with no stored row."""
    owner = str(employee_id or "").strip()
    if not owner:
        yield
        return
    token = _carried_owner.set(owner)
    try:
        yield
    finally:
        _carried_owner.reset(token)


def config_scoping_on(raw: Any) -> bool:
    """True when *raw* requires portal caller identity."""
    if not isinstance(raw, dict):
        return False
    platforms = raw.get("platforms")
    gateway = raw.get("gateway")
    if not isinstance(platforms, dict):
        platforms = {}
    if not isinstance(gateway, dict):
        gateway = {}
    gateway_platforms = gateway.get("platforms")
    if not isinstance(gateway_platforms, dict):
        gateway_platforms = {}
    for section in (platforms.get("api_server"), gateway_platforms.get("api_server"), gateway.get("api_server")):
        if not isinstance(section, dict):
            continue
        extra = section.get("extra") if isinstance(section.get("extra"), dict) else {}
        value = section.get("require_caller_identity", extra.get("require_caller_identity"))
        if str(value or "").strip().lower() in _TRUE or value is True:
            return True
    return False


def profile_scoping_on() -> bool:
    """True when this profile requires portal caller identity. Unreadable config is not scoping."""
    path = Path(get_hermes_home()) / "config.yaml"
    try:
        raw = load_user_config_effective(path, fail_closed=True, backup=False)
    except (OSError, ConfigIgnoredError, ValueError, YAMLError):
        return False
    return config_scoping_on(raw)


def resolve_recall_employee(persistence: Any, session_id: Optional[str]) -> str:
    """Owner for this search: stored marker, remembered child, else the in-process carry."""
    stored = employee_for_session(persistence, session_id) if persistence is not None and session_id else ""
    return stored or remembered_session_owner(session_id) or carried_portal_owner()


def recall_must_refuse(persistence: Any, session_id: Optional[str]) -> bool:
    """Refuse unresolved recall only for an api_server turn or a bound portal caller."""
    if carried_portal_owner() or remembered_session_owner(session_id):
        return False
    if not _unresolved_recall_applies():
        return False
    if persistence is None or session_row_missing(persistence, session_id):
        return True
    return False


def _unresolved_recall_applies() -> bool:
    if _bound_caller_present():
        return True
    platform = get_session_env("HERMES_SESSION_PLATFORM").strip().lower()
    return platform == "api_server" and profile_scoping_on()


def _bound_caller_present() -> bool:
    return current_caller() is not None


def _own_mattermost_dm(persistence: Any, session_id: Optional[str]) -> bool:
    """Parity recall may include this employee's own Mattermost DM sessions."""
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope  # health: allow PLC0415 -- turn scope imports session search
    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        return False
    if scope is None or not scope.parity or not scope.mattermost_user_id or not session_id:
        return False
    if employee_for_session(persistence, session_id):
        return False
    meta = _session_row(persistence, str(session_id))
    if meta is None:
        return False
    source = str(getattr(meta, "source", "") or "").strip().lower()
    chat_type = str(getattr(meta, "chat_type", "") or "").strip().lower()
    user_id = str(getattr(meta, "user_id", "") or "").strip()
    return source == "mattermost" and chat_type in {"dm", "direct"} and user_id == scope.mattermost_user_id


def portal_recall_blocks(persistence: Any, session_id: Optional[str]) -> bool:
    """True when this search must not see *session_id*."""
    employee = current_portal_employee()
    if employee:
        if session_allowed_for_employee(persistence, session_id, employee):
            return False
        return not _own_mattermost_dm(persistence, session_id)
    if not session_id or persistence is None:
        return False
    return bool(employee_for_session(persistence, session_id))
