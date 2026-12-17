"""Regression: a ``tool_call`` naming a directly-listed tool is dispatched as the local call.

The bridge exists to reach tools a session does NOT list directly; a name it does list carries
unambiguous intent, so the dispatcher runs it rather than spending an iteration on a refusal the
model then has to correct. Pins both halves: a direct name routes through to the real tool, and a
name outside the session's grant keeps its refusal.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from tools.calls import _dispatch_bridge_tool, handle_function_call


def _bridge_call(name: str, arguments: dict) -> dict:
    return {"calls": [{"name": name, "arguments": arguments}]}


def test_bridge_unwraps_a_directly_listed_tool_for_local_dispatch():
    result, underlying = _dispatch_bridge_tool(
        "tool_call", _bridge_call("read_file", {"path": "/tmp/direct-listing-probe.txt"}),
        ["file"], None,
    )
    assert result is None
    # needs_validation is false: a session-listed tool is not a deferred revival.
    assert underlying == ("read_file", {"path": "/tmp/direct-listing-probe.txt"}, False)


def test_handle_function_call_runs_search_files_through_tool_call(tmp_path, monkeypatch):
    from tools import deferral as ts

    dispatched = []

    def _dispatch(name, args, **kwargs):
        dispatched.append((name, args))
        return json.dumps({"matches": ["ok"]})

    monkeypatch.setattr("tools.calls.registry.dispatch", _dispatch)
    out = json.loads(handle_function_call(
        "tool_call",
        _bridge_call("search_files", {"pattern": "def main", "path": str(tmp_path)}),
        enabled_toolsets=["file"],
    ))
    assert dispatched == [("search_files", {"pattern": "def main", "path": str(tmp_path)})]
    assert "directly-listed" not in json.dumps(out)
    assert "matches" in json.dumps(out)


def test_direct_dispatch_does_not_widen_the_session_grant():
    result, underlying = _dispatch_bridge_tool(
        "tool_call", _bridge_call("terminal", {"command": "echo nope"}), ["file"], None,
    )
    assert underlying is None
    assert "terminal" in json.loads(result)["error"]


def test_out_of_session_tool_still_refused():
    result, underlying = _dispatch_bridge_tool(
        "tool_call", _bridge_call("terminal", {"command": "echo nope"}),
        ["file"], None,
    )
    assert underlying is None
    payload = json.loads(result)
    assert "error" in payload
    assert "call it directly" not in payload["error"].lower()


def test_wrapped_hermes_tool_search_on_session_list_runs_search(monkeypatch):
    from tools import deferral as ts

    seen = []

    def _search(args, **kwargs):
        seen.append(args)
        return json.dumps({"tools": []})

    monkeypatch.setattr(ts, "dispatch_tool_search", _search)
    defs = [{"type": "function", "function": {"name": "hermes_tool_search", "description": "x"}}]
    with patch("tools.schemas.get_tool_definitions", return_value=defs):
        result, underlying = _dispatch_bridge_tool(
            "tool_call", _bridge_call("hermes_tool_search", {"queries": [{"use_case": "files"}]}),
            ["file"], None,
        )
    assert underlying is None
    assert seen == [{"queries": [{"use_case": "files"}]}]
    assert json.loads(result)["tools"] == []


def test_wrapped_tool_search_runs_catalog_read_once(monkeypatch):
    from tools import deferral as ts

    seen = []

    def _search(args, **kwargs):
        seen.append(args)
        return json.dumps({"tools": [{"name": "todo_list"}]})

    monkeypatch.setattr(ts, "dispatch_tool_search", _search)
    defs = [{"type": "function", "function": {"name": "tool_search", "description": "x"}}]
    with patch("tools.schemas.get_tool_definitions", return_value=defs):
        result, underlying = _dispatch_bridge_tool(
            "tool_call", _bridge_call("tool_search", {"queries": [{"use_case": "todo"}]}),
            ["todo"], None,
        )
    assert underlying is None
    assert len(seen) == 1
    assert "itself a bridge tool" not in json.dumps(result)


def test_wrapped_tool_describe_runs_catalog_read_once(monkeypatch):
    from tools import deferral as ts

    seen = []

    def _describe(args, **kwargs):
        seen.append(args)
        return json.dumps({"tools": []})

    monkeypatch.setattr(ts, "dispatch_tool_describe", _describe)
    defs = [
        {"type": "function", "function": {"name": "tool_describe", "description": "x"}},
        {"type": "function", "function": {"name": "todo_list", "description": "y"}},
    ]
    with patch("tools.schemas.get_tool_definitions", return_value=defs):
        result, underlying = _dispatch_bridge_tool(
            "tool_call", _bridge_call("tool_describe", {"names": ["todo_list"]}),
            ["todo"], None,
        )
    assert underlying is None
    assert len(seen) == 1
    assert "itself a bridge tool" not in json.dumps(result)


def test_nested_tool_call_still_refused():
    from tools.deferral import normalize_tool_call_entries

    entries, err = normalize_tool_call_entries(_bridge_call("tool_call", {}))
    assert entries == []
    assert "itself a bridge tool" in (err or "")