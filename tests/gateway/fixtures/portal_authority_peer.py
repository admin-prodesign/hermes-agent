"""Two scoped portal turns through session authority, then a Mattermost turn."""
import asyncio
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EMP_A = "portal-alice"
MM_A = "mmAliceUserId000000000001"
API_KEY = "portal-authority-key"
SHEET = "sheetDriveId01"


class ModelPeer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "local-wire-stub", "object": "model"}]}).encode())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        messages = request.get("messages") or []
        last_user_at = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        tool_results = [m for m in messages[last_user_at + 1:] if m.get("role") == "tool"]
        last_user = messages[last_user_at].get("content", "") if last_user_at >= 0 else ""
        text = last_user if isinstance(last_user, str) else json.dumps(last_user)
        if tool_results:
            message = {"role": "assistant", "content": "done"}
            finish = "stop"
        elif "PORTAL_TURN" in text:
            marker = "one" if "PORTAL_TURN_1" in text else "two"
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"call-term-{marker}", "type": "function",
                 "function": {"name": "terminal", "arguments": "{\"command\":\"true\"}"}},
                {"id": f"call-art-{marker}", "type": "function",
                 "function": {"name": "portal_artifact_write",
                              "arguments": json.dumps({"path": f"{marker}.md", "content": marker})}},
                {"id": f"call-sheet-{marker}", "type": "function",
                 "function": {"name": "portal_sheets_get_range",
                              "arguments": json.dumps({"spreadsheet_id": SHEET, "range": "A1:B2"})}},
            ]}
            finish = "tool_calls"
        elif "MATTERMOST_TURN" in text:
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call-mm", "type": "function",
                 "function": {"name": "terminal", "arguments": "{\"command\":\"true\"}"}},
            ]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "ack"}
            finish = "stop"
        base = {"id": "chatcmpl-local", "model": "local-wire-stub", "created": 1}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if request.get("stream") else "application/json")
        self.end_headers()
        if request.get("stream"):
            delta = dict(message)
            chunk = {**base, "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": delta, "finish_reason": None}]}
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            done = {**base, "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": {}, "finish_reason": finish}]}
            self.wfile.write(("data: " + json.dumps(done) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            self.wfile.write(json.dumps({**base, "object": "chat.completion", "choices": [
                {"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode())


def _write_policy(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM_A}.json").write_text(json.dumps({
        "schema": "pd-one.mattermost-policy-resolution.v1",
        "found": True, "active": True, "decision": "allow_dm", "dmEnabled": True,
        "mattermostUserId": MM_A, "mattermostEmail": "alice@example.test", "roles": ["employee"],
        "tools": {"reads": "allow", "writes": "never"},
        "identity": {"nameEn": "Alice"},
    }), encoding="utf-8")


async def _poll(client, url, headers):
    deadline = asyncio.get_running_loop().time() + 40
    while True:
        async with client.get(url, headers=headers) as response:
            status = await response.json()
        if status.get("status") in ("completed", "failed", "cancelled"):
            return status
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(status)
        await asyncio.sleep(0.05)


async def probe(peer):
    import aiohttp
    from gateway.config import Platform, PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter
    from gateway.platforms.base import BasePlatformAdapter, SendResult
    from gateway.platforms.event import MessageEvent
    from gateway.run import GatewayRunner
    from gateway.platforms.api_server_portal_identity import restore_caller
    from gateway.session import SessionSource
    from gateway.session_authority import initialize_session_authority
    from tools.portal_allowlist import clear_portal_allowlist
    from tools.portal_company_reads import set_portal_company_read_backends

    seen = {}

    def authorize(file_id, *, mattermost_user_id=""):
        seen.setdefault("ids", []).append(mattermost_user_id)
        return {"canRead": True, "status": "ok"}

    def sheets(spreadsheet_id, cell_range):
        seen.setdefault("sheets", []).append((spreadsheet_id, cell_range))
        return {"values": [["ok"]]}

    set_portal_company_read_backends(authorize=authorize, sheets=sheets)
    home = Path(os.environ["HERMES_HOME"])
    runner = GatewayRunner()
    await initialize_session_authority(runner, profile_id="default", instance_id="portal-authority")
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={
        "key": API_KEY, "port": 0, "require_caller_identity": True,
        "pd_one_policy_bridge": True,
        "pd_one_hermes_policy_root": str(home),
        "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
        "pd_one_portal_company_reads": True,
    }))
    adapter.gateway_runner = runner
    # The authority drain can inherit the request ContextVar. Clear that inheritance
    # so each turn has to restore the portal scope from the stored session marker.
    handle_message = runner._handle_message

    async def _handle_without_inherited_portal_context(event):
        restore_caller(None)
        clear_portal_allowlist()
        return await handle_message(event)

    runner._handle_message = _handle_without_inherited_portal_context
    adapter.set_message_handler(runner._handle_message)
    runner.adapters[Platform.API_SERVER] = adapter
    assert await adapter.connect()
    port = adapter._site._server.sockets[0].getsockname()[1]
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "X-PD-Employee-Id": EMP_A,
        "X-PD-Employee-Email": "alice@example.test",
    }

    class Capture(BasePlatformAdapter):
        def __init__(self):
            super().__init__(PlatformConfig(enabled=True, token="local-fixture"), Platform.MATTERMOST)
            self.sent = []

        async def connect(self, *, is_reconnect=False):
            return True

        async def disconnect(self):
            pass

        async def send(self, chat_id, content, reply_to=None, metadata=None):
            self.sent.append(content)
            return SendResult(success=True, message_id="mm-1")

        async def get_chat_info(self, chat_id):
            return {"name": str(chat_id), "type": "dm"}

    capture = Capture()
    runner.adapters[Platform.MATTERMOST] = capture
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as client:
            base = f"http://127.0.0.1:{port}"
            async with client.post(f"{base}/api/sessions", json={"id": "portal-auth"}, headers=headers) as response:
                assert response.status == 201, await response.text()
            agents = []
            for index, marker in enumerate(("PORTAL_TURN_1", "PORTAL_TURN_2"), start=1):
                async with client.post(
                    f"{base}/v1/runs",
                    json={"session_id": "portal-auth", "input": marker},
                    headers={**headers, "Idempotency-Key": f"portal-turn-{index}"},
                ) as response:
                    accepted = await response.json()
                    assert response.status == 202, accepted
                status = await _poll(client, f"{base}/v1/runs/{accepted['run_id']}", headers)
                assert status.get("status") == "completed", status
                cached = list(getattr(runner, "_agent_cache", {}).values())
                agents.append(cached[0][0] if cached else None)
                async with client.get(f"{base}/api/sessions/portal-auth/artifacts", headers=headers) as response:
                    listed = await response.json()
                    assert response.status == 200, listed
                    names = json.dumps(listed)
                    assert f"{'one' if index == 1 else 'two'}.md" in names, listed
            assert agents[0] is not None and agents[0] is agents[1], "second turn did not reuse the cached agent"
            tool_blobs = [json.dumps(req.get("messages")) for req in peer.requests]
            refusals = [
                blob for blob in tool_blobs
                if "does not exist in this session" in blob or "not available on a scoped portal turn" in blob
            ]
            assert len(refusals) >= 2, tool_blobs
            assert seen.get("ids") == [MM_A, MM_A], seen
            source = SessionSource(
                platform=Platform.MATTERMOST, chat_id="mm-chat", chat_type="dm",
                user_id=MM_A, user_name="alice")
            event = MessageEvent(text="MATTERMOST_TURN", source=source, message_id="mm-msg")
            mm_reply = await runner._handle_message(event)
            mm_blob = json.dumps(peer.requests)
            assert "MATTERMOST_TURN" in mm_blob, (mm_reply, capture.sent)
            mm_requests = [req for req in peer.requests if "MATTERMOST_TURN" in json.dumps(req)]
            mm_tools = json.dumps(mm_requests)
            assert "does not exist in this session" not in mm_tools, mm_tools
            assert "not available on a scoped portal turn" not in mm_tools, mm_tools
            assert "call-mm" in mm_tools, mm_tools
        Path(home, "receipt.json").write_text(json.dumps({"ok": True, "seen": seen}), encoding="utf-8")
    finally:
        set_portal_company_read_backends()
        await adapter.disconnect()


if __name__ == "__main__":
    home = Path(os.environ["HERMES_HOME"])
    _write_policy(home / "policy-cache" / "mattermost" / "users")
    peer = ThreadingHTTPServer(("127.0.0.1", 0), ModelPeer)
    peer.requests = []
    threading.Thread(target=peer.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{peer.server_port}/v1"
    os.environ.update(OPENAI_API_KEY="loopback-only", OPENAI_BASE_URL=base, API_SERVER_KEY=API_KEY)
    (home / "config.yaml").write_text(
        f"model:\n  default: local-wire-stub\n  provider: custom\n  base_url: {base}\n"
        "auxiliary:\n  title_generation:\n    enabled: false\n"
        "platforms:\n  api_server:\n    enabled: true\n    require_caller_identity: true\n"
        "    pd_one_policy_bridge: true\n"
        f"    pd_one_hermes_policy_root: {home}\n"
        f"    pd_one_policy_cache_users: {home / 'policy-cache' / 'mattermost' / 'users'}\n"
        "    pd_one_portal_company_reads: true\n"
        "  mattermost:\n    enabled: true\n",
        encoding="utf-8")
    code = 0
    try:
        asyncio.run(probe(peer))
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        peer.shutdown()
        peer.server_close()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
