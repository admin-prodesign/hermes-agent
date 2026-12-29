"""PD One Portal api_server contract: caller identity, session isolation, artifacts.

Opt-in ``platforms.api_server.require_caller_identity`` (plus the Mattermost
``pd_one_*`` policy-bridge keys) scopes a multiplexed ``/p/<profile>/`` listener
to one employee. Default profiles without the flag keep today's api_server
behavior.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter, cors_middleware, security_headers_middleware
from gateway.platforms import api_server_portal_identity as portal
from hermes_constants import get_hermes_home


API_KEY = "portal-test-key-16"
EMP_A = "emp-alice"
EMP_B = "emp-bob"
MM_A = "mmAliceUserId000000000001"
MM_B = "mmBobUserId00000000000002"


def _identity_headers(employee_id: str, *, email: str = "", username: str = "", name: str = "") -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "X-PD-Employee-Id": employee_id,
    }
    if email:
        headers["X-PD-Employee-Email"] = email
    if username:
        headers["X-PD-Employee-Username"] = username
    if name:
        headers["X-PD-Employee-Name"] = name
    return headers


def _write_policy_cache(cache_dir: Path, user_id: str, *, person_id: str, email: str, tools_read: bool) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "pd-one.mattermost-policy-resolution.v1",
        "found": True,
        "active": True,
        "decision": "allow_dm",
        "dmEnabled": True,
        "mattermostUserId": user_id,
        "mattermostEmail": email,
        "mattermostUsername": person_id,
        "roles": ["employee"],
        "safeScopes": ["self"],
        "tools": {"reads": "allow" if tools_read else "deny", "writes": "never"},
        "identity": {
            "appsheetPersonId": person_id,
            "nameEn": person_id,
            "identityRule": "Exact Mattermost sender id only; no name/fuzzy fallback.",
        },
        "dataAccess": {"hr": "self" if tools_read else "none"},
    }
    (cache_dir / f"{user_id}.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def policy_root(tmp_path: Path) -> Path:
    root = tmp_path / "pdone-policy"
    cache = root / "policy-cache" / "mattermost" / "users"
    _write_policy_cache(cache, MM_A, person_id=EMP_A, email="alice@example.test", tools_read=True)
    _write_policy_cache(cache, MM_B, person_id=EMP_B, email="bob@example.test", tools_read=False)
    (root / "policies").mkdir(parents=True, exist_ok=True)
    return root


def _scoped_adapter(policy_root: Path) -> APIServerAdapter:
    extra = {
        "key": API_KEY,
        "require_caller_identity": True,
        "pd_one_policy_bridge": True,
        "pd_one_hermes_policy_root": str(policy_root),
        "pd_one_policy_cache_users": str(policy_root / "policy-cache" / "mattermost" / "users"),
        "pd_one_runtime": "portal",
    }
    return APIServerAdapter(PlatformConfig(enabled=True, extra=extra))


def _default_adapter() -> APIServerAdapter:
    return APIServerAdapter(PlatformConfig(enabled=True, extra={"key": API_KEY}))


def _app_for(adapter: APIServerAdapter) -> web.Application:
    mws = [mw for mw in (getattr(portal, "portal_scope_middleware", None), cors_middleware, security_headers_middleware) if mw is not None]
    app = web.Application(middlewares=mws)
    app["api_server_adapter"] = adapter
    for method, path, handler in adapter._http_route_table():
        app.router.add_route(method, path, handler)
    return app


async def _client(adapter: APIServerAdapter):
    return TestClient(TestServer(_app_for(adapter)))


def _artifact_root(employee_id: str, session_id: str) -> Path:
    return Path(get_hermes_home()) / "artifacts" / "portal-sessions" / employee_id / session_id


@pytest.mark.asyncio
async def test_missing_and_malformed_identity_headers_fail_closed(policy_root):
    adapter = _scoped_adapter(policy_root)
    async with await _client(adapter) as cli:
        missing = await cli.get("/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})
        assert missing.status in {401, 403}
        empty = await cli.get(
            "/api/sessions",
            headers={"Authorization": f"Bearer {API_KEY}", "X-PD-Employee-Id": "   "},
        )
        assert empty.status in {401, 403}
        traversal = await cli.get(
            "/api/sessions",
            headers=_identity_headers("../etc/passwd"),
        )
        assert traversal.status in {401, 403}
        slash = await cli.get("/api/sessions", headers=_identity_headers("alice/bob"))
        assert slash.status in {401, 403}
        bad_email = await cli.get(
            "/api/sessions",
            headers=_identity_headers(EMP_A, email="not an email"),
        )
        assert bad_email.status in {401, 403}


@pytest.mark.asyncio
async def test_default_profile_ignores_portal_identity_headers(policy_root):
    adapter = _default_adapter()
    async with await _client(adapter) as cli:
        created = await cli.post(
            "/api/sessions",
            json={"id": "default-sess"},
            headers={"Authorization": f"Bearer {API_KEY}"},
        )
        assert created.status == 201
        listed = await cli.get("/api/sessions", headers={"Authorization": f"Bearer {API_KEY}"})
        assert listed.status == 200
        body = await listed.json()
        assert any(row["id"] == "default-sess" for row in body["data"])
        artifacts = await cli.get(
            "/api/sessions/default-sess/artifacts",
            headers={"Authorization": f"Bearer {API_KEY}"},
        )
        assert artifacts.status == 404


@pytest.mark.asyncio
async def test_policy_bridge_uses_resolved_employee_identity(policy_root):
    adapter = _scoped_adapter(policy_root)
    captured: dict = {}

    async def _fake_run(**kwargs):
        captured.update(kwargs)
        return {"final_response": "ok", "session_id": kwargs.get("session_id")}, {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    adapter._run_agent = _fake_run  # type: ignore[method-assign]
    async with await _client(adapter) as cli:
        created = await cli.post(
            "/api/sessions", json={"id": "sess-alice"}, headers=_identity_headers(EMP_A, email="alice@example.test"))
        assert created.status == 201
        chat = await cli.post(
            "/api/sessions/sess-alice/chat",
            json={"message": "what can I read?"},
            headers=_identity_headers(EMP_A, email="alice@example.test"),
        )
        assert chat.status == 200
    prompt = captured.get("ephemeral_system_prompt") or ""
    assert "PD One Hermes permission bridge" in prompt
    assert MM_A in prompt
    assert EMP_A in prompt
    assert '"tools"' in prompt or "tools" in prompt
    artifact_dir = str(_artifact_root(EMP_A, "sess-alice"))
    assert artifact_dir in prompt


@pytest.mark.asyncio
async def test_denied_employee_policy_is_injected_fail_closed(policy_root):
    adapter = _scoped_adapter(policy_root)
    captured: dict = {}

    async def _fake_run(**kwargs):
        captured.update(kwargs)
        return {"final_response": "denied", "session_id": kwargs.get("session_id")}, {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    adapter._run_agent = _fake_run  # type: ignore[method-assign]
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-bob"}, headers=_identity_headers(EMP_B))
        assert created.status == 201
        chat = await cli.post(
            "/api/sessions/sess-bob/chat",
            json={"message": "show payroll"},
            headers=_identity_headers(EMP_B),
        )
        assert chat.status == 200
    prompt = captured.get("ephemeral_system_prompt") or ""
    assert MM_B in prompt
    assert '"reads":"deny"' in prompt.replace(" ", "") or '"reads": "deny"' in prompt


@pytest.mark.asyncio
async def test_session_isolation_across_employee_endpoints(policy_root):
    adapter = _scoped_adapter(policy_root)
    adapter._run_agent = AsyncMock(return_value=(
        {"final_response": "ok", "session_id": "sess-a"},
        {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    ))
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-a", "title": "Alice chat"},
                                 headers=_identity_headers(EMP_A))
        assert created.status == 201
        assert (await created.json())["session"]["user_id"] == EMP_A

        listed_a = await cli.get("/api/sessions", headers=_identity_headers(EMP_A))
        listed_b = await cli.get("/api/sessions", headers=_identity_headers(EMP_B))
        assert listed_a.status == 200 and listed_b.status == 200
        ids_a = {row["id"] for row in (await listed_a.json())["data"]}
        ids_b = {row["id"] for row in (await listed_b.json())["data"]}
        assert "sess-a" in ids_a
        assert "sess-a" not in ids_b

        for method, path, kwargs in (
            ("get", "/api/sessions/sess-a", {}),
            ("get", "/api/sessions/sess-a/messages", {}),
            ("patch", "/api/sessions/sess-a", {"json": {"title": "stolen"}}),
            ("post", "/api/sessions/sess-a/chat/stream", {"json": {"message": "hi"}}),
            ("delete", "/api/sessions/sess-a", {}),
        ):
            response = await getattr(cli, method)(path, headers=_identity_headers(EMP_B), **kwargs)
            assert response.status in {403, 404}, path

        own = await cli.get("/api/sessions/sess-a", headers=_identity_headers(EMP_A))
        assert own.status == 200
        messages = await cli.get("/api/sessions/sess-a/messages", headers=_identity_headers(EMP_A))
        assert messages.status == 200
        patched = await cli.patch(
            "/api/sessions/sess-a", json={"title": "Alice kept"}, headers=_identity_headers(EMP_A))
        assert patched.status == 200


@pytest.mark.asyncio
async def test_run_events_fail_closed_for_other_employee(policy_root):
    adapter = _scoped_adapter(policy_root)

    async def _fake_run(**kwargs):
        return {"final_response": "stream-ok", "session_id": kwargs.get("session_id")}, {
            "input_tokens": 1, "output_tokens": 1, "total_tokens": 2}

    adapter._run_agent = _fake_run  # type: ignore[method-assign]
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-run"}, headers=_identity_headers(EMP_A))
        assert created.status == 201
        stream = await cli.post(
            "/api/sessions/sess-run/chat/stream",
            json={"message": "hello"},
            headers=_identity_headers(EMP_A),
        )
        assert stream.status == 200
        text = await stream.text()
        run_id = None
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = json.loads(line[5:].strip() or "{}")
                run_id = payload.get("run_id") or run_id
        assert run_id
        owner_status = await cli.get(f"/v1/runs/{run_id}", headers=_identity_headers(EMP_A))
        assert owner_status.status == 200
        foreign_status = await cli.get(f"/v1/runs/{run_id}", headers=_identity_headers(EMP_B))
        assert foreign_status.status in {403, 404}
        foreign_events = await cli.get(f"/v1/runs/{run_id}/events", headers=_identity_headers(EMP_B))
        assert foreign_events.status in {403, 404}


@pytest.mark.asyncio
async def test_session_artifact_root_list_preview_and_sse(policy_root):
    adapter = _scoped_adapter(policy_root)

    async def _fake_run(**kwargs):
        root = _artifact_root(EMP_A, kwargs["session_id"])
        root.mkdir(parents=True, exist_ok=True)
        (root / "notes.md").write_text("# Notes\nhello", encoding="utf-8")
        (root / "page.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
        (root / "sheet.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (root / "doc.pdf").write_bytes(b"%PDF-1.4\n%EOF\n")
        return {"final_response": "wrote artifacts", "session_id": kwargs.get("session_id")}, {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    adapter._run_agent = _fake_run  # type: ignore[method-assign]
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-art"}, headers=_identity_headers(EMP_A))
        assert created.status == 201
        assert _artifact_root(EMP_A, "sess-art").is_dir()

        stream = await cli.post(
            "/api/sessions/sess-art/chat/stream",
            json={"message": "make files"},
            headers=_identity_headers(EMP_A),
        )
        assert stream.status == 200
        sse = await stream.text()
        assert "event: artifact" in sse or '"preview_kind"' in sse
        assert "notes.md" in sse

        listed = await cli.get("/api/sessions/sess-art/artifacts", headers=_identity_headers(EMP_A))
        assert listed.status == 200
        payload = await listed.json()
        kinds = {item["name"]: item["preview_kind"] for item in payload["data"]}
        assert kinds["notes.md"] == "markdown"
        assert kinds["page.html"] == "html"
        assert kinds["sheet.csv"] == "table"
        assert kinds["doc.pdf"] == "pdf"
        for item in payload["data"]:
            assert item["rel_path"]
            assert item["download_url"]
            assert "size_bytes" in item
            assert "mime_type" in item
            assert "updated_at" in item

        md = await cli.get("/api/sessions/sess-art/artifacts/notes.md", headers=_identity_headers(EMP_A))
        assert md.status == 200
        assert md.headers["X-Content-Type-Options"] == "nosniff"
        assert "markdown" in md.headers["Content-Type"]
        assert await md.text() == "# Notes\nhello"

        html = await cli.get("/api/sessions/sess-art/artifacts/page.html", headers=_identity_headers(EMP_A))
        assert html.status == 200
        csv = await cli.get("/api/sessions/sess-art/artifacts/sheet.csv", headers=_identity_headers(EMP_A))
        assert csv.status == 200
        pdf = await cli.get("/api/sessions/sess-art/artifacts/doc.pdf", headers=_identity_headers(EMP_A))
        assert pdf.status == 200
        assert pdf.headers["Content-Type"].startswith("application/pdf")


@pytest.mark.asyncio
async def test_artifact_cross_employee_and_path_escape_denied(policy_root, tmp_path):
    adapter = _scoped_adapter(policy_root)
    async with await _client(adapter) as cli:
        created = await cli.post("/api/sessions", json={"id": "sess-safe"}, headers=_identity_headers(EMP_A))
        assert created.status == 201
        root = _artifact_root(EMP_A, "sess-safe")
        (root / "ok.md").write_text("ok", encoding="utf-8")
        secret = tmp_path / "secret.txt"
        secret.write_text("classified", encoding="utf-8")
        (root / "escape.md").symlink_to(secret)

        foreign_list = await cli.get("/api/sessions/sess-safe/artifacts", headers=_identity_headers(EMP_B))
        assert foreign_list.status in {403, 404}
        foreign_get = await cli.get(
            "/api/sessions/sess-safe/artifacts/ok.md", headers=_identity_headers(EMP_B))
        assert foreign_get.status in {403, 404}

        traversal = await cli.get(
            "/api/sessions/sess-safe/artifacts/../../etc/passwd",
            headers=_identity_headers(EMP_A),
        )
        assert traversal.status in {400, 403, 404}
        encoded = await cli.get(
            "/api/sessions/sess-safe/artifacts/%2e%2e/%2e%2e/etc/passwd",
            headers=_identity_headers(EMP_A),
        )
        assert encoded.status in {400, 403, 404}
        symlink = await cli.get(
            "/api/sessions/sess-safe/artifacts/escape.md",
            headers=_identity_headers(EMP_A),
        )
        assert symlink.status in {400, 403, 404}
        absolute = await cli.get(
            "/api/sessions/sess-safe/artifacts//etc/passwd",
            headers=_identity_headers(EMP_A),
        )
        assert absolute.status in {400, 403, 404}
