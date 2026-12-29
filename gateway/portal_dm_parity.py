"""Opt-in portal turns that match the employee's Mattermost DM.

Off by default. Strict portal mode from the isolation branch stays in force
until ``platforms.api_server.pd_one_portal_dm_parity`` is on. Parity fails
closed unless the host sender and context gates are loaded and declare that
they cover portal turns.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional

_STREAM_SEEN: ContextVar[str] = ContextVar("portal_stream_seen", default="")
_STREAM_SENT: ContextVar[str] = ContextVar("portal_stream_sent", default="")

logger = logging.getLogger(__name__)

PARITY_KEY = "pd_one_portal_dm_parity"
SHARED_READ_KEY = "pd_one_portal_shared_read_roots"
REQUIRED_GATES = ("pd_one_sender_tool_gate", "pd_one_context_delegation_gate")
_TRUE = frozenset({"1", "true", "yes", "on"})
_EXECUTION_TOOLS = frozenset({
    "terminal", "process", "process_manage", "execute_code",
    "cronjob", "cronjob_manage", "computer_use",
})
_BLOCKED_MCP_SERVERS = frozenset({
    "blender", "freecad_spkane", "freecad_neka", "craft-anything",
    "craft_anything", "cad_report",
})
_ADMIN_ROLES = frozenset({"admin"})


def parity_withholds_always() -> bool:
    """A parity portal turn never writes a profile-wide always grant."""
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        return True
    return scope is not None and bool(scope.parity)


def parity_enabled(user_config: Optional[dict[str, Any]] = None) -> bool:
    """True when the served profile opts into DM parity."""
    raw = user_config
    if raw is None:
        try:
            from hermes_cli.config import load_config
            loaded = load_config()
            raw = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, TypeError):
            logger.debug("portal parity switch unreadable", exc_info=True)
            return False
    extra = _api_server_extra(raw if isinstance(raw, dict) else {})
    value = extra.get(PARITY_KEY)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE


def shared_read_roots(user_config: Optional[dict[str, Any]] = None) -> tuple[Path, ...]:
    """Operator-configured shared read-only roots. Default none."""
    raw = user_config if isinstance(user_config, dict) else {}
    if user_config is None:
        try:
            from hermes_cli.config import load_config
            loaded = load_config()
            raw = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, TypeError):
            return ()
    value = _api_server_extra(raw).get(SHARED_READ_KEY) or []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return ()
    roots = []
    for item in value:
        text = str(item or "").strip()
        if text:
            roots.append(Path(text).expanduser())
    return tuple(roots)


def parity_gates_ready() -> bool:
    """True when both host gates are loaded and cover portal turns."""
    try:
        from hermes_cli.plugins import get_plugin_manager
        plugins = get_plugin_manager()._plugins
    except Exception:
        logger.debug("portal parity gate lookup failed", exc_info=True)
        return False
    for name in REQUIRED_GATES:
        plugin = plugins.get(name)
        module = getattr(plugin, "module", None) if plugin is not None else None
        if (plugin is None or getattr(plugin, "error", None) or not getattr(plugin, "enabled", False)
                or module is None or not getattr(module, "covers_portal_dm_turns", False)):
            return False
    return True


def sender_is_admin(user_id: str) -> bool:
    """Admin from the policy cache. A missing or inactive entry is not admin."""
    user_id = str(user_id or "").strip()
    if not user_id or "/" in user_id or "\\" in user_id:
        return False
    try:
        from gateway.platforms.api_server_portal_identity import (
            load_portal_settings_from_config, load_user_policy)
        from hermes_cli.config import load_config
        loaded = load_config()
        settings = load_portal_settings_from_config(loaded if isinstance(loaded, dict) else {})
        policy = load_user_policy(settings, user_id)
    except Exception:
        logger.debug("portal parity admin lookup failed", exc_info=True)
        return False
    if not policy.get("found") or policy.get("active") is False:
        return False
    roles = {str(role).strip().lower() for role in (policy.get("roles") or [])}
    scopes = {str(scope).strip().lower() for scope in (policy.get("safeScopes") or [])}
    return bool((roles | scopes) & _ADMIN_ROLES)


_LOCAL_PATH_MCP = frozenset({
    "pd_one_local_file_search", "pd_one_legacy_xls_inspect", "pd_one_xlsx_workbook_inspect",
    "pd_one_office_docprops_inspect", "pd_one_office_visual_qa", "pd_one_doc_extract",
    "pd_one_office_file_ops", "pd_one_pptx_inspect", "pd_one_artifact_base64_encode",
    "pd_one_local_artifact_copy", "pd_one_json_artifact_inspect", "pd_one_video_frame_sample",
    "pd_one_svg_artifact_inspect", "pd_one_svg_embed_image", "pd_one_3mf_slicer_inspect",
    "pd_one_office_convert_to_pdf", "pd_one_step_geometry_inspect",
    "pd_one_step_printability_analyze", "pd_one_docx_inspect", "pd_one_docx_body_xml_inspect",
    "pd_one_docx_table_structure", "pd_one_docx_layout_patch", "pd_one_docx_table_search",
    "pd_one_doc_detect_format", "pd_one_doc_build_artifact", "pd_one_json_html_artifact_build",
    "pd_one_office_html_to_docx", "pd_one_pptx", "pd_one_pptx_company_convert",
    "pd_one_pptx_from_template", "call_function_twin",
})
_BLOCKED_TOOLSETS = frozenset({
    "blender", "freecad_spkane", "freecad_neka", "craft-anything", "craft_anything",
    "cad_report", "mcp-blender", "mcp-freecad_spkane", "mcp-freecad_neka",
    "mcp-craft-anything", "mcp-craft_anything", "mcp-cad_report", "memory", "honcho",
})


def local_path_mcp_tool(name: str) -> bool:
    """True when a company MCP tool reads or writes a local path."""
    return str(name or "").strip() in _LOCAL_PATH_MCP


def parity_toolsets(user_config: dict[str, Any], user_id: str) -> list[str]:
    """Mattermost toolsets plus reviewed PD One extensions, minus parity blocks."""
    from gateway.pd_one_channel_scopes import scoped_toolsets
    from tools.toolsets import _get_platform_tools

    names = scoped_toolsets(
        sorted(_get_platform_tools(user_config, "mattermost")), {"agent_id": "portal-dm"})
    admin = sender_is_admin(user_id)
    kept = []
    for name in names:
        if name in {"memory", "honcho"}:
            continue
        if not admin and name in _BLOCKED_TOOLSETS:
            continue
        kept.append(name)
    return kept


def parity_tool_refusal(tool_name: str, agent: Any = None) -> Optional[str]:
    """Core refusal for a parity portal turn. ``None`` leaves the call alone."""
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
    from tools.pd_one_safe_ops_class import mcp_server_name, safe_ops_class

    try:
        scope = active_portal_scope(agent)
    except PortalScopeMissing:
        return f"{str(tool_name or '').strip() or 'tool'} is not available on this portal turn"
    if scope is None or not scope.parity:
        return None
    name = str(tool_name or "").strip()
    bare = name.split(".")[-1]
    if bare in {"portal_sheets_get_range"} or name == "portal_sheets_get_range":
        return "portal_sheets_get_range is not used on a parity portal turn"
    server = mcp_server_name(name) or _mcp_server(name)
    admin = sender_is_admin(scope.mattermost_user_id)
    if server and server != "pdone_safe_ops" and not admin:
        return f"{name} is not available to this portal sender"
    if server == "pdone_safe_ops" and not admin and safe_ops_class(name) in {"refused", "unclassified"}:
        return f"{name} is not available to this portal sender"
    if server in _BLOCKED_MCP_SERVERS and not admin:
        return f"{name} is not available to this portal sender"
    tool = bare.split("__")[-1] if bare.startswith("mcp__") else bare
    if tool in _EXECUTION_TOOLS or bare in _EXECUTION_TOOLS:
        if tool in {"cronjob", "cronjob_manage"} or bare in {"cronjob", "cronjob_manage"}:
            return "cron is not available on a portal turn"
        if not admin:
            return f"{name} is not available to this portal sender"
    if tool == "skill_manage" and not admin:
        return "skill writes are not available to this portal sender"
    if not admin and tool in {"worker_scheduling_execute", "worker_scheduling"}:
        return f"{name} is not available to this portal sender"
    if tool == "memory":
        return "memory is not available on a portal turn"
    if not admin and (tool == "call_function_twin" or bare == "call_function_twin"):
        return f"{name} is not available to this portal sender"
    return None


def parity_turn_instruction(artifact_root: Path, scratch_root: Path) -> str:
    return (
        "[PD One portal DM parity]\n"
        "This chat is the employee's Mattermost DM with PD One. "
        "Write session files under the artifact directory "
        f"{artifact_root} or the session scratch directory {scratch_root}. "
        "Do not read another employee's files, secrets, or host config."
    )


def portal_stream_delta(delta: str) -> str:
    """Filter one streamed delta against the text already seen on this turn."""
    combined = _STREAM_SEEN.get() + str(delta or "")
    filtered = portal_outbound_text(combined)
    _STREAM_SEEN.set(combined)
    emitted = _STREAM_SENT.get()
    piece = filtered.removeprefix(emitted)
    _STREAM_SENT.set(filtered)
    return piece


def portal_stream_text(run: Any, delta: str) -> str:
    """Filter a run delta. *run* is unused; the turn context holds the cumulative text."""
    del run
    return portal_stream_delta(delta)


def portal_outbound_text(text: str) -> str:
    """Apply the DM private-HR filter and drop MEDIA paths this turn cannot deliver."""
    filtered = portal_private_hr_text(text)
    from gateway.portal_turn_scope import PortalScopeMissing, active_portal_scope
    try:
        scope = active_portal_scope()
    except PortalScopeMissing:
        scope = None
        parity = True
    else:
        parity = scope is not None and bool(scope.parity)
    if not parity or not filtered or "MEDIA:" not in filtered:
        return filtered
    from gateway.platforms.base import MEDIA_TAG_CLEANUP_RE, validate_media_delivery_path

    def _keep(match: Any) -> str:
        raw = str(match.group("path") or "").strip().strip("`\"'")
        return match.group(0) if validate_media_delivery_path(raw) else ""

    return MEDIA_TAG_CLEANUP_RE.sub(_keep, filtered)


def portal_private_hr_text(text: str) -> str:
    """Keep a parity portal reply under the same private-HR rule as a DM."""
    from gateway.pd_one_dm_identity import current_dm_authority
    from tools.pd_one_hr_fields import filter_private_hr_text, text_has_private_hr_markers
    from tools.pd_one_safe_ops import session_destination_allows_private_hr

    authority = current_dm_authority()
    if authority is None or not authority.parity or not text_has_private_hr_markers(text):
        return text
    return filter_private_hr_text(
        text, hr_only=session_destination_allows_private_hr(), chat_id=authority.chat_id)


def _mcp_server(name: str) -> str:
    text = str(name or "")
    if not text.startswith("mcp__"):
        return ""
    parts = text.split("__")
    return parts[1] if len(parts) >= 3 else ""


def _api_server_extra(raw: dict[str, Any]) -> dict[str, Any]:
    from tools.portal_allowlist import _api_server_extra as extra_of
    return extra_of(raw)
