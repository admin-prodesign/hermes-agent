"""Build a firm-template deck from validated picture-read specs (no model)."""

from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path
from typing import Any

from tools.pd_one_ops.pd_one_pptx_ops import (
    load_firm_presentation,
    load_prepare_deck_module,
    save_presentation,
)
from tools.pd_one_ops.pd_one_pptx_picture_read import validate_slide_spec


def _prepare_deck_module() -> Any:
    return load_prepare_deck_module('pd_one_prepare_deck_build')


def source_slide_png_hashes(source: Path) -> dict[int, str]:
    from tools.pd_one_ops.pd_one_pptx_picture_read import _embed_png_map

    return {index: hashlib.sha256(blob).hexdigest() for index, blob in _embed_png_map(source).items()}


def output_embedded_png_hashes(output: Path) -> set[str]:
    found: set[str] = set()
    with zipfile.ZipFile(output) as archive:
        for name in archive.namelist():
            if not name.startswith('ppt/media/') or not name.lower().endswith('.png'):
                continue
            found.add(hashlib.sha256(archive.read(name)).hexdigest())
    return found


def _pick_layout(
    helper: Any,
    presentation: Any,
    layout_name: str,
    slide_index: int,
    *,
    title: str = '',
) -> Any:
    name = (layout_name or '').strip()
    if not name or name == 'native-table':
        if slide_index > 1:
            name = '內文 Content'
        elif str(title or '').strip():
            name = '封面 Title'
        else:
            name = '內文 Content'
    try:
        return helper.layout_by_name(presentation, name)
    except KeyError:
        for master in presentation.slide_masters:
            for layout in master.slide_layouts:
                if layout.name == name:
                    return layout
        fallback = '內文 Content' if slide_index > 1 else '封面 Title'
        return helper.layout_by_name(presentation, fallback)


def _shape_is_title(shape: Any) -> bool:
    from pptx.enum.shapes import PP_PLACEHOLDER

    if not shape.is_placeholder:
        return False
    ph = shape.placeholder_format.type
    return ph in {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}


def _fix_title_geometry(shape: Any) -> None:
    from pptx.oxml.ns import qn

    sp = shape._element
    for body in sp.iter(qn('a:bodyPr')):
        body.attrib.pop('vert', None)
    xfrm = sp.find('.//' + qn('a:xfrm'))
    if xfrm is None:
        return
    ext = xfrm.find(qn('a:ext'))
    if ext is None:
        return
    cx = int(ext.get('cx') or 0)
    cy = int(ext.get('cy') or 0)
    if cx <= 0 or cy <= 0:
        ext.set('cx', '9144000')
        ext.set('cy', '1143000')


def _ensure_source_page_label(slide: Any, source_index: int, *, slide_width: int, slide_height: int) -> None:
    from pptx.util import Pt

    label = f'原稿第 {source_index} 頁'
    for shape in slide.shapes:
        if getattr(shape, 'has_text_frame', False) and label in (shape.text_frame.text or ''):
            return
    box_w = int(Pt(200))
    box_h = int(Pt(28))
    left = max(int(Pt(12)), slide_width - box_w - int(Pt(24)))
    top = slide_height - box_h - int(Pt(18))
    box = slide.shapes.add_textbox(left, top, box_w, box_h)
    box.text_frame.text = label


def _body_lines(spec: dict[str, Any]) -> list[str]:
    lines = spec.get('lines')
    if isinstance(lines, list):
        return [str(line) for line in lines if str(line).strip()]
    text = spec.get('text')
    if isinstance(text, str) and text.strip():
        return [line.strip() for line in text.splitlines() if line.strip()]
    return []


def _fill_body(slide: Any, lines: list[str]) -> None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    body_shape = None
    for shape in slide.shapes:
        if not shape.is_placeholder:
            continue
        ph = shape.placeholder_format.type
        if ph in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}:
            if getattr(shape, 'has_text_frame', False):
                body_shape = shape
                break
    if body_shape is None:
        for shape in slide.shapes:
            if getattr(shape, 'has_text_frame', False) and not _shape_is_title(shape):
                body_shape = shape
                break
    if body_shape is None or not lines or not getattr(body_shape, 'has_text_frame', False):
        return
    tf = body_shape.text_frame
    tf.clear()
    for idx, line in enumerate(lines):
        paragraph = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        paragraph.text = line
        paragraph.level = 0


def _append_body_lines(slide: Any, lines: list[str]) -> None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    if not lines:
        return
    body_shape = None
    for shape in slide.shapes:
        if not shape.is_placeholder:
            continue
        ph = shape.placeholder_format.type
        if ph in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}:
            if getattr(shape, 'has_text_frame', False):
                body_shape = shape
                break
    if body_shape is None:
        for shape in slide.shapes:
            if getattr(shape, 'has_text_frame', False) and not _shape_is_title(shape):
                body_shape = shape
                break
    if body_shape is None or not getattr(body_shape, 'has_text_frame', False):
        return
    existing = (body_shape.text_frame.text or '').splitlines()
    existing_set = {line.strip() for line in existing if line.strip()}
    to_add = [line for line in lines if line.strip() and line.strip() not in existing_set]
    if not to_add:
        return
    tf = body_shape.text_frame
    for line in to_add:
        paragraph = tf.add_paragraph() if tf.text else tf.paragraphs[0]
        paragraph.text = line
        paragraph.level = 0


def build_picture_deck(
    specs: list[dict[str, Any]],
    *,
    output: Path,
    source: Path,
    source_png_hashes: dict[int, str] | None = None,
) -> dict[str, Any]:
    for index, spec in enumerate(specs, start=1):
        slide_index = int(spec.get('slide_index') or index)
        if not validate_slide_spec(spec, slide_index=slide_index):
            raise ValueError(f'invalid slide spec at position {index}')
    helper = _prepare_deck_module()
    presentation = load_firm_presentation()
    helper._drop_all_slides(presentation)
    helper._strip_sample_shapes(presentation)
    helper._clear_all_subtitle_list_styles(presentation)
    for spec in sorted(specs, key=lambda row: int(row.get('slide_index') or 0)):
        slide_index = int(spec['slide_index'])
        title = str(spec.get('title') or '').strip()
        layout = _pick_layout(
            helper,
            presentation,
            str(spec.get('layout') or ''),
            slide_index,
            title=title,
        )
        slide = presentation.slides.add_slide(layout)
        if title:
            if slide.shapes.title is not None:
                slide.shapes.title.text = title
                _fix_title_geometry(slide.shapes.title)
        _fill_body(slide, _body_lines(spec))
        _ensure_source_page_label(
            slide,
            slide_index,
            slide_width=int(presentation.slide_width),
            slide_height=int(presentation.slide_height),
        )
    helper.finish_authoring(presentation)
    save_receipt = save_presentation(presentation, output)
    src_hashes = source_png_hashes or source_slide_png_hashes(source)
    out_hashes = output_embedded_png_hashes(output)
    pasted = sorted(set(src_hashes.values()) & out_hashes)
    if pasted:
        raise ValueError('output embeds a full source slide PNG')
    return {
        'slide_count': len(specs),
        'output_sha256': save_receipt.get('sha256'),
        'save': save_receipt,
        'source_png_hash_count': len(src_hashes),
        'output_png_hash_count': len(out_hashes),
    }