"""A cron job's ``_cron_max_tokens`` stops the tool loop before the next provider call.

The cap counts ``session_total_tokens`` (uncached input + cache read + cache write +
output), the same total ``add_session_usage`` already records. Cached input is included
on purpose: ignoring it would let a cache-heavy run blow past the cap. Agents without
the attribute — every non-cron session — are unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from run_agent import AIAgent


def _tool_call() -> SimpleNamespace:
    return SimpleNamespace(
        id="call_1",
        type="function",
        function=SimpleNamespace(name="web_search", arguments='{"query": "x"}'),
    )


def _response(*, content, tool_calls, usage) -> SimpleNamespace:
    message = SimpleNamespace(
        content=content,
        reasoning_content=None,
        reasoning=None,
        tool_calls=tool_calls,
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=message,
            finish_reason="tool_calls" if tool_calls else "stop",
        )],
        model="test/model",
        usage=usage,
    )


def _usage(prompt: int, cached: int, completion: int) -> SimpleNamespace:
    """Chat-completions usage. ``prompt_tokens`` includes the cached prefix."""
    return SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
    )


def _tool_definition() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }


def _make_loop_agent():
    with (
        patch("tools.schemas.get_tool_definitions", return_value=[_tool_definition()]),
        patch("tools.schemas.check_toolset_requirements", return_value={}),
        patch("agent.process_bootstrap.OpenAI"),
        patch("agent.model_metadata.get_model_context_length", return_value=256_000),
        patch("agent.context_compressor.get_model_context_length", return_value=256_000),
    ):
        agent = AIAgent(
            api_key="test-key-1234567890",
            base_url="https://openrouter.ai/api/v1",
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            max_iterations=10,
        )

    agent.client = MagicMock()
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent._disable_streaming = True
    agent.tool_delay = 0
    agent.save_trajectories = False
    agent.max_compression_attempts = 1

    compressor = MagicMock()
    compressor.protect_first_n = 3
    compressor.protect_last_n = 20
    compressor.threshold_tokens = 999_999_999
    compressor.context_length = 1_000_000_000
    compressor.last_prompt_tokens = -1
    compressor._verify_compaction_cleared_threshold = False
    compressor.awaiting_real_usage_after_compression = False
    compressor.should_compress.return_value = False
    compressor.should_compress_info.return_value = (False, None)
    compressor.should_compress_preflight.return_value = False
    compressor.should_defer_preflight_to_real_usage.return_value = False
    compressor.get_active_compression_failure_cooldown.return_value = None
    compressor.select_context.return_value = None
    compressor.get_automatic_compaction_status_message.return_value = ""
    agent.compression_enabled = False
    agent.context_compressor = compressor

    def _fake_execute_tool_calls(assistant_message, messages, *_args):
        tool_call = assistant_message.tool_calls[0]
        messages.append({
            "role": "tool",
            "name": tool_call.function.name,
            "tool_call_id": tool_call.id,
            "content": "ok",
        })

    agent._execute_tool_calls = _fake_execute_tool_calls
    return agent


def _run(agent, responses):
    agent.client.chat.completions.create.side_effect = responses
    with (
        patch.object(agent, "_flush_messages_to_session_db", return_value=True),
        patch.object(agent, "_persist_session"),
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
    ):
        return agent.run_conversation("do some tool work")


def test_cron_token_budget_stops_before_the_next_call_and_counts_cached_input():
    """Two calls of 45 billed tokens (30 of them cached) cross a budget of 80.

    Counting only uncached input + output would be 15 per call (30 after two) and
    the third call would still run. The third scripted response must not be sent.
    """
    agent = _make_loop_agent()
    agent._cron_max_tokens = 80
    one = _response(
        content=None, tool_calls=[_tool_call()],
        usage=_usage(prompt=40, cached=30, completion=5),
    )
    result = _run(agent, [one, one, one, _response(content="done", tool_calls=None, usage=None)])

    assert agent.client.chat.completions.create.call_count == 2
    assert agent.session_total_tokens == 90
    assert result["turn_exit_reason"] == "token_budget_exceeded"
    assert result["failed"] is False
    assert result["completed"] is True
    assert "[token budget]" in result["final_response"]
    assert "90" in result["final_response"] and "80" in result["final_response"]
    assert "No reply" not in result["final_response"]


def test_one_turn_that_overshoots_stops_right_after_it():
    """The crossing call finishes (its tool ran); the next provider call does not start."""
    agent = _make_loop_agent()
    agent._cron_max_tokens = 80
    over = _response(
        content=None, tool_calls=[_tool_call()],
        usage=_usage(prompt=80, cached=30, completion=10),
    )
    result = _run(agent, [over, _response(content="done", tool_calls=None, usage=None)])

    # prompt 80 includes 30 cached: billed total is 50 uncached + 30 cache + 10 out = 90.
    assert agent.client.chat.completions.create.call_count == 1
    assert agent.session_total_tokens == 90
    assert result["completed"] is True
    assert result["failed"] is False
    assert result["turn_exit_reason"] == "token_budget_exceeded"


def test_a_final_answer_that_overshoots_is_kept_for_the_cron_layer_to_annotate():
    """A terminal text response does not re-enter the loop, so the note is not minted here."""
    agent = _make_loop_agent()
    agent._cron_max_tokens = 80
    result = _run(agent, [
        _response(content="done", tool_calls=None, usage=_usage(prompt=80, cached=30, completion=10)),
    ])

    assert agent.client.chat.completions.create.call_count == 1
    assert agent.session_total_tokens == 90
    assert result["final_response"] == "done"
    assert result["completed"] is True
    assert str(result["turn_exit_reason"]).startswith("text_response")


def test_unset_or_non_positive_budget_runs_to_completion():
    """No attribute, and a zero cap, both consume every scripted response."""
    responses = [
        _response(content=None, tool_calls=[_tool_call()], usage=_usage(40, 30, 5)),
        _response(content=None, tool_calls=[_tool_call()], usage=_usage(40, 30, 5)),
        _response(content="done", tool_calls=None, usage=None),
    ]
    bare = _make_loop_agent()
    result = _run(bare, list(responses))
    assert bare.client.chat.completions.create.call_count == 3
    assert result["completed"] is True
    assert result["final_response"] == "done"
    assert "[token budget]" not in (result["final_response"] or "")

    zero = _make_loop_agent()
    zero._cron_max_tokens = 0
    result = _run(zero, list(responses))
    assert zero.client.chat.completions.create.call_count == 3
    assert result["final_response"] == "done"


def test_usage_less_calls_do_not_trip_the_budget():
    """A provider that omits usage does not increment the total, so the cap cannot fire on it."""
    agent = _make_loop_agent()
    agent._cron_max_tokens = 1
    result = _run(agent, [
        _response(content=None, tool_calls=[_tool_call()], usage=None),
        _response(content="done", tool_calls=None, usage=None),
    ])
    assert agent.client.chat.completions.create.call_count == 2
    assert agent.session_total_tokens == 0
    assert result["final_response"] == "done"


def test_cron_token_budget_predicate_ignores_non_cron_and_bad_caps():
    from agent.turn_iteration_prep import cron_token_budget_exhausted

    class _Agent:
        pass

    agent = _Agent()
    agent.session_total_tokens = 10_000
    assert cron_token_budget_exhausted(agent) is False
    for budget in (None, 0, -1, True, "100"):
        agent._cron_max_tokens = budget
        assert cron_token_budget_exhausted(agent) is False
    agent._cron_max_tokens = 100
    agent.session_total_tokens = 99
    assert cron_token_budget_exhausted(agent) is False
    agent.session_total_tokens = 100
    assert cron_token_budget_exhausted(agent) is True
