"""Rewrite outbound replies that claim a file was delivered after a refused or failed write.

The file-mutation verifier and ``write_file`` / ``patch`` guards refuse binary
document writes. A later successful write or attachment of the same artifact
clears the failure. Honest failure copy is left unchanged.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Iterable

from tools.results import FILE_MUTATING_TOOL_NAMES, file_mutation_result_landed

_EXPORT_NAME_MARKERS = (
    "write", "export", "save", "artifact", "docx", "xlsx", "pptx", "pdf", "html",
)
_PATH_KEYS = ("path", "output_path", "artifact", "file", "filepath", "resolved_path")
_FAILURE_TEXT_RE = re.compile(
    r"refusing to write|write_file failed|patch failed|could not write|"
    r"permission denied|not modified",
    re.IGNORECASE,
)
_HONEST_FAILURE_RE = re.compile(
    r"refus(?:e|ed|al)|failed|could not|cannot|unable|not (?:saved|attached|written|delivered)|"
    r"拒絕|失败|失敗|無法|无法|未(?:寫入|写入|儲存|储存|附上|交付)|沒有(?:儲存|附上)|没有(?:储存|附上)",
    re.IGNORECASE,
)
_DELIVERY_CLAIM_RE = re.compile(
    r"\b(?:ready|attached|saved|delivered|generated)\b|"
    r"已建立|已產出|已产出|已儲存|已储存|已附上|已交付|檔案已準備好|档案已准备好|已生成|已寫好|已写好",
    re.IGNORECASE,
)
_MEDIA_PATH_RE = re.compile(r"MEDIA:\s*(\S+)", re.IGNORECASE)

HONEST_FAILURE_REPLY = (
    "The file was not written or delivered ({names}). "
    "The write was refused or failed.\n"
    "檔案並未寫入或交付（{names}）。寫入被拒絕或失敗。"
)


@dataclass(frozen=True)
class FileWriteOutcome:
    path: str
    landed: bool


def _basename(path: str) -> str:
    return os.path.basename(str(path or "").rstrip("/\\")).lower()


def _tool_name_by_call_id(messages: Iterable[dict[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id") or call.get("call_id")
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(function.get("name") or call.get("name") or "")
            if call_id and name:
                mapping[str(call_id)] = name
    return mapping


def _tool_args_by_call_id(messages: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id") or call.get("call_id")
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            raw = function.get("arguments", call.get("arguments"))
            args: dict[str, Any] = {}
            if isinstance(raw, dict):
                args = raw
            elif isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    args = parsed
            if call_id:
                mapping[str(call_id)] = args
    return mapping


def _parse_result(result: Any) -> tuple[dict[str, Any] | None, str]:
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False) if result is not None else ""
    data = None
    if isinstance(result, dict):
        data = result
        text = json.dumps(result, ensure_ascii=False)
    elif isinstance(result, str) and result.strip():
        try:
            parsed = json.loads(result.strip())
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            data = parsed
    return data, text


def _paths_from_args(args: dict[str, Any]) -> list[str]:
    paths = []
    for key in _PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            paths.append(value.strip())
    return paths


def _paths_from_result(data: dict[str, Any] | None, text: str) -> list[str]:
    paths: list[str] = []
    if isinstance(data, dict):
        for key in _PATH_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                paths.append(value.strip())
        files = data.get("files_modified")
        if isinstance(files, list):
            paths.extend(str(item).strip() for item in files if item)
    for match in re.finditer(r"['\"]([^'\"]+\.[A-Za-z0-9]{1,8})['\"]", text):
        paths.append(match.group(1))
    return paths


def _is_file_artifact_tool(tool_name: str) -> bool:
    name = str(tool_name or "").strip().lower()
    if name in FILE_MUTATING_TOOL_NAMES:
        return True
    return any(marker in name for marker in _EXPORT_NAME_MARKERS)


def _write_landed(tool_name: str, result: Any) -> bool:
    if tool_name in FILE_MUTATING_TOOL_NAMES:
        payload = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return file_mutation_result_landed(tool_name, payload)
    data, text = _parse_result(result)
    if isinstance(data, dict):
        if data.get("error") or data.get("success") is False:
            return False
        if data.get("success") is True or any(data.get(key) for key in _PATH_KEYS):
            return True
    return not bool(_FAILURE_TEXT_RE.search(text))


def _write_failed(tool_name: str, result: Any) -> bool:
    if tool_name in FILE_MUTATING_TOOL_NAMES:
        return not _write_landed(tool_name, result)
    data, text = _parse_result(result)
    if isinstance(data, dict) and (data.get("error") or data.get("success") is False):
        return True
    return bool(_FAILURE_TEXT_RE.search(text))


def _turn_slice(messages: list[dict[str, Any]], history_offset: int) -> list[dict[str, Any]]:
    if not history_offset or len(messages) >= history_offset:
        return messages[history_offset:]
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], dict) and messages[index].get("role") == "user":
            return messages[index:]
    return list(messages)


def collect_file_write_outcomes(
    messages: list[dict[str, Any]] | None, history_offset: int = 0,
) -> list[FileWriteOutcome]:
    """Return this turn's file write/save/export outcomes in call order."""
    turn = _turn_slice(list(messages or []), history_offset)
    names = _tool_name_by_call_id(turn)
    args_by_id = _tool_args_by_call_id(turn)
    outcomes: list[FileWriteOutcome] = []
    for msg in turn:
        if not isinstance(msg, dict) or msg.get("role") not in ("tool", "function"):
            continue
        call_id = str(msg.get("tool_call_id") or msg.get("call_id") or "")
        tool_name = names.get(call_id, "")
        result = msg.get("content")
        data, text = _parse_result(result)
        refusal = bool(_FAILURE_TEXT_RE.search(text))
        if not tool_name and not refusal:
            continue
        if tool_name and not _is_file_artifact_tool(tool_name) and not refusal:
            continue
        paths = _paths_from_args(args_by_id.get(call_id, {})) + _paths_from_result(data, text)
        if not paths:
            continue
        landed = bool(tool_name) and _write_landed(tool_name or "write_file", result) and not refusal
        failed = refusal or (bool(tool_name) and _write_failed(tool_name, result))
        if not landed and not failed:
            continue
        for path in dict.fromkeys(paths):
            outcomes.append(FileWriteOutcome(path=path, landed=landed and not failed))
    return outcomes


def unresolved_failed_file_paths(
    messages: list[dict[str, Any]] | None, history_offset: int = 0, reply: str = "",
) -> list[str]:
    """Failed artifact paths with no later successful write of the same basename."""
    pending: dict[str, str] = {}
    for outcome in collect_file_write_outcomes(messages, history_offset):
        key = _basename(outcome.path)
        if not key:
            continue
        if outcome.landed:
            pending.pop(key, None)
        else:
            pending[key] = outcome.path
    if reply:
        landed_names = {
            _basename(outcome.path)
            for outcome in collect_file_write_outcomes(messages, history_offset)
            if outcome.landed
        }
        for match in _MEDIA_PATH_RE.finditer(reply):
            key = _basename(match.group(1).strip().strip("'\""))
            if key in landed_names:
                pending.pop(key, None)
    return list(pending.values())


def reply_claims_file_delivery(text: str) -> bool:
    """True when *text* asserts a file was written, saved, attached, or delivered."""
    body = str(text or "")
    if not body.strip() or _HONEST_FAILURE_RE.search(body):
        return False
    return bool(_DELIVERY_CLAIM_RE.search(body))


def honest_file_delivery_failure_reply(paths: list[str]) -> str:
    names = ", ".join(os.path.basename(path) or path for path in paths) or "file"
    return HONEST_FAILURE_REPLY.format(names=names)


def guard_file_delivery_claim(
    text: str, messages: list[dict[str, Any]] | None, history_offset: int = 0,
) -> str:
    """Rewrite a false delivery claim when this turn still has unresolved failed writes."""
    body = str(text or "")
    failed = unresolved_failed_file_paths(messages, history_offset, body)
    if not failed or not reply_claims_file_delivery(body):
        return body
    return honest_file_delivery_failure_reply(failed)
