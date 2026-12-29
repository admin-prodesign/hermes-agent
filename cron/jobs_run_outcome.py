"""Stamp one completed cron run onto the job record.

Moved out of ``cron/jobs.py`` so the store module can keep its line budget
while ``mark_job_run`` stays the single completion chokepoint.
"""

from __future__ import annotations

from typing import Any, Optional

from cron import jobs_error_text


def record_run_outcome(
    job: dict[str, Any], success: bool, error: Optional[str], delivery_error: Optional[str],
    status: Optional[str], now: str, *, silent: bool = False,
    token_budget_warning: Optional[dict] = None,
) -> None:
    """Stamp one completed run onto *job*: status fields, failure streak, alert markers, claims.

    ``silent``: the run produced nothing to show (the agent's ``[SILENT]``, a monitor
    ``no_change`` tick, or an empty/gated script run). The desktop's Bell tray reads it to tell
    results worth surfacing from bookkeeping-only ticks; a later run overwrites it either way.
    """
    job["last_run_at"] = now
    job["last_run_silent"] = bool(silent)
    job.pop("manual_run_at", None)
    job.pop("manual_run_restore_at", None)
    # The transient manual-run context is single-fire: the run that just completed consumed it.
    job.pop("manual_run_prompt", None)
    delivery_failed = isinstance(delivery_error, str) and bool(delivery_error.strip())
    job["last_status"] = status or (
        "error" if not success else ("delivery_failed" if delivery_failed else "ok"))
    cancelled = status == "cancelled"  # an operator stop is not a failure
    # A token-budget stop is a completed run (the schedule advances, no failure streak)
    # that still keeps its reason. A plain success would otherwise clear last_error.
    budget_stop = status == "token_budget_exceeded"
    if budget_stop:
        job["last_error"] = (
            jobs_error_text.sanitize_persisted_error(error) or "token budget exceeded")
    else:
        job["last_error"] = (
            None if success or cancelled else jobs_error_text.sanitize_persisted_error(error))
    if success or budget_stop:
        # Healthy run: drop the alert-once dedup markers so a FUTURE break re-alerts, and clear
        # the forward-failure stamp so it only describes CURRENT auto-fire health.
        job.pop("preflight_alerted", None)
        job.pop("last_fire_error", None)
        job["failure_streak"] = 0
    elif not cancelled:
        # Consecutive agent-failure streak; delivery failures do NOT count
        # (scheduler._failure_streak_nudge).
        job["failure_streak"] = int(job.get("failure_streak") or 0) + 1
        # Sticky last-failure stamp (#118354): the next success resets last_status and
        # failure_streak, erasing the only job-level trace that a run ever failed, so a monitor
        # sampling jobs.json sees a permanently green job. last_failure survives success (latest
        # failure wins); the recency window is the consumer's call.
        job["last_failure"] = {"at": now, "detail": jobs_error_text.sanitize_persisted_error(error) or (status or "run failed")}
    if delivery_failed or not (silent or status == "delivery_queued"):  # no send finished yet
        job["last_delivery_error"] = jobs_error_text.sanitize_persisted_error(delivery_error)
    # Warn mode crossed max_tokens without becoming a failure or a hard stop. ``at`` matches
    # last_run_at so a reader can see they describe the same run. Stop mode does not set this.
    if token_budget_warning:
        job["last_token_budget_warning"] = {
            "at": now,
            "used": token_budget_warning.get("used"),
            "budget": token_budget_warning.get("budget"),
        }
    # Clear both claims: the run is over, so the job is claimable again.
    job["fire_claim"] = None
    job.pop("pending_slot", None)
    if job.get("run_claim") is not None:  # keep key absence for legacy records
        job["run_claim"] = None
