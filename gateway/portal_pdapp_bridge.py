"""Portal PDAPP bridge: a real Mattermost DM anchor, then the existing intake.

The employee's Mattermost id comes from the bound portal scope. Model-supplied
channel and post ids are ignored. Outcomes stay on the existing admin listener,
which replies in the DM thread. No new ledger endpoint is added.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from gateway.platforms._shared import get_scoped_secret
from hermes_cli.profiles import get_active_profile_name, get_profile_dir
from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

_ANCHOR_TTL_S = 15 * 60
_ANCHOR_MIN_INTERVAL_S = 60
_ID_LEN = 26
_ANCHOR_TEXT = "PD One portal approval anchor"
_LEDGER_REL = Path("legacy-openclaw") / "workspace" / "state" / "admin-approval-tickets.jsonl"
_PROFILE_HOME_ENVS = ("HERMES_PROFILE_HOME", "PD_ONE_PROFILE_HOME")

msvcrt = None
try:
    import fcntl
except ImportError:  # pragma: no cover - platform-specific fallback
    fcntl = None
    try:
        import msvcrt
    except ImportError:  # pragma: no cover - platform-specific fallback
        msvcrt = None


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


def ensure_portal_anchor(user_id: str, session_id: str, summary: str = "") -> dict[str, Any]:
    """Post one neutral DM anchor for this portal session, reusing a recent one."""
    del summary
    user_id = str(user_id or "").strip()
    session_id = str(session_id or "").strip()
    with _state_lock():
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
        body = f"{_ANCHOR_TEXT}\nsession: {session_id}"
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
    if not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return False
    owner = ""
    found = False
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        nested = row.get("ticket") if isinstance(row.get("ticket"), dict) else {}
        row_ticket = str(row.get("ticket_id") or nested.get("ticket_id") or "")
        if row_ticket != ticket_id:
            continue
        found = True
        requester = str(
            row.get("requester_user_id") or nested.get("requester_user_id") or ""
        ).strip()
        if requester:
            owner = requester
    return found and owner == user_id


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


def _ledger_path() -> Path:
    """Approval ledger path, resolved the same way safe-ops resolves APPROVAL_LEDGER."""
    return _pdone_profile_root() / _LEDGER_REL


def _pdone_profile_root() -> Path:
    """PD One profile folder: explicit profile home, else the served profile, else profiles/pdone."""
    for key in _PROFILE_HOME_ENVS:
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw).expanduser()
    named = _named_profile_dir()
    if named is not None:
        return named
    home = Path(get_hermes_home())
    if home.parent.name == "profiles":
        return home
    return home / "profiles" / "pdone"


def _named_profile_dir() -> Optional[Path]:
    """Profile directory named by the runtime, matching safe-ops profile_root."""
    name = ""
    for key in ("HERMES_PROFILE_NAME", "HERMES_PROFILE"):
        raw = os.environ.get(key, "").strip()
        if raw:
            name = raw
            break
    if not name:
        try:
            name = str(get_active_profile_name() or "").strip()
        except (OSError, RuntimeError, ValueError):
            return None
    if not name or name in {"custom", "default"}:
        return None
    try:
        directory = Path(get_profile_dir(name))
    except (OSError, RuntimeError, ValueError):
        return None
    if directory.parent.name != "profiles":
        return None
    return directory


def _state_path() -> Path:
    return Path(get_hermes_home()) / "portal-pdapp-anchors.json"


def _load_state() -> dict[str, Any]:
    path = _state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


@contextmanager
def _state_lock() -> Iterator[None]:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f"{path.name}.lock")
    if fcntl is None and msvcrt is None:
        yield
        return
    if msvcrt and (not lock_path.exists() or lock_path.stat().st_size == 0):
        lock_path.write_text(" ", encoding="utf-8")
    with open(lock_path, "r+" if msvcrt else "a+", encoding="utf-8") as fd:
        _flock(fd, True)
        try:
            yield
        finally:
            _flock(fd, False)


def _flock(fd: Any, lock: bool) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX if lock else fcntl.LOCK_UN)
        return
    if msvcrt is None:
        return
    fd.seek(0)
    locking = getattr(msvcrt, "locking", None)
    if callable(locking):
        mode = getattr(msvcrt, "LK_LOCK" if lock else "LK_UNLCK", 0)
        locking(fd.fileno(), mode, 1)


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
        return (
            str(get_scoped_secret("MATTERMOST_URL", "") or ""),
            str(get_scoped_secret("MATTERMOST_TOKEN", "") or ""),
        )
    except (OSError, RuntimeError, ValueError):
        return "", ""
