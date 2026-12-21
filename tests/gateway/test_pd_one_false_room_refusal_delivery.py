"""Regression: invented Mattermost room refusals continue toward typed tools when the sender is allowed."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gateway.config import Platform
from gateway.pd_one_turn_delivery import (
    PD_ONE_FALSE_ROOM_REFUSAL_NUDGE,
    PdOneDeliveryGateInput,
    build_pd_one_delivery_gate_input,
    merge_continued_pd_one_agent_result,
    should_continue_pd_one_false_room_refusal,
    turn_included_pd_one_typed_tool_call,
)
from gateway.response_filters import (
    is_pd_one_real_sender_policy_deny,
    looks_like_pd_one_invented_room_refusal,
)
from gateway.run_turn_runner import TurnRunner
from gateway.session import SessionSource


def _allowed_policy() -> dict:
    return {
        "found": True,
        "active": True,
        "decision": "allow",
        "dataAccess": {
            "googleDocsGroupDerivedAccess": "writer/owner grants in-place edits without admin ticket",
        },
    }


def _deny_policy() -> dict:
    return {"found": True, "active": True, "decision": "deny_writes", "setupResponse": "Denied."}


def _gate(*, response: str, agent_result: dict | None = None, policy: dict | None = None) -> PdOneDeliveryGateInput:
    return PdOneDeliveryGateInput(
        platform="mattermost",
        sender_user_id="user-1",
        channel_id="chan-1",
        user_message="Please update the work manual heading.",
        response_text=response,
        agent_result=agent_result or {"final_response": response, "tools": [], "messages": []},
        channel_scope={"agent_id": "ops", "prompt": "Ops channel."},
        sender_policy=policy if policy is not None else _allowed_policy(),
    )


def test_looks_like_invented_room_refusal_matches_restart_chat_pattern():
    text = "This chat cannot change that manual. Tell me to restart."
    assert looks_like_pd_one_invented_room_refusal(text)
    assert not is_pd_one_real_sender_policy_deny(text)


def test_real_sender_policy_deny_is_not_treated_as_invented_room_refusal():
    text = "Sender policy denies editing that document for your account."
    assert is_pd_one_real_sender_policy_deny(text)
    assert not should_continue_pd_one_false_room_refusal(_gate(response=text, policy=_deny_policy()))


def test_should_continue_when_allowed_sender_skipped_typed_tool():
    response = "This chat cannot change that manual. Tell me to restart."
    assert should_continue_pd_one_false_room_refusal(_gate(response=response))


def test_should_not_continue_after_typed_tool_error():
    response = "pd_one_google_docs_document_ops failed: permission denied on file."
    agent_result = {
        "final_response": response,
        "failed": False,
        "tools": ["pd_one_google_docs_document_ops"],
        "messages": [
            {"role": "assistant", "content": "", "tool_calls": [{"name": "pd_one_google_docs_document_ops"}]},
            {"role": "tool", "content": response},
        ],
    }
    assert turn_included_pd_one_typed_tool_call(agent_result)
    assert not should_continue_pd_one_false_room_refusal(_gate(response=response, agent_result=agent_result))


class _ContinuationAgent:
    calls = 0

    def __init__(self, **kwargs):
        self.tools = []

    def run_conversation(self, message, conversation_history=None, **kwargs):
        type(self).calls += 1
        assert PD_ONE_FALSE_ROOM_REFUSAL_NUDGE in str(message)
        return {
            "final_response": "Updated the manual.",
            "messages": list(conversation_history or []) + [{"role": "assistant", "content": "Updated the manual."}],
            "tools": ["pd_one_google_docs_document_ops"],
            "api_calls": 1,
        }


def test_turn_runner_continues_invented_refusal_toward_typed_tool(monkeypatch):
    _ContinuationAgent.calls = 0
    refusal = "This chat cannot change that manual. Tell me to restart."
    first = {
        "final_response": refusal,
        "messages": [
            {"role": "user", "content": "Update the manual heading."},
            {"role": "assistant", "content": refusal},
        ],
        "tools": [],
        "api_calls": 1,
    }
    source = SessionSource(platform=Platform.MATTERMOST, chat_id="chan-1", chat_type="channel", user_id="user-1")
    ctx = SimpleNamespace(
        source=source,
        message="Update the manual heading.",
        session_key="agent:main:mattermost:channel:chan-1",
        session_id="sess-1",
        inbound_message_id="post-1",
        persist_user_display_kind=None,
        persist_user_display_metadata=None,
        mute_notification_reply=False,
        title_user_message=None,
        moa_config=None,
        memory_recall=None,
        channel_prompt="",
        user_config={
            "mattermost": {
                "pd_one_channel_scopes": {
                    "chan-1": {"agent_id": "ops", "name": "Ops", "prompt": "Ops channel."},
                }
            }
        },
    )

    class _Adapter:
        def _load_pd_one_user_policy(self, user_id: str):
            assert user_id == "user-1"
            return _allowed_policy()

    runner = SimpleNamespace(
        user_config=ctx.user_config,
        _delivery_adapter_for=lambda _source: _Adapter(),
    )
    turn_runner = TurnRunner(runner, ctx)
    captured: dict = {}

    def _fake_run(agent, agent_history, observed_group_context, persist_msg, persist_ts):
        captured["message"] = turn_runner._ctx.message
        captured["history_tail"] = list(agent_history)[-1]["content"]
        return {
            "final_response": "Updated the manual.",
            "messages": list(agent_history) + [{"role": "assistant", "content": "Updated the manual."}],
            "tools": ["pd_one_google_docs_document_ops"],
            "api_calls": 1,
        }

    monkeypatch.setattr(turn_runner, "_run_conversation_with_approval", _fake_run)
    continued = turn_runner._maybe_continue_pd_one_false_room_refusal(
        _ContinuationAgent(),
        [{"role": "user", "content": "Update the manual heading."}],
        first,
        None,
        observed_group_context=None,
        persist_user_message_override="Update the manual heading.",
        persist_user_timestamp_override=None,
    )

    assert captured["message"] == PD_ONE_FALSE_ROOM_REFUSAL_NUDGE
    assert captured["history_tail"] == PD_ONE_FALSE_ROOM_REFUSAL_NUDGE
    assert continued["final_response"] == "Updated the manual."
    assert continued["pd_one_false_room_refusal_continued"] is True
    assert "pd_one_google_docs_document_ops" in continued["tools"]
    assert refusal not in continued["final_response"]


def test_build_gate_input_resolves_scope_from_user_config():
    source = SessionSource(platform=Platform.MATTERMOST, chat_id="chan-1", chat_type="channel", user_id="user-1")
    ctx = SimpleNamespace(
        source=source,
        message="hi",
        user_config={
            "mattermost": {
                "pd_one_channel_scopes": {"chan-1": {"agent_id": "ops", "prompt": "No deletes in this room."}},
            }
        },
    )
    gate = build_pd_one_delivery_gate_input(SimpleNamespace(user_config=ctx.user_config), ctx, {"final_response": "x"})
    assert gate is not None
    assert gate.channel_scope["agent_id"] == "ops"


def test_merge_continued_result_keeps_tool_history():
    first = {"tools": [], "api_calls": 1, "final_response": "blocked"}
    second = {"tools": ["pd_one_google_docs_document_ops"], "api_calls": 2, "final_response": "ok"}
    merged = merge_continued_pd_one_agent_result(first, second)
    assert merged["tools"] == ["pd_one_google_docs_document_ops"]
    assert merged["api_calls"] == 3
    assert merged["pd_one_false_room_refusal_continued"] is True


@pytest.mark.parametrize(
    "nudge",
    [PD_ONE_FALSE_ROOM_REFUSAL_NUDGE],
)
def test_false_refusal_nudge_mentions_typed_writer(nudge: str):
    assert "typed" in nudge.lower()
    assert "restart" in nudge.lower()