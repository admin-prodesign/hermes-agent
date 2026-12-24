"""Quiet-window gate. pdone, then the top-level default profile (PD Neo).

A profile is quiet when it has no leases, newest message >= 90s, no live
goal, no in-flight admission, no non-terminal async delegation, no live
resumable subagent, and its gateway's ``busy`` verb says idle. An active
goal whose last activity is older than ``stale_goal_s`` is ignored, unless
its session holds a live lease. Last activity is ``last_turn_at`` (written
with every ``turns_used`` increment) or ``updated_at``; ``created_at`` stands
in only for a goal that never took a turn. A goal with turns but no
last-activity stamp still blocks. The gate does not write goal state. A
missing ``state.db`` for a configured profile is a configuration error and
fails immediately.

An unreachable gateway, or one whose ``busy`` answer is an error, is busy.
The one exception is ``unknown verb: 'busy'``: a gateway that predates the
verb is not busy by itself, so this deploy can land once. Database fallbacks
still apply. A ``queued``, ``started``, or ``unknown`` admission is in flight
when its session was seen inside ``STALE_INFLIGHT_S`` (newest message, else
``sessions.started_at``), or when ``owner_epoch`` equals the current
``runtime_epoch``. Older rows, and rows whose age cannot be proven and that
this gateway epoch does not own, are ignored. A ``resumable`` subagent older
than ``STALE_INFLIGHT_S`` is ignored; one with a null ``updated_at`` still
blocks.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path

from gateway.control_socket import exchange_gateway_control
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence_reader
from scripts.deploy.nemo.layout import (
    DEFAULT_POLL_S,
    DEFAULT_PROFILES,
    DEFAULT_QUIET_S,
    DEFAULT_STALE_GOAL_S,
    profile_home,
)
from scripts.deploy.nemo.multiplex import control_home

# session_admissions has no activity timestamp of its own. A queued, started, or
# unknown row is in flight when its session was seen inside this window, or when
# owner_epoch is the current runtime_epoch. Anything else is abandoned and must
# not pin deploys forever.
STALE_INFLIGHT_S = 6 * 3600.0
_SOCKET_TIMEOUT_S = 2.0
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProfileSnapshot:
    profile: str
    db: Path
    missing: bool
    leases: int
    newest_message_at: float | None
    live_goals: int
    admissions: int = 0
    delegations: int = 0
    subagents: int = 0
    gateway_busy: bool = False

    def quiet(self, now: float, quiet_s: float) -> bool:
        if self.missing or self.leases > 0 or self.live_goals > 0 or self.gateway_busy:
            return False
        if self.admissions or self.delegations or self.subagents:
            return False
        if self.newest_message_at is None:
            return True
        return (now - self.newest_message_at) >= quiet_s


class MissingProfileDatabase(RuntimeError):
    """A configured profile's state.db is absent. Do not wait it out."""

    def __init__(self, snapshots: list[ProfileSnapshot]):
        self.snapshots = tuple(snapshots)
        details = ", ".join(f"{item.profile} ({item.db})" for item in snapshots)
        super().__init__(f"gate: configured profile state database does not exist: {details}")


def _as_float(raw: object) -> float | None:
    if raw in (None, ""):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _as_int(raw: object, default: int = 0) -> int | None:
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _goal_last_activity(data: dict) -> float | None:
    """Newest known activity stamp, or None when unknown.

    ``created_at`` alone only describes a goal that never took a turn; a goal with
    turns needs ``last_turn_at`` or ``updated_at``, otherwise its activity is unknown.
    """
    stamps = {key: _as_float(data.get(key)) for key in ("last_turn_at", "updated_at", "created_at")}
    if _as_int(data.get("turns_used"), 0) != 0 and stamps["last_turn_at"] is None and stamps["updated_at"] is None:
        return None
    known = [stamp for stamp in stamps.values() if stamp is not None]
    return max(known) if known else None


def _idle_age(data: dict, now: float, stale_s: float) -> float | None:
    """Seconds since last activity when that is at least ``stale_s``; None when the goal may be busy."""
    activity = _goal_last_activity(data)
    if activity is None or (now - activity) < stale_s:
        return None
    return now - activity


def _live_goals(store, now: float, stale_s: float, *, profile: str, leased: set[str]) -> int:
    live = 0
    for entry in store.state_meta.list_prefix("goal:"):
        try:
            data = json.loads(entry.value)
        except (TypeError, json.JSONDecodeError):
            live += 1  # unreadable goal state blocks cutover
            continue
        if not isinstance(data, dict) or data.get("status") != "active":
            continue
        if str(entry.key).removeprefix("goal:") in leased:
            live += 1
            continue
        age = _idle_age(data, now, stale_s)
        if age is None:
            live += 1
            continue
        logger.info(
            "gate: ignoring idle goal %s on profile %s (last activity %.0fs / %.1fd ago)",
            entry.key, profile, age, age / 86400,
        )
    return live


def _session_seen_at(store, session_id: str | None) -> float | None:
    if not session_id:
        return None
    seen = store.messages.latest_timestamp(SessionId(session_id))
    if seen is not None:
        return _as_float(seen)
    return store.sessions.started_at_if_present(SessionId(session_id))


def _inflight_admission(
    seen: float | None, owner_epoch: int | None, current_epoch: int | None, now: float,
) -> bool:
    """Busy when the session was seen inside the window, or this gateway epoch owns the row.

    The same decision covers ``queued``, ``started``, and ``unknown``.
    """
    if seen is not None and (now - seen) < STALE_INFLIGHT_S:
        return True
    return owner_epoch is not None and current_epoch is not None and owner_epoch == current_epoch


def _log_stale_admission(profile: str, seq: object, status: object, age: float) -> None:
    logger.info(
        "gate: ignoring stale admission seq=%s status=%s age=%.0fs on profile %s",
        "-" if seq is None else seq, status, age, profile,
    )


def _count_admissions(store, now: float, *, profile: str) -> int:
    current = store.runtime.current_epoch()
    count = 0
    for row in store.admissions.list_pending_admission_probes():
        if row.status not in ("queued", "started", "unknown"):
            continue
        seen = _session_seen_at(store, row.target_session_id)
        if _inflight_admission(seen, row.owner_epoch, current, now):
            count += 1
            continue
        if seen is not None:
            _log_stale_admission(profile, row.seq, row.status, now - seen)
    return count


def _count_subagents(store, now: float) -> int:
    count = 0
    for row in store.coordination.list_subagent_activity():
        if row.state in ("running", "claimed"):
            count += 1
            continue
        if row.state != "resumable":
            continue
        seen = _as_float(row.updated_at)
        if seen is None or (now - seen) < STALE_INFLIGHT_S:
            count += 1
    return count


def inspect_db(
    profile: str, db_path: Path, now: float, *, stale_goal_s: float = DEFAULT_STALE_GOAL_S,
) -> ProfileSnapshot:
    """Read-only snapshot. A missing database is not quiet."""
    if not db_path.is_file():
        return ProfileSnapshot(profile, db_path, True, 0, None, 0)
    with open_persistence_reader(db_path, patience_s=5) as store:
        leases = store.coordination.list_live_lease_keys(now=now)
        return ProfileSnapshot(
            profile, db_path, False,
            len(leases),
            store.messages.newest_timestamp(),
            _live_goals(store, now, stale_goal_s, profile=profile, leased={key for key in leases if key}),
            _count_admissions(store, now, profile=profile),
            store.coordination.count_nonterminal_delegations(),
            _count_subagents(store, now),
        )


def _unsupported_busy(response: dict) -> bool:
    error = str(response.get("error") or "")
    return error.startswith("unknown verb:") and "'busy'" in error


def _positive(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _answered_busy(result: dict) -> bool:
    """Idle only when the verb says so and every count it reported is zero."""
    if result.get("busy") is not False:
        return True
    counts = result.get("counts")
    if isinstance(counts, dict) and any(_positive(value) for value in counts.values()):
        return True
    return _positive(result.get("desktop_tui_uncovered")) or _positive(result.get("desktop_tui"))


def gateway_busy(home: Path, profile: str, *, timeout: float = _SOCKET_TIMEOUT_S) -> bool:
    """True when this profile's gateway has in-flight work, or cannot say that it does not.

    ``unknown verb: 'busy'`` is the carve-out for a gateway that predates the verb.
    Unreachable, timed out, malformed, and every other error are busy.
    """
    response, reached = exchange_gateway_control(control_home(home, profile), "busy", timeout=timeout)
    if not reached or not isinstance(response, dict):
        return True
    if response.get("ok") is not True:
        return not _unsupported_busy(response)
    result = response.get("result")
    if not isinstance(result, dict):
        return True
    return _answered_busy(result)


def profile_db(home: Path, name: str) -> Path:
    return profile_home(home, name) / "state.db"


def all_quiet(snapshots: list[ProfileSnapshot], now: float, quiet_s: float) -> bool:
    return bool(snapshots) and all(item.quiet(now, quiet_s) for item in snapshots)


def _mark_gateway_busy(home: Path, snapshots: list[ProfileSnapshot], probe) -> list[ProfileSnapshot]:
    marked: list[ProfileSnapshot] = []
    for item in snapshots:
        try:
            busy = bool(probe(home, item.profile))
        except Exception:
            logger.warning("gate: busy probe failed for %s", item.profile, exc_info=True)
            busy = True
        marked.append(replace(item, gateway_busy=busy))
    return marked


def poll_until_quiet(
    home: Path, profiles: tuple[str, ...] = DEFAULT_PROFILES, *,
    quiet_s: float = DEFAULT_QUIET_S, poll_s: float = DEFAULT_POLL_S, timeout_s: float = 600.0,
    stale_goal_s: float = DEFAULT_STALE_GOAL_S,
    now_fn=time.time, sleep_fn=time.sleep, clock_fn=time.monotonic,
    busy_fn=None,
) -> tuple[bool, list[ProfileSnapshot]]:
    """Poll every ``poll_s`` until every profile is quiet or ``timeout_s`` elapses.

    A missing ``state.db`` for a configured profile raises ``MissingProfileDatabase``
    on the first inspect instead of waiting out the timeout. ``busy_fn(home, profile)``
    overrides the control-socket probe; the default treats an unreachable socket as busy.
    """
    probe = gateway_busy if busy_fn is None else busy_fn
    started = clock_fn()
    latest: list[ProfileSnapshot] = []
    while True:
        now = float(now_fn())
        latest = [
            inspect_db(name, profile_db(home, name), now, stale_goal_s=stale_goal_s)
            for name in profiles
        ]
        missing = [item for item in latest if item.missing]
        if missing:
            raise MissingProfileDatabase(missing)
        latest = _mark_gateway_busy(home, latest, probe)
        if all_quiet(latest, now, quiet_s):
            return True, latest
        if clock_fn() - started >= timeout_s:
            return False, latest
        sleep_fn(poll_s)
