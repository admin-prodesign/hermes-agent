"""Parity classification for every ``pdone_safe_ops`` tool.

A non-admin portal turn may call a tool only when this table names it.
``open`` tools take no local path. ``confined`` tools have every listed path
parameter rewritten into the session roots. ``refused`` tools stay off for
non-admins. A catalog name missing from this table is refused.
"""

from __future__ import annotations

# Local path parameters, from each MCP wrapper signature. UNC share paths are
# not listed: those tools authorize the bound requester against the share.
CONFINED_PATHS: dict[str, tuple[str, ...]] = {
    "pd_one_cached_sheet_json_search": ("input_path",),
    "pd_one_cached_dest_rest_count": ("input_path",),
    "pd_one_sheets_batch_update": ("data_json", "receipt"),
    "pd_one_bounded_sheet_cell_write": ("bind_json", "receipt"),
    "pd_one_sheets_append": ("values_json", "receipt"),
    "pd_one_sheets_header_update_row": ("values_json", "receipt"),
    "pd_one_google_docs_document_ops": ("inspect_receipt_path",),
    "pd_one_python_cad_stack_status": ("input_path", "second_input_path"),
    "pd_one_step_geometry_inspect": ("input_path",),
    "pd_one_step_printability_analyze": ("input_path",),
    "pd_one_hermes_result_messages_summary": ("result_path",),
    "pd_one_json_artifact_inspect": ("input_paths",),
    "pd_one_local_file_search": ("paths",),
    "apps_script_project_ops": ("staged_source_path",),
    "pd_one_appsheet_definition_apply_approved": ("patch_envelope_path",),
    "pd_one_legacy_xls_inspect": ("input_path",),
    "pd_one_xlsx_workbook_inspect": ("input_paths", "preview_input"),
    "pd_one_doc_extract": ("input_path",),
    "pd_one_office_file_ops": ("input_path", "output_path", "spec_path"),
    "pd_one_pptx_inspect": ("input_path",),
    "pd_one_pptx_ooxml_text_inspect": ("input_path",),
    "pd_one_artifact_base64_encode": ("input_path",),
    "pd_one_video_frame_sample": ("input_path",),
    "pd_one_local_video_compose": ("inputs", "output_path"),
    "pd_one_origin_thread_media_deliver": ("file_path",),
    "pd_one_artifact_identity_inventory": ("root",),
    "pd_one_3mf_slicer_inspect": ("input_path",),
    "pd_one_svg_artifact_inspect": ("input_path",),
    "pd_one_svg_embed_image": ("input_path",),
    "pd_one_docx_inspect": ("input_path",),
    "pd_one_docx_body_xml_inspect": ("input_path",),
    "pd_one_docx_table_structure": ("input_path",),
    "pd_one_docx_layout_patch": ("input_path", "output_path"),
    "pd_one_docx_table_search": ("input_path",),
    "pd_one_doc_detect_format": ("input_path",),
    "pd_one_doc_build_artifact": ("spec_path", "output_path"),
    "pd_one_local_artifact_copy": ("input_path", "output_path"),
    "pd_one_json_html_artifact_build": ("spec_path", "output_path"),
    "pd_one_office_html_to_docx": ("input_path", "output_path"),
    "pd_one_ecrn_docx_unique_text_patch": ("input_path", "output_path"),
    "pd_one_docx_exact_text_patch": ("input_path", "output_path"),
    "pd_one_pptx_exact_text_patch": ("input_path", "output_path"),
    "pd_one_pptx": ("source_path", "output_path", "spec", "input_path", "usage_path"),
    "pd_one_pptx_company_convert": ("source_path", "output_path", "artifacts_dir"),
    "pd_one_pptx_from_template": ("template_path", "source_path", "output_path"),
    "pd_one_office_docprops_inspect": ("input_path",),
    "pd_one_office_visual_qa": ("input_path", "output_dir"),
    "pd_one_office_deb_contents": ("package_path",),
    "pd_one_office_convert_to_pdf": ("input_path", "output_path"),
    "pd_one_typhoon_automation": ("fixture",),
}

# Non-admins cannot confine these: they mutate the host, decide approvals, or
# write a shared profile path that is not a session argument.
REFUSED_NON_ADMIN: frozenset[str] = frozenset({
    "call_function_twin",
    "pd_one_gateway_restart",
    "pd_one_python_docx_dependency_repair",
    "pd_one_admin_approval_decide",
    "pd_one_sip_thread_index_build",
    "pd_one_item_number_local_fixture_copy",
    "pd_one_equipment_workbook_build",
    "pd_one_item_number_xlsx_compiler",
    "pd_one_item_number_windows_excel_qa",
    "worker_scheduling_apps_script_patch",
})

OPEN_TOOLS: frozenset[str] = frozenset({
    "pd_one_capability_registry",
    "pd_one_sheets_get_range",
    "pd_one_google_drive_parent_chain",
    "pd_one_google_drive_search_files",
    "pd_one_dangerous_command_audit",
    "pd_one_ecrn_approval_pilot_status",
    "pd_one_ecrn_approval_pilot_check",
    "pd_one_google_group_members",
    "pd_one_google_group_owner_enforcement",
    "pd_one_google_docs_metadata_inspect",
    "pd_one_google_group_change_apply",
    "pd_one_smb_unc_content_search",
    "pd_one_sqlsrv_windows_acl_read",
    "pd_one_unc_docx_table",
    "pd_one_google_group_change_dry_run",
    "pd_one_auth_browser_status",
    "pd_one_sysstat_summary",
    "pd_one_numeric_summary",
    "pd_one_text_metrics",
    "pd_one_disk_space_summary",
    "pd_one_local_process_listener_inspect",
    "pd_one_user_process_snapshot",
    "pd_one_python_package_dry_run",
    "pd_one_python_media_stack_status",
    "pd_one_cad_runtime_status",
    "pd_one_timezone_snapshot",
    "pd_one_protected_portal_origin_probe",
    "pd_one_timestamp_to_epoch",
    "pd_one_epoch_milliseconds_to_iso",
    "pd_one_sheets_serial_column_convert",
    "pd_one_ollama_embedding_triage",
    "pd_one_ollama_embedding_watchdog_triage",
    "pd_one_mattermost_channel_lookup",
    "pd_one_mattermost_channel_post_audit",
    "pd_one_admin_alert_source_audit",
    "pd_one_mattermost_channel_setup",
    "pd_one_mattermost_channel_create",
    "pd_one_mattermost_channel_member_add",
    "pd_one_admin_approval_request",
    "pd_one_admin_approval_list_open",
    "pd_one_approval_ticket_status",
    "pd_one_admin_approval_kanban_status",
    "pd_one_mattermost_member_search",
    "pd_one_mattermost_thread_move",
    "pd_one_yammer_archive_search",
    "pd_one_policy_change_dry_run",
    "appsheet_record_ops",
    "pd_one_appsheet_hr_employee_patch",
    "pd_one_appsheet_table_probe",
    "pd_one_appsheet_user_access",
    "pd_one_appsheet_incident_morning_briefing_qa",
    "pd_one_appsheet_definition_inspect",
    "pd_one_item_number_render_qa_status",
    "pd_one_item_number_historical_sample_summary",
    "pd_one_sip_thread_index_audit",
    "pd_one_office_toolchain_status",
    "pd_one_item_number_workflow_check",
    "pd_one_employee_watch",
    "pd_one_drive_acl_authorize",
    "pd_one_portal_module_change_authorize",
    "pd_one_work_manual_change_authorize",
    "pd_one_appsheet_row_get",
})

# Caller identity the Hermes process overwrites when the schema declares it.
IDENTITY_PARAMS: frozenset[str] = frozenset({
    "requester_user_id", "sender_id", "requester_id", "user_id",
})

# Ticket parameters. A value is kept only when the ledger names the bound requester.
TICKET_PARAMS: frozenset[str] = frozenset({"ticket_id", "approval_ticket_id"})

# Origin fields bound to the employee's real Mattermost DM. A model value is replaced.
ORIGIN_PARAMS: frozenset[str] = frozenset({
    "origin_channel_id", "origin_root_id", "origin_post_id", "origin_channel_name",
})

# Authorization claims a portal turn cannot verify. Presence refuses the call.
UNVERIFIED_CLAIM_PARAMS: frozenset[str] = frozenset({
    "authorizing_post_id", "decision_post_id", "mm_post_id",
})

# channel_id values that authorize the call rather than naming an action target.
CONTEXT_CHANNEL_TOOLS: frozenset[str] = frozenset({
    "pd_one_google_docs_document_ops",
    "pd_one_portal_module_change_authorize",
    "pd_one_work_manual_change_authorize",
    "pd_one_origin_thread_media_deliver",
    "pd_one_mattermost_channel_post_audit",
    "pd_one_mattermost_channel_setup",
})

# Built-in tools and the path parameters confinement rewrites.
BUILTIN_PATHS: dict[str, tuple[str, ...]] = {
    "read_file": ("path",),
    "write_file": ("path",),
    "patch": ("path",),
    "search_files": ("path",),
    "vision_analyze": ("image_path", "image_url"),
    "video_analyze": ("video_url", "video_path", "path"),
    "image_generate": ("output_path",),
    "text_to_speech": ("output_path",),
    "desktop_project": ("path",),
    "kanban_create": ("workspace_path",),
    "terminal": ("workdir",),
    "cronjob": ("workdir",),
    "cronjob_manage": ("workdir",),
    "worker_scheduling_execute": ("output_dir",),
}

# Schema names that look like paths but are not host files.
BUILTIN_NON_PATHS: dict[str, tuple[str, ...]] = {
    "skill_view": ("file_path",),
    "kanban_attach": ("filename",),
    "kanban_attach_url": ("filename",),
    "portal_artifact_read": ("path",),
    "portal_artifact_write": ("path",),
    "portal_artifact_edit": ("path",),
    "session_search": ("profile",),
    "computer_use": ("direction",),
    "video_generate": ("aspect_ratio",),
}

BUILTIN_URL_TOOLS: frozenset[str] = frozenset({
    "web_extract", "web_search",
})


def bare_tool_name(name: str) -> str:
    text = str(name or "").strip()
    if text.startswith("mcp__"):
        parts = text.split("__")
        return parts[-1] if parts else text
    return text.split(".")[-1]


def mcp_server_name(name: str) -> str:
    text = str(name or "")
    if not text.startswith("mcp__"):
        return ""
    parts = text.split("__")
    return parts[1] if len(parts) >= 3 else ""


def safe_ops_class(name: str) -> str:
    """``open``, ``confined``, ``refused``, or ``unclassified``."""
    bare = bare_tool_name(name)
    if bare in REFUSED_NON_ADMIN:
        return "refused"
    if bare in CONFINED_PATHS:
        return "confined"
    if bare in OPEN_TOOLS:
        return "open"
    return "unclassified"


def classified_catalog_names() -> frozenset[str]:
    return frozenset(CONFINED_PATHS) | REFUSED_NON_ADMIN | OPEN_TOOLS
