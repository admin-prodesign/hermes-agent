"""Thread-safe positive refusal evidence bound to the attempt's original turn, and whether a tool of
that turn may have run when one of its tool rounds could not be saved."""
from functools import wraps
import json
import threading

_lock = threading.Lock()
_CRON_ATTEMPTED = "cron_attempted"


def _stored(agent):
    return getattr(agent, "_turn_tool_tally", None)


def _turn_tally(stored):
    return stored if isinstance(stored, dict) and "attempted" in stored else None


def _cron_count(stored):
    if not isinstance(stored, dict) or _CRON_ATTEMPTED not in stored:
        return None
    value = stored[_CRON_ATTEMPTED]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def reset(agent):
    with _lock:
        cron = _cron_count(_stored(agent))
        tally = {"attempted": 0, "refused": 0, "refused_names": [], "not_started": 0,
                 "unsaved_after_run": False}
        if cron is not None:
            tally[_CRON_ATTEMPTED] = cron
        agent._turn_tool_tally = tally


def begin_cron_run(agent) -> None:
    """Start this cron run's tool count at a genuine zero, including before the first turn reset.
    A later begin on the same agent replaces a stale count and leaves an in-flight turn tally."""
    with _lock:
        stored = _stored(agent)
        if isinstance(stored, dict):
            stored[_CRON_ATTEMPTED] = 0
            return
        agent._turn_tool_tally = {_CRON_ATTEMPTED: 0}


def cron_run_attempts(agent):
    """This cron run's tool attempts, including a genuine zero. None when no run installed a count."""
    with _lock:
        return _cron_count(_stored(agent))


def _tally(agent):
    return _turn_tally(_stored(agent))


def _attempted_tally(agent):
    tally = _tally(agent)
    return tally if tally is not None and tally["attempted"] > 0 else None


def _may_have_run(tally) -> bool:
    # Calls with no proof they did not run (inline tools, connectors, malformed arguments) count as run.
    return tally["attempted"] > tally["refused"] + tally["not_started"]


def note_unsaved_round(agent) -> None:
    """A tool round could not be saved: record whether any call of this turn may have run (not refused,
    not stopped before its handler), so the storage explainer does not recommend a blind retry."""
    with _lock:
        tally = _tally(agent)
        if tally is not None:
            tally["unsaved_after_run"] = _may_have_run(tally)


def unsaved_after_run(agent) -> bool:
    with _lock:
        tally = _tally(agent)
        return tally is not None and tally["unsaved_after_run"]


def count_not_started(tally) -> None:
    """Book one registry call stopped before its handler on ``tally`` (a turn's tally; None outside a turn)."""
    if tally is not None and "not_started" in tally:
        with _lock:
            tally["not_started"] += 1


def export(agent, result):
    with _lock:
        tally = _attempted_tally(agent)
        if isinstance(result, dict) and tally is not None:
            result.update(tool_calls_attempted=tally["attempted"], tool_calls_refused=tally["refused"],
                          tool_calls_refused_names=list(tally["refused_names"]))
            # Preserve an explicit persistence-failure verdict (unsaved_after_run) when already stamped.
            result.setdefault("tools_may_have_run", _may_have_run(tally))


def _guard_refused(name, result):
    if name != "terminal" or not isinstance(result, str) or len(result) >= 65536 or not result.lstrip().startswith("{"):
        return False
    try:
        body = json.loads(result)
    except ValueError:
        return False
    # exit_code -1: the approval / workdir envelope; 1: the terminal guards' ``_blocked_json``.
    return (isinstance(body, dict) and body.get("output") == "" and body.get("exit_code") in (-1, 1)
            and "error" in body and (body.get("status") in ("blocked", "pending_approval")
                                     or body.get("approval_pending") is True))


def count_attempt(agent):
    """Book one attempt that is not a refusal; returns the turn's tally (None outside a turn).
    A call whose arguments never parsed is answered before execution middleware runs, and it
    counts here: else one malformed call beside one refused call read as every call refused.
    A cron run count lives on the same stored tally and still advances outside a turn."""
    with _lock:
        stored = _stored(agent)
        tally = _turn_tally(stored)
        if tally is not None:
            tally["attempted"] += 1
        cron = _cron_count(stored)
        if cron is not None:
            stored[_CRON_ATTEMPTED] = cron + 1
        return tally


def track_attempt(run):
    """Exceptions, unfinished calls and middleware short-circuits are attempts, never positive
    refusals: execution middleware may replace a call with a real result (cache, Relay handoff)."""
    @wraps(run)
    def tracked(agent, **kwargs):
        tally = count_attempt(agent)
        state = run(agent, **kwargs)
        if tally is not None and (state.blocked or _guard_refused(kwargs["function_name"], state.result)):
            with _lock:
                tally["refused"] += 1
                name = kwargs["function_name"]
                if name not in tally["refused_names"] and len(tally["refused_names"]) < 5:
                    tally["refused_names"].append(name)
        return state
    return tracked
