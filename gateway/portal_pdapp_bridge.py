"""Portal PDAPP bridge: a real Mattermost DM anchor, then the existing intake.

The employee's Mattermost id comes from the bound portal scope. Model-supplied
channel and post ids are ignored. Outcomes stay on the existing admin listener,
which replies in the DM thread. No new ledger endpoint is added.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_ANCHOR_TTL_S = 15 * 60
_ANCHOR_MIN_INTERVAL_S = 60
_ID_LEN = 26


def resolve_employee_dm(user_id: str) -> dict[str, Any]:
    """Return the bot's direct channel with *user_id*, or an error payload."""
    user_id = str(user_id or "").strip()
    if len(user_id) != _ID_LEN:
        return {"ok": False, "error": "mattermost user id is missing"}
    me = _api("GET", "/api/v4/users/me")
    bot_id = str((me or {}).get("id") or "")
    if len(bot_id) != _ID_LEN:
        return {"ok": False, "error": "mattermost bot identity is unavailable"}
    channel = _api("POST", "/api/v4/channels/direct", [bot_id, user_id])
    channel_id = str((channel or {}).get("id") or "")
    if len(channel_id) != _ID_LEN:
        return {"ok": False, "error": "mattermost direct channel is unavailable"}
    return {"ok": True, "channel_id": channel_id, "bot_id": bot_id}


def ensure_portal_anchor(user_id: str, session_id: str, summary: str) -> dict[str, Any]:
    """Post one DM anchor for this portal session, reusing a recent one."""
    user_id = str(user_id or "").strip()
    session_id = str(session_id or "").strip()
    state = _load_state()
    key = f"{user_id}:{session_id}"
    now = int(time.time())
    previous = state.get(key) if isinstance(state.get(key), dict) else None
    if previous and now - int(previous.get("at") or 0) < _ANCHOR_TTL_S:
        return {
            "ok": True,
            "channel_id": str(previous.get("channel_id") or ""),
            "post_id": str(previous.get("post_id") or ""),
            "reused": True,
        }
    last_at = int(state.get(f"_last_at:{user_id}") or 0)
    if now - last_at < _ANCHOR_MIN_INTERVAL_S and previous is None:
        return {"ok": False, "error": "portal anchor rate limited"}
    dm = resolve_employee_dm(user_id)
    if not dm.get("ok"):
        return dm
    body = (
        "PD One portal approval anchor\n"
        f"session: {session_id}\n"
        f"{str(summary or '').strip()[:900]}"
    )
    post = _api("POST", "/api/v4/posts", {"channel_id": dm["channel_id"], "message": body})
    post_id = str((post or {}).get("id") or "")
    if len(post_id) != _ID_LEN:
        return {"ok": False, "error": "mattermost anchor post failed"}
    state[key] = {"at": now, "channel_id": dm["channel_id"], "post_id": post_id}
    state[f"_last_at:{user_id}"] = now
    _save_state(state)
    return {"ok": True, "channel_id": dm["channel_id"], "post_id": post_id, "reused": False}


def ticket_belongs_to(ticket_id: str, user_id: str) -> bool:
    """True when the approval ledger records *ticket_id* for *user_id*."""
    ticket_id = str(ticket_id or "").strip()
    user_id = str(user_id or "").strip()
    if not ticket_id or not user_id:
        return False
    path = _ledger_path()
    if path is None or not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and str(row.get("ticket_id") or "") == ticket_id:
            return str(row.get("requester_user_id") or "") == user_id
    return False


def portal_origin_for(user_id: str, session_id: str) -> Optional[dict[str, str]]:
    """Existing DM anchor for this session, if the bridge already posted one."""
    state = _load_state()
    row = state.get(f"{user_id}:{session_id}")
    if not isinstance(row, dict):
        return None
    channel_id = str(row.get("channel_id") or "")
    post_id = str(row.get("post_id") or "")
    if len(channel_id) != _ID_LEN or len(post_id) != _ID_LEN:
        return None
    return {"channel_id": channel_id, "post_id": post_id}


def _ledger_path() -> Optional[Path]:
    try:
        from tools.pd_one_ops.pd_one_safe_ops_part0 import APPROVAL_LEDGER
        return Path(APPROVAL_LEDGER())
    except (ImportError, OSError, RuntimeError, ValueError):
        return None


def _state_path() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()) / "portal-pdapp-anchors.json"


def _load_state() -> dict[str, Any]:
    path = _state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")


def _api(method: str, path: str, payload: Any = None) -> Optional[dict[str, Any]]:
    base, token = _mattermost_auth()
    if not base or not token:
        return None
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        base.rstrip("/") + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        logger.debug("portal pdapp mattermost call failed", exc_info=True)
        return None
    return body if isinstance(body, dict) else None


def _mattermost_auth() -> tuple[str, str]:
    try:
        from gateway.platforms._shared import get_scoped_secret
        return (
            str(get_scoped_secret("MATTERMOST_URL", "") or ""),
            str(get_scoped_secret("MATTERMOST_TOKEN", "") or ""),
        )
    except (ImportError, OSError, RuntimeError, ValueError):
        return "", ""
