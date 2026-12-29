"""Cheap recovery check for cron jobs marked pending after an outside-dependency outage.

Runs at most every few minutes from the tick. Injectable probes test DNS, Google
(``gog``), Bitwarden (``bws``) and Mattermost with no LLM. When every probe
passes, one pending job is selected and the tick submits it through the same
pool, claim path and executions ledger as a due job.

Tests inject probes, a clock and a dispatch function: nothing here opens the
network unless the default probes run on a live host.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from datetime import datetime
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from agent.memory_provider import spawn_context_thread
from agent.secret_sources.bitwarden import find_bws, validate_server_url
from cron.dependency_outage import (
    CANDIDATE_KEY,
    catch_up_mark_ready,
    drop_catch_up_candidate,
    drop_catch_up_if_skipped,
    expire_or_give_up_catch_up,
    mark_pending_catch_up,
    note_recovery_attempt,
    outage_catch_up_enabled,
    settle_pending_catch_up,
)
from cron.executions import create_execution, finish_execution
from cron.jobs import (
    _current_cron_store,
    _jobs_lock,
    _write_marker,
    claim_job_for_fire,
    get_job,
    is_job_runnable,
    list_jobs,
    load_jobs,
    save_jobs,
    update_job,
)
from cron.occurrences import completed_occurrence, pending_catch_up_slots
from gateway.platforms._shared import get_scoped_secret
from hermes_cli.config import load_config
from hermes_time import now as hermes_now

logger = logging.getLogger("cron.scheduler")

# Tick is 60s; probe every three ticks so a long outage does not hammer DNS.
RECOVERY_INTERVAL_SECONDS = 180
PROBE_BUDGET_SECONDS = 8
_PROBE_CONNECT_SECONDS = 3
_MARKER_NAME = "dependency_recovery_at"

Probe = Callable[[], bool]
Dispatch = Callable[[dict[str, Any], str], bool]

# At most one recovery run in flight per process. The tick sets this when it
# submits and clears it when the future finishes.
_recovery_inflight = False
# Hung probe threads, keyed by probe name. A later check must not start another
# thread for a probe that is still blocked (getaddrinfo during an outage).
_hung_probes: dict[str, threading.Thread] = {}
_hung_lock = threading.Lock()

# Probe confirmation for opaque failures. Cache TTL is one tick: a burst of
# failures in the same minute shares one round, and a later failure re-probes.
# A confirmed outage stays in history for the catch-up expiry window so a run
# that overlapped it can still be marked after the dependencies recover.
PROBE_CACHE_TTL_SECONDS = 60
_OUTAGE_HISTORY_SECONDS = 24 * 3600


class _ProbeState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.inflight: Optional[threading.Event] = None
        self.cached_at = 0.0
        self.cached_down: Optional[bool] = None
        self.history: list[tuple[datetime, datetime, bool]] = []


_probe_states: dict[str, _ProbeState] = {}
_probe_states_lock = threading.Lock()


def recovery_in_flight() -> bool:
    return _recovery_inflight


def set_recovery_in_flight(value: bool) -> None:
    global _recovery_inflight
    _recovery_inflight = bool(value)


def _now(now: Optional[datetime] = None) -> datetime:
    if now is not None:
        return now
    return hermes_now()


def _marker_path():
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
    _write_marker(_MARKER_NAME, _now(now).isoformat(), ".recovery_")


def _probe_still_hung(name: str) -> bool:
    with _hung_lock:
        thread = _hung_probes.get(name)
        if thread is None:
            return False
        if thread.is_alive():
            return True
        _hung_probes.pop(name, None)
        return False


def _call_with_timeout(fn: Callable[[], Any], timeout: float, *, name: str = "probe") -> Any:
    """Run *fn* with a hard timeout. A hang counts as failure and is abandoned.

    The waiter does not join the worker: a stuck ``getaddrinfo`` must not hold
    the tick lock. A probe that is still hung is not started again.
    """
    if timeout <= 0:
        return None
    if _probe_still_hung(name):
        logger.info("Cron recovery probe %s is still hung; not starting another", name)
        return None
    box: dict[str, Any] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            box["value"] = fn()
        except Exception:
            logger.info("Cron recovery probe %s failed", name, exc_info=True)
            box["failed"] = True
        finally:
            done.set()

    thread = spawn_context_thread(_run, name=f"cron-recovery-{name}", daemon=True)
    thread.start()
    if done.wait(timeout):
        if box.get("failed"):
            return None
        return box.get("value")
    with _hung_lock:
        _hung_probes[name] = thread
    logger.info("Cron recovery probe %s timed out after %.1fs", name, timeout)
    return None


def _scoped_secret(name: str) -> str:
    value = get_scoped_secret(name, "")
    return str(value or "").strip()


def _probe_dns() -> bool:
    resolved = _call_with_timeout(
        lambda: socket.getaddrinfo("dns.google", 443), _PROBE_CONNECT_SECONDS, name="dns-resolve")
    return bool(resolved)


def _probe_google() -> bool:
    """Google is reachable when DNS works and a TCP connect to googleapis succeeds.

    ``gog`` itself is a CLI; the outage that matters is Google being unreachable.
    """
    try:
        with socket.create_connection(("www.googleapis.com", 443), timeout=_PROBE_CONNECT_SECONDS):
            return True
    except OSError:
        return False


def _bitwarden_host() -> tuple[str, int]:
    """Host and port for the Bitwarden probe. Honors config and ``BWS_SERVER_URL``."""
    url = ""
    try:
        cfg = load_config() or {}
        secrets = cfg.get("secrets") if isinstance(cfg, dict) else None
        bitwarden = secrets.get("bitwarden") if isinstance(secrets, dict) else None
        if isinstance(bitwarden, dict):
            url = str(bitwarden.get("server_url") or "").strip()
    except Exception:
        logger.info("Cron Bitwarden recovery probe could not read config", exc_info=True)
    if not url:
        url = _scoped_secret("BWS_SERVER_URL")
    if not url:
        return "api.bitwarden.com", 443
    try:
        parsed = urlparse(validate_server_url(url))
    except ValueError:
        logger.info("Cron Bitwarden recovery probe ignored an invalid server URL")
        return "api.bitwarden.com", 443
    host = parsed.hostname or "api.bitwarden.com"
    return host, parsed.port or 443


def _probe_bitwarden() -> bool:
    """Bitwarden is reachable when ``bws`` is absent (nothing to wait for) or the
    configured API host accepts a TCP connection."""
    if find_bws(install_if_missing=False) is None:
        return True
    host, port = _bitwarden_host()
    try:
        with socket.create_connection((host, port), timeout=_PROBE_CONNECT_SECONDS):
            return True
    except OSError:
        return False


def _mattermost_url() -> str:
    """Mattermost URL the way the adapter reads it: config extra, then scoped secret."""
    url = ""
    try:
        cfg = load_config() or {}
        platforms = cfg.get("platforms") if isinstance(cfg, dict) else None
        mm = platforms.get("mattermost") if isinstance(platforms, dict) else None
        if isinstance(mm, dict):
            extra = mm.get("extra") if isinstance(mm.get("extra"), dict) else {}
            url = str(extra.get("url") or mm.get("url") or mm.get("base_url") or "")
        if not url and isinstance(cfg, dict):
            gateway = cfg.get("gateway")
            gw_platforms = gateway.get("platforms") if isinstance(gateway, dict) else None
            gw_mm = gw_platforms.get("mattermost") if isinstance(gw_platforms, dict) else None
            extra = gw_mm.get("extra") if isinstance(gw_mm, dict) else None
            if isinstance(extra, dict):
                url = str(extra.get("url") or "")
            if not url and isinstance(gw_mm, dict):
                url = str(gw_mm.get("url") or "")
        if not url:
            url = str((cfg.get("mattermost") or {}).get("url") or "") if isinstance(cfg, dict) else ""
    except Exception:
        logger.info("Cron Mattermost recovery probe could not read config", exc_info=True)
        url = ""
    if not url:
        url = _scoped_secret("MATTERMOST_URL")
    return url.strip()


def _probe_mattermost() -> bool:
    """Mattermost is reachable when no URL is configured, or the configured host answers."""
    url = _mattermost_url()
    if not url:
        return True
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = parsed.hostname
    if not host:
        return True
    port = parsed.port or (443 if parsed.scheme != "http" else 80)
    try:
        with socket.create_connection((host, port), timeout=_PROBE_CONNECT_SECONDS):
            return True
    except OSError:
        return False


DEFAULT_PROBES: dict[str, Probe] = {
    "dns": _probe_dns,
    "google": _probe_google,
    "bitwarden": _probe_bitwarden,
    "mattermost": _probe_mattermost,
}


def probes_pass(
    probes: Optional[dict[str, Probe]] = None, *, budget: float = PROBE_BUDGET_SECONDS,
) -> bool:
    """True when every injected (or default) probe reports reachable within *budget*."""
    table = probes if probes is not None else DEFAULT_PROBES
    deadline = time.monotonic() + budget
    for name, probe in table.items():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info("Cron recovery probes exceeded the %ss budget", budget)
            return False
        try:
            ok = bool(_call_with_timeout(probe, remaining, name=name))
        except Exception:
            logger.info("Cron recovery probe %s failed", name, exc_info=True)
            return False
        if not ok:
            logger.info("Cron recovery probe %s is still down; pending catch-up waits", name)
            return False
    return True


def _persist_job_fields(job_id: str, **fields: Any) -> None:
    update_job(job_id, fields)


def sweep_stale_catch_up_marks(now: Optional[datetime] = None) -> None:
    """Expire or give up marks, and drop marks whose job is now ``skip``."""
    current = _now(now)
    for job in list_jobs(include_disabled=True):
        try:
            stored = dict(job)
            changed = drop_catch_up_if_skipped(stored) or expire_or_give_up_catch_up(stored, current)
            if changed:
                _persist_job_fields(job["id"], pending_catch_up=stored.get("pending_catch_up"))
        except Exception:
            logger.warning(
                "Cron catch-up housekeeping skipped job '%s'",
                job.get("name", job.get("id")), exc_info=True)


def maybe_sweep_stale_catch_up_marks(now: Optional[datetime] = None) -> None:
    """Housekeeping hook: never raises into the tick."""
    try:
        sweep_stale_catch_up_marks(now)
    except Exception:
        logger.warning("Cron catch-up housekeeping failed", exc_info=True)


def _pending_jobs(now: Optional[datetime] = None) -> list[dict[str, Any]]:
    current = _now(now)
    owed = []
    for job in list_jobs(include_disabled=False):
        stored = dict(job)
        if drop_catch_up_if_skipped(stored):
            _persist_job_fields(job["id"], pending_catch_up=None)
            continue
        if not is_job_runnable(stored):
            continue
        if stored.get("unreachable_retry"):
            continue  # the short unreachable ladder still owns this job
        if not pending_catch_up_slots(stored):
            continue
        if not catch_up_mark_ready(stored, current):
            continue
        owed.append(stored)
    owed.sort(key=_attempt_sort_key)
    return owed


def _attempt_sort_key(job: dict[str, Any]) -> tuple:
    pending = job.get("pending_catch_up")
    if not isinstance(pending, dict):
        pending = {}
    stamp = pending.get("last_attempt_at") or pending.get("marked_at") or ""
    return (stamp, job.get("id") or "")


def _drop_completed_slots(job: dict[str, Any]) -> list[str]:
    """Ledger dedupe: a slot that already completed is not owed."""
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


def select_recovery_job(
    *,
    probes: Optional[dict[str, Probe]] = None,
    now: Optional[datetime] = None,
    force: bool = False,
    skip_job_ids: Optional[set[str]] = None,
) -> Optional[tuple[dict[str, Any], str]]:
    """Probe dependencies and return at most one owed ``(job, slot)``.

    Does not run the job. The tick submits the selection through the same pool
    as due jobs. ``force`` skips the interval gate (tests).
    """
    if not outage_catch_up_enabled():
        return None
    if recovery_in_flight():
        return None
    sweep_stale_catch_up_marks(now)
    pending = _pending_jobs(now)
    if not pending:
        return None
    if not force and not recovery_due(now):
        return None
    _stamp_recovery(now)
    if not probes_pass(probes):
        return None
    skip = skip_job_ids or set()
    for job in pending:
        if job.get("id") in skip:
            continue
        slots = _drop_completed_slots(job)
        if not slots:
            continue
        slot = slots[0]
        logger.info(
            "Job '%s': dependencies recovered; catching up slot %s",
            job.get("name", job.get("id")), slot)
        selected = dict(job, _scheduled_instant=slot, _catch_up_slot=slot)
        return selected, slot
    return None


def dispatch_catch_up_slot(job: dict[str, Any], slot: str) -> bool:
    """Claim and run one owed slot. Used by unit tests that inject a dispatch.

    Live ticks do not call this: they submit through the scheduler pool so
    adapters, the event loop, drain and concurrency limits still apply.
    """
    # cron.scheduler imports this module's tick hook, so the run helper stays a late import.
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


def process_catch_up_job(job: dict, adapters, loop, verbose: bool) -> bool:
    """Tick worker: claim the owed slot and run it with the tick's adapters and loop."""
    # cron.scheduler imports the tick module that calls this helper.
    from cron import store_health
    from cron.scheduler import run_one_job, settle_unstarted_execution

    slot = job.get("_catch_up_slot") or job.get("_scheduled_instant")
    try:
        claimed = claim_job_for_fire(job["id"], return_job=True, catch_up_slot=slot)
    except OSError as exc:
        store_health.note_unwritable(
            exc, f"skipped catch-up '{job.get('name') or job['id']}'", "claim", [job])
        settle_unstarted_execution(
            job["execution_id"], job["id"], f"Cron store unwritable; not started: {exc}")
        return False
    except BaseException as exc:
        settle_unstarted_execution(
            job["execution_id"], job["id"], f"Fire claim failed: {type(exc).__name__}: {exc}")
        raise
    if not claimed:
        finish_execution(
            job["execution_id"], success=False, error="Fire claim lost; execution was not started.")
        return True
    claimed_job = dict(claimed) if isinstance(claimed, dict) else dict(job)
    claimed_job["execution_id"] = job["execution_id"]
    claimed_job["_scheduled_instant"] = slot
    claimed_job["_catch_up_slot"] = slot
    return run_one_job(claimed_job, adapters=adapters, loop=loop, verbose=verbose)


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
    Live ticks use :func:`select_recovery_job` and submit through the pool.
    """
    selected = select_recovery_job(probes=probes, now=now, force=force)
    if selected is None:
        return 0
    job, slot = selected
    _record_recovery_attempt(job, now)
    runner = dispatch or dispatch_catch_up_slot
    runner(job, slot)
    return 1


def _record_recovery_attempt(job: dict[str, Any], now: Optional[datetime] = None) -> None:
    """Count a submitted recovery try. A mark already settled by the run is left alone."""
    with _jobs_lock():
        jobs = load_jobs()
        for stored in jobs:
            if stored.get("id") != job.get("id"):
                continue
            pending = stored.get("pending_catch_up")
            if not isinstance(pending, dict):
                return
            note_recovery_attempt(stored, now)
            save_jobs(jobs)
            return


def maybe_run_recovery_check(**kwargs) -> int:
    """Test hook: never raises into the caller."""
    try:
        return run_recovery_check(**kwargs)
    except Exception:
        logger.warning("Cron dependency recovery check failed", exc_info=True)
        return 0


def maybe_select_recovery_job(**kwargs) -> Optional[tuple[dict[str, Any], str]]:
    """Tick hook: never raises into the scheduler loop."""
    try:
        if not outage_catch_up_enabled():
            maybe_sweep_stale_catch_up_marks(kwargs.get("now"))
            return None
        maybe_schedule_catch_up_confirm()
        return select_recovery_job(**kwargs)
    except Exception:
        logger.warning("Cron dependency recovery check failed", exc_info=True)
        return None


def _profile_probe_state() -> _ProbeState:
    key = str(_current_cron_store().cron_dir)
    with _probe_states_lock:
        state = _probe_states.get(key)
        if state is None:
            state = _ProbeState()
            _probe_states[key] = state
        return state


def _probe_ok(probe: Probe, budget: float, name: str) -> bool:
    try:
        return bool(_call_with_timeout(probe, budget, name=name))
    except Exception:
        logger.info("Cron recovery probe %s failed", name, exc_info=True)
        return False


def _confirmed_outage_round(probes: Optional[dict[str, Probe]]) -> bool:
    """True when a failed probe also fails its immediate retry.

    One lost packet that succeeds on retry is a blip, not an outage. A probe
    that fails twice is a confirmed outage even if a sibling probe recovered.
    """
    table = probes if probes is not None else DEFAULT_PROBES
    deadline = time.monotonic() + PROBE_BUDGET_SECONDS
    failed: list[str] = []
    for name, probe in table.items():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info("Cron catch-up probes exceeded the %ss budget", PROBE_BUDGET_SECONDS)
            return True
        if not _probe_ok(probe, remaining, name):
            failed.append(name)
    if not failed:
        return False
    for name in failed:
        remaining = deadline - time.monotonic()
        probe = table[name]
        if remaining <= 0 or not _probe_ok(probe, remaining, name):
            return True
    return False


def _history_covers(state: _ProbeState, started: Optional[datetime], failed: Optional[datetime]) -> bool:
    if failed is None:
        return False
    start = started or failed
    cutoff = failed.timestamp() - _OUTAGE_HISTORY_SECONDS
    for window_start, window_end, down in state.history:
        if not down or window_end.timestamp() < cutoff:
            continue
        if window_start <= failed and window_end >= start:
            return True
    return False


def _apply_candidate(job: dict[str, Any], confirmed: bool) -> None:
    candidate = job.get(CANDIDATE_KEY)
    if not isinstance(candidate, dict):
        return
    drop_catch_up_candidate(job)
    slot = candidate.get("slot")
    error = candidate.get("error")
    if confirmed:
        if not job.get("no_agent") and candidate.get("agent_clear") is not True:
            logger.warning(
                "Job '%s': catch-up not marked because the agent tool tally was not clear; "
                "leaving the job scheduled",
                job.get("name", job.get("id")))
            return
        mark_pending_catch_up(job, slot, error=error, source="probes")
        return
    pending = job.get("pending_catch_up")
    if isinstance(pending, dict) and pending.get("awaiting_probe"):
        pending = dict(pending)
        pending.pop("awaiting_probe", None)
        job["pending_catch_up"] = pending
        settle_pending_catch_up(
            job, success=False, error=error, slot=slot, status=None)


def _jobs_with_candidates() -> bool:
    for job in list_jobs(include_disabled=True):
        if isinstance(job.get(CANDIDATE_KEY), dict):
            return True
    return False


def confirm_catch_up_candidates(
    *,
    probes: Optional[dict[str, Probe]] = None,
    wait: bool = False,
) -> None:
    """Probe once for this profile and mark opaque failures the probes confirm.

    Does not take the tick lock. The jobs lock is taken only after probing, to
    write marks. Concurrent callers share the in-flight round.
    """
    if not outage_catch_up_enabled():
        return
    state = _profile_probe_state()
    with state.lock:
        waiting = state.inflight
        if waiting is None:
            state.inflight = threading.Event()
            owner = True
        else:
            owner = False
    if not owner:
        if wait and waiting is not None:
            waiting.wait(PROBE_BUDGET_SECONDS + 5)
        return
    started = hermes_now()
    try:
        fresh = (
            state.cached_down is not None
            and (time.monotonic() - state.cached_at) < PROBE_CACHE_TTL_SECONDS
        )
        if fresh:
            confirmed_now = bool(state.cached_down)
        else:
            confirmed_now = _confirmed_outage_round(probes)
            finished = hermes_now()
            state.cached_at = time.monotonic()
            state.cached_down = confirmed_now
            state.history.append((started, finished, confirmed_now))
            state.history = [
                row for row in state.history
                if (finished - row[1]).total_seconds() < _OUTAGE_HISTORY_SECONDS
            ]
        with _jobs_lock():
            jobs = load_jobs()
            changed = False
            for job in jobs:
                candidate = job.get(CANDIDATE_KEY)
                if not isinstance(candidate, dict):
                    continue
                failed_at = None
                started_at = None
                try:
                    if isinstance(candidate.get("failed_at"), str):
                        failed_at = datetime.fromisoformat(candidate["failed_at"])
                    if isinstance(candidate.get("started_at"), str):
                        started_at = datetime.fromisoformat(candidate["started_at"])
                except ValueError:
                    failed_at = None
                confirmed = confirmed_now or _history_covers(state, started_at, failed_at)
                _apply_candidate(job, confirmed)
                changed = True
            if changed:
                save_jobs(jobs)
    finally:
        with state.lock:
            done = state.inflight
            state.inflight = None
        if done is not None:
            done.set()


def maybe_schedule_catch_up_confirm() -> None:
    """Start one background confirm round when a candidate is waiting.

    Never probes on the caller thread, so the tick and the jobs lock stay free.
    Successful runs and a disabled switch do not start a round.
    """
    try:
        if not outage_catch_up_enabled():
            return
        if not _jobs_with_candidates():
            return
        state = _profile_probe_state()
        with state.lock:
            if state.inflight is not None:
                return

        def _run() -> None:
            try:
                confirm_catch_up_candidates()
            except Exception:
                logger.warning("Cron catch-up probe confirmation failed", exc_info=True)

        spawn_context_thread(_run, name="cron-catch-up-confirm", daemon=True).start()
    except Exception:
        logger.warning("Cron catch-up probe confirmation could not start", exc_info=True)
