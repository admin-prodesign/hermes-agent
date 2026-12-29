"""Pre-launch portal listener, allowlist, titles, and approval-route checks."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter, cors_middleware, security_headers_middleware
from gateway.platforms import api_server_portal_identity as portal
from gateway.platforms.api_server_portal_listener import portal_only_bind_refusal, portal_only_denial
from hermes_constants import get_hermes_home
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from tools.calls import handle_function_call
from tools.portal_allowlist import activate_portal_allowlist, clear_portal_allowlist
from tools.portal_company_reads import portal_sheets_get_range, set_portal_company_read_backends

API_KEY = "portal-test-key-16"
EMP_A = "emp-alice"
EMP_B = "emp-bob"
MM_A = "mmAliceUserId000000000001"
MM_B = "mmBobUserId00000000000002"


def _write_policy(cache_dir: Path, user_id: str, person_id: str) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{user_id}.json").write_text(json.dumps({
        "schema": "pd-one.mattermost-policy-resolution.v1",
        "found": True, "active": True, "decision": "allow_dm", "dmEnabled": True,
        "mattermostUserId": user_id, "roles": ["employee"],
        "tools": {"reads": "allow", "writes": "never"},
        "identity": {"appsheetPersonId": person_id, "nameEn": user_id},
    }), encoding="utf-8")


@pytest.fixture
def policy_root(tmp_path: Path) -> Path:
    root = tmp_path / "pdone-policy"
    cache = root / "policy-cache" / "mattermost" / "users"
    _write_policy(cache, MM_A, EMP_A)
    _write_policy(cache, MM_B, EMP_B)
    (root / "policies").mkdir(parents=True, exist_ok=True)
    return root


def _headers(employee_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {API_KEY}", "X-PD-Employee-Id": employee_id}


def _scoped_adapter(policy_root: Path) -> APIServerAdapter:
    return APIServerAdapter(PlatformConfig(enabled=True, extra={
        "key": API_KEY,
        "require_caller_identity": True,
        "pd_one_policy_bridge": True,
        "pd_one_hermes_policy_root": str(policy_root),
        "pd_one_policy_cache_users": str(policy_root / "policy-cache" / "mattermost" / "users"),
        "pd_one_runtime": "portal",
    }))


async def _client(adapter: APIServerAdapter):
    app = web.Application(middlewares=[portal.portal_scope_middleware, cors_middleware, security_headers_middleware])
    app["api_server_adapter"] = adapter
    for method, path, handler in adapter._http_route_table():
        app.router.add_route(method, path, handler)
        app.router.add_route(method, f"/p/{{profile}}{path}", handler)
    return TestClient(TestServer(app))


def test_portal_only_listener_refuses_non_loopback_bind():
    adapter = SimpleNamespace(
        config=SimpleNamespace(extra={"portal_only_profiles": ["pdone"]}),
        _host="0.0.0.0",
    )
    assert portal_only_bind_refusal(adapter)
    adapter._host = "127.0.0.1"
    assert portal_only_bind_refusal(adapter) is None


@pytest.mark.asyncio
async def test_portal_only_listener_hides_root_default_and_unscoped_profiles(monkeypatch):
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={
        "key": API_KEY, "portal_only_profiles": ["pdone"],
    }))
    monkeypatch.setattr(
        "gateway.platforms.api_server_portal_listener._profile_scoping_on",
        lambda profile: profile == "pdone",
    )
    async with await _client(adapter) as cli:
        assert (await cli.get("/health")).status == 200
        assert (await cli.get("/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})).status == 404
        assert (await cli.get("/p/default/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})).status == 404
        assert (await cli.get("/p/other/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})).status == 404
        denied = portal_only_denial(adapter, SimpleNamespace(path="/p/pdone/api/sessions", method="GET"))
        assert denied is None
        allowed = await cli.get("/p/pdone/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})
        assert allowed.status != 404
        monkeypatch.setattr(
            "gateway.platforms.api_server_portal_listener._profile_scoping_on",
            lambda profile: False,
        )
        assert (await cli.get("/p/pdone/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})).status == 404


@pytest.mark.asyncio
async def test_scoped_approval_and_clarify_routes_are_not_found(policy_root):
    adapter = _scoped_adapter(policy_root)
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-approve"}, headers=_headers(EMP_A))
        assert created.status == 201
        for path in (
            "/v1/runs/run-missing/approval",
            "/v1/runs/run-missing/clarify",
            "/v1/runs/run-missing/steer",
        ):
            response = await cli.post(path, json={"approved": True}, headers=_headers(EMP_A))
            assert response.status == 404


@pytest.mark.asyncio
async def test_portal_titles_do_not_collide_or_leak_session_ids(policy_root):
    adapter = _scoped_adapter(policy_root)
    store = adapter._ensure_store()
    store.sessions.create(NewSession(session_id=SessionId("mm-chat"), source="mattermost"))
    store.sessions.set_title(SessionId("mm-chat"), "New chat")
    async with await _client(adapter) as cli:
        first = await cli.post(
            "/api/sessions", json={"id": "portal-a", "title": "New chat"}, headers=_headers(EMP_A))
        second = await cli.post(
            "/api/sessions", json={"id": "portal-b", "title": "New chat"}, headers=_headers(EMP_B))
        assert first.status == 201
        assert second.status == 201
        same_owner = await cli.post(
            "/api/sessions", json={"id": "portal-a2", "title": "New chat"}, headers=_headers(EMP_A))
        assert same_owner.status == 400
        body = await same_owner.text()
        assert "mm-chat" not in body and "portal-a" not in body and "portal-b" not in body
        patched = await cli.patch(
            "/api/sessions/portal-b", json={"title": "New chat"}, headers=_headers(EMP_B))
        assert patched.status == 200
        clash = await cli.patch(
            "/api/sessions/portal-a", json={"title": "New chat"}, headers=_headers(EMP_A))
        assert clash.status == 200
        other = await cli.post(
            "/api/sessions", json={"id": "portal-a3", "title": "Other"}, headers=_headers(EMP_A))
        assert other.status == 201
        patch_clash = await cli.patch(
            "/api/sessions/portal-a3", json={"title": "New chat"}, headers=_headers(EMP_A))
        assert patch_clash.status == 400
        patch_body = await patch_clash.text()
        assert "portal-a" not in patch_body and "mm-chat" not in patch_body
        forked = await cli.post(
            "/api/sessions/portal-a/fork", json={"id": "portal-a-fork"}, headers=_headers(EMP_A))
        assert forked.status == 201
        fork_title = (await forked.json())["session"]["title"]
        assert fork_title != "New chat"
        assert "mm-chat" not in fork_title
    found = store.sessions.get_by_title("New chat")
    assert found is not None
    assert str(found.session_id) == "mm-chat"
    store.sessions.create(NewSession(
        session_id=SessionId("portal-auto"), source="api_server",
        model_config={"_pd_portal_owner": {"employee_id": EMP_A, "artifact_session_id": "portal-auto"}}))
    store.sessions.set_title(SessionId("portal-auto"), "Held auto")
    store.sessions.create(NewSession(
        session_id=SessionId("portal-auto-2"), source="api_server",
        model_config={"_pd_portal_owner": {"employee_id": EMP_A, "artifact_session_id": "portal-auto-2"}}))
    from agent.title_generator import _persist_session_title
    titled = _persist_session_title(
        store, "portal-auto-2", "Held auto", source="llm", persistence=store)
    assert titled == "Held auto #2"
    assert store.sessions.get_title(SessionId("portal-auto-2")) == "Held auto #2"
    assert store.sessions.get_title(SessionId("mm-chat")) == "New chat"


def test_portal_allowlist_blocks_dispatch_aliases_and_deferred_names():
    from tools.schemas import get_tool_definitions

    clear_portal_allowlist()
    activate_portal_allowlist({})
    try:
        advertised = {
            str((tool.get("function") or {}).get("name") or tool.get("name") or "")
            for tool in get_tool_definitions(
                enabled_toolsets=["web", "todo", "session_search", "portal_artifacts", "terminal", "file"],
                quiet_mode=True,
                skip_tool_search_assembly=True,
            )
        }
        assert {"web_search", "todo_list", "session_search", "portal_artifact_write"} <= advertised
        assert "terminal" not in advertised and "read_file" not in advertised
        assert "portal_sheets_get_range" not in advertised
        found = json.loads(handle_function_call("tool_search", {"queries": ["portal_artifact_write"]}))
        assert "portal_artifact_write" in json.dumps(found)
        hidden = json.loads(handle_function_call("tool_search", {"queries": ["terminal"]}))
        assert "terminal" not in (hidden.get("tools") or {})
        for name in (
            "terminal", "read_file", "execute_code", "delegate_task", "memory",
            "mcp__pdone_safe_ops__pd_one_sheets_get_range",
            "mcp__anything__web_search",
            "pd_one_sheets_get_range",
            "portal_sheets_get_range",
        ):
            result = json.loads(handle_function_call(name, {}))
            assert "not available on a scoped portal turn" in str(result.get("error") or result)
        nested = json.loads(handle_function_call("tool_call", {"name": "terminal", "arguments": {}}))
        assert "not available" in json.dumps(nested)
        described = json.loads(handle_function_call("tool_describe", {"names": ["terminal"]}))
        assert "terminal" not in json.dumps(described) or "not available" in json.dumps(described)
    finally:
        clear_portal_allowlist()


def test_portal_sheets_read_uses_bound_mattermost_id_and_fails_closed(monkeypatch):
    from gateway.platforms.api_server_portal_identity import CallerIdentity, restore_caller

    monkeypatch.setattr(
        "tools.portal_company_reads.portal_company_reads_available", lambda: True)
    seen: dict = {}

    def authorize(file_id, *, mattermost_user_id=""):
        seen["id"] = mattermost_user_id
        return {"canRead": mattermost_user_id == MM_A, "reason": "no_matching_ace"}

    def sheets(spreadsheet_id, cell_range):
        seen["sheet"] = (spreadsheet_id, cell_range)
        return {"values": [["ok"]]}

    set_portal_company_read_backends(authorize=authorize, sheets=sheets)
    restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=MM_A))
    activate_portal_allowlist({"platforms": {"api_server": {"pd_one_portal_company_reads": True}}})
    try:
        denied = json.loads(portal_sheets_get_range("sheet1", "A1:B2", {"username": "alice"}))
        assert denied["success"] is False
        ok = json.loads(portal_sheets_get_range("sheet1", "A1:B2", {}))
        assert ok["success"] is True
        assert seen["id"] == MM_A
        restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=""))
        missing = json.loads(portal_sheets_get_range("sheet1", "A1:B2", {}))
        assert missing["success"] is False
        restore_caller(CallerIdentity(employee_id=EMP_B, mattermost_user_id=MM_B))
        refused = json.loads(portal_sheets_get_range("sheet1", "A1:B2", {}))
        assert refused["success"] is False
        assert "sheet" in seen
    finally:
        restore_caller(None)
        clear_portal_allowlist()
        set_portal_company_read_backends()


def test_portal_artifact_tools_stay_inside_the_session_root(policy_root, monkeypatch):
    from gateway.platforms.api_server_portal_identity import CallerIdentity, restore_caller
    from tools.portal_artifact_tools import (
        portal_artifact_read, portal_artifact_write,
    )

    restore_caller(CallerIdentity(employee_id=EMP_A, mattermost_user_id=MM_A))
    activate_portal_allowlist({})
    monkeypatch.setattr(
        "tools.portal_artifact_tools.get_session_env",
        lambda name, default="": "sess-art" if name == "HERMES_SESSION_ID" else default,
    )
    try:
        written = json.loads(portal_artifact_write("note.md", "hello"))
        assert written["success"] is True
        assert json.loads(portal_artifact_read("note.md"))["content"] == "hello"
        escaped = json.loads(portal_artifact_write("../outside.md", "no"))
        assert escaped["success"] is False
        blocked = json.loads(portal_artifact_write("note.py", "no"))
        assert blocked["success"] is False
        root = Path(get_hermes_home()) / "artifacts" / "portal-sessions" / EMP_A / "sess-art"
        assert (root / "note.md").read_text(encoding="utf-8") == "hello"
    finally:
        restore_caller(None)
        clear_portal_allowlist()
