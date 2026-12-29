"""Portal-owner limit for ``session_search``.

A scoped portal turn is identified by the server-set ``_pd_portal_owner`` marker
on the current session, walking ``parent_session_id`` so a delegated child stays
inside the same employee. Unmarked sessions keep profile-wide recall.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Optional

PORTAL_OWNER_KEY = "_pd_portal_owner"
_WALK_LIMIT = 32

_portal_employee: ContextVar[str] = ContextVar("session_search_portal_employee", default="")


def marker_employee(meta: Any) -> str:
    config = getattr(meta, "model_config", None) or {}
    if not isinstance(config, dict):
        return ""
    marker = config.get(PORTAL_OWNER_KEY)
    if not isinstance(marker, dict):
        return ""
    return str(marker.get("employee_id") or "").strip()


def employee_for_session(persistence: Any, session_id: Optional[str]) -> str:
    """Employee id from this session or the nearest marked ancestor, else ``""``."""
    seen: set[str] = set()
    current = str(session_id or "").strip()
    for _ in range(_WALK_LIMIT):
        if not current or current in seen:
            return ""
        seen.add(current)
        meta = persistence.sessions.get(current)
        if meta is None:
            return ""
        employee = marker_employee(meta)
        if employee:
            return employee
        parent = getattr(meta, "parent_session_id", None)
        current = str(parent or "").strip()
    return ""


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


def portal_recall_blocks(persistence: Any, session_id: Optional[str]) -> bool:
    """True when the active portal turn must not see *session_id*."""
    employee = current_portal_employee()
    return bool(employee) and not session_allowed_for_employee(persistence, session_id, employee)
