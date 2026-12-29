"""Cheap recovery check for cron jobs marked pending after an outside-dependency outage.

Runs at most every few minutes from the tick. Injectable probes test DNS, Google
(``gog``), Bitwarden (``bws``) and Mattermost with no LLM. When every probe
passes, one pending job is dispatched through the normal claim + executions
ledger path so a slot that already completed cannot post twice.

Tests inject probes, a clock and a dispatch function: nothing here opens the
network unless the default probes run on a live host.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Callable, Optional

logger = logging.getLogger("cron.scheduler")

# Tick is 60s; probe every three ticks so a long outage does not hammer DNS.
RECOVERY_INTERVAL_SECONDS = 180
_MARKER_NAME = "dependency_recovery_at"

Probe = Callable[[], bool]
Dispatch = Callable[[dict[str, Any], str], bool]


def _now(now: Optional[datetime] = None) -> datetime:
    if now is not None:
        return now
    from hermes_time import now as hermes_now

    return hermes_now()


def _marker_path():
    from cron.jobs import _current_cron_store

    return _current_cron_store().cron_dir / _MARKER_NAME


def recovery_due(now: Optional[datetime] = None, *, interval: int = RECOVERY_INTERVAL_SECONDS) -> bool:
    """True when the last probe is older than *interval* (or never ran)."""
    current = _now(now)
    try:
        raw = _marker_path().read_text(encoding="utf-8-sig").strip()
        last = datetime.fromisoformat(raw)
        if last.tzinfo is None:
            return True
        return (current - last).total_seconds() >= interval
    except (OSError, ValueError):
        return True


def _stamp_recovery(now: Optional[datetime] = None) -> None:
    from cron.jobs import _write_marker

    _write_marker(_MARKER_NAME, _now(now).isoformat(), ".recovery_")


def _probe_dns() -> bool:
    import socket

    try:
        socket.getaddrinfo("dns.google", 443)
        return True
    except OSError:
        return False
    except Exception:
        logger.info("Cron DNS recovery probe failed", exc_info=True)
        return False


def _probe_google() -> bool:
    """Google is reachable when DNS works and a TCP connect to googleapis succeeds.

    ``gog`` itself is a CLI; the outage that matters is Google being unreachable.
    """
    import socket

    try:
        with socket.create_connection(("www.googleapis.com", 443), timeout=3):
            return True
    except OSError:
        return False


def _probe_bitwarden() -> bool:
    """Bitwarden is reachable when ``bws`` is absent (nothing to wait for) or the
    public API host accepts a TCP connection."""
    import socket

    from agent.secret_sources.bitwarden import find_bws

    if find_bws(install_if_missing=False) is None:
        return True
    try:
        with socket.create_connection(("api.bitwarden.com", 443), timeout=3):
            return True
    except OSError:
        return False


def _probe_mattermost() -> bool:
    """Mattermost is reachable when no URL is configured, or the configured host answers."""
    import socket
    from urllib.parse import urlparse

    url = ""
    try:
        from hermes_cli.config import load_config

        cfg = load_config() or {}
        platforms = cfg.get("platforms") if isinstance(cfg, dict) else None
        mm = platforms.get("mattermost") if isinstance(platforms, dict) else None
        if isinstance(mm, dict):
            url = str(mm.get("url") or mm.get("base_url") or "")
        if not url:
            url = str((cfg.get("mattermost") or {}).get("url") or "") if isinstance(cfg, dict) else ""
    except Exception:
        # Config unreadable: do not hold catch-up on a probe that cannot name a host.
        logger.info("Cron Mattermost recovery probe could not read config", exc_info=True)
        return True
    if not url:
        return True
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = parsed.hostname
    if not host:
        return True
    port = parsed.port or (443 if parsed.scheme != "http" else 80)
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


DEFAULT_PROBES: dict[str, Probe] = {
    "dns": _probe_dns,
    "google": _probe_google,
    "bitwarden": _probe_bitwarden,
    "mattermost": _probe_mattermost,
}


def probes_pass(probes: Optional[dict[str, Probe]] = None) -> bool:
    """True when every injected (or default) probe reports reachable."""
    table = probes if probes is not None else DEFAULT_PROBES
    for name, probe in table.items():
        try:
            ok = bool(probe())
        except Exception:
            logger.info("Cron recovery probe %s failed", name, exc_info=True)
            return False
        if not ok:
            logger.info("Cron recovery probe %s is still down; pending catch-up waits", name)
            return False
    return True


def _pending_jobs() -> list[dict[str, Any]]:
    from cron.jobs import is_job_runnable, list_jobs
    from cron.occurrences import pending_catch_up_slots

    owed = []
    for job in list_jobs(include_disabled=False):
        if not is_job_runnable(job):
            continue
        if job.get("unreachable_retry"):
            continue  # the short unreachable ladder still owns this job
        slots = pending_catch_up_slots(job)
        if slots:
            owed.append(job)
    return owed


def _drop_completed_slots(job: dict[str, Any]) -> list[str]:
    """Ledger dedupe: a slot that already completed is not owed."""
    from cron.jobs import get_job, save_jobs, load_jobs, _jobs_lock
    from cron.occurrences import completed_occurrence, pending_catch_up_slots

    kept = []
    for slot in pending_catch_up_slots(job):
        if completed_occurrence(job, slot):
            continue
        kept.append(slot)
    if kept == pending_catch_up_slots(job):
        return kept
    with _jobs_lock():
        jobs = load_jobs()
        for stored in jobs:
            if stored.get("id") != job.get("id"):
                continue
            pending = stored.get("pending_catch_up")
            if kept and isinstance(pending, dict):
                pending = dict(pending)
                pending["slots"] = kept
                stored["pending_catch_up"] = pending
            else:
                stored.pop("pending_catch_up", None)
            save_jobs(jobs)
            break
    refreshed = get_job(job["id"])
    return pending_catch_up_slots(refreshed or job)


def dispatch_catch_up_slot(job: dict[str, Any], slot: str) -> bool:
    """Claim and run one owed slot through the normal fire path and ledger."""
    from cron.executions import create_execution, finish_execution
    from cron.jobs import claim_job_for_fire
    from cron.occurrences import completed_occurrence
    from cron.scheduler import run_one_job

    if completed_occurrence(job, slot):
        return False
    claimed = claim_job_for_fire(
        job["id"], return_job=True, catch_up_slot=slot)
    if not isinstance(claimed, dict):
        return False
    claimed["_scheduled_instant"] = slot
    claimed["_catch_up_slot"] = slot
    execution = create_execution(job["id"], source="catch_up", scheduled_instant=slot)
    claimed["execution_id"] = execution["id"]
    try:
        return bool(run_one_job(claimed))
    except Exception as exc:
        finish_execution(execution["id"], success=False, error=str(exc))
        raise


def run_recovery_check(
    *,
    probes: Optional[dict[str, Probe]] = None,
    dispatch: Optional[Dispatch] = None,
    now: Optional[datetime] = None,
    force: bool = False,
) -> int:
    """Probe dependencies and, when they pass, dispatch at most one pending job.

    Returns the number of jobs dispatched (0 or 1). ``force`` skips the interval
    gate (tests). One-at-a-time: a second owed job waits for the next check.
    """
    pending = _pending_jobs()
    if not pending:
        return 0
    if not force and not recovery_due(now):
        return 0
    _stamp_recovery(now)
    if not probes_pass(probes):
        return 0
    runner = dispatch or dispatch_catch_up_slot
    for job in pending:
        slots = _drop_completed_slots(job)
        if not slots:
            continue
        slot = slots[0]
        logger.info(
            "Job '%s': dependencies recovered; catching up slot %s",
            job.get("name", job.get("id")), slot)
        runner(job, slot)
        return 1
    return 0


def maybe_run_recovery_check(**kwargs) -> int:
    """Tick hook: never raises into the scheduler loop."""
    try:
        return run_recovery_check(**kwargs)
    except Exception:
        logger.warning("Cron dependency recovery check failed", exc_info=True)
        return 0
