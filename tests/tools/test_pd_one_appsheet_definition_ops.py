"""Behaviour contracts for AppSheet definition inspect/apply safe-ops tools."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.pd_one_ops import pd_one_appsheet_definition_ops as ops
import tools.pd_one_safe_ops as safe_ops

ANDY_USER_ID = "5nak6m7nmf8kudbrwbtccazbgc"
EMPLOYEE_USER_ID = "abcdefghijklmnopqrstuvwx"
ORIGIN_POST_ID = "zyxwvutsrqponmlkjihgfedcba"


class _FakeClient:
    def __init__(self, *, app_id: str, app_name: str, apps: dict[str, dict]) -> None:
        self.app_id = app_id
        self.app_name = app_name
        self._apps = apps
        self.saved: list[dict] = []

    def load_app(self, version: str = "") -> tuple[dict, dict]:
        key = version or "latest"
        app = self._apps[key]
        return {"Success": True}, app

    def save_app(self, app: dict) -> dict:
        self.saved.append(app)
        self._apps["latest"] = app
        return {"status_code": 200, "success": True, "error": None, "text_len": 1, "wrapper": {}}

    def promote_stable(self, version: str) -> dict:
        return {"ok": True, "status_code": 200, "response": {"version": version}}


def _sample_app(version: str = "v1") -> dict:
    return {
        "Version": version,
        "StableVersion": version,
        "IsValid": True,
        "IsRunnable": True,
        "IsDeployable": True,
        "AppData": {"DataSchemas": [{"Name": "Case"}], "TableSlices": []},
        "Presentation": {"Controls": [{"Name": "Case_Form"}]},
    }


def test_editor_cookie_paths_prefers_desktop_when_readable(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    desktop = tmp_path / "browser-profiles" / "pdone-desktop"
    desktop.mkdir(parents=True)
    desktop_cookie = desktop / "Default" / "Cookies"
    desktop_key = desktop / "Local State"
    desktop_cookie.parent.mkdir(parents=True)
    desktop_cookie.write_bytes(b"sqlite")
    desktop_key.write_bytes(b"{}")
    desktop_cookie.chmod(0o644)
    desktop_key.chmod(0o644)

    cookie, key = ops.editor_cookie_paths()
    assert cookie == desktop_cookie
    assert key == desktop_key


def test_editor_cookie_paths_falls_back_to_legacy_when_desktop_unreadable(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    profile = tmp_path / "profiles" / "pdone"
    legacy_cookie = (
        profile / "legacy-openclaw/browser/openclaw/user-data/Default/Cookies"
    )
    legacy_key = profile / "legacy-openclaw/browser/openclaw/user-data/Local State"
    legacy_cookie.parent.mkdir(parents=True)
    legacy_cookie.write_bytes(b"legacy")
    legacy_key.write_bytes(b"{}")

    cookie, key = ops.editor_cookie_paths()
    assert cookie == legacy_cookie.resolve()
    assert key == legacy_key.resolve()


def test_editor_cookie_paths_raises_when_desktop_exists_but_unreadable(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    desktop = tmp_path / "browser-profiles" / "pdone-desktop"
    desktop_cookie = desktop / "Default" / "Cookies"
    desktop_key = desktop / "Local State"
    desktop_cookie.parent.mkdir(parents=True)
    desktop_cookie.write_bytes(b"sqlite")
    desktop_key.write_bytes(b"{}")
    desktop_cookie.chmod(0o000)
    desktop_key.chmod(0o000)
    profile = tmp_path / "profiles" / "pdone"
    legacy_cookie = (
        profile / "legacy-openclaw/browser/openclaw/user-data/Default/Cookies"
    )
    legacy_key = profile / "legacy-openclaw/browser/openclaw/user-data/Local State"
    legacy_cookie.parent.mkdir(parents=True)
    legacy_cookie.write_bytes(b"legacy")
    legacy_key.write_bytes(b"{}")
    monkeypatch.setattr(ops, "_repair_pdone_desktop_browser_profile_ownership", lambda *a, **k: False)

    try:
        cookie, key = ops.editor_cookie_paths()
    except RuntimeError as exc:
        assert "unreadable" in str(exc)
        assert str(desktop_key) in str(exc)
    else:
        assert cookie != legacy_cookie.resolve()
        assert key != legacy_key.resolve()
        pytest.fail(f"expected unreadable permission error, got {cookie!s} {key!s}")
    # Cleanup so tmp_path teardown can remove mode-000 files.
    desktop_cookie.chmod(0o700)
    desktop_key.chmod(0o700)


def test_editor_cookie_paths_returns_desktop_after_repair(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    desktop = tmp_path / "browser-profiles" / "pdone-desktop"
    desktop_cookie = desktop / "Default" / "Cookies"
    desktop_key = desktop / "Local State"
    desktop_cookie.parent.mkdir(parents=True)
    desktop_cookie.write_bytes(b"sqlite")
    desktop_key.write_bytes(b"{}")
    desktop_cookie.chmod(0o000)
    desktop_key.chmod(0o000)

    def _repair(user_data_dir, *, key_file, expected_desktop_key):
        desktop_cookie.chmod(0o644)
        desktop_key.chmod(0o644)
        return True

    monkeypatch.setattr(ops, "_repair_pdone_desktop_browser_profile_ownership", _repair)

    cookie, key = ops.editor_cookie_paths()
    assert cookie == desktop_cookie
    assert key == desktop_key


def test_load_app_401_is_clear_unauthorized():
    import requests

    class _Resp:
        status_code = 401
        text = "unauthorized"

        def json(self):
            return {}

    client = ops.EditorClient(requests.Session(), app_id=ops.DEFAULT_APP_ID, app_name=ops.DEFAULT_APP_NAME)
    client._session.get = lambda *a, **k: _Resp()  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="unauthorized"):
        client.load_app("")


def test_mcp_handlers_register_definition_tools():
    handlers = safe_ops.mcp_read_handlers()
    assert "pd_one_appsheet_definition_inspect" in handlers
    assert "pd_one_appsheet_definition_apply_approved" in handlers
    assert callable(handlers["pd_one_appsheet_definition_inspect"])
    assert callable(handlers["pd_one_appsheet_definition_apply_approved"])


def test_inspect_returns_read_only_payload():
    app = _sample_app("42")
    client = _FakeClient(app_id=ops.DEFAULT_APP_ID, app_name=ops.DEFAULT_APP_NAME, apps={"latest": app, "42": app})

    payload = ops.inspect_definition(client_factory=lambda: client)
    assert payload["status"] == "ok"
    assert payload["capability"] == "pd_one_appsheet_definition_inspect"
    assert payload["safety"]["read_only"] is True
    assert payload["latest"]["Version"] == "42"
    assert client.saved == []


def test_apply_dry_run_does_not_save(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    home = tmp_path / "profiles" / "pdone"
    home.mkdir(parents=True)
    cache = home / "cache" / "scratch"
    cache.mkdir(parents=True)
    proposed_path = cache / "proposed.json"
    proposed = _sample_app("next")
    proposed_path.write_text(json.dumps(proposed), encoding="utf-8")
    envelope_path = cache / "envelope.json"
    envelope_path.write_text(
        json.dumps(
            {
                "patch_id": "demo-patch",
                "app_id": ops.DEFAULT_APP_ID,
                "app_name": ops.DEFAULT_APP_NAME,
                "proposed_app_path": str(proposed_path),
                "proposed_app_sha256": ops.app_json_sha256(proposed),
                "change_summary": ["add demo view"],
            }
        ),
        encoding="utf-8",
    )
    before = _sample_app("before")
    client = _FakeClient(
        app_id=ops.DEFAULT_APP_ID,
        app_name=ops.DEFAULT_APP_NAME,
        apps={"latest": before},
    )
    payload = ops.apply_definition(
        patch_envelope_path=str(envelope_path),
        dry_run=True,
        client_factory=lambda: client,
    )
    assert payload["mode"] == "dry-run"
    assert payload["plan"]["would_change"] is True
    assert client.saved == []


def test_apply_live_requires_confirm_and_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    home = tmp_path / "profiles" / "pdone"
    cache = home / "cache" / "scratch"
    cache.mkdir(parents=True)
    proposed_path = cache / "proposed.json"
    proposed = _sample_app("next")
    proposed_path.write_text(json.dumps(proposed), encoding="utf-8")
    envelope_path = cache / "envelope.json"
    envelope_path.write_text(
        json.dumps(
            {
                "patch_id": "demo-patch",
                "app_id": ops.DEFAULT_APP_ID,
                "proposed_app_path": str(proposed_path),
            }
        ),
        encoding="utf-8",
    )
    client = _FakeClient(
        app_id=ops.DEFAULT_APP_ID,
        app_name=ops.DEFAULT_APP_NAME,
        apps={"latest": _sample_app("before")},
    )
    with pytest.raises(SystemExit):
        ops.apply_definition(
            patch_envelope_path=str(envelope_path),
            dry_run=False,
            ticket_id="PDAPP-20261029-ABCDEF01",
            confirm_live_write="wrong",
            client_factory=lambda: client,
        )


def test_apply_live_saves_and_readbacks_with_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    profile = tmp_path / "profiles" / "pdone"
    cache = profile / "cache" / "scratch"
    cache.mkdir(parents=True)
    monkeypatch.setattr(
        ops,
        "authorize_ticket",
        lambda ticket_id, *, patch_id, app_id: {
            "ticket_id": ticket_id,
            "status": "approved",
            "patch_id": patch_id,
            "app_id": app_id,
        },
    )
    proposed = _sample_app("next")
    proposed_path = cache / "proposed.json"
    proposed_path.write_text(json.dumps(proposed), encoding="utf-8")
    envelope_path = cache / "envelope.json"
    envelope_path.write_text(
        json.dumps(
            {
                "patch_id": "demo-patch",
                "app_id": ops.DEFAULT_APP_ID,
                "app_name": ops.DEFAULT_APP_NAME,
                "proposed_app_path": str(proposed_path),
                "proposed_app_sha256": ops.app_json_sha256(proposed),
            }
        ),
        encoding="utf-8",
    )
    before = _sample_app("before")
    client = _FakeClient(
        app_id=ops.DEFAULT_APP_ID,
        app_name=ops.DEFAULT_APP_NAME,
        apps={"latest": before},
    )
    payload = ops.apply_definition(
        patch_envelope_path=str(envelope_path),
        dry_run=False,
        ticket_id="PDAPP-20261029-ABCDEF01",
        confirm_live_write=ops.LIVE_CONFIRMATION,
        client_factory=lambda: client,
    )
    assert payload["status"] == "ok"
    assert payload["writes"] is True
    assert payload["execution"]["verified"] is True
    assert len(client.saved) == 1
    assert Path(payload["snapshot_before_path"]).is_file()


def _envelope_paths(tmp_path, monkeypatch, *, change_summary: list[str] | None = None):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    profile = tmp_path / "profiles" / "pdone"
    cache = profile / "cache" / "scratch"
    cache.mkdir(parents=True)
    proposed = _sample_app("next")
    proposed_path = cache / "proposed.json"
    proposed_path.write_text(json.dumps(proposed), encoding="utf-8")
    envelope_path = cache / "envelope.json"
    envelope_path.write_text(
        json.dumps(
            {
                "patch_id": "demo-patch",
                "app_id": ops.DEFAULT_APP_ID,
                "app_name": ops.DEFAULT_APP_NAME,
                "proposed_app_path": str(proposed_path),
                "proposed_app_sha256": ops.app_json_sha256(proposed),
                "change_summary": change_summary or ["add demo view"],
            }
        ),
        encoding="utf-8",
    )
    return envelope_path, proposed


def test_apply_live_authorized_by_andy_origin_post_without_pdapp(tmp_path, monkeypatch):
    envelope_path, _proposed = _envelope_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(ops, "andy_origin_user_id", lambda: ANDY_USER_ID)

    def _fetch(post_id: str) -> dict:
        assert post_id == ORIGIN_POST_ID
        return {
            "id": post_id,
            "user_id": ANDY_USER_ID,
            "delete_at": 0,
            "message": "Please apply add demo view to the AppSheet editor definition.",
        }

    before = _sample_app("before")
    client = _FakeClient(
        app_id=ops.DEFAULT_APP_ID,
        app_name=ops.DEFAULT_APP_NAME,
        apps={"latest": before},
    )
    payload = ops.apply_definition(
        patch_envelope_path=str(envelope_path),
        dry_run=False,
        requester_user_id=ANDY_USER_ID,
        origin_post_id=ORIGIN_POST_ID,
        confirm_live_write=ops.LIVE_CONFIRMATION,
        client_factory=lambda: client,
        post_fetcher=_fetch,
    )
    assert payload["status"] == "ok"
    assert payload["writes"] is True
    assert payload["authorization"]["authorization"] == "andy_origin_post"
    assert payload.get("ticket_id") is None
    assert payload["origin_post_id"] == ORIGIN_POST_ID


def test_apply_live_rejects_employee_origin_post(tmp_path, monkeypatch):
    envelope_path, _proposed = _envelope_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(ops, "andy_origin_user_id", lambda: ANDY_USER_ID)
    client = _FakeClient(
        app_id=ops.DEFAULT_APP_ID,
        app_name=ops.DEFAULT_APP_NAME,
        apps={"latest": _sample_app("before")},
    )
    with pytest.raises(SystemExit):
        ops.apply_definition(
            patch_envelope_path=str(envelope_path),
            dry_run=False,
            requester_user_id=EMPLOYEE_USER_ID,
            origin_post_id=ORIGIN_POST_ID,
            confirm_live_write=ops.LIVE_CONFIRMATION,
            client_factory=lambda: client,
            post_fetcher=lambda post_id: {
                "id": post_id,
                "user_id": EMPLOYEE_USER_ID,
                "delete_at": 0,
                "message": "add demo view please",
            },
        )
