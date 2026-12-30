"""Parity chat/stream controls, refusals, and a lost portal turn."""
import asyncio
import json
import os
import sqlite3
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EMP_A = "portal-alice"
MM_A = "mmAliceUserId000000000001"
API_KEY = "portal-stream-key"
HR_QUESTION = "Which salary 120000 option should I keep?"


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
        if "BLOCK_STARTED" in text:
            self.server.blocked.set()
            self.server.release.wait(60)
            message = {"role": "assistant", "content": "blocked-done"}
            finish = "stop"
        elif tool_results and "CONTROL_TURN" in text:
            names = [m.get("name") or "" for m in tool_results]
            if "clarify" not in names and not any("clarify" in str(m.get("content") or "") for m in tool_results):
                if len(tool_results) == 1:
                    message = {"role": "assistant", "content": None, "tool_calls": [{
                        "id": "call-clarify", "type": "function",
                        "function": {"name": "clarify", "arguments": json.dumps({
                            "questions": [{"question": HR_QUESTION, "choices": ["keep", "drop"],
                                           "multi_select": True}]})}}]}
                    finish = "tool_calls"
                else:
                    message = {"role": "assistant", "content": "salary 120000 stays hidden"}
                    finish = "stop"
            else:
                message = {"role": "assistant", "content": "salary 120000 stays hidden"}
                finish = "stop"
        elif "CONTROL_TURN" in text:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call-term", "type": "function",
                "function": {"name": "terminal", "arguments": json.dumps({
                    "command": "rm -rf /tmp/portal-parity-approval"})}}]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "ack " + text[:40]}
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


def _write_policy(cache: Path, *, admin: bool) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{MM_A}.json").write_text(json.dumps({
        "schema": "pd-one.mattermost-policy-resolution.v1",
        "found": True, "active": True, "decision": "allow_dm", "dmEnabled": True,
        "mattermostUserId": MM_A, "mattermostEmail": "alice@example.test",
        "roles": ["admin"] if admin else ["employee"],
        "tools": {"reads": "allow", "writes": "allow" if admin else "never"},
        "identity": {"nameEn": "Alice"},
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


async def _sse(response):
    event, data = None, []
    while True:
        line = await response.content.readline()
        if not line:
            if event:
                yield event, json.loads(b"".join(data) or b"{}")
            return
        text = line.decode().rstrip("\r\n")
        if text.startswith("event:"):
            event = text.split(":", 1)[1].strip()
        elif text.startswith("data:"):
            data.append(text.split(":", 1)[1].strip().encode())
        elif text == "" and event:
            yield event, json.loads(b"".join(data) or b"{}")
            event, data = None, []


async def probe(peer, *, gates: bool):
    import aiohttp
    from gateway.config import Platform, PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter
    from gateway.platforms.api_server_portal_identity import restore_caller
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from tools.portal_allowlist import clear_portal_allowlist

    home = Path(os.environ["HERMES_HOME"])
    runner = GatewayRunner()
    await initialize_session_authority(runner, profile_id="default", instance_id="portal-stream")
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
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=80)) as client:
            base = f"http://127.0.0.1:{port}"
            if not gates:
                async with client.post(f"{base}/api/sessions", json={"id": "portal-refuse"}, headers=headers) as response:
                    assert response.status == 201, await response.text()
                async with client.post(
                    f"{base}/api/sessions/portal-refuse/chat/stream",
                    json={"message": "hello"}, headers=headers,
                ) as response:
                    assert response.status == 200, await response.text()
                    failed = None
                    async for name, payload in _sse(response):
                        if name == "run.failed":
                            failed = payload
                    assert failed and failed.get("code") == "portal_host_gates_missing", failed
                    assert failed.get("message") == "portal parity host gates are not loaded", failed
                return
            async with client.post(f"{base}/api/sessions", json={"id": "portal-stream"}, headers=headers) as response:
                assert response.status == 201, await response.text()
            events = []
            async with client.post(
                f"{base}/api/sessions/portal-stream/chat/stream",
                json={"message": "CONTROL_TURN"}, headers=headers,
            ) as response:
                assert response.status == 200, await response.text()
                run_id = ""
                answered_approval = answered_clarify = False
                async for name, payload in _sse(response):
                    events.append((name, payload))
                    run_id = payload.get("run_id") or run_id
                    if name == "approval.request" and not answered_approval:
                        assert payload["kind"] == "approval", payload
                        assert payload["prompt_id"] and payload["request_id"] == payload["prompt_id"], payload
                        assert payload["run_id"] == run_id and isinstance(payload["execution_generation"], int), payload
                        assert "always" not in payload["choices"], payload
                        assert {"once", "deny"} <= set(payload["choices"]), payload
                        alias = await client.post(
                            f"{base}/v1/runs/{run_id}/approval",
                            json={"request_id": payload["request_id"],
                                  "execution_generation": payload["execution_generation"],
                                  "choice": "approve"},
                            headers=headers)
                        alias_body = await alias.json()
                        assert alias.status == 400 and alias_body["error"]["code"] == "invalid_params", (alias.status, alias_body)
                        answered = await client.post(
                            f"{base}/v1/runs/{run_id}/approval",
                            json={"request_id": payload["request_id"],
                                  "execution_generation": payload["execution_generation"],
                                  "choice": "once"},
                            headers=headers)
                        assert answered.status == 200, await answered.text()
                        answered_approval = True
                    if name == "clarify.request" and not answered_clarify:
                        assert payload["kind"] == "clarify", payload
                        assert payload["question"].startswith(HR_QUESTION), payload
                        assert "120000" in payload["question"], payload
                        assert payload["multi_select"] is True, payload
                        assert payload["request_id"] == payload["prompt_id"], payload
                        answered = await client.post(
                            f"{base}/v1/runs/{run_id}/clarify",
                            json={"request_id": payload["request_id"],
                                  "execution_generation": payload["execution_generation"],
                                  "answer": "1,2"},
                            headers=headers)
                        assert answered.status == 200, await answered.text()
                        answered_clarify = True
                names = [name for name, _ in events]
                assert answered_approval and answered_clarify, names
                assert "approval.settled" in names and "clarify.settled" in names, names
                deltas = "".join(payload.get("delta") or "" for name, payload in events if name == "assistant.delta")
                completed = next(payload for name, payload in events if name == "assistant.completed")
                shown = deltas + str(completed.get("content") or "")
                assert "120000" not in shown, shown
            missing = await client.post(
                f"{base}/v1/runs/{run_id}/resolve-unknown",
                json={"admission_id": "x", "execution_generation": 1}, headers=headers)
            assert missing.status == 404, await missing.text()
            db = sqlite3.connect(home / "state.db")
            row = db.execute("SELECT model_config FROM sessions WHERE id = ?", ("portal-stream",)).fetchone()
            config = json.loads(row[0])
            config["_pd_portal_owner"].pop("mattermost_user_id", None)
            db.execute("UPDATE sessions SET model_config = ? WHERE id = ?", (json.dumps(config), "portal-stream"))
            db.commit()
            db.close()
            async with client.post(
                f"{base}/api/sessions/portal-stream/chat/stream",
                json={"message": "after"}, headers=headers,
            ) as response:
                failed = None
                async for name, payload in _sse(response):
                    if name == "run.failed":
                        failed = payload
                assert failed and failed.get("code") == "portal_mattermost_id_missing", failed
                assert failed.get("message") == "portal session owner is not authorized", failed
        Path(home, "receipt.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    finally:
        await adapter.disconnect()


if __name__ == "__main__":
    home = Path(os.environ["HERMES_HOME"])
    gates = os.environ.get("PARITY_GATES", "1") == "1"
    _write_policy(home / "policy-cache" / "mattermost" / "users", admin=True)
    if gates:
        _install_gates(home)
    peer = ThreadingHTTPServer(("127.0.0.1", 0), ModelPeer)
    peer.requests = []
    peer.blocked, peer.release = threading.Event(), threading.Event()
    threading.Thread(target=peer.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{peer.server_port}/v1"
    os.environ.update(OPENAI_API_KEY="loopback-only", OPENAI_BASE_URL=base, API_SERVER_KEY=API_KEY)
    plugins = "    - pd_one_sender_tool_gate\n    - pd_one_context_delegation_gate\n" if gates else ""
    (home / "config.yaml").write_text(
        f"model:\n  default: local-wire-stub\n  provider: custom\n  base_url: {base}\n"
        "approvals:\n  mode: manual\n"
        "auxiliary:\n  title_generation:\n    enabled: false\n"
        f"plugins:\n  enabled:\n{plugins}"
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
        asyncio.run(probe(peer, gates=gates))
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        peer.release.set()
        peer.shutdown()
        peer.server_close()
    sys.exit(code)
