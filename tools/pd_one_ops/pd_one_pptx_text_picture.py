"""Text-plus-picture company convert: preserve image bytes, nudge layout only (no model)."""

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
) -> dict[str, Any]:
    from pptx import Presentation

    fd, tmp_name = tempfile.mkstemp(prefix=f'.{output.stem}-tp-', suffix='.pptx', dir=str(output.parent))
    os.close(fd)
    staged = Path(tmp_name)
    try:
        reflow_meta = _reflow_stage(source, template, staged)
        prs = Presentation(str(staged))
        nudge_rows: list[dict[str, Any]] = []
        slide_width = int(prs.slide_width)
        slide_height = int(prs.slide_height)
        for slide in prs.slides:
            nudge_rows.append(
                nudge_slide_pictures(slide, slide_width=slide_width, slide_height=slide_height)
            )
        repair_meta = repair_company_presentation(prs, source_slide_count=source_slide_count)
        save_receipt = save_presentation(prs, output)
        chart_restore = _restore_charts_from_source(source, output)
    finally:
        staged.unlink(missing_ok=True)
    return {
        'reflow': reflow_meta,
        'repair': repair_meta,
        'picture_nudge': nudge_rows,
        'save': save_receipt,
        'chart_restore': chart_restore,
    }