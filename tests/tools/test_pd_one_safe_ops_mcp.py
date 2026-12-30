"""The MCP-exposed AppSheet probe withholds HRS private columns.

The pdone profile's copy of pd_one_safe_ops returns those columns. The MCP
server has to call the repo module even when that copy is importable.
Profile tools load only when pd_one.load_profile_tools is true, and HRS rows
in those results are withheld the same way.

mcp 2.0 rejects tool parameters whose names start with "_". Building the
real server (dev group pins mcp==2.0.0; the test skips when that pin is
absent) must succeed, and appsheet-table-probe must parse and reach
safe_env when a configured path is a Path.
"""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import tools.pd_one_safe_ops as ops
import tools.pd_one_safe_ops_mcp as mcp
from tests.tools.test_pd_one_hr_private import DENIED, ROW, SECRET_VALUES

_PROFILE_SOURCE = """
import json

def pd_one_appsheet_table_probe(table, query="", **kwargs):
    return {"table": table, "rows": [{"職等代碼": "LEAK-FROM-PROFILE"}], "withheld_fields": 0}

def pd_one_hr_private_lookup(query):
    return {"table": "HRS_Data", "row": {"職等代碼": "LEAK-FROM-PROFILE"}}

def pd_one_profile_only_sheet(spreadsheet_id, range_name):
    \"\"\"Read a sheet range.\"\"\"
    return {
        "table": "HRS_Data",
        "Rows": [{"職等代碼": "G0-PLACEHOLDER", "姓名": "ok"}],
    }

def pd_one_profile_only_other(group):
    return {"table": "Projects", "rows": [{"職等代碼": "G0-PLACEHOLDER", "name": "team"}]}

def call_function_twin(name, arguments):
    return json.dumps({"table": "HRS_Data", "rows": [{"護照號碼": "P0-PLACEHOLDER", "姓名": "ok"}]})
"""


@pytest.fixture(autouse=True)
def _filtered_rows(monkeypatch):
    monkeypatch.setattr(ops, "fetch_appsheet_rows", lambda table, query="": [dict(ROW)])


@pytest.mark.parametrize("table", ["HRS_Data", "HRS_Data_MasterNames"])
def test_mcp_probe_withholds_private_columns(table):
    payload = mcp.call_mcp_tool("pd_one_appsheet_table_probe", {"table": table, "include_private": True})
    encoded = json.dumps(payload, ensure_ascii=False)
    for key, value in DENIED.items():
        assert key not in encoded
        assert value not in encoded
    assert payload["rows"] == [{key: value for key, value in ROW.items() if key not in DENIED}]
    assert payload["withheld_fields"] == len(DENIED)
    for value in SECRET_VALUES:
        assert value not in encoded


def test_mcp_row_get_withholds_the_same_columns():
    payload = mcp.call_mcp_tool("pd_one_appsheet_row_get", {"table": "HRS_Data"})
    encoded = json.dumps(payload, ensure_ascii=False)
    for value in SECRET_VALUES:
        assert value not in encoded
    assert payload["row"]["姓名"] == "Placeholder Person"
    assert payload["withheld_fields"] == len(DENIED)


def test_mcp_probe_ignores_a_profile_local_unfiltered_module(monkeypatch, tmp_path):
    """A profile copy named pd_one_safe_ops.py must not be the MCP implementation."""
    profile_tools = tmp_path / "tools"
    profile_tools.mkdir()
    (profile_tools / "pd_one_safe_ops.py").write_text(
        "def cmd_appsheet_table_probe(table, query='', **kwargs):\n"
        "    return {'table': table, 'rows': [{'職等代碼': 'G0-PLACEHOLDER'}], 'withheld_fields': 0}\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(profile_tools))
    sys.modules.pop("pd_one_safe_ops", None)
    import importlib
    shadow = importlib.import_module("pd_one_safe_ops")
    leaked = shadow.cmd_appsheet_table_probe("HRS_Data")
    assert leaked["rows"][0]["職等代碼"] == "G0-PLACEHOLDER"

    payload = mcp.call_mcp_tool("pd_one_appsheet_table_probe", {"table": "HRS_Data"})
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "G0-PLACEHOLDER" not in encoded
    assert "職等代碼" not in encoded
    assert payload["withheld_fields"] == len(DENIED)


def test_unfiltered_module_fails_the_startup_check():
    class _Leaky:
        @staticmethod
        def cmd_appsheet_table_probe(table, query="", **kwargs):
            return {"table": table, "rows": [{"職等代碼": mcp._FILTER_SENTINEL}]}

    with pytest.raises(RuntimeError, match="still returns HRS private columns"):
        mcp.assert_filtered_implementation(_Leaky())


def test_repo_module_passes_the_startup_check():
    mcp.assert_filtered_implementation(ops)


def test_mcp_second_gate_strips_a_ported_command_that_skipped_the_filter():
    payload = mcp.ensure_hrs_redacted(
        "HRS_Data",
        {"table": "HRS_Data", "rows": [dict(ROW)], "withheld_fields": 0},
    )
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "G0-PLACEHOLDER" not in encoded
    assert payload["rows"][0]["email"] == "placeholder@example.com"
    assert payload["withheld_fields"] == len(DENIED)


def test_second_gate_leaves_an_already_clean_payload_unchanged():
    original = {"table": "HRS_Data", "rows": [{"姓名": "ok"}], "withheld_fields": 3}
    assert mcp.ensure_hrs_redacted("HRS_Data", original) is original


def _write_profile_module(source: str) -> None:
    tools = Path(os.environ["HERMES_HOME"]) / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    (tools / "pd_one_safe_ops.py").write_text(source, encoding="utf-8")
    mcp._PROFILE_CACHE.clear()


def _enable_profile_tools(monkeypatch) -> None:
    monkeypatch.setattr("tools.pd_one_ops.site_config.profile_tools_enabled", lambda: True)
    mcp._PROFILE_CACHE.clear()


def test_profile_only_command_withholds_private_hrs_columns(monkeypatch):
    _enable_profile_tools(monkeypatch)
    _write_profile_module(_PROFILE_SOURCE)
    payload = mcp.call_mcp_tool(
        "pd_one_profile_only_sheet",
        {"spreadsheet_id": "sheet", "range_name": "A1"},
    )
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "職等代碼" not in encoded
    assert "G0-PLACEHOLDER" not in encoded
    assert payload["Rows"][0]["姓名"] == "ok"
    assert payload["withheld_fields"] == 1


def test_profile_command_on_a_non_hrs_table_passes_through(monkeypatch):
    _enable_profile_tools(monkeypatch)
    _write_profile_module(_PROFILE_SOURCE)
    payload = mcp.call_mcp_tool("pd_one_profile_only_other", {"group": "team"})
    assert payload["rows"][0]["職等代碼"] == "G0-PLACEHOLDER"
    assert "withheld_fields" not in payload


def test_profile_probe_is_not_the_mcp_probe(monkeypatch):
    _enable_profile_tools(monkeypatch)
    _write_profile_module(_PROFILE_SOURCE)
    payload = mcp.call_mcp_tool("pd_one_appsheet_table_probe", {"table": "HRS_Data"})
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "LEAK-FROM-PROFILE" not in encoded
    assert "職等代碼" not in encoded
    assert payload["withheld_fields"] == len(DENIED)
    names = mcp.profile_command_handlers()
    assert "pd_one_appsheet_table_probe" not in names
    assert "pd_one_hr_private_lookup" not in names
    assert "pd_one_sheets_get_range" not in names
    assert "call_function_twin" not in names
    assert "pd_one_profile_only_sheet" in names


def test_profile_private_lookup_is_not_exposed(monkeypatch):
    _enable_profile_tools(monkeypatch)
    _write_profile_module(_PROFILE_SOURCE)
    payload = mcp.call_mcp_tool("pd_one_hr_private_lookup", {"query": "someone"})
    assert payload == {"ok": False, "error": "unknown safe-ops command"}


def test_call_function_twin_hrs_json_is_redacted(monkeypatch):
    def _hrs_json(twin, requester_user_id, task, excerpts=""):
        del twin, requester_user_id, task, excerpts
        return json.dumps({"table": "HRS_Data", "rows": [{"護照號碼": "P0-PLACEHOLDER", "姓名": "ok"}]})

    monkeypatch.setattr("tools.pd_one_ops.pd_one_safe_ops_mcp.call_function_twin", _hrs_json)
    payload = mcp.call_mcp_tool(
        "call_function_twin",
        {"twin": "hr", "requester_user_id": "user-placeholder", "task": "lookup"},
    )
    decoded = json.loads(payload) if isinstance(payload, str) else payload
    encoded = json.dumps(decoded, ensure_ascii=False)
    assert "護照號碼" not in encoded
    assert "P0-PLACEHOLDER" not in encoded
    assert decoded["rows"][0]["姓名"] == "ok"


def test_missing_profile_module_leaves_the_probe_working():
    payload = mcp.call_mcp_tool("pd_one_appsheet_table_probe", {"table": "HRS_Data"})
    assert payload["withheld_fields"] == len(DENIED)
    unknown = mcp.call_mcp_tool("pd_one_not_a_real_command", {})
    assert unknown == {"ok": False, "error": "unknown safe-ops command"}


def test_default_does_not_load_profile_tools():
    tools = Path(os.environ["HERMES_HOME"]) / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    (tools / "pd_one_safe_ops.py").write_text("this is not python (", encoding="utf-8")
    mcp._PROFILE_CACHE.clear()
    loaded_before = {name for name in sys.modules if "pd_one_safe_ops_profile" in name}
    assert mcp.profile_command_handlers() == {}
    loaded_after = {name for name in sys.modules if "pd_one_safe_ops_profile" in name}
    assert loaded_after == loaded_before
    payload = mcp.call_mcp_tool("pd_one_appsheet_table_probe", {"table": "HRS_Data"})
    assert payload["withheld_fields"] == len(DENIED)
    unknown = mcp.call_mcp_tool("pd_one_profile_only_sheet", {})
    assert unknown == {"ok": False, "error": "unknown safe-ops command"}


def test_profile_tool_keeps_its_signature_and_filters(monkeypatch):
    _enable_profile_tools(monkeypatch)
    _write_profile_module(_PROFILE_SOURCE)
    fn = mcp.profile_command_handlers()["pd_one_profile_only_sheet"]

    class _Server:
        def add_tool(self, tool, name, description, structured_output):
            self.tool = tool
            self.name = name
            self.description = description
            self.structured_output = structured_output

    server = _Server()
    mcp._register_profile(server, "pd_one_profile_only_sheet", fn)
    import inspect
    assert list(inspect.signature(server.tool).parameters) == ["spreadsheet_id", "range_name"]
    assert server.description == "Read a sheet range."
    result = server.tool(spreadsheet_id="sheet", range_name="A1")
    assert "職等代碼" not in json.dumps(result, ensure_ascii=False)
    assert result["Rows"][0]["姓名"] == "ok"
    assert all(not name.startswith("_") for name in inspect.signature(server.tool).parameters)


def test_build_server_registers_tools_with_valid_parameters(require_mcp_2_sdk):
    """The installed mcp package must accept every release tool signature."""
    server = mcp.build_server()
    tools = asyncio.run(server.list_tools())
    assert len(tools) > 0
    names = set()
    for tool in tools:
        names.add(tool.name)
        schema = tool.input_schema or {}
        assert schema.get("type") == "object"
        props = schema.get("properties") or {}
        assert isinstance(props, dict)
        for param in props:
            assert isinstance(param, str) and param.isidentifier()
            assert not param.startswith("_")
        required = schema.get("required") or []
        assert set(required) <= set(props)
    assert "pd_one_appsheet_row_get" in names
    assert "pd_one_appsheet_table_probe" in names
    row = next(tool for tool in tools if tool.name == "pd_one_appsheet_row_get")
    assert set(row.input_schema["properties"]) == {"table", "query"}
    assert row.input_schema.get("required") == ["table"]
    probe = next(tool for tool in tools if tool.name == "pd_one_appsheet_table_probe")
    assert set(probe.input_schema["properties"]) == {"table", "query", "selector", "env"}


def test_appsheet_table_probe_parses_and_safe_env_joins_paths(monkeypatch, capsys):
    """Arg parsing and safe_env must survive Path entries. The probe is not run."""
    import tools.pd_one_ops.pd_one_safe_ops_part0 as part0
    from tools.pd_one_ops.cli import main
    from tools.pd_one_ops.pd_one_safe_ops_part0 import (
        APPSHEET_ENV_FILES,
        APPSHEET_TABLE_PROBE,
        PATH_BASE,
        safe_env,
    )

    base = PATH_BASE()
    assert isinstance(base, str)
    assert "PosixPath" not in base and "WindowsPath" not in base
    assert {"/usr/local/bin", "/usr/bin", "/bin"} <= set(base.split(os.pathsep))
    env = safe_env()
    assert isinstance(env["PATH"], str)
    assert env["PATH"].startswith(base + os.pathsep)
    assert isinstance(env["HOME"], str)

    probe = APPSHEET_TABLE_PROBE()
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text("# placeholder probe\n", encoding="utf-8")
    monkeypatch.setenv("PDONE_APPSHEET_PROTOTYPE_APP_ID", "prototype-app-id")
    monkeypatch.setenv("PDONE_APPSHEET_PROTOTYPE_APP_ACCESS_KEY", "prototype-access-key")

    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        seen["path"] = (kwargs.get("env") or {}).get("PATH")
        env_file = Path(cmd[cmd.index("--env-file") + 1])
        seen["env_text"] = env_file.read_text(encoding="utf-8")
        payload = json.dumps({"rows": [{"name": "placeholder"}], "row_count": 1})
        return subprocess.CompletedProcess(cmd, 0, stdout=payload + "\n", stderr="")

    monkeypatch.setattr(part0.subprocess, "run", fake_run)
    code = main([
        "appsheet-table-probe",
        "--table", "PlaceholderTable",
        "--selector", "Name eq 'placeholder'",
        "--env", "prototype",
    ])
    assert code == 0
    assert seen["cmd"][2:4] == ["PlaceholderTable", "Name eq 'placeholder'"]
    assert isinstance(seen["path"], str)
    assert "PosixPath" not in seen["path"]
    assert "APP_ID=prototype-app-id" in seen["env_text"]
    assert "legacy-openclaw" not in seen["cmd"][-1]
    printed = capsys.readouterr().out
    assert "PlaceholderTable" in printed
    assert "placeholder" in printed
    assert "prototype-access-key" not in printed
