"""Skip a PDAPP ticket when the exact sender may already do a reversible action.

This widens the 17 Nov channel skip that lives on the approval-request command.
It is not a second approval system. A skip is returned only when every gate
holds. Any missing policy, grant, or target fails closed to a ticket.

The profile wrapper ``tools/pd_one_safe_ops.py`` on the live host is not in
this repo. This module is the check the release command runs.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from tools.pd_one_safe_ops import load_user_policy
from tools.pd_one_ops.portal_module_change_authorize import authorize as authorize_portal
from tools.pd_one_ops.work_manual_change_authorize import authorize as authorize_manual

_LOG = logging.getLogger("pd_one_ops")
_NEGATION_RE = re.compile(r"(?i)\b(?:not|no|don't|do not)\b|不是|不要|非")
_RECURRING_RE = re.compile(
    r"(?i)\b(?:recurring|cron|daily|weekly|standing job|every\s+"
    r"(?:day|week|month))\b|每天|每週|每周|定期|排程"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])(1[A-Za-z0-9_-]{32,43})(?![A-Za-z0-9_-])")
_MANUAL_RE = re.compile(r"(?i)work manual|工作手冊|作業手冊")
_PORTAL_RE = re.compile(r"(?i)portal\s+(?:page|module)|入口網站")
_CREATE_RE = re.compile(
    r"(?i)(\b(?:create|add|new)\b.{0,80}\b(?:"
    r"google sheet|google doc|google slide|google form|spreadsheet|"
    r"portal page|portal module|office draft)\b|"
    r"\b(?:google sheet|google doc|google slide|google form|spreadsheet|"
    r"portal page|portal module)\b.{0,40}\b(?:create|add|new)\b|"
    r"新增.{0,24}(?:試算表|文件|簡報|表單|入口網站頁|頁面)|"
    r"建立.{0,24}(?:試算表|文件|頁面))"
)
_EDIT_RE = re.compile(
    r"(?i)\b(?:update|edit|change|insert)\b.{0,40}\b(?:sheet|doc|document|cell|tab)\b|"
    r"修改|更新"
)
_OVERWRITE_RE = re.compile(r"(?i)\boverwrite\b|覆寫")
_RECOVERY_RE = re.compile(
    r"(?i)version history|previous version is recoverable|verified backup|"
    r"already backed up|可還原|已備份|版本紀錄"
)
_READ_RE = re.compile(r"(?i)\b(?:read|show|look\s*up|lookup|list)\b|查詢|查看|讀取")
_WRITE_VERB_RE = re.compile(
    r"(?i)\b(?:create|add|update|edit|write|change|delete|overwrite|insert)\b|"
    r"新增|修改|刪除|覆寫"
)
_SOURCE_RE = re.compile(
    r"(?i)\b(?:source write|write the source|edit the (?:repo|repository|source)|"
    r"repo write)\b"
)
_HARD_STOPS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "acl_share_move_delete",
        re.compile(
            r"(?i)\b(?:delete|purge|destroy|wipe|trash|share|acl|permission|"
            r"move|relocate|unlink)\b|刪除|清除|銷毀|分享|搬移|權限"
        ),
    ),
    (
        "secrets",
        re.compile(
            r"(?i)\b(?:credential|password|api[- ]?key|secret(?:[- ]store)?)\b|"
            r"憑證|密碼|金鑰"
        ),
    ),
    (
        "gateway_restart",
        re.compile(r"(?i)\b(?:gateway|restart)\b|重啟"),
    ),
    (
        "deploy",
        re.compile(
            r"(?i)\b(?:deploy(?:ment|ed|ing)?|go live|publish(?:ed|ing)?|"
            r"public[- ]static reload)\b|上線|部署|發布"
        ),
    ),
    (
        "external_send",
        re.compile(r"(?i)external send|\bemail\b|外寄|對外寄"),
    ),
    (
        "payroll_people",
        re.compile(
            r"(?i)\b(?:payroll|salary|compensation|personnel file|hr private|"
            r"people data)\b|薪資|薪水|人事資料|個資|考績"
        ),
    ),
    (
        "script_schema",
        re.compile(
            r"(?i)apps script|code\.gs|\bschema\b|saveapp|security filter|"
            r"script patch|source code"
        ),
    ),
)
_WRITE_ROLES = frozenset({"writer", "editor", "owner", "write"})
_READ_ROLES = frozenset({"reader", "viewer", "commenter", "read", "comment"})
_DM_TYPES = frozenset({"dm", "direct", "direct_message", "d"})
_CHANNEL_TYPES = frozenset(
    {"channel", "group", "public", "private_channel", "o", "p", "g"}
)
_DENY_ACCESS = frozenset({"deny", "denied", "disabled", "none", "never"})
_READ_DOMAINS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_MANUAL_RE, "workManuals"),
    (re.compile(r"(?i)\bquality\b|\bsip\b|品保"), "qualityStandards"),
    (re.compile(r"(?i)\bfinance\b|財務"), "financeRecords"),
    (re.compile(r"(?i)company knowledge|公司知識"), "companyKnowledge"),
    (re.compile(r"(?i)operational doc|作業指導"), "operationalDocs"),
)
_STAYS_IN_DM = frozenset({"", "this dm", "this thread", "origin thread", "here"})


@dataclass(frozen=True)
class SkipRequest:
    """One approval-request decision. Loaders fill this before the pure check."""

    requester_user_id: str
    origin_channel_id: str
    origin_channel_name: str
    requested_action: str
    required_capabilities: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    read_vs_write: str = ""
    expiry: str = ""
    owner: str = ""
    destination: str = ""
    dry_run: bool = False
    is_owner: bool = False
    chat_type: str = ""
    policy_available: bool = False
    policy: dict[str, Any] | None = None
    documents_available: bool = False
    documents: tuple[tuple[str, str], ...] = ()
    manual_grant_available: bool = True
    manual_grant: dict[str, Any] | None = None
    portal_grant_available: bool = True
    portal_grant: dict[str, Any] | None = None

    @property
    def text(self) -> str:
        return "\n".join((self.requested_action, "\n".join(self.required_capabilities)))


def _affirmative(pattern: re.Pattern[str], text: str) -> bool:
    for match in pattern.finditer(text or ""):
        window = text[max(0, match.start() - 24) : match.start()]
        if _NEGATION_RE.search(window):
            continue
        return True
    return False


def hard_stop_reason(text: str, *, grant_covers_source: bool = False) -> str | None:
    """Stable reason when the action must stay on a ticket. None when it does not."""
    for reason, pattern in _HARD_STOPS:
        if _affirmative(pattern, text):
            return reason
    if _affirmative(_SOURCE_RE, text) and not grant_covers_source:
        return "source_write_outside_grant"
    return None


def _is_recurring(text: str) -> bool:
    for match in _RECURRING_RE.finditer(text or ""):
        window = text[max(0, match.start() - 16) : match.start()]
        if _NEGATION_RE.search(window):
            continue
        return True
    return False


def standing_without_expiry(req: SkipRequest) -> bool:
    if not _is_recurring(req.text):
        return False
    return not (
        _DATE_RE.match(req.expiry.strip())
        and req.owner.strip()
        and req.destination.strip()
    )


def reversible_class(req: SkipRequest) -> str | None:
    text = req.requested_action or ""
    if _affirmative(_CREATE_RE, text):
        return "create"
    if _affirmative(_OVERWRITE_RE, text) and _affirmative(_RECOVERY_RE, text):
        return "restorable_edit"
    if _affirmative(_EDIT_RE, text) and not _affirmative(_OVERWRITE_RE, text):
        return "restorable_edit"
    mode = req.read_vs_write.strip().lower()
    if mode == "read" or _affirmative(_READ_RE, text):
        if mode != "write" and not _affirmative(_WRITE_VERB_RE, text):
            return "read"
    return None


def sender_active(req: SkipRequest) -> bool:
    if not req.policy_available or not isinstance(req.policy, dict):
        return False
    policy = req.policy
    if policy.get("found") is False:
        return False
    if policy.get("active") is not True and str(policy.get("status") or "") != "active":
        return False
    bound = str(policy.get("mattermostUserId") or "")
    if bound and bound != req.requester_user_id:
        return False
    return True


def surface_kind(req: SkipRequest) -> str:
    chat = req.chat_type.strip().lower()
    if chat in _DM_TYPES:
        return "dm"
    if chat in _CHANNEL_TYPES:
        return "channel"
    name = req.origin_channel_name.strip().lower()
    if name.startswith("dm") or "direct message" in name:
        return "dm"
    channels = (req.policy or {}).get("channels") if req.policy_available else None
    if not isinstance(channels, dict):
        return "unknown"
    entry = channels.get(req.origin_channel_id)
    if entry is None:
        return "unknown"
    access = entry.get("access") if isinstance(entry, dict) else entry
    if str(access or "").lower() in _DENY_ACCESS or not str(access or "").strip():
        return "unknown"
    return "channel"


def writes_state(req: SkipRequest) -> str:
    """allow, confirm, never, or unavailable. Unknown values are unavailable."""
    tools = (req.policy or {}).get("tools") if isinstance(req.policy, dict) else None
    if not isinstance(tools, dict):
        return "unavailable"
    value = str(tools.get("writes") or "").strip().lower()
    if not value:
        return "unavailable"
    if value == "never":
        return "never"
    if "drive-group-authorized" in value or value.startswith("allow"):
        return "allow"
    if value in {"confirm-by-admin", "confirm"}:
        return "confirm"
    return "unavailable"


def _file_ids(req: SkipRequest) -> tuple[str, ...]:
    found = list(req.document_ids)
    for match in _FILE_ID_RE.finditer(req.requested_action or ""):
        if match.group(1) not in found:
            found.append(match.group(1))
    return tuple(found)


def _file_level(req: SkipRequest) -> str | None:
    """write, read, or None. None when a named file is missing or the list is not loaded."""
    ids = _file_ids(req)
    if not ids:
        return None
    if not req.documents_available:
        return None
    levels = {file_id: level for file_id, level in req.documents}
    found = [levels.get(file_id) for file_id in ids]
    if any(level is None for level in found):
        return None
    if all(level == "write" for level in found):
        return "write"
    if all(level in {"read", "write"} for level in found):
        return "read"
    return None


def _allowish(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text or text in _DENY_ACCESS or text.startswith("deny"):
        return False
    tokens = ("read", "allow", "summar", "search", "draft", "write", "confirm", "create")
    return any(token in text for token in tokens)


def _read_in_scope(req: SkipRequest) -> bool:
    data_access = (req.policy or {}).get("dataAccess") if isinstance(req.policy, dict) else None
    if not isinstance(data_access, dict):
        return False
    matched = False
    for pattern, key in _READ_DOMAINS:
        if not _affirmative(pattern, req.requested_action or ""):
            continue
        matched = True
        if not _allowish(data_access.get(key)):
            return False
    return matched


def _grant_executes(grant: dict[str, Any] | None) -> bool:
    return isinstance(grant, dict) and grant.get("execute") is True


def target_allowed(req: SkipRequest, kind: str) -> bool:
    if _MANUAL_RE.search(req.requested_action or "") and not req.manual_grant_available:
        return False
    if _PORTAL_RE.search(req.requested_action or "") and not req.portal_grant_available:
        return False
    granted = _grant_executes(req.manual_grant) or _grant_executes(req.portal_grant)
    state = writes_state(req)
    if kind == "create":
        if _PORTAL_RE.search(req.requested_action or "") or _MANUAL_RE.search(req.requested_action or ""):
            return granted and state in {"allow", "confirm"}
        return state in {"allow", "confirm"}
    if kind == "restorable_edit":
        if state not in {"allow", "confirm"}:
            return False
        if granted:
            return True
        return _file_level(req) == "write"
    if _file_ids(req):
        return _file_level(req) in {"read", "write"}
    return _read_in_scope(req)


def _result_stays_in_dm(req: SkipRequest, kind: str) -> bool:
    """A DM skip is a read whose answer stays in that DM. A write does not."""
    if kind != "read":
        return False
    destination = req.destination.strip().lower()
    names = _STAYS_IN_DM | {
        req.origin_channel_id.strip().lower(),
        req.origin_channel_name.strip().lower(),
    }
    return destination in names


def _department(req: SkipRequest) -> tuple[str, str, str]:
    for grant in (req.manual_grant, req.portal_grant):
        if not isinstance(grant, dict):
            continue
        name = str(grant.get("departmentChannelName") or grant.get("department_channel_name") or "")
        channel_id = str(grant.get("departmentChannelId") or grant.get("department_channel_id") or "")
        message = str(grant.get("redirectEn") or "")
        if name or message:
            return name, channel_id, message
    return "", "", ""


def _redirect(req: SkipRequest) -> dict[str, Any] | None:
    name, channel_id, message = _department(req)
    if not name and not message:
        return None
    if not message:
        message = (
            f"This stays on a ticket from a DM. Ask in the department channel {name} "
            "so the result is visible there, or open a PDAPP ticket."
        )
    return {
        "status": "redirect_to_department_channel",
        "capability": "pd_one_admin_approval_request",
        "ticket_id": None,
        "reason": "dm_result_leaves_dm_or_data_not_in_scope",
        "department_channel_name": name,
        "department_channel_id": channel_id,
        "employee_message": message,
        "safety": {"no_ticket_created": True, "no_ledger_write": True},
    }


def _skip_payload(req: SkipRequest, kind: str, surface: str) -> dict[str, Any]:
    status = "dry_run_already_authorized_no_ticket" if req.dry_run else "already_authorized_no_ticket"
    where = "this channel" if surface == "channel" else "this DM"
    label = kind.replace("_", " ")
    return {
        "status": status,
        "capability": "pd_one_admin_approval_request",
        "ticket_id": None,
        "reason": f"reversible_{kind}_{surface}",
        "requester_user_id": req.requester_user_id,
        "employee_message": (
            f"This reversible {label} is already allowed for the exact sender. "
            f"Do not create a PDAPP ticket. Do the work in {where} and read it back."
        ),
        "safety": {
            "no_ticket_created": True,
            "no_ledger_write": True,
            "exact_sender_required": True,
            "hard_stops_still_ticketed": True,
        },
    }


def reversible_skip(req: SkipRequest) -> dict[str, Any] | None:
    """Return a no-ticket payload, a DM redirect, or None so the caller opens a ticket."""
    if req.is_owner:
        return None
    grant_covers_source = False
    if hard_stop_reason(req.text, grant_covers_source=grant_covers_source):
        return None
    if standing_without_expiry(req):
        return None
    kind = reversible_class(req)
    if kind is None or not sender_active(req):
        return None
    surface = surface_kind(req)
    if surface == "unknown":
        return None
    if not target_allowed(req, kind):
        return _redirect(req) if surface == "dm" else None
    if surface == "dm" and not _result_stays_in_dm(req, kind):
        return _redirect(req)
    return _skip_payload(req, kind, surface)


def _documents(policy: dict[str, Any] | None) -> tuple[bool, tuple[tuple[str, str], ...]]:
    if not isinstance(policy, dict):
        return False, ()
    workspace = policy.get("googleWorkspace")
    if not isinstance(workspace, dict) or "documentAccess" not in workspace:
        return False, ()
    access = workspace.get("documentAccess")
    docs = access.get("documents") if isinstance(access, dict) else None
    if not isinstance(docs, list):
        return False, ()
    parsed: list[tuple[str, str]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        file_id = str(doc.get("id") or doc.get("fileId") or doc.get("document_id") or "")
        role = str(doc.get("role") or doc.get("access") or "").lower()
        if role in _WRITE_ROLES:
            level = "write"
        elif role in _READ_ROLES:
            level = "read"
        else:
            continue
        if file_id:
            parsed.append((file_id, level))
    return True, tuple(parsed)


def _lookup_grant(
    mentioned: bool,
    loader: Callable[[], dict[str, Any]],
) -> tuple[bool, dict[str, Any] | None]:
    if not mentioned:
        return True, None
    try:
        result = loader()
    except (OSError, ValueError, TypeError):
        _LOG.exception("pd one approval grant unavailable")
        return False, None
    if not isinstance(result, dict):
        return False, None
    return True, result


def employee_reversible_skip_payload(
    *,
    is_owner: bool,
    requester_user_id: str,
    origin_channel_id: str,
    origin_channel_name: str,
    requested_action: str,
    required_capabilities: list[str] | None = None,
    document_ids: list[str] | None = None,
    read_vs_write: str = "",
    expiry: str = "",
    owner: str = "",
    destination: str = "",
    dry_run: bool = False,
    policy_loader: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Load the exact-sender cache and the two grant modules, then decide."""
    if is_owner:
        return None
    preview = SkipRequest(
        requester_user_id=requester_user_id,
        origin_channel_id=origin_channel_id,
        origin_channel_name=origin_channel_name,
        requested_action=requested_action,
        required_capabilities=tuple(required_capabilities or ()),
        read_vs_write=read_vs_write,
    )
    if hard_stop_reason(preview.text) or reversible_class(preview) is None:
        return None
    loader = policy_loader or load_user_policy
    try:
        policy = loader(requester_user_id)
    except (OSError, ValueError, TypeError):
        _LOG.exception("pd one exact-sender policy unavailable")
        policy = None
    policy_available = isinstance(policy, dict)
    documents_available, documents = _documents(policy if policy_available else None)
    surface = surface_kind(
        SkipRequest(
            requester_user_id=requester_user_id,
            origin_channel_id=origin_channel_id,
            origin_channel_name=origin_channel_name,
            requested_action=requested_action,
            policy_available=policy_available,
            policy=policy if policy_available else None,
        )
    )
    chat = surface if surface in {"dm", "channel"} else ""
    manual_available, manual = _lookup_grant(
        bool(_MANUAL_RE.search(requested_action or "")),
        lambda: authorize_manual(
            mattermost_user_id=requester_user_id,
            channel_id=origin_channel_id,
            chat_type=chat or "channel",
        ),
    )
    portal_available, portal = _lookup_grant(
        bool(_PORTAL_RE.search(requested_action or "")),
        lambda: authorize_portal(
            mattermost_user_id=requester_user_id,
            channel_id=origin_channel_id,
        ),
    )
    return reversible_skip(
        SkipRequest(
            requester_user_id=requester_user_id,
            origin_channel_id=origin_channel_id,
            origin_channel_name=origin_channel_name,
            requested_action=requested_action,
            required_capabilities=tuple(required_capabilities or ()),
            document_ids=tuple(document_ids or ()),
            read_vs_write=read_vs_write,
            expiry=expiry,
            owner=owner,
            destination=destination,
            dry_run=dry_run,
            is_owner=False,
            chat_type=chat,
            policy_available=policy_available,
            policy=policy if policy_available else None,
            documents_available=documents_available,
            documents=documents,
            manual_grant_available=manual_available,
            manual_grant=manual,
            portal_grant_available=portal_available,
            portal_grant=portal,
        )
    )
