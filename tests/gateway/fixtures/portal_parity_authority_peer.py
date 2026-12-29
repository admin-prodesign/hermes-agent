"""One parity portal turn through session authority, with host gates loaded."""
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
EMP_B = "portal-bob"
MM_B = "mmBobUserId00000000000002"
API_KEY = "portal-authority-key"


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
        outside = os.environ["PARITY_OUTSIDE"]
        if tool_results:
            message = {"role": "assistant", "content": "done"}
            finish = "stop"
        elif "PARITY_TURN" in text:
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call-term", "type": "function",
                 "function": {"name": "terminal", "arguments": "{\"command\":\"true\"}"}},
                {"id": "call-read", "type": "function",
                 "function": {"name": "read_file", "arguments": json.dumps({"path": outside})}},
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
            chunk = {**base, "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": dict(message), "finish_reason": None}]}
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
    for user_id, email, name in (
        (MM_A, "alice@example.test", "Alice"),
        (MM_B, "bob@example.test", "Bob"),
    ):
        (cache / f"{user_id}.json").write_text(json.dumps({
            "schema": "pd-one.mattermost-policy-resolution.v1",
            "found": True, "active": True, "decision": "allow_dm", "dmEnabled": True,
            "mattermostUserId": user_id, "mattermostEmail": email, "roles": ["employee"],
            "tools": {"reads": "allow", "writes": "never"},
            "identity": {"nameEn": name},
        }), encoding="utf-8")


def _install_gates(home: Path) -> None:
    for name in ("pd_one_sender_tool_gate", "pd_one_context_delegation_gate"):
        root = home / "plugins" / name
        root.mkdir(parents=True)
        (root / "plugin.yaml").write_text(
            f"name: {name}\nversion: \"1.0.0\"\nhooks:\n  - pre_tool_call\n", encoding="utf-8")
        (root / "__init__.py").write_text(
            "covers_portal_dm_turns = True\n"
            "def register(ctx):\n"
            "    ctx.register_hook('pre_tool_call', lambda **kwargs: None)\n",
            encoding="utf-8")
    hook = home / "hooks" / "parity-lifecycle"
    hook.mkdir(parents=True)
    (hook / "HOOK.yaml").write_text("name: parity-lifecycle\nevents:\n  - agent:start\n  - agent:end\n", encoding="utf-8")
    (hook / "handler.py").write_text(
        "from pathlib import Path\n"
        "import json, os\n"
        "def handle(event_type, context):\n"
        "    path = Path(os.environ['HERMES_HOME']) / 'hooks-seen.jsonl'\n"
        "    with path.open('a', encoding='utf-8') as handle:\n"
        "        handle.write(json.dumps({'event': event_type, 'parity': context.get('portal_dm_parity'),"
        " 'user_id': context.get('user_id'), 'chat_type': context.get('chat_type')}) + '\\n')\n",
        encoding="utf-8")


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
    from gateway.run import GatewayRunner
    from gateway.platforms.api_server_portal_identity import restore_caller
    from gateway.session_authority import initialize_session_authority
    from tools.portal_allowlist import clear_portal_allowlist

    home = Path(os.environ["HERMES_HOME"])
    outside = home / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    os.environ["PARITY_OUTSIDE"] = str(outside)
    runner = GatewayRunner()
    await initialize_session_authority(runner, profile_id="default", instance_id="portal-parity")
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={
        "key": API_KEY, "port": 0, "require_caller_identity": True,
        "pd_one_policy_bridge": True,
        "pd_one_hermes_policy_root": str(home),
        "pd_one_policy_cache_users": str(home / "policy-cache" / "mattermost" / "users"),
        "pd_one_portal_dm_parity": True,
    }))
    adapter.gateway_runner = runner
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
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as client:
            base = f"http://127.0.0.1:{port}"
            async with client.post(f"{base}/api/sessions", json={"id": "portal-parity"}, headers=headers) as response:
                assert response.status == 201, await response.text()
            async with client.post(
                f"{base}/v1/runs",
                json={"session_id": "portal-parity", "input": "PARITY_TURN"},
                headers={**headers, "Idempotency-Key": "parity-turn-1"},
            ) as response:
                accepted = await response.json()
                assert response.status == 202, accepted
            status = await _poll(client, f"{base}/v1/runs/{accepted['run_id']}", headers)
            assert status.get("status") == "completed", status
            tool_results = []
            for req in peer.requests:
                for message in req.get("messages") or []:
                    if message.get("role") == "tool":
                        tool_results.append(str(message.get("content") or ""))
            joined = "\n".join(tool_results)
            assert "does not exist in this session" in joined or "not available" in joined, joined
            assert "path is not available on this portal turn" in joined, joined
            assert "secret" not in joined, joined
            prompts = [json.dumps(req.get("messages")) for req in peer.requests if req.get("messages")]
            assert prompts and "PD One portal DM parity" in prompts[0], prompts[:1]
            assert "tmp/portal-scratch" in prompts[0], prompts[0][:500]
            async with client.post(
                f"{base}/v1/runs",
                json={"session_id": "portal-parity", "input": "PARITY_TURN"},
                headers={**headers, "Idempotency-Key": "parity-turn-2"},
            ) as response:
                accepted = await response.json()
                assert response.status == 202, accepted
            status = await _poll(client, f"{base}/v1/runs/{accepted['run_id']}", headers)
            assert status.get("status") == "completed", status
            bob = {
                "Authorization": f"Bearer {API_KEY}",
                "X-PD-Employee-Id": EMP_B,
                "X-PD-Employee-Email": "bob@example.test",
            }
            async with client.post(f"{base}/api/sessions", json={"id": "portal-bob"}, headers=bob) as response:
                assert response.status == 201, await response.text()
            async with client.post(
                f"{base}/v1/runs",
                json={"session_id": "portal-bob", "input": "PARITY_TURN"},
                headers={**bob, "Idempotency-Key": "parity-bob-1"},
            ) as response:
                accepted = await response.json()
                assert response.status == 202, accepted
            status = await _poll(client, f"{base}/v1/runs/{accepted['run_id']}", bob)
            assert status.get("status") == "completed", status
            joined = "\n".join(
                str(message.get("content") or "")
                for req in peer.requests
                for message in req.get("messages") or []
                if message.get("role") == "tool")
            assert joined.count("path is not available on this portal turn") >= 3, joined
            assert "secret" not in joined, joined
        seen = (home / "hooks-seen.jsonl").read_text(encoding="utf-8")
        assert seen.count('"event": "agent:start"') >= 3, seen
        assert '"parity": true' in seen, seen
        assert MM_A in seen and MM_B in seen, seen
        Path(home, "receipt.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    finally:
        await adapter.disconnect()


if __name__ == "__main__":
    home = Path(os.environ["HERMES_HOME"])
    _write_policy(home / "policy-cache" / "mattermost" / "users")
    _install_gates(home)
    peer = ThreadingHTTPServer(("127.0.0.1", 0), ModelPeer)
    peer.requests = []
    threading.Thread(target=peer.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{peer.server_port}/v1"
    os.environ.update(OPENAI_API_KEY="loopback-only", OPENAI_BASE_URL=base, API_SERVER_KEY=API_KEY)
    (home / "config.yaml").write_text(
        f"model:\n  default: local-wire-stub\n  provider: custom\n  base_url: {base}\n"
        "auxiliary:\n  title_generation:\n    enabled: false\n"
        "plugins:\n  enabled:\n    - pd_one_sender_tool_gate\n    - pd_one_context_delegation_gate\n"
        "platforms:\n  api_server:\n    enabled: true\n    require_caller_identity: true\n"
        "    pd_one_policy_bridge: true\n"
        f"    pd_one_hermes_policy_root: {home}\n"
        f"    pd_one_policy_cache_users: {home / 'policy-cache' / 'mattermost' / 'users'}\n"
        "    pd_one_portal_dm_parity: true\n"
        "  mattermost:\n    enabled: true\n"
        "mattermost:\n  pd_one_channel_scopes:\n    _default:\n      agent_id: employee-dm\n",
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
