"""Parity chat/stream control events and portal turn refusals.

Non-parity session streams keep the existing approval-notify shape. A parity
portal turn forwards the pending-controls prompt, plus ``request_id`` and
``run_id``, so the client can answer ``/v1/runs/{run_id}/approval`` and
``/clarify``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gateway.pd_one_dm_identity import current_dm_authority
from gateway.portal_dm_parity import portal_private_hr_text
from tools.pd_one_hr_fields import filter_private_hr_text, text_has_private_hr_markers
from tools.pd_one_safe_ops import session_destination_allows_private_hr

# Session id -> (hr_only, chat_id). Recorded while the parity turn is bound,
# because assistant.completed is emitted after that scope has been cleared.
_COMPLETED_HR_RULE: dict[str, tuple[bool, str]] = {}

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


def remember_portal_stream_hr_rule(session_id: str) -> None:
    """Keep this parity turn's DM private-HR rule for the later completed event."""
    sid = str(session_id or "").strip()
    authority = current_dm_authority()
    if not sid or authority is None or not authority.parity:
        return
    _COMPLETED_HR_RULE[sid] = (session_destination_allows_private_hr(), authority.chat_id)


def portal_stream_completed(text: str, session_id: str = "") -> str:
    """Filter a finished parity reply with the same DM rule as the deltas.

    Stream deltas are filtered while the turn is bound. ``assistant.completed``
    is emitted after that scope is cleared, so this uses the rule recorded for
    the session. An HR or admin DM keeps private HR text; any other DM does not.
    """
    raw = str(text or "")
    if not raw:
        return raw
    rule = _COMPLETED_HR_RULE.get(str(session_id or "").strip())
    if rule is None:
        return portal_private_hr_text(raw)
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
