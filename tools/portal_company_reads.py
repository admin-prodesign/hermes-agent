"""In-process, caller-bound company reads for scoped portal turns.

These reads do not call the profile MCP server. The live stdio server may be an
older pinned release that does not receive the portal caller, and the current
Sheets MCP wrapper does not pass a requester, so Drive ACL is skipped. This
module fixes the Mattermost id from the bound caller, checks Drive ACL in this
process, and fails closed when that check cannot be shown to allow the read.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from typing import Any, Callable, Optional

from tools.portal_allowlist import company_reads_enabled, reject_model_identity
from tools.registry import registry

logger = logging.getLogger(__name__)

AuthorizeFn = Callable[..., dict[str, Any]]
SheetsFn = Callable[[str, str], dict[str, Any]]

_authorize_impl: Optional[AuthorizeFn] = None
_sheets_impl: Optional[SheetsFn] = None


def set_portal_company_read_backends(
    *, authorize: Optional[AuthorizeFn] = None, sheets: Optional[SheetsFn] = None,
) -> None:
    """Test seam. Production leaves both unset and uses the in-process helpers."""
    global _authorize_impl, _sheets_impl
    _authorize_impl = authorize
    _sheets_impl = sheets


def portal_company_reads_available() -> bool:
    return company_reads_enabled()


def _deny(reason: str) -> str:
    return json.dumps({"success": False, "status": "denied", "error": reason}, ensure_ascii=False)


def _bound_mattermost_id() -> str:
    from gateway.platforms.api_server_portal_identity import current_caller  # health: allow PLC0415 -- portal identity imports tool modules
    caller = current_caller()
    if caller is None:
        return ""
    return str(caller.mattermost_user_id or "").strip()


def _authorize(file_id: str, mattermost_user_id: str) -> dict[str, Any]:
    if _authorize_impl is not None:
        return _authorize_impl(file_id, mattermost_user_id=mattermost_user_id)
    from tools.pd_one_ops.drive_acl_authorize import authorize, public_view  # health: allow PLC0415 -- Drive helper is only needed for a live company read
    return public_view(authorize(file_id, mattermost_user_id=mattermost_user_id), redact=True)


def _read_sheet(spreadsheet_id: str, cell_range: str) -> dict[str, Any]:
    if _sheets_impl is not None:
        return _sheets_impl(spreadsheet_id, cell_range)
    from tools.pd_one_ops.pd_one_safe_ops_part0 import SHEETS_SAFE_OPS  # health: allow PLC0415 -- sheets helper is only needed for a live company read
    helper = SHEETS_SAFE_OPS()
    if not helper.exists():
        raise RuntimeError("sheets helper missing")
    proc = subprocess.run(
        [sys.executable, str(helper), "get", spreadsheet_id, cell_range, "--print-values"],
        check=False, text=True, encoding="utf-8", errors="replace",
        capture_output=True, timeout=150, stdin=subprocess.DEVNULL, shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("sheets read failed")
    data = json.loads(proc.stdout or "{}")
    if not isinstance(data, dict):
        raise RuntimeError("sheets read returned invalid JSON")
    return data


def portal_sheets_get_range(spreadsheet_id: str, range: str, args: Optional[dict[str, Any]] = None) -> str:
    if not portal_company_reads_available():
        return _deny("portal company reads are off")
    identity_error = reject_model_identity(args or {})
    if identity_error:
        return _deny(identity_error)
    mattermost_id = _bound_mattermost_id()
    if not mattermost_id:
        return _deny("caller has no resolved Mattermost id")
    file_id = str(spreadsheet_id or "").strip()
    cell_range = str(range or "").strip()
    if not file_id or not cell_range or len(cell_range) > 240:
        return _deny("spreadsheet id and a range of at most 240 characters are required")
    try:
        receipt = _authorize(file_id, mattermost_id)
    except Exception:
        logger.exception("portal sheets Drive ACL check failed")
        return _deny("drive ACL check failed")
    if not isinstance(receipt, dict) or not receipt.get("canRead"):
        reason = ""
        if isinstance(receipt, dict):
            reason = str(receipt.get("reason") or "")
        return _deny(reason or "drive ACL denied read")
    try:
        data = _read_sheet(file_id, cell_range)
    except Exception:
        logger.exception("portal sheets read failed")
        return _deny("sheets read failed")
    return json.dumps({
        "success": True,
        "capability": "portal_sheets_get_range",
        "spreadsheet_id": file_id,
        "range": cell_range,
        "data": data,
    }, ensure_ascii=False)


registry.register(
    name="portal_sheets_get_range", toolset="portal_company_reads",
    schema={
        "name": "portal_sheets_get_range",
        "description": (
            "Read a bounded Google Sheets range after a Drive ACL check for the "
            "bound portal caller. Identity comes from the server, not from arguments."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "spreadsheet_id": {"type": "string"},
                "range": {"type": "string"},
            },
            "required": ["spreadsheet_id", "range"],
        },
    },
    handler=lambda args, **kw: portal_sheets_get_range(
        str((args or {}).get("spreadsheet_id") or ""),
        str((args or {}).get("range") or ""),
        args if isinstance(args, dict) else {},
    ),
    check_fn=portal_company_reads_available,
)
