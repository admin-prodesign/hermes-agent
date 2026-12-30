"""Parity chat/stream control events and portal turn refusals.

Non-parity session streams keep the existing approval-notify shape. A parity
portal turn forwards the pending-controls prompt, plus ``request_id`` and
``run_id``, so the client can answer ``/v1/runs/{run_id}/approval`` and
``/clarify``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gateway.pd_one_dm_identity import current_dm_authority
from gateway.platforms.api_server_portal_identity import portal_owner_marker
from gateway.portal_dm_parity import parity_enabled, portal_private_hr_text
from gateway.session_results import execution_result
from persistence_assembly import open_persistence, profile_scope
from tools.pd_one_hr_fields import filter_private_hr_text, text_has_private_hr_markers
from tools.pd_one_safe_ops import session_destination_allows_private_hr

_HR_RULE_KEY = "_portal_hr_rule"

_REFUSALS = {
    "portal session owner is not authorized": "portal_mattermost_id_missing",
    "portal parity host gates are not loaded": "portal_host_gates_missing",
    "portal session owner could not be resolved": "portal_owner_unresolved",
    "portal artifact root is unavailable": "portal_artifact_root_unavailable",
    "portal tool allowlist is empty": "portal_allowlist_empty",
    "portal turn scope could not be established": "portal_scope_unavailable",
    "portal session has no owner marker": "portal_owner_missing",
    "portal profile config is unreadable": "portal_config_unavailable",
    "scoped turn has no caller identity": "portal_caller_missing",
    "portal session store unavailable": "portal_store_unavailable",
}


def stamp_portal_hr_rule(result: Any) -> Any:
    """Record this parity turn's DM private-HR rule on *result* while the scope is bound."""
    if not isinstance(result, dict):
        return result
    authority = current_dm_authority()
    if authority is None or not authority.parity:
        return result
    result[_HR_RULE_KEY] = [session_destination_allows_private_hr(), authority.chat_id]
    return result


def stamp_captured_portal_hr_rule() -> None:
    """Copy the bound DM rule onto the admission result captured for this turn."""
    captured = execution_result.get()
    if isinstance(captured, dict):
        stamp_portal_hr_rule(captured.get("result"))


def _rule_from_run(run: Any) -> Optional[tuple[bool, str]]:
    if not isinstance(run, dict):
        return None
    rule = run.pop(_HR_RULE_KEY, None)
    if (
        isinstance(rule, (list, tuple)) and len(rule) == 2
        and isinstance(rule[0], bool) and isinstance(rule[1], str)
    ):
        return rule[0], rule[1]
    return None


def _parity_portal_session(session_id: str) -> bool:
    """True when *session_id* is a portal-owned session and parity is on."""
    sid = str(session_id or "").strip()
    if not sid or not parity_enabled():
        return False
    store = open_persistence(profile_scope(), eager=False)
    try:
        row = store.sessions.get(sid)
    finally:
        store.close()
    if row is None:
        return False
    marker = portal_owner_marker({
        "model_config": dict(getattr(row, "model_config", None) or {}),
    })
    return bool(marker.get("employee_id"))


def portal_stream_completed(text: str, run: Any = None, session_id: str = "") -> str:
    """Filter a finished parity reply with the same DM rule as the deltas.

    The rule travels on this run's result. A parity portal run whose result
    has no rule is redacted. An HR or admin DM keeps private HR text.
    """
    raw = str(text or "")
    if not raw:
        return raw
    rule = _rule_from_run(run)
    if rule is None and current_dm_authority() is not None:
        return portal_private_hr_text(raw)
    if rule is None:
        if _parity_portal_session(session_id) and text_has_private_hr_markers(raw):
            return filter_private_hr_text(raw, hr_only=False)
        return raw
    if not text_has_private_hr_markers(raw):
        return raw
    hr_only, chat_id = rule
    return filter_private_hr_text(raw, hr_only=hr_only, chat_id=chat_id)


def portal_refusal_fields(response: Any) -> dict[str, Any]:
    """Stable chat/stream fields for a portal turn that never started."""
    message = str(response or "").strip()
    code = _REFUSALS.get(message)
    if not code:
        return {}
    return {"portal_refusal": True, "code": code, "error": message}


def enqueue_session_stream_control(
    adapter: Any, run_id: str, events: Any, message_id: str, approval_data: dict[str, Any],
    approval_request_event: Callable[..., dict[str, Any]],
) -> None:
    """Enqueue one session-stream control event.

    A parity payload carries ``_portal_control_event``. Every other caller keeps
    the historical ``approval.request`` card.
    """
    event_name = approval_data.get("_portal_control_event")
    if isinstance(event_name, str) and event_name:
        payload = {key: value for key, value in approval_data.items() if key != "_portal_control_event"}
        payload.setdefault("message_id", message_id)
        if event_name == "approval.request":
            adapter._set_run_status(
                run_id, "waiting_for_approval", last_event=event_name, approval=payload)
        elif event_name.endswith(".request"):
            adapter._set_run_status(run_id, "running", last_event=event_name)
        events.enqueue(event_name, payload)
        return
    event = approval_request_event(run_id, approval_data, message_id=message_id)
    adapter._set_run_status(run_id, "waiting_for_approval", last_event="approval.request", approval=event)
    events.enqueue("approval.request", event)
