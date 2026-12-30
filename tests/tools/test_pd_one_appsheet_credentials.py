"""AppSheet probe credentials come from env, then Bitwarden project nemo."""
from __future__ import annotations

from pathlib import Path

import pytest

import tools.pd_one_safe_ops as ops
import tools.pd_one_safe_ops_mcp as mcp
from tools.pd_one_ops import appsheet_credentials as creds

_REPO = Path(__file__).resolve().parents[2]
_CREDENTIAL_MODULES = (
    _REPO / "tools/pd_one_ops/appsheet_credentials.py",
    _REPO / "tools/pd_one_ops/pd_one_safe_ops_part0.py",
    _REPO / "tools/pd_one_ops/pd_one_safe_ops_mcp_part0.py",
    _REPO / "tools/pd_one_ops/pd_one_safe_ops_mcp_part1.py",
    _REPO / "tools/pd_one_safe_ops.py",
)
_FORBIDDEN_CREDENTIAL_PATHS = (
    "deployed-app.env",
    "prototype-app.env",
    "AppSheet/keydrop",
)
_DEPLOYED_ID = "deployed-app-id-placeholder"
_DEPLOYED_KEY = "deployed-access-key-placeholder"
_BWS_ID = "bws-deployed-app-id-placeholder"
_BWS_KEY = "bws-deployed-access-key-placeholder"


@pytest.fixture(autouse=True)
def _clear_appsheet_env(monkeypatch):
    for name in (
        "PDONE_APPSHEET_DEPLOYED_APP_ID",
        "PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY",
        "PDONE_APPSHEET_DEPLOYED_RUN_AS_USER_EMAIL",
        "PDONE_APPSHEET_PROTOTYPE_APP_ID",
        "PDONE_APPSHEET_PROTOTYPE_APP_ACCESS_KEY",
        "PDONE_APPSHEET_PROTOTYPE_RUN_AS_USER_EMAIL",
        "BWS_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(creds, "load_bws_secrets", dict)


def test_deployed_creds_from_env(monkeypatch):
    monkeypatch.setenv("PDONE_APPSHEET_DEPLOYED_APP_ID", _DEPLOYED_ID)
    monkeypatch.setenv("PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY", _DEPLOYED_KEY)
    monkeypatch.setenv("PDONE_APPSHEET_DEPLOYED_RUN_AS_USER_EMAIL", "hr@example.com")
    resolved = creds.resolve_appsheet_credentials("deployed")
    assert resolved == {
        "APP_ID": _DEPLOYED_ID,
        "APP_ACCESS_KEY": _DEPLOYED_KEY,
        "RUN_AS_USER_EMAIL": "hr@example.com",
    }


def test_env_wins_over_bws(monkeypatch):
    monkeypatch.setenv("PDONE_APPSHEET_DEPLOYED_APP_ID", _DEPLOYED_ID)
    monkeypatch.setenv("PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY", _DEPLOYED_KEY)
    monkeypatch.setattr(
        creds,
        "load_bws_secrets",
        lambda: {
            "PDONE_APPSHEET_DEPLOYED_APP_ID": _BWS_ID,
            "PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY": _BWS_KEY,
        },
    )
    resolved = creds.resolve_appsheet_credentials("deployed")
    assert resolved["APP_ID"] == _DEPLOYED_ID
    assert resolved["APP_ACCESS_KEY"] == _DEPLOYED_KEY


def test_deployed_creds_from_mocked_bws(monkeypatch):
    monkeypatch.setattr(
        creds,
        "load_bws_secrets",
        lambda: {
            "PDONE_APPSHEET_DEPLOYED_APP_ID": _BWS_ID,
            "PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY": _BWS_KEY,
        },
    )
    resolved = creds.resolve_appsheet_credentials("deployed")
    assert resolved["APP_ID"] == _BWS_ID
    assert resolved["APP_ACCESS_KEY"] == _BWS_KEY


def test_missing_credential_error_names_the_key_without_secret_values(monkeypatch):
    monkeypatch.setattr(
        creds,
        "load_bws_secrets",
        lambda: {"PDONE_APPSHEET_DEPLOYED_APP_ACCESS_KEY": _BWS_KEY},
    )
    with pytest.raises(creds.AppsheetCredentialError) as caught:
        creds.resolve_appsheet_credentials("deployed")
    message = str(caught.value)
    assert "PDONE_APPSHEET_DEPLOYED_APP_ID" in message
    assert _BWS_KEY not in message
    assert _DEPLOYED_KEY not in message


def test_credential_modules_have_no_legacy_appsheet_keydrop_paths():
    creds_text = (_REPO / "tools/pd_one_ops/appsheet_credentials.py").read_text(
        encoding="utf-8"
    )
    assert "legacy-openclaw" not in creds_text
    for path in _CREDENTIAL_MODULES:
        text = path.read_text(encoding="utf-8")
        for banned in _FORBIDDEN_CREDENTIAL_PATHS:
            assert banned not in text, f"{path} still contains {banned}"


def test_query_without_selector_is_a_parameter_error():
    payload = ops.merged_appsheet_table_probe(
        table="HR_Employees",
        query="Placeholder Person",
        selector="",
    )
    assert payload["ok"] is False
    assert "selector is required" in payload["error"]
    assert "query is not a supported argument" in payload["error"]
    assert payload.get("rows") in (None, [])


def test_mcp_query_without_selector_does_not_return_empty_rows():
    payload = mcp.call_mcp_tool(
        "pd_one_appsheet_table_probe",
        {"table": "HR_Employees", "query": "Placeholder Person"},
    )
    encoded = str(payload)
    assert "selector is required" in encoded
    assert "query is not a supported argument" in encoded
    if isinstance(payload, dict):
        assert payload.get("ok") is False
        assert not payload.get("rows")


def test_table_only_probe_still_filters_held_rows(monkeypatch):
    monkeypatch.setattr(
        ops,
        "fetch_appsheet_rows",
        lambda table, query="": [{"姓名": "Placeholder Person", "Grade": "keep-out"}],
    )
    payload = ops.merged_appsheet_table_probe(table="Equipment")
    assert payload["rows"] == [{"姓名": "Placeholder Person", "Grade": "keep-out"}]


def test_query_with_held_rows_still_filters():
    payload = ops.merged_appsheet_table_probe(
        table="Equipment",
        query="press",
        rows=[{"name": "press"}],
    )
    assert payload["rows"] == [{"name": "press"}]
