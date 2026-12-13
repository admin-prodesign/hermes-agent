"""Mattermost final-reply gate: continue invented room refusals when the sender may do the work."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from gateway.pd_one_channel_scopes import resolve_pd_one_channel_scope
from gateway.response_filters import (
    is_pd_one_real_sender_policy_deny,
    looks_like_pd_one_invented_room_refusal,
)
_MAX_FALSE_REFUSAL_CONTINUATIONS = 1

_PD_ONE_DRIVE_WRITER_MARKERS = (
    "without andy/admin approval",
    "writer/owner grants",
    "drive-group-authorized",
    "in-place edits without",
)

_TYPED_PD_ONE_TOOL_MARKERS = ("pd_one_", "pdone_", "mcp-pdone", "mcp_pdone")

PD_ONE_FALSE_ROOM_REFUSAL_NUDGE = (
    "[System: The exact sender is allowed for this work and this channel has no written block. "
    "Do not refuse because a tool is missing from the old room list or because a restart is needed. "
    "Call the typed PD One writer tool that performs this request now, then reply with the tool result.]"
)


@dataclass(frozen=True)
class PdOneDeliveryGateInput:
    platform: str
    sender_user_id: str
    channel_id: str
    user_message: str
    response_text: str
    agent_result: dict[str, Any]
    channel_scope: dict[str, Any] | None
    sender_policy: dict[str, Any] | None
    continuation_count: int = 0


def _platform_value(platform: Any) -> str:
    return str(getattr(platform, "value", platform) or "").strip().lower()


def _is_typed_pd_one_tool_name(name: Any) -> bool:
    text = str(name or "").strip().lower()
    return bool(text) and any(marker in text for marker in _TYPED_PD_ONE_TOOL_MARKERS)


def _drive_writer_grant(data_access: Any) -> bool:
    if not isinstance(data_access, dict):
        return False
    text = str(data_access.get("googleDocsGroupDerivedAccess") or "").lower()
    return any(marker in text for marker in _PD_ONE_DRIVE_WRITER_MARKERS)


def turn_included_pd_one_typed_tool_call(agent_result: dict[str, Any] | None) -> bool:
    """True when this turn already invoked a PD One typed writer tool (including a failing call)."""
    if not isinstance(agent_result, dict):
        return False
    for entry in agent_result.get("tools") or []:
        if _is_typed_pd_one_tool_name(entry):
            return True
    for message in agent_result.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            tool_name = call.get("name") if isinstance(call, dict) else None
            if _is_typed_pd_one_tool_name(tool_name):
                return True
            if isinstance(fn, dict) and _is_typed_pd_one_tool_name(fn.get("name")):
                return True
    return False


def _sender_policy_allows_work(policy: dict[str, Any] | None) -> bool:
    if not isinstance(policy, dict):
        return False
    if policy.get("found") is False or policy.get("active") is False:
        return False
    decision = str(policy.get("decision") or "").strip().lower()
    if decision.startswith("deny"):
        return False
    roles = {str(role).strip().lower() for role in (policy.get("roles") or [])}
    scopes = {str(scope).strip().lower() for scope in (policy.get("safeScopes") or [])}
    if "admin" in roles or "admin" in scopes:
        return True
    if _drive_writer_grant(policy.get("dataAccess")):
        return True
    tools = policy.get("tools")
    if isinstance(tools, dict):
        writes = str(tools.get("writes", "")).strip().lower()
        if writes in {"allow", "true", "yes", "1"}:
            return True
        allowed = tools.get("allowed") or tools.get("allowlist") or tools.get("registryAllow")
        if isinstance(allowed, list) and allowed:
            return True
        if isinstance(allowed, dict) and allowed:
            return True
    if decision.startswith("allow"):
        return True
    return False


_WRITTEN_BLOCK_LINE = re.compile(
    r"(?i)\b(?:do not|never|must not|blocked|forbidden|refuse)\b.{0,80}\b(?:write|edit|change|update|document|sheet|manual)\b"
)


def channel_has_written_block_for_work(channel_scope: dict[str, Any] | None, user_message: str) -> bool:
    """True only when channel-specific instructions explicitly name a block on this kind of work."""
    if not isinstance(channel_scope, dict):
        return False
    prompt = str(channel_scope.get("prompt") or "").strip()
    if not prompt:
        return False
    lowered_message = str(user_message or "").lower()
    for line in prompt.splitlines():
        stripped = line.strip()
        if not stripped or not _WRITTEN_BLOCK_LINE.search(stripped):
            continue
        if any(token in stripped.lower() for token in ("this chat", "this channel", "this room")):
            return True
        if lowered_message and any(word in stripped.lower() for word in lowered_message.split()[:6] if len(word) > 3):
            return True
    return False


def build_pd_one_delivery_gate_input(
    runner: Any,
    turn_ctx: Any,
    agent_result: dict[str, Any],
    *,
    sender_policy: dict[str, Any] | None = None,
    continuation_count: int = 0,
) -> PdOneDeliveryGateInput | None:
    source = getattr(turn_ctx, "source", None)
    if source is None:
        return None
    platform = _platform_value(getattr(source, "platform", ""))
    if platform != "mattermost":
        return None
    user_config = getattr(turn_ctx, "user_config", None) or getattr(runner, "user_config", None) or {}
    channel_id = str(getattr(source, "chat_id", "") or "")
    sender_user_id = str(getattr(source, "user_id", "") or "")
    scope = resolve_pd_one_channel_scope(user_config, "mattermost", channel_id, user_id=sender_user_id)
    if sender_policy is None:
        adapter = runner._delivery_adapter_for(source) if hasattr(runner, "_delivery_adapter_for") else None
        loader = getattr(adapter, "_load_pd_one_user_policy", None)
        sender_policy = loader(sender_user_id) if callable(loader) and sender_user_id else None
    response_text = ""
    if isinstance(agent_result, dict):
        response_text = str(agent_result.get("final_response") or "")
    return PdOneDeliveryGateInput(
        platform=platform,
        sender_user_id=sender_user_id,
        channel_id=channel_id,
        user_message=str(getattr(turn_ctx, "message", "") or ""),
        response_text=response_text,
        agent_result=agent_result if isinstance(agent_result, dict) else {},
        channel_scope=scope,
        sender_policy=sender_policy if isinstance(sender_policy, dict) else None,
        continuation_count=continuation_count,
    )


def should_continue_pd_one_false_room_refusal(gate: PdOneDeliveryGateInput | None) -> bool:
    if gate is None or gate.platform != "mattermost":
        return False
    if gate.continuation_count >= _MAX_FALSE_REFUSAL_CONTINUATIONS:
        return False
    text = gate.response_text.strip()
    if not text or not looks_like_pd_one_invented_room_refusal(text):
        return False
    if is_pd_one_real_sender_policy_deny(text):
        return False
    if gate.agent_result.get("failed"):
        return False
    if turn_included_pd_one_typed_tool_call(gate.agent_result):
        return False
    if not _sender_policy_allows_work(gate.sender_policy):
        return False
    if channel_has_written_block_for_work(gate.channel_scope, gate.user_message):
        return False
    return True


def merge_continued_pd_one_agent_result(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    merged = dict(second)
    first_tools = list(first.get("tools") or [])
    second_tools = list(second.get("tools") or [])
    merged["tools"] = list(dict.fromkeys([*first_tools, *second_tools]))
    merged["pd_one_false_room_refusal_continued"] = True
    merged["api_calls"] = int(first.get("api_calls") or 0) + int(second.get("api_calls") or 0)
    return merged