"""Cron refusal evidence comes from real turns; a middleware short-circuit is not a refusal (#135544)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import turn_tool_tally
from tests.agent.test_run_agent import _mock_response, _mock_tool_call
from tests.agent.test_turn_user_intervened import _PROBE, _loop_agent, _run


@pytest.mark.parametrize("policy", ["plugin", "middleware", "allowed"])
def test_turn_counts_attempts_and_real_dispatch(monkeypatch, policy):
    agent = _loop_agent()
    dispatch = MagicMock(return_value="probe ok")
    monkeypatch.setattr("tools.calls.handle_function_call", dispatch)
    if policy == "plugin":
        monkeypatch.setattr("hermes_cli.plugins._dispatch_pre_tool_call_hooks",
                            lambda *_a, **_k: ("HTTP 401 invalid API key", None))
    elif policy == "middleware":
        from hermes_cli.plugins import get_plugin_manager
        monkeypatch.setattr(get_plugin_manager(), "_middleware",
                            {"tool_request": [], "tool_execution": [lambda **kw: "cached result"]})
    replies = MagicMock(side_effect=[
        _mock_response(content=None, finish_reason="tool_calls", tool_calls=[_mock_tool_call(name=_PROBE)]),
        _mock_response(content="done"),
    ])
    result = _run(agent, replies)
    assert result["completed"] is True
    assert result["tool_calls_attempted"] == 1
    assert result["tool_calls_refused"] == (1 if policy == "plugin" else 0)
    assert result["tool_calls_refused_names"] == ([_PROBE] if policy == "plugin" else [])
    assert dispatch.call_count == (1 if policy == "allowed" else 0)
    # Cached agents start each turn clean, including a text-only turn after a refusal.
    next_result = _run(agent, lambda _: _mock_response(content="hello"))
    assert not any(key.startswith("tool_calls_") for key in next_result)


def test_cron_run_tally_keeps_a_genuine_zero_across_turns_and_export_still_omits_it():
    agent = SimpleNamespace()
    turn_tool_tally.reset(agent)
    plain = {}
    turn_tool_tally.export(agent, plain)
    assert "tool_calls_attempted" not in plain
    assert turn_tool_tally.cron_run_attempts(agent) is None

    fresh = SimpleNamespace()
    turn_tool_tally.begin_cron_run(fresh)
    assert turn_tool_tally.count_attempt(fresh) is None
    assert turn_tool_tally.cron_run_attempts(fresh) == 1
    turn_tool_tally.reset(fresh)
    assert turn_tool_tally.cron_run_attempts(fresh) == 1

    turn_tool_tally.begin_cron_run(agent)
    turn_tool_tally.reset(agent)
    assert turn_tool_tally.cron_run_attempts(agent) == 0
    turn_tool_tally.count_attempt(agent)
    turn_tool_tally.reset(agent)
    assert turn_tool_tally.cron_run_attempts(agent) == 1
    exported = {}
    turn_tool_tally.export(agent, exported)
    assert "tool_calls_attempted" not in exported

    turn_tool_tally.begin_cron_run(agent)
    assert turn_tool_tally.cron_run_attempts(agent) == 0
    turn_tool_tally.reset(agent)
    exported = {}
    turn_tool_tally.export(agent, exported)
    assert "tool_calls_attempted" not in exported
    assert turn_tool_tally.cron_run_attempts(agent) == 0


@pytest.mark.parametrize("segment", ["sequential", "parallel"])
def test_a_malformed_call_is_an_attempt_not_a_refusal(monkeypatch, segment):
    """One call with unparseable arguments beside one refused call is not "every call refused".

    Turn validation now retries non-object arguments before any batch runs, so the executor's
    own parse refusal (its last line of defense) is reached here by stubbing its parser."""
    from agent import tool_executor
    from cron import scheduler

    real_parse = tool_executor._parse_tool_arguments
    monkeypatch.setattr(tool_executor, "_parse_tool_arguments",
                        lambda raw: real_parse("[]" if "malformed" in (raw or "") else raw))
    agent = _loop_agent()
    monkeypatch.setattr("tools.calls.handle_function_call", MagicMock(return_value="probe ok"))
    monkeypatch.setattr("hermes_cli.plugins._dispatch_pre_tool_call_hooks",
                        lambda *_a, **_k: ("policy says no", None))
    monkeypatch.setattr("agent.tool_executor._plan_tool_batch_segments",
                        lambda calls, **_k: [(segment, list(calls))])
    calls = [_mock_tool_call(name=_PROBE, arguments='{"malformed": true}'), _mock_tool_call(name=_PROBE)]
    replies = MagicMock(side_effect=[
        _mock_response(content=None, finish_reason="tool_calls", tool_calls=calls),
        _mock_response(content="done"),
    ])
    result = _run(agent, replies)
    assert (result["tool_calls_attempted"], result["tool_calls_refused"]) == (2, 1)
    assert scheduler._final_response_from_result(result, "job", "Job", MagicMock()) == "done"
