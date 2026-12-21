"""Per-job ``timezone``, ``grace_minutes`` and ``max_tokens`` knobs (sibling of ``cron/jobs.py``).

A job may pin its own IANA ``timezone``: its cron expression is then that zone's WALL CLOCK,
independent of the profile's configured zone. Absent/None means "inherit the profile", so a
store written before this field existed keeps byte-identical behaviour. ``grace_minutes``
overrides the computed half-period catch-up window for one job (``0`` = never catch up).

``max_tokens`` is an optional per-run token cap. Absent/None is unlimited, the same as a
job written before the field existed. On edit, ``0`` and ``""`` clear it; create rejects
anything that is not a positive integer. ``max_tokens_mode`` (``auto`` / ``stop`` / ``warn``,
default ``auto``) chooses whether crossing that cap hard-stops the run. ``auto`` warns when
``fires_per_24h`` is under 2 and stops otherwise.

Behaviour lives here, not in the facade: ``cron/jobs.py`` is already past the file-lines
ratchet. The facade keeps the call sites (``compute_next_run``, the due scan, and every write
site that advances ``next_run_at``), which read the pins through this module.

Why the due scan needs the pin too: ``_ensure_aware`` normalizes a stored instant into a zone,
and the cron repair predicates then compare WALL CLOCKS. Normalizing a New-York job's instant
into a Los-Angeles profile zone makes the wall clock look like it is still in the future, so
``_repair_timezone_shifted_cron`` re-anchors to the NEXT occurrence and the due one is lost —
the "job timezone east of the profile timezone silently never fires" failure. See
``cron.jobs._evaluate_due_job``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

TIMEZONE_KEY = "timezone"
GRACE_KEY = "grace_minutes"
JITTER_KEY = "jitter_seconds"
MAX_TOKENS_KEY = "max_tokens"
MAX_TOKENS_MODE_KEY = "max_tokens_mode"

# croniter's expanded lists (second_at_beginning=False, the default this repo uses):
# minute, hour, day, month, dow, and — when present — second, then year.
# ``['*']`` is the whole span of that field. A 5-field expression fires once per
# matching minute (second 0), so the second span defaults to 1.
_MINUTE_FIELD = 0
_HOUR_FIELD = 1
_SECOND_FIELD = 5
_FIELD_SPAN = {_MINUTE_FIELD: 60, _HOUR_FIELD: 24, _SECOND_FIELD: 60}
_EXPLICIT_TOKEN_MODES = frozenset({"stop", "warn"})

# ``0`` is a real value ("skip a missed occurrence instead of running it late"); a whole day is
# the most a late run can usefully be.
MIN_GRACE_MINUTES = 0
MAX_GRACE_MINUTES = 24 * 60

# Longest late start a job may ask for (one hour); see occurrences.spread_offset_seconds.
MAX_JITTER_SECONDS = 3600

# A corrupt persisted value would otherwise log on every 60s scan. Warn once per distinct value.
_warned: set[str] = set()


def reset_warning_state() -> None:
    """Forget which corrupt values were already warned about (tests, config reloads)."""
    _warned.clear()


def _warn_once(kind: str, value: Any, detail: str) -> None:
    key = f"{kind}:{value!r}"
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(
        "Job %s %r is invalid (%s); falling back to the profile setting. Fix or clear it with "
        "`hermes cron edit`.", kind, value, detail)


def normalize_timezone(value: Any) -> Optional[str]:
    """Validate a job's ``timezone`` and return the canonical IANA key.

    ``None``/``""`` mean "inherit the profile timezone", stored as an ABSENT key. Anything that
    is not a resolvable IANA zone raises ValueError BEFORE the record is written, so a typo can
    never reach the tick loop.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            "timezone must be an IANA name such as 'Asia/Hong_Kong', "
            f"not {type(value).__name__}.")
    name = value.strip()
    if not name:
        return None
    try:
        return ZoneInfo(name).key
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Unknown timezone {name!r}. Use an IANA key from "
            f"`zoneinfo.available_timezones()`, e.g. 'Asia/Hong_Kong'.") from exc


def normalize_grace_minutes(value: Any) -> Optional[int]:
    """Validate a job's ``grace_minutes`` override; None means "use the computed window".

    ``0`` is a real value (never catch up), so it must never be collapsed into absent:
    ``0 == False`` in Python, which is exactly the trap the ``workdir`` update lambda
    (``v in {None, "", False}``) would spring. Bools are therefore rejected explicitly.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(
            "grace_minutes must be a whole number of minutes (0 = never catch up), "
            "not a boolean.")
    if isinstance(value, str):
        if not value.strip():
            return None
        if not value.strip().lstrip("+-").isdigit():
            raise ValueError(
                f"grace_minutes must be a whole number of minutes, not {value!r}.")
    try:
        minutes = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"grace_minutes must be a whole number of minutes, not {value!r}.") from exc
    if isinstance(value, float) and value != minutes:
        raise ValueError(
            f"grace_minutes must be a whole number of minutes, not {value!r}.")
    if not MIN_GRACE_MINUTES <= minutes <= MAX_GRACE_MINUTES:
        raise ValueError(
            f"grace_minutes must be between {MIN_GRACE_MINUTES} and "
            f"{MAX_GRACE_MINUTES} (0 = never catch up), got {minutes}.")
    return minutes


def normalize_jitter_seconds(value: Any) -> Optional[int]:
    """Validate a job's ``jitter_seconds``: the longest random delay before a scheduled run starts.

    ``None``/``""``/``0`` mean no jitter and are stored as an ABSENT key, so a job without jitter
    is byte-identical to one created before the field existed.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("jitter_seconds must be a whole number of seconds, not a boolean.")
    if isinstance(value, str):
        if not value.strip():
            return None
        if not value.strip().isdigit():
            raise ValueError(f"jitter_seconds must be a whole number of seconds, not {value!r}.")
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"jitter_seconds must be a whole number of seconds, not {value!r}.") from exc
    if isinstance(value, float) and value != seconds:
        raise ValueError(f"jitter_seconds must be a whole number of seconds, not {value!r}.")
    if not 0 <= seconds <= MAX_JITTER_SECONDS:
        raise ValueError(
            f"jitter_seconds must be between 0 and {MAX_JITTER_SECONDS} (0 = no jitter), got {seconds}.")
    return seconds or None


def zone_for_job(job_or_timezone: Any) -> Optional[ZoneInfo]:
    """The zone a job's schedule is expressed in, or None to inherit the profile's.

    Accepts a job record or a bare ``timezone`` value. Never raises: a corrupt stored value
    degrades to the profile zone (warned once per value) instead of breaking the tick it is
    read in — the 60s scan must not die on one bad record.
    """
    if isinstance(job_or_timezone, dict):
        value = job_or_timezone.get(TIMEZONE_KEY)
    else:
        value = job_or_timezone
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return ZoneInfo(value.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        _warn_once(TIMEZONE_KEY, value, str(exc))
        return None


def grace_seconds_override(grace_minutes: Any) -> Optional[int]:
    """Catch-up window in seconds from an explicit override, or None to compute it from cadence.

    Tolerant read (the record may have been hand-edited): a bad value is ignored rather than
    crashing the scan.
    """
    try:
        minutes = normalize_grace_minutes(grace_minutes)
    except ValueError as exc:
        _warn_once(GRACE_KEY, grace_minutes, str(exc))
        return None
    return None if minutes is None else minutes * 60


def normalize_max_tokens(value: Any, *, clear_zero: bool = False) -> Optional[int]:
    """Per-run token cap. None/"" means unlimited (the key is not stored).

    ``0`` clears the cap only when ``clear_zero`` is set (``hermes cron edit --max-tokens 0``).
    On create, ``0`` is rejected: a budget is a positive integer or absent. Bools are rejected
    because ``True == 1`` (the same trap ``grace_minutes`` documents for ``0 == False``).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("max_tokens must be a positive integer (tokens per run), not a boolean.")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if not text.lstrip("+-").isdigit():
            raise ValueError(f"max_tokens must be a positive integer, not {value!r}.")
        value = text
    try:
        tokens = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"max_tokens must be a positive integer, not {value!r}.") from exc
    if isinstance(value, float) and value != tokens:
        raise ValueError(f"max_tokens must be a positive integer, not {value!r}.")
    if tokens == 0 and clear_zero:
        return None
    if tokens <= 0:
        raise ValueError("max_tokens must be greater than 0 (on edit, pass 0 to clear the cap).")
    return tokens


def read_max_tokens(value: Any) -> Optional[int]:
    """Positive budget, or None when unset.

    A corrupt stored value is unlimited (warned once) so one hand-edited job cannot kill
    the tick it is read in. Create and update reject that value before it is written.
    """
    try:
        return normalize_max_tokens(value)
    except ValueError as exc:
        key = f"{MAX_TOKENS_KEY}:{value!r}"
        if key not in _warned:
            _warned.add(key)
            logger.warning(
                "Job max_tokens %r is invalid (%s); this run is unlimited. "
                "Fix or clear it with `hermes cron edit --max-tokens 0`.",
                value, exc)
        return None


def prune_max_tokens(record: dict[str, Any]) -> None:
    """A cleared budget is stored by dropping the key, not as null (same spelling as the
    other optional knobs: an absent key means unlimited)."""
    if MAX_TOKENS_KEY in record and record.get(MAX_TOKENS_KEY) is None:
        record.pop(MAX_TOKENS_KEY, None)


def prune_inherited_knobs(record: dict[str, Any]) -> None:
    """An explicitly cleared knob is stored by DROPPING the key, not as null: an absent optional
    key is this repo's spelling for "unset" (see ``cron/jobs.py``'s optional-field write loop),
    and a stored null would render as a pinned-but-blank zone.

    ``grace_minutes`` is tested with ``is None`` — ``0`` is the real "never catch up" value and
    must survive, which is exactly the ``0 == False`` trap an ``in {None, "", False}`` test
    would spring.
    """
    if TIMEZONE_KEY in record and not record.get(TIMEZONE_KEY):
        record.pop(TIMEZONE_KEY, None)
    if GRACE_KEY in record and record.get(GRACE_KEY) is None:
        record.pop(GRACE_KEY, None)
    if JITTER_KEY in record and not record.get(JITTER_KEY):
        record.pop(JITTER_KEY, None)


def _croniter_cls():
    """croniter, or None when it cannot be imported.

    ``cron.jobs`` owns the lazy import (croniter is slow, and only cron expressions need
    it). This module is imported by that facade, so the import stays inside the function:
    a top-level ``cron.jobs`` import would cycle.
    """
    from cron import jobs as jobs_mod

    if not jobs_mod._ensure_croniter():
        return None
    return jobs_mod.croniter


def _time_field_count(expanded: list, index: int, *, default: Optional[int] = None) -> Optional[int]:
    """How many values one cron time field takes. None when it isn't a plain integer list."""
    if index >= len(expanded):
        return default
    values = expanded[index]
    if values == ["*"] or values == "*":
        return _FIELD_SPAN[index]
    if not isinstance(values, (list, tuple)) or not values:
        return None
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        return None
    return len(values)


def _fires_on_a_matching_day(expanded: Any) -> Optional[int]:
    """Fires on one matching day. That is the max in any 24h window: every matching day
    repeats the same hours, minutes and seconds, and a half-open 24h window holds at most
    one copy of that set."""
    if not isinstance(expanded, (list, tuple)) or len(expanded) < 2:
        return None
    minute = _time_field_count(expanded, _MINUTE_FIELD)
    hour = _time_field_count(expanded, _HOUR_FIELD)
    second = _time_field_count(expanded, _SECOND_FIELD, default=1)
    if minute is None or hour is None or second is None:
        return None
    return minute * hour * second


def _interval_fires_per_24h(minutes: Any) -> Optional[float]:
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return None
    return 1440 / minutes


def _cron_fires_per_24h(expr: Any) -> Optional[float]:
    if not isinstance(expr, str) or not expr.strip():
        return None
    croniter_cls = _croniter_cls()
    if croniter_cls is None:
        return None
    try:
        iterator = croniter_cls(expr.strip(), datetime(2026, 1, 1, tzinfo=UTC))
    except (ValueError, TypeError):
        return None
    per_day = _fires_on_a_matching_day(getattr(iterator, "expanded", None))
    if per_day is None:
        return None
    try:
        iterator.get_next(datetime)
    except (ValueError, TypeError):
        # Parsed, but no occurrence exists (31 Feb). The densest window is empty.
        return 0
    return per_day


def fires_per_24h(schedule: Any) -> Optional[float]:
    """Maximum fires in any 24-hour window, or None when ``schedule`` can't be parsed.

    ``schedule`` is the stored dict (``kind`` of ``cron`` / ``interval`` / ``once``).
    An interval is ``1440 / minutes``. A one-shot is 1. A cron expression is counted
    with croniter. None keeps the token cap on today's hard stop.
    """
    if not isinstance(schedule, dict):
        return None
    kind = schedule.get("kind")
    if kind == "once":
        return 1
    if kind == "interval":
        return _interval_fires_per_24h(schedule.get("minutes"))
    if kind == "cron":
        return _cron_fires_per_24h(schedule.get("expr"))
    return None


def resolve_max_tokens_mode(job: Any) -> str:
    """``warn`` or ``stop`` for this job's ``max_tokens`` cap.

    An explicit ``max_tokens_mode`` of ``stop`` or ``warn`` wins. ``auto`` (the default,
    including an absent or unrecognized value) warns when the schedule fires fewer than
    twice per 24h and stops otherwise. An unparseable schedule stops: a cap we cannot
    classify must not drop the hard stop.
    """
    raw = "auto"
    schedule = None
    if isinstance(job, dict):
        raw = job.get(MAX_TOKENS_MODE_KEY, "auto")
        schedule = job.get("schedule")
    mode = raw.strip().lower() if isinstance(raw, str) else ""
    if mode in _EXPLICIT_TOKEN_MODES:
        return mode
    fires = fires_per_24h(schedule)
    if fires is None or fires >= 2:
        return "stop"
    return "warn"


def oneshot_instant(value: Any, zone: Optional[ZoneInfo] = None) -> Optional[datetime]:
    """Parse a one-shot ``run_at`` into an aware instant, or None when unparseable.

    An offset-bearing value is already an instant. An offset-LESS value is the job's own wall
    clock, so a pinned zone interprets it in that zone (``2026-06-01T09:00:00`` means 09:00
    for THIS job) instead of in the host's local time.
    """
    from cron.jobs import _ensure_aware  # late import: the facade owns naive normalization

    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None and zone is not None:
        return dt.replace(tzinfo=zone)
    return _ensure_aware(dt, zone)
