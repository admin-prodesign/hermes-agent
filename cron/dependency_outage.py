"""Narrow classifier for cron failures caused by an outside-dependency outage.

A scheduled job (script or agent) that fails because DNS, the network, Google
(``gog``), Bitwarden (``bws``) or Mattermost cannot be reached is marked for
catch-up instead of being dropped after the alert. Ordinary script errors stay
ordinary failures: a non-zero exit, a traceback, or a script timeout is not an
outage.

The needles are explicit on purpose. Extending this list is a behaviour change
and belongs with a unit test that names the new positive.
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Optional

from cron.jobs import _cron_config_number
from cron.jobs_error_text import sanitize_persisted_error
from cron.jobs_time import fires_per_24h
from cron.missed_runs import job_catches_up
from cron.occurrences import scheduled_instant
from hermes_time import now as hermes_now

logger = logging.getLogger("cron.jobs")

# DNS / resolver text from libc, curl, Python and Go. Bare "failed to resolve"
# is not enough: ordinary code uses that phrase for templates and configs.
_DNS_NEEDLES = (
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "temporary dns resolution failure",
    "nameresolutionerror",
    "failed to resolve host",
    "could not resolve host",
    "getaddrinfo failed",
    "no address associated with hostname",
    "no such host",
    "eai_again",
    "enotfound",
)

# Network-path failures that are not a resolver miss.
_NETWORK_NEEDLES = (
    "network is unreachable",
    "network unreachable",
    "no route to host",
    "connection reset by peer",
    "connection reset",
    "dial tcp",
    "failed to establish a new connection",
    "client.timeout exceeded while awaiting headers",
    "timeout awaiting response headers",
    "etimedout",
)

_REFUSED_NEEDLES = (
    "connection refused",
    "econnrefused",
)

# Connection / read timeouts that already name the network operation.
# Bare "timed out" counts only when the same text also names a network context.
_TIMEOUT_NEEDLES = (
    "connection timed out",
    "connect timeout",
    "read timed out",
    "operation timed out",
    "i/o timeout",
)

_NETWORK_CONTEXT = (
    "tcp", "udp", "http", "https", "connect", "connection", "socket",
    "dns", "host", "dial", "network", "resolve", "lookup",
)

# Named house dependencies from the 2026-12-27/28 outage. A mention alone is
# not enough: the same line must also say the dependency could not be reached.
# ``gog`` is a word so "logging" and "goggles" do not match.
_DEPENDENCY_NAMES = (
    re.compile(r"\bgog\b"),
    re.compile(r"\bbws\b"),
    re.compile(r"\bbitwarden\b"),
    re.compile(r"\bmattermost\b"),
)
_DEPENDENCY_UNREACHABLE = (
    "unreachable",
    "could not connect",
    "failed to connect",
    "cannot connect",
    "can't connect",
    "connection refused",
    "timed out",
    "name or service not known",
    "temporary failure in name resolution",
    "could not resolve",
    "no such host",
    "network is unreachable",
    "no route to host",
    "connection reset",
    "dial tcp",
)

# Ordinary job failures that must never be treated as an outage. The script
# wrapper lines are stripped before this check so a real network error in
# stderr still classifies.
_ORDINARY_NEEDLES = (
    "permission denied",
    "no such file or directory",
    "filenotfounderror",
    "permissionerror",
    "jsondecodeerror",
    "modulenotfounderror",
)

# Recovery bounds. A marked slot is retried with backoff, then dropped with a
# warning. The job is never paused or disabled for giving up.
MAX_CATCH_UP_ATTEMPTS = 5
MAX_CATCH_UP_SLOTS = 8
CATCH_UP_EXPIRE_SECONDS = 24 * 3600
_BACKOFF_BASE_SECONDS = 180
_BACKOFF_CAP_SECONDS = 3600

_SCRIPT_EXIT = re.compile(r"^script exited with code\s+-?\d+\s*", re.IGNORECASE)
# Go HTTP client errors name the verb and URL: Get "https://..." / Post "https://...".
_HTTP_VERB_URL = re.compile(r'\b(?:get|post|put|patch|delete|head)\s+"https?://')
# Standalone "timeout" is a failure word. "--timeout" and "timeout_seconds" are not.
_STANDALONE_TIMEOUT = re.compile(r"(?<![\w-])timeout(?![\w-])")
# gh prints ``error connecting to <host>``. A hostname is required so a bare
# ``error connecting to`` or ``error connecting to the database`` stays ordinary.
_ERROR_CONNECTING_HOST = re.compile(
    r"error connecting to\s+"
    r"(?:localhost|(?:[a-z0-9-]+\.)+[a-z0-9-]+|(?:\d{1,3}\.){3}\d{1,3})\b"
)
_DELIBERATE_PREFIXES = (
    "script not found:",
    "script path is not a file:",
    "script timed out after",
    "script cancelled:",
    "interpreter not found",
    "interpreter path is not a file",
)
CANDIDATE_KEY = "catch_up_candidate"

# Per-run tool tally, published just before mark_job_run and consumed there.
# Missing means unknown: the probe path then refuses to mark an agent job.
_tool_calls: dict[str, Optional[int]] = {}
_tool_lock = threading.Lock()
_candidate_written = threading.local()


def outage_catch_up_enabled() -> bool:
    """``cron.catch_up_outage``; default off so per-job policies can be set first."""
    return bool(_cron_config_number("catch_up_outage", False, lambda raw: raw is True))


def _as_text(error: str | BaseException | None) -> str:
    if error is None:
        return ""
    if isinstance(error, BaseException):
        parts = [type(error).__name__, str(error)]
        cause = error.__cause__ or error.__context__
        if cause is not None:
            parts.append(str(cause))
        return " ".join(parts)
    return str(error)


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle in text for needle in needles)


def _unwrap_script_failure(text: str) -> Optional[str]:
    """Body of a wrapped script failure, or None when the wrapper itself is ordinary.

    ``scheduler_script`` reports ``Script exited with code {n}`` plus optional
    ``stderr:`` / ``stdout:`` blocks. The wrapper is not the failure: classify
    the body. A script watchdog timeout or cancel stays ordinary.
    """
    stripped = text.strip()
    lower = stripped.lower()
    if lower.startswith("script timed out after") or lower.startswith("script cancelled:"):
        return None
    if not _SCRIPT_EXIT.match(lower):
        return stripped
    parts = []
    for label in ("stderr:", "stdout:"):
        idx = lower.find(label)
        if idx >= 0:
            parts.append(stripped[idx + len(label):])
    if not parts:
        return None
    return "\n".join(parts)


def _timeout_is_network(text: str) -> bool:
    if _contains_any(text, _TIMEOUT_NEEDLES):
        return True
    if "timed out" not in text and "timeout" not in text:
        return False
    return _contains_any(text, _NETWORK_CONTEXT)


def _context_deadline_is_network(text: str) -> bool:
    """``context deadline exceeded`` counts only with an HTTP or network operation."""
    if "context deadline exceeded" not in text:
        return False
    if _HTTP_VERB_URL.search(text):
        return True
    return "dial " in text or "lookup " in text


def _dependency_outage_on_same_line(text: str) -> bool:
    for raw in text.splitlines() or [text]:
        line = raw.lower()
        if not any(pattern.search(line) for pattern in _DEPENDENCY_NAMES):
            continue
        if _contains_any(line, _DEPENDENCY_UNREACHABLE):
            return True
        if _STANDALONE_TIMEOUT.search(line):
            return True
    return False


def _network_outage(text: str) -> bool:
    if _contains_any(text, _DNS_NEEDLES + _NETWORK_NEEDLES + _REFUSED_NEEDLES):
        return True
    if _timeout_is_network(text):
        return True
    if _context_deadline_is_network(text):
        return True
    if "connecterror" in text or "connecttimeout" in text or "networkerror" in text:
        return True
    if _ERROR_CONNECTING_HOST.search(text):
        return True
    return _dependency_outage_on_same_line(text)


def is_transient_dependency_failure(error: str | BaseException | None) -> bool:
    """True when *error* is a DNS, network, refused, timeout, or named-dependency outage.

    The match is on the failure text (scripts return strings; agent jobs persist
    ``last_error``). Exception type names such as ``ConnectError`` count too.
    """
    body = _unwrap_script_failure(_as_text(error))
    if not body:
        return False
    text = body.strip().lower()
    if not text:
        return False
    if _network_outage(text):
        return True
    if _contains_any(text, _ORDINARY_NEEDLES):
        return False
    return False


def catch_up_policy(job: dict[str, Any]) -> str:
    """``once`` / ``queue`` / ``skip`` for this job.

    ``catch_up: true`` and ``once`` are the same policy. ``false`` and ``skip``
    skip. ``queue`` runs each owed slot. Absent follows the existing missed-run
    default (``missed_runs.job_catches_up``): recurring jobs run once, one-shots
    skip.
    """
    value = job.get("catch_up")
    if value == "queue":
        return "queue"
    if value is False or value == "skip":
        return "skip"
    if value is True or value == "once":
        return "once"
    return "once" if job_catches_up(job) else "skip"


def rare_job_must_not_pause(job: dict[str, Any]) -> bool:
    """Andy's rule: a job that fires fewer than twice a day is warn-only, never paused."""
    fires = fires_per_24h(job.get("schedule"))
    return fires is not None and fires < 2


def _pending_dict(job: dict[str, Any]) -> dict[str, Any]:
    pending = job.get("pending_catch_up")
    return dict(pending) if isinstance(pending, dict) else {}


def _slot_list(pending: dict[str, Any]) -> list[str]:
    slots = pending.get("slots")
    if not isinstance(slots, list):
        return []
    return [s for s in slots if isinstance(s, str)]


def _now_iso(now: Optional[datetime] = None) -> str:
    if now is not None:
        return now.isoformat()
    return hermes_now().isoformat()


def _parse_iso(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def backoff_seconds(attempts: int) -> int:
    """Seconds to wait after *attempts* recovery tries. First try is immediate."""
    if attempts <= 0:
        return 0
    delay = _BACKOFF_BASE_SECONDS * (2 ** (attempts - 1))
    return min(delay, _BACKOFF_CAP_SECONDS)


def remember_tool_calls(job_id: str, attempted: Optional[int]) -> None:
    """Publish this run's ``tool_calls_attempted`` for the catch-up decision."""
    with _tool_lock:
        _tool_calls[str(job_id)] = None if attempted is None else int(attempted)


def take_tool_calls(job_id: str) -> tuple[bool, Optional[int]]:
    """Return ``(known, attempted)`` and clear the published tally."""
    with _tool_lock:
        key = str(job_id)
        if key not in _tool_calls:
            return False, None
        return True, _tool_calls.pop(key)


def consume_candidate_written() -> bool:
    """True once when this thread just stored a probe candidate."""
    written = bool(getattr(_candidate_written, "flag", False))
    _candidate_written.flag = False
    return written


def is_deliberate_failure(error: str | BaseException | None, status: Optional[str] = None) -> bool:
    """Operator cancel, missing script, and invalid config are not outages."""
    if status in {"cancelled", "token_budget_exceeded", "blocked_config"}:
        return True
    text = _as_text(error).strip().lower()
    if text.startswith("[blocked_config"):
        return True
    return any(text.startswith(prefix) for prefix in _DELIBERATE_PREFIXES)


def failed_agent_run_may_catch_up(job: dict[str, Any]) -> bool:
    """True when a failed run may create or keep a catch-up mark.

    ``no_agent`` scripts and a failure before the agent started are unaffected.
    An agent job is marked only when this run's tally is a proven zero. A tool
    attempt, or an unknown tally, leaves the job scheduled and is logged.
    """
    known, attempted = take_tool_calls(str(job.get("id") or ""))
    if job.get("no_agent"):
        return True
    if known and attempted == 0:
        return True
    if known and attempted is None:
        # Published as a pre-agent failure: the agent never started.
        return True
    reason = "tool tally is unknown" if not known or attempted is None else (
        f"{attempted} tool call(s) were attempted")
    logger.warning(
        "Job '%s': catch-up not marked because %s; leaving the job scheduled",
        job.get("name", job.get("id")), reason)
    return False


def remember_pre_agent_failure(job_id: str) -> None:
    """The failure happened before the agent started, so no tool could have run."""
    remember_tool_calls(job_id, None)


def write_catch_up_candidate(
    job: dict[str, Any], slot: Optional[str], *, error: Optional[str],
    claim: Optional[dict[str, Any]] = None, recovery: bool = False,
) -> bool:
    """Keep the slot key until probes confirm or reject an opaque failure."""
    if catch_up_policy(job) == "skip":
        job.pop(CANDIDATE_KEY, None)
        return False
    instant = scheduled_instant(slot) if slot else None
    if instant is None:
        return False
    started = None
    if isinstance(claim, dict) and isinstance(claim.get("at"), str):
        started = claim.get("at")
    job[CANDIDATE_KEY] = {
        "slot": instant,
        "error": sanitize_persisted_error(error or "") or "",
        "started_at": started,
        "failed_at": _now_iso(),
        "recovery": bool(recovery),
        "agent_clear": True,
    }
    _candidate_written.flag = True
    return True


def drop_catch_up_candidate(job: dict[str, Any]) -> None:
    job.pop(CANDIDATE_KEY, None)


def mark_pending_catch_up(
    job: dict[str, Any], slot: Optional[str], *, error: Optional[str] = None,
    now: Optional[datetime] = None, source: Optional[str] = None,
) -> bool:
    """Record a pending catch-up mark. Returns True when a mark was written.

    ``skip`` drops the late run. ``once`` coalesces onto a single slot (the
    latest owed instant). ``queue`` appends each distinct slot, capped at
    ``MAX_CATCH_UP_SLOTS``. Never pauses or unpauses the job.
    """
    if catch_up_policy(job) == "skip":
        job.pop("pending_catch_up", None)
        return False
    instant = scheduled_instant(slot) if slot else None
    if instant is None:
        return False
    policy = catch_up_policy(job)
    pending = _pending_dict(job)
    slots = _slot_list(pending)
    if policy == "once":
        slots = [instant]
    elif instant not in slots:
        slots.append(instant)
        slots.sort()
        if len(slots) > MAX_CATCH_UP_SLOTS:
            dropped = slots[MAX_CATCH_UP_SLOTS:]
            slots = slots[:MAX_CATCH_UP_SLOTS]
            logger.warning(
                "Job '%s': catch-up queue capped at %d slots; dropped %s",
                job.get("name", job.get("id")), MAX_CATCH_UP_SLOTS, ", ".join(dropped))
    stamped = _now_iso(now)
    pending.update({
        "slots": slots,
        "policy": policy,
        "reason": pending.get("reason") or "dependency_outage",
        "error": sanitize_persisted_error(error or "") or "",
        "marked_at": pending.get("marked_at") or stamped,
        "attempts": int(pending.get("attempts") or 0),
        "next_attempt_at": pending.get("next_attempt_at") or stamped,
    })
    if source:
        pending["source"] = source
    pending.pop("awaiting_probe", None)
    job["pending_catch_up"] = pending
    drop_catch_up_candidate(job)
    return True


def catch_up_mark_ready(job: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """True when the mark is still owed and its backoff window has elapsed."""
    pending = job.get("pending_catch_up")
    if not isinstance(pending, dict):
        return False
    if pending.get("awaiting_probe"):
        return False
    current = now if now is not None else hermes_now()
    nxt = _parse_iso(pending.get("next_attempt_at"))
    if nxt is not None and current < nxt:
        return False
    return True


def expire_or_give_up_catch_up(job: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Drop a stale or exhausted mark. Returns True when the mark was cleared.

    Never pauses or disables the job.
    """
    pending = job.get("pending_catch_up")
    if not isinstance(pending, dict):
        return False
    current = now if now is not None else hermes_now()
    try:
        attempts = int(pending.get("attempts") or 0)
    except (TypeError, ValueError):
        logger.warning(
            "Job '%s': pending catch-up has a malformed attempt count; dropping the mark",
            job.get("name", job.get("id")))
        job.pop("pending_catch_up", None)
        return True
    marked = _parse_iso(pending.get("marked_at"))
    expired = marked is not None and (current - marked).total_seconds() >= CATCH_UP_EXPIRE_SECONDS
    exhausted = attempts >= MAX_CATCH_UP_ATTEMPTS
    if not expired and not exhausted:
        return False
    reason = "expired" if expired else f"gave up after {attempts} attempts"
    logger.warning(
        "Job '%s': pending catch-up %s; leaving the job scheduled",
        job.get("name", job.get("id")), reason)
    job.pop("pending_catch_up", None)
    return True


def note_recovery_attempt(job: dict[str, Any], now: Optional[datetime] = None) -> None:
    """Count one recovery try and set the next backoff window."""
    pending = _pending_dict(job)
    if not pending:
        return
    current = now if now is not None else hermes_now()
    try:
        attempts = int(pending.get("attempts") or 0) + 1
    except (TypeError, ValueError):
        logger.warning(
            "Job '%s': pending catch-up has a malformed attempt count; dropping the mark",
            job.get("name", job.get("id")))
        job.pop("pending_catch_up", None)
        return
    pending["attempts"] = attempts
    pending["last_attempt_at"] = current.isoformat()
    pending["next_attempt_at"] = (current + timedelta(seconds=backoff_seconds(attempts))).isoformat()
    job["pending_catch_up"] = pending


def drop_catch_up_if_skipped(job: dict[str, Any]) -> bool:
    """If the job is now ``skip``, drop its mark. Returns True when a mark was dropped."""
    if catch_up_policy(job) != "skip":
        return False
    if "pending_catch_up" not in job:
        return False
    job.pop("pending_catch_up", None)
    return True


def settle_pending_catch_up(
    job: dict[str, Any], *, success: bool, error: Optional[str], slot: Optional[str],
    status: Optional[str] = None,
) -> None:
    """Update the pending mark after a run. Success consumes the slot; a fresh
    outage re-marks it; an ordinary failure of a recovery run drops that slot
    so a broken script cannot spin. Never pauses the job."""
    instant = scheduled_instant(slot) if slot else None
    pending = job.get("pending_catch_up")
    slots = _slot_list(pending) if isinstance(pending, dict) else []

    if success or status in {"cancelled", "token_budget_exceeded"}:
        if catch_up_policy(job) == "once" or not instant:
            job.pop("pending_catch_up", None)
            return
        slots = [s for s in slots if s != instant]
        if slots and isinstance(pending, dict):
            pending = dict(pending)
            pending["slots"] = slots
            job["pending_catch_up"] = pending
        else:
            job.pop("pending_catch_up", None)
        return

    if is_transient_dependency_failure(error):
        mark_pending_catch_up(job, instant, error=error, source="text")
        return

    # Ordinary failure: if this run was catching a marked slot up, drop that
    # slot. A first-time ordinary failure does not create a mark.
    drop_owed_catch_up_slot(job, instant)


def drop_owed_catch_up_slot(job: dict[str, Any], slot: Optional[str]) -> None:
    """Remove one owed slot without scheduling another catch-up."""
    instant = scheduled_instant(slot) if slot else None
    pending = job.get("pending_catch_up")
    slots = _slot_list(pending) if isinstance(pending, dict) else []
    if instant and instant in slots:
        slots = [s for s in slots if s != instant]
        if slots and isinstance(pending, dict):
            pending = dict(pending)
            pending["slots"] = slots
            job["pending_catch_up"] = pending
        else:
            job.pop("pending_catch_up", None)


def note_run_for_catch_up(
    job: dict[str, Any], claim: dict[str, Any], *, success: bool,
    error: Optional[str], status: Optional[str] = None,
) -> bool:
    """Settle or mark after a run. True when this run was a catch-up fire.

    A catch-up fire must not advance ``next_run_at`` or count another
    occurrence. A normal fire stamps ``scheduled_instant``; an outage failure
    of that fire is marked only while ``cron.catch_up_outage`` is on. A run
    that succeeded and only failed delivery consumes the mark: the job already
    ran, and the delivery queue retries the send.
    """
    owed = claim.get("catch_up_slot") if isinstance(claim, dict) else None
    if success or status in {"cancelled", "token_budget_exceeded"}:
        drop_catch_up_candidate(job)
        take_tool_calls(str(job.get("id") or ""))
        if owed:
            settle_pending_catch_up(job, success=True, error=error, slot=owed, status=status)
            return True
        slot = claim.get("scheduled_instant") if isinstance(claim, dict) else None
        if catch_up_policy(job) == "once":
            job.pop("pending_catch_up", None)
        elif slot:
            settle_pending_catch_up(
                job, success=True, error=error, slot=slot, status=status)
        return False
    if owed:
        if not outage_catch_up_enabled():
            drop_catch_up_candidate(job)
            take_tool_calls(str(job.get("id") or ""))
            settle_pending_catch_up(job, success=False, error=error, slot=owed, status=status)
            return True
        if is_deliberate_failure(error, status):
            drop_catch_up_candidate(job)
            settle_pending_catch_up(job, success=False, error=error, slot=owed, status=status)
            return True
        if not failed_agent_run_may_catch_up(job):
            # A blocked rerun must not be marked again: settle would re-queue a
            # text-matched outage and the next recovery could repeat the side effect.
            drop_catch_up_candidate(job)
            drop_owed_catch_up_slot(job, owed)
            return True
        if is_transient_dependency_failure(error):
            settle_pending_catch_up(job, success=False, error=error, slot=owed, status=status)
            return True
        # Opaque recovery failure: hold the mark until probes confirm. A healthy
        # probe round then drops the slot, so a broken script cannot spin.
        pending = job.get("pending_catch_up")
        if isinstance(pending, dict):
            pending = dict(pending)
            pending["awaiting_probe"] = True
            job["pending_catch_up"] = pending
        write_catch_up_candidate(job, owed, error=error, claim=claim, recovery=True)
        return True
    slot = claim.get("scheduled_instant") if isinstance(claim, dict) else None
    if not outage_catch_up_enabled():
        drop_catch_up_candidate(job)
        take_tool_calls(str(job.get("id") or ""))
        return False
    if is_deliberate_failure(error, status):
        take_tool_calls(str(job.get("id") or ""))
        return False
    if not failed_agent_run_may_catch_up(job):
        drop_catch_up_candidate(job)
        return False
    if is_transient_dependency_failure(error):
        settle_pending_catch_up(job, success=False, error=error, slot=slot, status=status)
        return False
    write_catch_up_candidate(job, slot, error=error, claim=claim, recovery=False)
    return False
