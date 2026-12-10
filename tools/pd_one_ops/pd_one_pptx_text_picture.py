"""Text-plus-picture company convert: per-picture classify, keep photographs or rebuild natively."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

from tools.pd_one_ops.pd_one_pptx_company_convert import (
    _reflow_stage,
    _restore_charts_from_source,
    repair_company_presentation,
)
from tools.pd_one_ops.pd_one_pptx_ops import save_presentation


def picture_sort_keys(shapes: Any) -> list[tuple[int, int]]:
    pictures = [shape for shape in shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
    pictures.sort(key=lambda shape: (int(shape.top), int(shape.left)))
    return [(int(shape.top), int(shape.left)) for shape in pictures]


def picture_blob_hashes_sorted(shapes: Any) -> list[str]:
    import hashlib

    pictures = [shape for shape in shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
    pictures.sort(key=lambda shape: (int(shape.top), int(shape.left)))
    digests: list[str] = []
    for shape in pictures:
        blob = getattr(shape, 'image', None)
        raw = blob.blob if blob is not None else b''
        digests.append(hashlib.sha256(raw).hexdigest())
    return digests


def _shape_is_title(shape: Any) -> bool:
    if not getattr(shape, 'is_placeholder', False):
        return False
    ph = shape.placeholder_format.type
    return ph in {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}


def _text_boxes(slide: Any) -> list[Any]:
    boxes: list[Any] = []
    for shape in slide.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            continue
        if _shape_is_title(shape):
            boxes.append(shape)
            continue
        if getattr(shape, 'has_text_frame', False) and (shape.text_frame.text or '').strip():
            boxes.append(shape)
    return boxes


def _overlap(a_left: int, a_top: int, a_w: int, a_h: int, b_left: int, b_top: int, b_w: int, b_h: int) -> bool:
    return not (
        a_left + a_w <= b_left
        or b_left + b_w <= a_left
        or a_top + a_h <= b_top
        or b_top + b_h <= a_top
    )


def _footer_top(slide_height: int) -> int:
    return int(slide_height * 0.9)


def _contain_fit_resize(shape: Any, *, max_width: int, max_height: int) -> None:
    width = int(shape.width)
    height = int(shape.height)
    if width <= 0 or height <= 0:
        return
    scale = min(max_width / width, max_height / height, 1.0)
    if scale == 1.0:
        return
    shape.width = max(1, int(width * scale))
    shape.height = max(1, int(height * scale))


def nudge_slide_pictures(slide: Any, *, slide_width: int, slide_height: int) -> dict[str, Any]:
    """Nudge pictures to clear text/footer overlap without changing top-then-left order."""
    before_order = picture_sort_keys(slide.shapes)
    pictures = [shape for shape in slide.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE]
    pictures.sort(key=lambda shape: (int(shape.top), int(shape.left)))
    original_boxes = [
        (int(shape.left), int(shape.top), int(shape.width), int(shape.height)) for shape in pictures
    ]
    text_boxes = _text_boxes(slide)
    footer_y = _footer_top(slide_height)
    nudged = 0
    for shape in pictures:
        original = (int(shape.left), int(shape.top), int(shape.width), int(shape.height))
        left, top, width, height = original
        if top + height > footer_y:
            top = max(0, footer_y - height - 40000)
        for text_shape in text_boxes:
            if _overlap(left, top, width, height, int(text_shape.left), int(text_shape.top), int(text_shape.width), int(text_shape.height)):
                candidate_top = int(text_shape.top) + int(text_shape.height) + 40000
                if candidate_top + height <= footer_y:
                    top = candidate_top
        if left + width > slide_width:
            left = max(0, slide_width - width)
        if top < 0:
            top = 0
        shape.left = left
        shape.top = top
        _contain_fit_resize(shape, max_width=slide_width - left, max_height=footer_y - top)
        if (int(shape.left), int(shape.top)) != (original[0], original[1]):
            nudged += 1
    after_order = picture_sort_keys(slide.shapes)
    if before_order != after_order:
        for shape, (o_left, o_top, o_w, o_h) in zip(pictures, original_boxes):
            shape.left = o_left
            shape.top = o_top
            shape.width = o_w
            shape.height = o_h
        return {'nudged': 0, 'order_preserved': False, 'before': before_order, 'after': after_order}
    return {'nudged': nudged, 'order_preserved': True, 'before': before_order, 'after': after_order}


def convert_text_plus_pictures(
    *,
    source: Path,
    template: Path,
    output: Path,
    source_slide_count: int,
    classify_call_fn: Any | None = None,
    read_call_fn: Any | None = None,
    usage_path: Path | None = None,
) -> dict[str, Any]:
    from pptx import Presentation

    from tools.pd_one_ops.pd_one_pptx_picture_class import (
        graft_native_from_spec,
        picture_png_bytes,
        run_classify_picture,
        sorted_picture_shapes,
    )
    from tools.pd_one_ops.pd_one_pptx_picture_read import (
        PICTURE_READ_JOB_CAP,
        read_slide_spec_once,
        should_start_next_slide_read,
        usage_total_tokens,
    )

    fd, tmp_name = tempfile.mkstemp(prefix=f'.{output.stem}-tp-', suffix='.pptx', dir=str(output.parent))
    os.close(fd)
    staged = Path(tmp_name)
    usage_file = usage_path
    if usage_file is None:
        usage_file = output.parent / f'.{output.stem}-picture-read-usage.jsonl'
    picture_rows: list[dict[str, Any]] = []
    converted_slides: set[int] = set()
    tokens_used = 0
    try:
        reflow_meta = _reflow_stage(source, template, staged)
        prs = Presentation(str(staged))
        nudge_rows: list[dict[str, Any]] = []
        slide_width = int(prs.slide_width)
        slide_height = int(prs.slide_height)
        for slide_number, slide in enumerate(prs.slides, start=1):
            pending_grafts: list[tuple[Any, dict[str, Any]]] = []
            shapes = sorted_picture_shapes(slide)
            for picture_number, shape in enumerate(shapes, start=1):
                if not should_start_next_slide_read(usage_file, job_cap=PICTURE_READ_JOB_CAP):
                    picture_rows.append(
                        {
                            'slide_index': slide_number,
                            'picture_index': picture_number,
                            'status': 'skipped',
                            'reason': 'job_cap_reached',
                        }
                    )
                    continue
                png_bytes = picture_png_bytes(shape)
                class_result = run_classify_picture(
                    slide_index=slide_number,
                    picture_index=picture_number,
                    png_bytes=png_bytes,
                    usage_path=str(usage_file),
                    call_fn=classify_call_fn,
                )
                slide_tokens = int(class_result.get('picture_read_tokens') or 0)
                tokens_used += slide_tokens
                if class_result.get('status') != 'ok':
                    picture_rows.append(
                        {
                            'slide_index': slide_number,
                            'picture_index': picture_number,
                            'status': 'blocked',
                            'blocker': class_result.get('blocker'),
                            'picture_read_tokens': slide_tokens,
                        }
                    )
                    continue
                classification = class_result.get('classification') or {}
                disposition = classification.get('disposition')
                row = {
                    'slide_index': slide_number,
                    'picture_index': picture_number,
                    'pixel_class': classification.get('pixel_class'),
                    'disposition': disposition,
                    'picture_read_tokens': slide_tokens,
                }
                if disposition == 'keep':
                    row['status'] = 'kept'
                    picture_rows.append(row)
                    continue
                if not should_start_next_slide_read(usage_file, job_cap=PICTURE_READ_JOB_CAP):
                    row['status'] = 'blocked'
                    row['reason'] = 'job_cap_before_read'
                    picture_rows.append(row)
                    continue
                spec, read_tokens, read_err = read_slide_spec_once(
                    slide_index=slide_number,
                    png_bytes=png_bytes,
                    call_fn=read_call_fn,
                )
                tokens_used += read_tokens
                if usage_file.is_file():
                    from tools.pd_one_ops.pd_one_pptx_picture_read import append_usage_row

                    before = usage_total_tokens(usage_file) - read_tokens
                    append_usage_row(
                        usage_file,
                        {
                            'kind': 'picture_spec',
                            'slide_index': slide_number,
                            'picture_index': picture_number,
                            'total_tokens': read_tokens,
                            'status': 'ok' if spec else 'failed',
                            'error': read_err,
                            'job_total_before': max(before, 0),
                            'job_total_after': usage_total_tokens(usage_file),
                        },
                    )
                if spec is None:
                    row['status'] = 'kept'
                    row['read_error'] = read_err
                    row['reason'] = 'read_failed_keep_picture'
                    picture_rows.append(row)
                    continue
                pending_grafts.append((shape, spec))
                row['status'] = 'converted'
                row['spec_title'] = spec.get('title')
                picture_rows.append(row)
            if pending_grafts:
                converted_slides.add(slide_number)
            for shape, spec in reversed(pending_grafts):
                graft_native_from_spec(slide, shape, spec, merge_body=True)
            nudge_rows.append(
                nudge_slide_pictures(slide, slide_width=slide_width, slide_height=slide_height)
            )
        repair_meta = repair_company_presentation(
            prs,
            source_slide_count=source_slide_count,
            source=source,
            skip_title_restore_slides=converted_slides,
        )
        save_receipt = save_presentation(prs, output)
        chart_restore = _restore_charts_from_source(source, output)
    finally:
        staged.unlink(missing_ok=True)
    return {
        'reflow': reflow_meta,
        'repair': repair_meta,
        'picture_nudge': nudge_rows,
        'picture_disposition': picture_rows,
        'picture_read_tokens': tokens_used,
        'save': save_receipt,
        'chart_restore': chart_restore,
    }