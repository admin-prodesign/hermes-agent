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

from typing import Any, Optional

# DNS / resolver text from libc, curl, Python and Go.
_DNS_NEEDLES = (
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "failed to resolve",
    "could not resolve host",
    "getaddrinfo failed",
    "no address associated with hostname",
)

# Network-path failures that are not a resolver miss.
_NETWORK_NEEDLES = (
    "network is unreachable",
    "network unreachable",
    "no route to host",
    "connection reset by peer",
    "connection reset",
)

_REFUSED_NEEDLES = (
    "connection refused",
)

# Connection / read timeouts. A cron *script* timeout is excluded below: that is
# the job hanging, not the network.
_TIMEOUT_NEEDLES = (
    "connection timed out",
    "connect timeout",
    "read timed out",
    "operation timed out",
    "i/o timeout",
    "timed out",
)

# Named house dependencies from the 2026-12-27/28 outage. A mention alone is
# not enough: the same line must also say the dependency could not be reached.
_DEPENDENCY_NAMES = (
    "gog",
    "bws",
    "bitwarden",
    "mattermost",
)
_DEPENDENCY_UNREACHABLE = (
    "unreachable",
    "could not connect",
    "failed to connect",
    "cannot connect",
    "can't connect",
    "connection refused",
    "timed out",
    "timeout",
    "name or service not known",
    "temporary failure in name resolution",
    "could not resolve",
    "network is unreachable",
    "no route to host",
    "connection reset",
)

# Ordinary job failures that must never be treated as an outage, even when a
# timeout word appears (the script watchdog uses "timed out").
_ORDINARY_NEEDLES = (
    "script timed out after",
    "script cancelled:",
    "script exited with code",
    "traceback (most recent call last)",
    "permission denied",
    "no such file or directory",
    "filenotfounderror",
    "permissionerror",
    "jsondecodeerror",
    "modulenotfounderror",
)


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


def is_transient_dependency_failure(error: str | BaseException | None) -> bool:
    """True when *error* is a DNS, network, refused, timeout, or named-dependency outage.

    The match is on the failure text (scripts return strings; agent jobs persist
    ``last_error``). Exception type names such as ``ConnectError`` count too.
    """
    text = _as_text(error).strip().lower()
    if not text:
        return False
    if _contains_any(text, _ORDINARY_NEEDLES) and not _contains_any(text, _DNS_NEEDLES + _NETWORK_NEEDLES + _REFUSED_NEEDLES):
        return False
    if _contains_any(text, _DNS_NEEDLES + _NETWORK_NEEDLES + _REFUSED_NEEDLES + _TIMEOUT_NEEDLES):
        return True
    if "connecterror" in text or "connecttimeout" in text or "networkerror" in text:
        return True
    if _contains_any(text, _DEPENDENCY_NAMES) and _contains_any(text, _DEPENDENCY_UNREACHABLE):
        return True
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
    from cron.missed_runs import job_catches_up

    return "once" if job_catches_up(job) else "skip"


def rare_job_must_not_pause(job: dict[str, Any]) -> bool:
    """Andy's rule: a job that fires fewer than twice a day is warn-only, never paused."""
    from cron.jobs_time import fires_per_24h

    fires = fires_per_24h(job.get("schedule"))
    return fires is not None and fires < 2


def mark_pending_catch_up(
    job: dict[str, Any], slot: Optional[str], *, error: Optional[str] = None,
) -> bool:
    """Record a pending catch-up mark. Returns True when a mark was written.

    ``skip`` drops the late run. ``once`` coalesces onto a single slot (the
    latest owed instant). ``queue`` appends each distinct slot. Never pauses
    the job, including jobs that run less than twice a day.
    """
    from cron.occurrences import scheduled_instant

    if catch_up_policy(job) == "skip":
        job.pop("pending_catch_up", None)
        return False
    instant = scheduled_instant(slot) if slot else None
    if instant is None:
        return False
    policy = catch_up_policy(job)
    pending = job.get("pending_catch_up")
    slots: list[str] = []
    if isinstance(pending, dict) and isinstance(pending.get("slots"), list):
        slots = [s for s in pending["slots"] if isinstance(s, str)]
    if policy == "once":
        slots = [instant]
    elif instant not in slots:
        slots.append(instant)
        slots.sort()
    job["pending_catch_up"] = {
        "slots": slots,
        "policy": policy,
        "reason": "dependency_outage",
        "error": (error or "")[:500],
    }
    # A dependency failure is not a reason to pause. Rare jobs stay warn-only.
    if job.get("state") == "paused" and rare_job_must_not_pause(job):
        job["state"] = "scheduled"
        job["enabled"] = True
        job.pop("paused_at", None)
        job.pop("paused_reason", None)
    return True


def settle_pending_catch_up(
    job: dict[str, Any], *, success: bool, error: Optional[str], slot: Optional[str],
    status: Optional[str] = None,
) -> None:
    """Update the pending mark after a run. Success consumes the slot; a fresh
    outage re-marks it; an ordinary failure of a recovery run drops that slot
    so a broken script cannot spin. Never pauses the job."""
    from cron.occurrences import scheduled_instant

    instant = scheduled_instant(slot) if slot else None
    pending = job.get("pending_catch_up")
    slots: list[str] = []
    if isinstance(pending, dict) and isinstance(pending.get("slots"), list):
        slots = [s for s in pending["slots"] if isinstance(s, str)]

    if success or status in {"cancelled", "token_budget_exceeded"}:
        if catch_up_policy(job) == "once" or not instant:
            job.pop("pending_catch_up", None)
            return
        slots = [s for s in slots if s != instant]
        if slots:
            pending = dict(pending) if isinstance(pending, dict) else {}
            pending["slots"] = slots
            job["pending_catch_up"] = pending
        else:
            job.pop("pending_catch_up", None)
        return

    if is_transient_dependency_failure(error):
        mark_pending_catch_up(job, instant, error=error)
        return

    # Ordinary failure: if this run was catching a marked slot up, drop that
    # slot. A first-time ordinary failure does not create a mark.
    if instant and instant in slots:
        slots = [s for s in slots if s != instant]
        if slots and isinstance(pending, dict):
            pending = dict(pending)
            pending["slots"] = slots
            job["pending_catch_up"] = pending
        else:
            job.pop("pending_catch_up", None)
