"""Parity chat/stream control events and portal turn refusals.

Non-parity session streams keep the existing approval-notify shape. A parity
portal turn forwards the pending-controls prompt, plus ``request_id`` and
``run_id``, so the client can answer ``/v1/runs/{run_id}/approval`` and
``/clarify``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gateway.portal_dm_parity import parity_enabled
from tools.pd_one_hr_fields import filter_private_hr_text, text_has_private_hr_markers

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


def portal_stream_completed(text: str) -> str:
    """Filter a finished parity reply after the turn scope has been cleared.

    Stream deltas are filtered while the turn is bound. ``assistant.completed``
    is emitted later, so this applies the same private-HR rule from the parity
    switch alone. Private HR lookup stays closed on a portal turn.
    """
    raw = str(text or "")
    if not raw or not parity_enabled():
        return raw
    if not text_has_private_hr_markers(raw):
        return raw
    return filter_private_hr_text(raw, hr_only=False)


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
