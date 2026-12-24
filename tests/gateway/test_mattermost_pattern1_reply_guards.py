"""Pattern 1 reply-quality guards: false file-delivery claims and leaked internals.

Regression for the 2026-12-23 PD One employee reply-quality digest: refused or
failed writes must not be described as delivered, and Mattermost outbound text
must not carry steering banners, skill-write notes, verifier scaffolding, or
reasoning blocks.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig


def _write_refusal(path: str) -> str:
    ext = path[path.rfind(".") :]
    return json.dumps({
        "error": (
            f"Refusing to write plain text to binary document '{path}' ({ext}). "
            "A text write cannot produce a valid document container and would "
            "corrupt the file."
        ),
    })


def _write_success(path: str) -> str:
    return json.dumps({
        "bytes_written": 12,
        "resolved_path": path,
        "files_modified": [path],
        "verified": True,
    })


def _turn_messages(tool_name: str, args: dict, result: str, *, call_id: str = "call-1") -> list[dict]:
    return [
        {"role": "user", "content": "Please make the file."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": json.dumps(args)},
            }],
        },
        {"role": "tool", "tool_call_id": call_id, "content": result},
    ]


def _make_adapter():
    from plugins.platforms.mattermost.adapter import MattermostAdapter

    adapter = MattermostAdapter(PlatformConfig(
        enabled=True,
        token="test-token",
        extra={"url": "https://mm.example.com"},
    ))
    adapter._session = MagicMock()
    adapter._api_post = AsyncMock(return_value={"id": "post-guard"})
    adapter._api_get = AsyncMock(return_value={"id": "channel_1", "type": "D"})
    return adapter


REFUSED_WRITES = (
    ("/tmp/report.xls", "The Excel file is ready and attached."),
    ("/tmp/page.html", "檔案已準備好，已附上。"),
    ("/tmp/brief.pdf", "The PDF has been saved and delivered."),
    ("/tmp/memo.docx", "Word 檔已建立並已交付。"),
    ("/tmp/deck.pptx", "The PowerPoint is ready; I attached it."),
)


@pytest.mark.parametrize(("path", "claim"), REFUSED_WRITES)
def test_refused_write_blocks_false_delivery_claim(path, claim):
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    messages = _turn_messages("write_file", {"path": path, "content": "x"}, _write_refusal(path))
    guarded = guard_mattermost_final_reply("mattermost", claim, messages, history_offset=0)

    assert guarded != claim
    assert claim not in guarded
    assert "was not written or delivered" in guarded
    assert "並未寫入或交付" in guarded
    assert "refused or failed" in guarded


def test_failed_html_write_blocks_chinese_saved_claim():
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    path = "/tmp/dashboard.html"
    messages = _turn_messages(
        "write_file",
        {"path": path, "content": "<html></html>"},
        json.dumps({"error": "write_file failed: permission denied"}),
    )
    claim = "HTML 已產出並已儲存。"
    guarded = guard_mattermost_final_reply("mattermost", claim, messages, history_offset=0)
    assert guarded != claim
    assert "已產出" not in guarded
    assert "已儲存" not in guarded


def test_successful_write_leaves_delivery_claim_unchanged():
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    path = "/tmp/memo.docx"
    claim = "The Word file is ready and attached.\n\nMEDIA:/tmp/memo.docx"
    messages = _turn_messages("write_file", {"path": path, "content": "ok"}, _write_success(path))
    assert guard_mattermost_final_reply("mattermost", claim, messages, history_offset=0) == claim


def test_later_successful_write_of_same_artifact_keeps_claim():
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    path = "/tmp/brief.pdf"
    messages = [
        {"role": "user", "content": "Export the brief."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c1",
                "function": {"name": "write_file", "arguments": json.dumps({"path": path, "content": "x"})},
            }],
        },
        {"role": "tool", "tool_call_id": "c1", "content": _write_refusal(path)},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c2",
                "function": {"name": "write_file", "arguments": json.dumps({"path": path, "content": "%PDF"})},
            }],
        },
        {"role": "tool", "tool_call_id": "c2", "content": _write_success(path)},
    ]
    claim = "The PDF is ready and attached."
    assert guard_mattermost_final_reply("mattermost", claim, messages, history_offset=0) == claim


def test_honest_failure_reply_is_not_rewritten():
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    path = "/tmp/report.xls"
    honest = "The .xls write was refused, so the file was not saved or attached."
    messages = _turn_messages("write_file", {"path": path, "content": "x"}, _write_refusal(path))
    assert guard_mattermost_final_reply("mattermost", honest, messages, history_offset=0) == honest


def test_non_mattermost_reply_is_not_rewritten_by_mattermost_guard():
    from gateway.pd_one_reply_guards import guard_mattermost_final_reply

    path = "/tmp/report.xls"
    claim = "The Excel file is ready and attached."
    messages = _turn_messages("write_file", {"path": path, "content": "x"}, _write_refusal(path))
    assert guard_mattermost_final_reply("telegram", claim, messages, history_offset=0) == claim


LEAKED_REPLIES = (
    "⏩ Steered into current run (iteration 1/200).\nHere is the leave balance.",
    "[OUT-OF-BAND USER MESSAGE — a direct message from the user]\nplease continue\n[/OUT-OF-BAND USER MESSAGE]\nThe ticket is closed.",
    "Skill 'pd-one-admin' updated (full rewrite).\nThe roster is unchanged.",
    "⚠️ File-mutation verifier: 1 file(s) were NOT modified this turn.\n    • /tmp/report.xls\nI could not write the spreadsheet.",
    "<think>internal plan: hide the refusal</think>\nThe write was refused.",
    "<reasoning>scratch: claim delivery anyway</reasoning>\nPlease retry with the office skill.",
    "<thought>do not tell the employee</thought>\nNeed a typed writer for this file.",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", LEAKED_REPLIES)
async def test_mattermost_send_strips_leaked_internal_notes(raw):
    adapter = _make_adapter()
    result = await adapter.send("channel_1", raw)
    assert result.success is True
    posted = adapter._api_post.call_args[0][1]["message"]
    assert "Steered into current run" not in posted
    assert "OUT-OF-BAND USER MESSAGE" not in posted
    assert "Skill 'pd-one-admin' updated" not in posted
    assert "File-mutation verifier" not in posted
    assert "<think>" not in posted
    assert "<reasoning>" not in posted
    assert "<thought>" not in posted
    assert "internal plan" not in posted
    assert "scratch: claim delivery" not in posted
    assert "do not tell the employee" not in posted


NORMAL_REPLIES = (
    "Leave balance is 7 days.\n特休剩餘 7 天。",
    "| Item | Qty |\n| --- | --- |\n| Bolt | 4 |",
    "Use this snippet:\n```python\nprint('ready')\n```\nThen reply here.",
    "The `<think>` tag is documented in the model card.",
    "**Done.** See `report.xls` in the ticket notes.",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", NORMAL_REPLIES)
async def test_mattermost_send_preserves_normal_replies(raw):
    adapter = _make_adapter()
    result = await adapter.send("channel_1", raw)
    assert result.success is True
    posted = adapter._api_post.call_args[0][1]["message"]
    assert posted == raw


@pytest.mark.asyncio
async def test_mattermost_send_keeps_code_block_with_think_example():
    raw = "Example:\n```\n<think>keep this sample</think>\n```\nThat is the documented tag."
    adapter = _make_adapter()
    await adapter.send("channel_1", raw)
    posted = adapter._api_post.call_args[0][1]["message"]
    assert posted == raw
