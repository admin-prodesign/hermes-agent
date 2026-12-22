#!/usr/bin/env python3
"""Bounded company-template PPTX conversion with fingerprint routing.

inspect — fingerprint slides and report which convert path applies.
list    — action names plus fingerprint → path map (no paths).
convert — picture-only: bounded vision specs + native build; text+picture: reflow + nudges;
          text/chart-only: standard reflow (no model on the latter two).
stress  — built-in fixtures, convert each, JSON pass/fail report (no employee source).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.pd_one_ops import pd_one_pptx_reflow as reflow_mod
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.oxml.ns import qn

from tools.pd_one_ops.pd_one_pptx_ops import (
    DEFAULT_FOOTER_TEXT,
    INPUT_ROOTS,
    OUTPUT_ROOTS,
    _is_within,
    _require_path,
    _require_sha256,
    _run_no_corruption_gate,
    _run_sanitize,
    _sha256,
    resolve_firm_template,
    save_presentation,
)

CAPABILITY = 'pd_one_pptx_company_convert'
MAX_SLIDES = 80

CONVERT_PATH_BY_DECK_CLASS: dict[str, str] = {
    'picture_only': 'picture_read_native_build',
    'text_plus_pictures': 'text_picture_classify_keep_or_native',
    'text_or_chart': 'standard_reflow_repair',
}

ACTION_REGISTRY: dict[str, str] = {
    'list': 'Return action names and which deck fingerprint uses which convert path.',
    'inspect': 'Fingerprint the source deck and report deck_class (caller does not choose the path).',
    'convert': (
        'Route by fingerprint: picture_only runs capped per-slide vision reads then native firm build; '
        'text_plus_pictures classifies each picture then keeps photographs or rebuilds designed regions natively; '
        'text_or_chart uses standard reflow (no model).'
    ),
    'stress': 'Run built-in stress fixtures through convert and write a JSON report.',
}
MIN_BODY_PT = 14.0
MIN_TITLE_PT = 28.0

WORKER_NOTE_FRAGMENTS = (
    'Source decision kept as written',
    'Unclear axis label',
    'Source: printed labels',
    'Printed gaps',
    'printed points only',
    'Covered lines',
)
FABRICATED_TITLE_NUMBER_RE = re.compile(r'^\s*0?\d+\s*[.．、\-–—]\s*')
SAMPLE_SUBTITLE_STRINGS = (
    '成型部 · Injection Molding',
    '週會 Weekly review · 內部使用 Internal',
)
SOURCE_PAGE_RE = re.compile(r'原稿第\s*\d+\s*頁')
SOURCE_ORIGIN_RE = re.compile(r'來源：第\s*\d+\s*頁')
SOURCE_MARK_RE = re.compile(r'(?:原稿第\s*\d+\s*頁|來源：第\s*\d+\s*頁)')
DECORATIVE_CARD_INDEX_RE = re.compile(r'^\s*0?[1-3]\s*$')
PROCESS_LINE_RE = re.compile(r'^\s*\[\?\]')
PROCUREMENT_TITLE_MARK = '成本差異與採購優化策略建議'
PROCUREMENT_VALUE_MARKERS = ('15.3', '12.57', '16.39', '8.62', '66萬', '7032E3', 'A-300P')
SLIDE_NUM_LITERAL_PLACEHOLDER = '<#>'
A_T_RE = re.compile(r'<a:t>([^<]*)</a:t>')
PIC_RE = re.compile(r'<p:pic\b')
CHART_FRAME_RE = re.compile(r'<p:graphicFrame\b')
GRAPHIC_FRAME_RE = re.compile(r'<p:graphicFrame\b.*?</p:graphicFrame>', flags=re.DOTALL)
VERT_RE = re.compile(r'\bvert="[^"]*"')
SER_NAME_RE = re.compile(r'<c:v>([^<]+)</c:v>')
OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
CHART_REL = OFFICE_REL + 'chart'
PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'

_REPAIR_LOGGER = logging.getLogger('pd_one_ops')


def _base_receipt(*, action: str, status: str = 'ok', **extra: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        'status': status,
        'capability': CAPABILITY,
        'action': action,
        'model_started': False,
        'picture_read_tokens': 0,
        'approval_card': False,
        **extra,
    }
    return receipt


def _require_output(path: str | Path, *, overwrite: bool) -> Path:
    output = Path(path).expanduser().resolve(strict=False)
    if not any(_is_within(output, root) for root in OUTPUT_ROOTS()):
        raise ValueError(f'output is outside approved staged artifact roots: {output}')
    if output.suffix.lower() != '.pptx':
        raise ValueError('output must be a .pptx')
    if ' ' in output.name:
        raise ValueError('output filename must not contain spaces')
    if output.exists() and not overwrite:
        raise ValueError(f'output exists (pass overwrite): {output}')
    return output


def _read_slide_xmls(path: Path) -> list[tuple[int, str]]:
    slides: list[tuple[int, str]] = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        for index in range(1, MAX_SLIDES + 1):
            name = f'ppt/slides/slide{index}.xml'
            if name not in names:
                break
            slides.append((index, archive.read(name).decode('utf-8', 'replace')))
    return slides


def _slide_fingerprint(slide_xml: str) -> dict[str, Any]:
    pictures = len(PIC_RE.findall(slide_xml))
    text_runs = len(A_T_RE.findall(slide_xml))
    charts = len(CHART_FRAME_RE.findall(slide_xml))
    title_vert = bool(VERT_RE.search(slide_xml))
    worker_notes = [frag for frag in WORKER_NOTE_FRAGMENTS if frag in slide_xml]
    return {
        'picture_count': pictures,
        'text_run_count': text_runs,
        'chart_count': charts,
        'title_has_vert': title_vert,
        'worker_notes_present': worker_notes,
    }


def fingerprint_deck(path: Path) -> dict[str, Any]:
    slides = _read_slide_xmls(path)
    if not slides:
        raise ValueError('deck has no slides')
    per_slide = [{'slide_index': idx, **_slide_fingerprint(xml)} for idx, xml in slides]
    picture_only = all(
        row['picture_count'] >= 1 and row['text_run_count'] == 0 for row in per_slide
    )
    any_text = any(row['text_run_count'] > 0 for row in per_slide)
    any_picture = any(row['picture_count'] > 0 for row in per_slide)
    if picture_only:
        deck_class = 'picture_only'
    elif any_text and any_picture:
        deck_class = 'text_plus_pictures'
    else:
        deck_class = 'text_or_chart'
    any_vert = any(row['title_has_vert'] for row in per_slide)
    any_worker = any(row['worker_notes_present'] for row in per_slide)
    return {
        'slide_count': len(per_slide),
        'deck_class': deck_class,
        'convert_path': CONVERT_PATH_BY_DECK_CLASS.get(deck_class, 'standard_reflow_repair'),
        'slides': per_slide,
        'any_title_vert': any_vert,
        'worker_notes_present': any_worker,
    }


def _template_hashes() -> tuple[dict[str, str], Path]:
    template = resolve_firm_template()
    digest = _sha256(template)
    info = {'path': str(template), 'sha256': digest, 'sha256_before': digest, 'sha256_after': digest}
    return info, template


def list_company() -> dict[str, Any]:
    actions = {name: ACTION_REGISTRY[name] for name in ('list', 'inspect', 'convert', 'stress')}
    paths = {
        deck_class: {
            'path': path,
            'description': ACTION_REGISTRY['convert'],
        }
        for deck_class, path in CONVERT_PATH_BY_DECK_CLASS.items()
    }
    return _base_receipt(action='list', actions=actions, convert_paths=paths)


def inspect_company(*, source_path: str | Path) -> dict[str, Any]:
    source = _require_path(source_path, INPUT_ROOTS(), 'source')
    if source.suffix.lower() != '.pptx':
        raise ValueError('source must be a .pptx')
    template_info, _template = _template_hashes()
    source_digest = _sha256(source)
    fp = fingerprint_deck(source)
    return _base_receipt(
        action='inspect',
        source={
            'path': str(source),
            'sha256': source_digest,
            'sha256_before': source_digest,
            'sha256_after': source_digest,
        },
        template=template_info,
        fingerprint=fp,
    )


def _collect_visible_text(prs: Any) -> str:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    chunks: list[str] = []

    def walk(shapes) -> None:
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(shape.shapes)
                continue
            if getattr(shape, 'has_text_frame', False):
                chunks.append(shape.text_frame.text or '')
            if getattr(shape, 'has_table', False):
                for row in shape.table.rows:
                    for cell in row.cells:
                        chunks.append(cell.text or '')

    for slide in prs.slides:
        walk(slide.shapes)
    return '\n'.join(chunks)


def _emu_to_pt(emu: int | None) -> float:
    if not emu:
        return 0.0
    return emu / 12700.0


def _set_font_floor(shape: Any, *, is_title: bool) -> None:
    if not getattr(shape, 'has_text_frame', False):
        return
    floor_pt = MIN_TITLE_PT if is_title else MIN_BODY_PT
    floor_emu = int(floor_pt * 12700)
    for paragraph in shape.text_frame.paragraphs:
        for run in paragraph.runs:
            current = _emu_to_pt(int(run.font.size)) if run.font.size is not None else 0.0
            if current < floor_pt:
                run.font.size = floor_emu


def _shape_is_title(shape: Any) -> bool:
    from pptx.enum.shapes import PP_PLACEHOLDER

    if not shape.is_placeholder:
        return False
    ph = shape.placeholder_format.type
    return ph in {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}


def _fix_title_geometry(shape: Any) -> None:
    from pptx.oxml.ns import qn
    from pptx.util import Emu

    sp = shape._element
    for body in sp.iter(qn('a:bodyPr')):
        body.attrib.pop('vert', None)
    xfrm = sp.find('.//' + qn('a:xfrm'))
    if xfrm is None:
        return
    off = xfrm.find(qn('a:off'))
    if off is None:
        off = xfrm.makeelement(qn('a:off'), {})
        xfrm.insert(0, off)
    if not off.get('x'):
        off.set('x', '838200')
    if not off.get('y'):
        off.set('y', '365125')
    ext = xfrm.find(qn('a:ext'))
    if ext is None:
        return
    cx = int(ext.get('cx') or 0)
    cy = int(ext.get('cy') or 0)
    if cx <= 0 or cy <= 0:
        ext.set('cx', '9144000')
        ext.set('cy', '1143000')
        cx, cy = 9144000, 1143000
    if cy > cx * 1.2:
        ext.set('cx', str(max(cx, cy)))
        ext.set('cy', str(min(cx, cy)))
        shape.width = Emu(max(cx, cy))
        shape.height = Emu(min(cx, cy))


def _clean_paragraph_text(text: str) -> str:
    lines: list[str] = []
    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        if PROCESS_LINE_RE.match(line):
            continue
        if any(frag in line for frag in WORKER_NOTE_FRAGMENTS):
            continue
        if line in SAMPLE_SUBTITLE_STRINGS:
            continue
        if DECORATIVE_CARD_INDEX_RE.match(line):
            continue
        lines.append(line)
    return '\n'.join(lines)


def _apply_text_cleanup(shape: Any) -> None:
    if not getattr(shape, 'has_text_frame', False):
        return
    for paragraph in shape.text_frame.paragraphs:
        cleaned = _clean_paragraph_text(paragraph.text)
        if cleaned != paragraph.text:
            if paragraph.runs:
                paragraph.runs[0].text = cleaned
                for run in paragraph.runs[1:]:
                    run.text = ''
            else:
                paragraph.text = cleaned


def _scrub_source_marks_from_text(text: str) -> str:
    cleaned = SOURCE_MARK_RE.sub('', text or '')
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _shape_text_is_source_mark_only(shape: Any) -> bool:
    if not getattr(shape, 'has_text_frame', False):
        return False
    raw = (shape.text_frame.text or '').strip()
    if not raw:
        return False
    stripped = _scrub_source_marks_from_text(raw)
    return not stripped


def _scrub_source_page_marks(slide: Any) -> int:
    """Remove source-page notes from the slide; never add or keep 原稿第 / 來源：第."""
    removed = 0
    for shape in list(slide.shapes):
        if _shape_text_is_source_mark_only(shape):
            shape._element.getparent().remove(shape._element)
            removed += 1
            continue
        if not getattr(shape, 'has_text_frame', False):
            continue
        text = shape.text_frame.text or ''
        if not SOURCE_MARK_RE.search(text):
            continue
        cleaned = _scrub_source_marks_from_text(text)
        ph = shape.placeholder_format.type if getattr(shape, 'is_placeholder', False) else None
        if ph == PP_PLACEHOLDER.FOOTER:
            shape.text_frame.text = cleaned if cleaned else DEFAULT_FOOTER_TEXT
        else:
            shape.text_frame.text = cleaned
        removed += 1
    return removed


def _pull_on_canvas(slide: Any, *, slide_width: int, slide_height: int) -> None:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    max_x = slide_width
    max_y = slide_height
    for shape in slide.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            continue
        shape.left = max(shape.left, 0)
        shape.top = max(shape.top, 0)
        if shape.left + shape.width > max_x:
            shape.left = max(0, max_x - shape.width)
        if shape.top + shape.height > max_y:
            shape.top = max(0, max_y - shape.height)


def _insert_slide_after(prs: Any, slide_index: int, layout: Any) -> Any:
    new_slide = prs.slides.add_slide(layout)
    sld_id_lst = prs.slides._sldIdLst
    new_id = sld_id_lst[-1]
    sld_id_lst.remove(new_id)
    sld_id_lst.insert(slide_index + 1, new_id)
    return new_slide


def _visual_bounds(shape: Any) -> tuple[int, int, int, int]:
    return (int(shape.left), int(shape.top), int(shape.width), int(shape.height))


def _bounds_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    a_left, a_top, a_w, a_h = a
    b_left, b_top, b_w, b_h = b
    return not (
        a_left + a_w <= b_left
        or b_left + b_w <= a_left
        or a_top + a_h <= b_top
        or b_top + b_h <= a_top
    )


def _slide_visual_shapes(slide: Any) -> list[Any]:
    shapes: list[Any] = []
    for shape in slide.shapes:
        if shape.shape_type in {MSO_SHAPE_TYPE.PICTURE, MSO_SHAPE_TYPE.CHART}:
            shapes.append(shape)
    shapes.sort(key=lambda s: (int(s.top), int(s.left)))
    return shapes


def _move_shape_to_slide(shape: Any, dest_slide: Any) -> None:
    element = shape._element
    element.getparent().remove(element)
    dest_slide.shapes._spTree.insert(2, element)


def _split_one_overlapping_visual(prs: Any, slide_index: int) -> bool:
    """Move one overlapping picture or chart onto a continuation slide."""
    slide = prs.slides[slide_index]
    visuals = _slide_visual_shapes(slide)
    for index in range(len(visuals) - 1):
        upper = visuals[index]
        for lower in visuals[index + 1 :]:
            if not _bounds_overlap(_visual_bounds(upper), _visual_bounds(lower)):
                continue
            new_slide = _insert_slide_after(prs, slide_index, slide.slide_layout)
            if slide.shapes.title is not None and new_slide.shapes.title is not None:
                new_slide.shapes.title.text = slide.shapes.title.text
                _fix_title_geometry(new_slide.shapes.title)
            _move_shape_to_slide(lower, new_slide)
            return True
    return False


def _split_overlapping_visuals(prs: Any) -> int:
    splits = 0
    index = 0
    while index < len(prs.slides):
        if _split_one_overlapping_visual(prs, index):
            splits += 1
            continue
        index += 1
    return splits


def _clear_subtitle_title_duplicate(slide: Any) -> None:
    title_text = ''
    if slide.shapes.title is not None and getattr(slide.shapes.title, 'has_text_frame', False):
        title_text = (slide.shapes.title.text or '').strip()
    if not title_text:
        return
    for shape in slide.shapes:
        if not getattr(shape, 'is_placeholder', False):
            continue
        ph = shape.placeholder_format.type
        if ph != PP_PLACEHOLDER.SUBTITLE:
            continue
        if not getattr(shape, 'has_text_frame', False):
            continue
        sub = (shape.text_frame.text or '').strip()
        if sub == title_text:
            shape.text_frame.text = ''


def _refresh_slide_number_fields(prs: Any) -> None:
    for index, slide in enumerate(prs.slides, start=1):
        num = str(index)
        for fld in slide._element.iter(qn('a:fld')):
            if (fld.get('type') or '').lower() != 'slidenum':
                continue
            for node in fld.iter(qn('a:t')):
                node.text = num
        for shape in slide.shapes:
            if not getattr(shape, 'has_text_frame', False):
                continue
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    if run.text and SLIDE_NUM_LITERAL_PLACEHOLDER in run.text:
                        run.text = run.text.replace(SLIDE_NUM_LITERAL_PLACEHOLDER, num)
        for node in slide._element.iter(qn('a:t')):
            if node.text and SLIDE_NUM_LITERAL_PLACEHOLDER in node.text:
                node.text = node.text.replace(SLIDE_NUM_LITERAL_PLACEHOLDER, num)


def _shape_has_vert_text(shape: Any) -> bool:
    from pptx.oxml.ns import qn

    sp = shape._element
    for body in sp.iter(qn('a:bodyPr')):
        if body.get('vert'):
            return True
    return False


def _reset_top_band_vertical_titles(slide: Any, *, slide_height: int) -> int:
    """Title-area shapes must read horizontally across the top, not down the left edge."""
    top_band = int(slide_height * 0.28)
    fixed = 0
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False):
            continue
        if int(shape.top) > top_band:
            continue
        if _shape_is_title(shape) or _shape_has_vert_text(shape):
            _fix_title_geometry(shape)
            fixed += 1
    return fixed


def _primary_body_shape(slide: Any) -> Any | None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    for shape in slide.shapes:
        if not shape.is_placeholder:
            continue
        ph = shape.placeholder_format.type
        if ph in {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}:
            if not getattr(shape, 'has_text_frame', False):
                continue
            return shape
    for shape in slide.shapes:
        if getattr(shape, 'has_text_frame', False) and not _shape_is_title(shape):
            text = shape.text_frame.text or ''
            if SOURCE_MARK_RE.search(text):
                continue
            return shape
    return None


def _is_source_page_label_shape(shape: Any) -> bool:
    if not getattr(shape, 'has_text_frame', False):
        return False
    return bool(SOURCE_MARK_RE.search(shape.text_frame.text or ''))


def _slide_has_procurement_title(slide: Any) -> bool:
    if slide.shapes.title is not None and getattr(slide.shapes.title, 'has_text_frame', False):
        if PROCUREMENT_TITLE_MARK in (slide.shapes.title.text or ''):
            return True
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False):
            continue
        if PROCUREMENT_TITLE_MARK in (shape.text_frame.text or ''):
            return True
    return False


def _procurement_lines_from_source_xml(slide_xml: str) -> list[str]:
    title = _source_slide_title(slide_xml)
    lines = list(_source_body_lines(slide_xml))
    known = {line.strip() for line in lines}
    for chunk in A_T_RE.findall(slide_xml):
        for raw in chunk.splitlines():
            line = raw.strip()
            if not line or line == title:
                continue
            if reflow_mod._clean_title(line) == title:
                continue
            if reflow_mod._is_brand_or_footer_text(line):
                continue
            if reflow_mod._is_gallery_demo_text(line):
                continue
            if any(frag in line for frag in WORKER_NOTE_FRAGMENTS):
                continue
            if line in known:
                continue
            lines.append(line)
            known.add(line)
    return lines


def _replenish_procurement_strategy_slides(prs: Any, source: Path) -> int:
    slides_xml = _read_slide_xmls(source)
    rebuilt = 0
    for offset, slide in enumerate(prs.slides):
        source_index = _slide_source_index(slide, offset + 1)
        src_xml = ''
        if 1 <= source_index <= len(slides_xml):
            _, src_xml = slides_xml[source_index - 1]
        from_source = PROCUREMENT_TITLE_MARK in _source_slide_title(src_xml) if src_xml else False
        if not from_source and not _slide_has_procurement_title(slide):
            continue
        pictures = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        wanted = _procurement_lines_from_source_xml(src_xml) if src_xml else []
        if not pictures and not wanted:
            continue
        for shape in pictures:
            shape._element.getparent().remove(shape._element)
        if not wanted:
            if pictures:
                rebuilt += 1
            continue
        have = _visible_body_lines(slide)
        missing = [line for line in wanted if line not in have]
        if missing:
            _append_body_lines(slide, missing)
        if pictures or missing:
            rebuilt += 1
    return rebuilt


def _strip_template_demo_shapes(slide: Any) -> int:
    removed = 0
    for shape in list(slide.shapes):
        if not getattr(shape, 'has_text_frame', False):
            continue
        if reflow_mod._is_gallery_demo_text(shape.text_frame.text or ''):
            shape._element.getparent().remove(shape._element)
            removed += 1
    return removed


def _slide_content_fingerprint(slide: Any) -> str:
    title = ''
    if slide.shapes.title is not None and getattr(slide.shapes.title, 'has_text_frame', False):
        title = (slide.shapes.title.text or '').strip()
    body = '\n'.join(_visible_body_lines(slide))
    pic_bits: list[str] = []
    for shape in slide.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            pic_bits.append(f'{int(shape.left)},{int(shape.top)},{int(shape.width)},{int(shape.height)}')
    chart_bits: list[str] = []
    for shape in slide.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.CHART:
            chart_bits.append(f'{int(shape.left)},{int(shape.top)},{int(shape.width)},{int(shape.height)}')
    return f'{title}\n{body}\npics:{";".join(sorted(pic_bits))}:charts:{";".join(sorted(chart_bits))}'


def _remove_slide_at(prs: Any, index: int) -> None:
    slide_id = prs.slides._sldIdLst[index]
    prs.part.drop_rel(slide_id.rId)
    prs.slides._sldIdLst.remove(slide_id)


def _prune_duplicate_tail_slides(prs: Any, source_slide_count: int) -> int:
    if source_slide_count < 1:
        return 0
    removed = 0
    index = source_slide_count
    while index < len(prs.slides):
        fingerprint = _slide_content_fingerprint(prs.slides[index])
        duplicate = any(
            fingerprint == _slide_content_fingerprint(prs.slides[earlier])
            for earlier in range(index)
        )
        if not duplicate:
            index += 1
            continue
        _remove_slide_at(prs, index)
        removed += 1
    return removed


def _source_body_lines(slide_xml: str) -> list[str]:
    title = reflow_mod._extract_title(slide_xml)
    lines: list[str] = []
    for block in reflow_mod._shape_blocks(slide_xml, 'p:sp'):
        typ = reflow_mod._ph_type(block)
        if typ in {'title', 'ctrtitle', 'ctrTitle', 'dt', 'ftr', 'sldnum', 'sldNum'}:
            continue
        text = reflow_mod._plain_text(block)
        if not text or reflow_mod._is_brand_or_footer_text(text):
            continue
        if reflow_mod._clean_title(text) == title:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if any(frag in line for frag in WORKER_NOTE_FRAGMENTS):
                continue
            if PROCESS_LINE_RE.match(line):
                continue
            lines.append(line)
    return lines


def _visible_body_lines(slide: Any) -> list[str]:
    lines: list[str] = []
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False) or _shape_is_title(shape):
            continue
        if _is_source_page_label_shape(shape):
            continue
        for raw in (shape.text_frame.text or '').splitlines():
            line = raw.strip()
            if not line:
                continue
            if any(frag in line for frag in WORKER_NOTE_FRAGMENTS):
                continue
            lines.append(line)
    return lines


def _append_body_lines(slide: Any, lines: list[str]) -> None:
    from pptx.util import Pt

    if not lines:
        return
    body = _primary_body_shape(slide)
    if body is None or not getattr(body, 'has_text_frame', False):
        return
    tf = body.text_frame
    tf.word_wrap = True
    for line in lines:
        paragraph = tf.add_paragraph() if tf.text else tf.paragraphs[0]
        paragraph.text = line
        paragraph.level = 0
        for run in paragraph.runs:
            run.font.size = Pt(14)
    _set_font_floor(body, is_title=False)


def _source_slide_title(slide_xml: str) -> str:
    return reflow_mod._extract_title(slide_xml)


def _sanitize_output_title(current: str, source_title: str) -> str:
    cleaned = (current or '').strip()
    source = (source_title or '').strip()
    if source:
        if FABRICATED_TITLE_NUMBER_RE.search(cleaned) and not FABRICATED_TITLE_NUMBER_RE.search(source):
            cleaned = FABRICATED_TITLE_NUMBER_RE.sub('', cleaned, count=1).strip()
        if '臺' in cleaned and '台' in source and '臺' not in source:
            return source
        return source
    if FABRICATED_TITLE_NUMBER_RE.search(cleaned):
        return FABRICATED_TITLE_NUMBER_RE.sub('', cleaned, count=1).strip()
    return cleaned


def _slide_source_index(slide: Any, fallback: int) -> int:
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False):
            continue
        match = SOURCE_MARK_RE.search(shape.text_frame.text or '')
        if match:
            digits = re.search(r'(\d+)', match.group(0))
            if digits:
                return int(digits.group(1))
    return fallback


def _body_bottom(slide: Any) -> int:
    bottom = 0
    for shape in slide.shapes:
        if not getattr(shape, 'has_text_frame', False) or _shape_is_title(shape):
            continue
        if _is_source_page_label_shape(shape):
            continue
        bottom = max(bottom, int(shape.top) + int(shape.height))
    return bottom


def _split_overflow_slide(prs: Any, slide_index: int) -> bool:
    """Move trailing body paragraphs to a continuation slide when content crosses the footer band."""
    from pptx.util import Pt

    slide = prs.slides[slide_index]
    max_bottom = int(prs.slide_height) - int(Pt(42))
    body = _primary_body_shape(slide)
    if body is None or not getattr(body, 'has_text_frame', False):
        return False
    if _body_bottom(slide) <= max_bottom:
        return False
    tf = body.text_frame
    paragraphs = list(tf.paragraphs)
    if len(paragraphs) <= 1:
        return False
    overflow: list[str] = []
    while paragraphs and _body_bottom(slide) > max_bottom:
        last = paragraphs[-1]
        text = (last.text or '').strip()
        if not text:
            tf._element.remove(last._element)
            paragraphs.pop()
            continue
        overflow.insert(0, text)
        tf._element.remove(last._element)
        paragraphs.pop()
    if not overflow:
        return False
    layout = slide.slide_layout
    new_slide = prs.slides.add_slide(layout)
    # python-pptx appends; move into position after slide_index
    sld_id_lst = prs.slides._sldIdLst
    new_id = sld_id_lst[-1]
    sld_id_lst.remove(new_id)
    sld_id_lst.insert(slide_index + 1, new_id)
    if slide.shapes.title is not None and new_slide.shapes.title is not None:
        new_slide.shapes.title.text = slide.shapes.title.text
        _fix_title_geometry(new_slide.shapes.title)
    _append_body_lines(new_slide, overflow)
    return True


def _preserve_source_text_and_split(
    prs: Any,
    source: Path,
    *,
    skip_title_restore_slides: set[int] | None = None,
) -> dict[str, Any]:
    slides_xml = _read_slide_xmls(source)
    lines_replenished = 0
    slides_split = 0
    titles_restored = 0
    skip_titles = skip_title_restore_slides or set()
    for offset, slide in enumerate(prs.slides):
        slide_number = offset + 1
        source_index = _slide_source_index(slide, slide_number)
        if source_index < 1 or source_index > len(slides_xml):
            continue
        _num, src_xml = slides_xml[source_index - 1]
        want_title = _source_slide_title(src_xml)
        title_shape = slide.shapes.title
        if slide_number not in skip_titles and title_shape is not None and want_title:
            sanitized = _sanitize_output_title(title_shape.text_frame.text or '', want_title)
            if sanitized != (title_shape.text_frame.text or '').strip():
                title_shape.text_frame.text = sanitized
                titles_restored += 1
        wanted_lines = _source_body_lines(src_xml)
        have_lines = _visible_body_lines(slide)
        missing = [line for line in wanted_lines if line not in have_lines]
        if missing:
            _append_body_lines(slide, missing)
            lines_replenished += len(missing)
    idx = 0
    while idx < len(prs.slides):
        if _split_overflow_slide(prs, idx):
            slides_split += 1
            idx += 1
        idx += 1
    return {
        'lines_replenished': lines_replenished,
        'slides_split': slides_split,
        'titles_restored': titles_restored,
    }


def _raise_overlapping_body(slide: Any) -> None:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    bodies = [s for s in slide.shapes if getattr(s, 'has_text_frame', False) and not _shape_is_title(s)]
    bodies.sort(key=lambda s: int(s.top))
    for index in range(len(bodies) - 1):
        upper = bodies[index]
        lower = bodies[index + 1]
        gap = int(lower.top) - int(upper.top + upper.height)
        if gap < 0:
            lower.top = int(upper.top + upper.height) + 80000
        _set_font_floor(lower, is_title=False)


def repair_company_presentation(
    prs: Any,
    *,
    source_slide_count: int,
    source: Path | None = None,
    skip_title_restore_slides: set[int] | None = None,
) -> dict[str, Any]:
    preserve_meta: dict[str, Any] = {}
    procurement_rebuilt = 0
    if source is not None:
        procurement_rebuilt = _replenish_procurement_strategy_slides(prs, source)
        preserve_meta = _preserve_source_text_and_split(
            prs,
            source,
            skip_title_restore_slides=skip_title_restore_slides,
        )
    titles_fixed = 0
    notes_stripped = 0
    vertical_reset = 0
    demo_shapes_removed = 0
    slide_width = int(prs.slide_width)
    slide_height = int(prs.slide_height)
    visual_splits = _split_overlapping_visuals(prs)
    for slide_index, slide in enumerate(prs.slides, start=1):
        _clear_subtitle_title_duplicate(slide)
        demo_shapes_removed += _strip_template_demo_shapes(slide)
        vertical_reset += _reset_top_band_vertical_titles(slide, slide_height=slide_height)
        for shape in list(slide.shapes):
            if _shape_is_title(shape):
                _apply_text_cleanup(shape)
                title_text = (shape.text_frame.text or '').strip()
                if title_text:
                    shape.text_frame.text = title_text
                _fix_title_geometry(shape)
                _set_font_floor(shape, is_title=True)
                titles_fixed += 1
            elif getattr(shape, 'has_text_frame', False):
                before = shape.text_frame.text or ''
                _apply_text_cleanup(shape)
                if (shape.text_frame.text or '') != before:
                    notes_stripped += 1
                _set_font_floor(shape, is_title=False)
        _raise_overlapping_body(slide)
        _pull_on_canvas(slide, slide_width=slide_width, slide_height=slide_height)
        _scrub_source_page_marks(slide)
    tail_slides_pruned = _prune_duplicate_tail_slides(prs, source_slide_count)
    _refresh_slide_number_fields(prs)
    return {
        'titles_repaired': titles_fixed,
        'notes_stripped': notes_stripped,
        'vertical_titles_reset': vertical_reset,
        'visual_splits': visual_splits,
        'procurement_slides_rebuilt': procurement_rebuilt,
        'template_demo_shapes_removed': demo_shapes_removed,
        'duplicate_tail_slides_pruned': tail_slides_pruned,
        **preserve_meta,
    }


def _zip_parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _write_zip(path: Path, parts: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, 'w') as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)


def _rels_entries(xml: bytes) -> list[tuple[str, str, str]]:
    root = ET.fromstring(xml)  # noqa: S314
    rows: list[tuple[str, str, str]] = []
    for child in root:
        if child.tag.endswith('Relationship'):
            rows.append(
                (
                    str(child.get('Id') or ''),
                    str(child.get('Type') or ''),
                    str(child.get('Target') or ''),
                )
            )
    return rows


def _rels_xml(entries: list[tuple[str, str, str]]) -> bytes:
    root = ET.Element(f'{{{PKG_REL_NS}}}Relationships')
    for rid, typ, target in entries:
        ET.SubElement(
            root,
            f'{{{PKG_REL_NS}}}Relationship',
            {'Id': rid, 'Type': typ, 'Target': target},
        )
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def _next_rid(used: set[str]) -> str:
    index = 1
    while f'rId{index}' in used:
        index += 1
    return f'rId{index}'


def _restore_charts_from_source(source: Path, dest: Path) -> dict[str, Any]:
    """Re-graft chart graphicFrames and chart parts reflow may have dropped."""
    src_parts = _zip_parts(source)
    dest_parts = _zip_parts(dest)
    slides_restored = 0
    parts_copied = 0
    slide_count = sum(1 for name in src_parts if re.fullmatch(r'ppt/slides/slide\d+\.xml', name))
    for index in range(1, slide_count + 1):
        slide_name = f'ppt/slides/slide{index}.xml'
        rel_name = f'ppt/slides/_rels/slide{index}.xml.rels'
        if slide_name not in src_parts or slide_name not in dest_parts:
            continue
        src_xml = src_parts[slide_name].decode('utf-8', 'replace')
        dst_xml = dest_parts[slide_name].decode('utf-8', 'replace')
        src_frames = GRAPHIC_FRAME_RE.findall(src_xml)
        dst_frames = GRAPHIC_FRAME_RE.findall(dst_xml)
        if len(src_frames) <= len(dst_frames):
            continue
        missing = src_frames[len(dst_frames) :]
        dst_xml = dst_xml.replace('</p:spTree>', ''.join(missing) + '</p:spTree>', 1)
        dest_parts[slide_name] = dst_xml.encode('utf-8')
        src_rels = _rels_entries(src_parts[rel_name]) if rel_name in src_parts else []
        dest_rels = _rels_entries(dest_parts[rel_name]) if rel_name in dest_parts else []
        used_ids = {rid for rid, _typ, _target in dest_rels}
        used_targets = {target for _rid, _typ, target in dest_rels}
        rid_map: dict[str, str] = {}
        for rid, typ, target in src_rels:
            if typ != CHART_REL:
                continue
            chart_part = (Path('ppt/slides') / Path(target)).as_posix()
            chart_part = re.sub(r'^ppt/slides/\.\./', 'ppt/', chart_part)
            if chart_part not in src_parts:
                continue
            if chart_part not in dest_parts:
                dest_parts[chart_part] = src_parts[chart_part]
                parts_copied += 1
            chart_rel = chart_part.replace('ppt/', 'ppt/_rels/') + '.rels'
            if chart_rel in src_parts and chart_rel not in dest_parts:
                dest_parts[chart_rel] = src_parts[chart_rel]
                parts_copied += 1
            for embed_name, payload in src_parts.items():
                if embed_name.startswith('ppt/embeddings/') and embed_name not in dest_parts:
                    dest_parts[embed_name] = payload
                    parts_copied += 1
            if target in used_targets:
                continue
            new_rid = rid_map.get(rid) or _next_rid(used_ids)
            rid_map[rid] = new_rid
            used_ids.add(new_rid)
            used_targets.add(target)
            dest_rels.append((new_rid, typ, target))
            for frame in missing:
                dst_xml = dst_xml.replace(f'r:id="{rid}"', f'r:id="{new_rid}"', 1)
        dest_parts[slide_name] = dst_xml.encode('utf-8')
        dest_parts[rel_name] = _rels_xml(dest_rels)
        slides_restored += 1
    if slides_restored or parts_copied:
        _write_zip(dest, dest_parts)
    return {'slides_restored': slides_restored, 'chart_parts_copied': parts_copied}


def _reflow_stage(source: Path, template: Path, dest: Path) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{dest.stem}-reflow-', suffix='.pptx', dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        extra = reflow_mod.reflow_apply(source, template, tmp_path)
        sanitize = _run_sanitize(tmp_path)
        if sanitize['status'] != 'ok':
            raise RuntimeError(f"pptx sanitize failed: {sanitize.get('detail', 'unknown error')}")
        gate = _run_no_corruption_gate(tmp_path)
        if gate['status'] != 'ok':
            raise RuntimeError(f"Office no-corruption gate failed: {gate.get('detail', 'unknown')}")
        os.replace(tmp_path, dest)
        tmp_path = None
        extra.update({'pptx_office_sanitize': sanitize, 'office_no_corruption_gate': gate})
        return extra
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _convert_picture_only_deck(
    *,
    source: Path,
    output: Path,
    template_info: dict[str, str],
    source_digest_before: str,
    fp: dict[str, Any],
) -> dict[str, Any]:
    from tools.pd_one_ops.pd_one_pptx_picture_build import build_picture_deck
    from tools.pd_one_ops.pd_one_pptx_picture_read import (
        PICTURE_READ_JOB_CAP,
        PICTURE_READ_SLIDE_CAP,
        can_start_picture_reader,
        read_picture_deck_specs,
    )

    if not can_start_picture_reader():
        return _base_receipt(
            action='convert',
            status='blocked',
            blocker='picture_reader_unavailable',
            model_started=False,
            picture_read_tokens=0,
            fingerprint=fp,
            caps={
                'job_cap': PICTURE_READ_JOB_CAP,
                'per_slide_cap': PICTURE_READ_SLIDE_CAP,
            },
            source={
                'path': str(source),
                'sha256': source_digest_before,
                'sha256_before': source_digest_before,
                'sha256_after': source_digest_before,
            },
            template=template_info,
            convert_path=CONVERT_PATH_BY_DECK_CLASS['picture_only'],
        )
    usage_path = output.parent / f'.{output.stem}-picture-read-usage.jsonl'
    specs_dir = output.parent / f'.{output.stem}-picture-specs'
    if usage_path.exists():
        usage_path.unlink()
    read_result = read_picture_deck_specs(source, usage_path=usage_path, specs_dir=specs_dir)
    tokens = int(read_result.get('picture_read_tokens') or 0)
    specs = read_result.get('specs') or []
    if not specs:
        return _base_receipt(
            action='convert',
            status='blocked',
            blocker='picture_read_failed',
            model_started=bool(tokens),
            picture_read_tokens=tokens,
            fingerprint=fp,
            picture_read=read_result,
            caps={
                'job_cap': PICTURE_READ_JOB_CAP,
                'per_slide_cap': PICTURE_READ_SLIDE_CAP,
            },
            source={
                'path': str(source),
                'sha256': source_digest_before,
                'sha256_before': source_digest_before,
                'sha256_after': source_digest_before,
            },
            template=template_info,
            convert_path=CONVERT_PATH_BY_DECK_CLASS['picture_only'],
        )
    try:
        build_meta = build_picture_deck(specs, output=output, source=source)
    except ValueError as exc:
        return _base_receipt(
            action='convert',
            status='blocked',
            blocker='picture_build_failed',
            detail=str(exc),
            model_started=True,
            picture_read_tokens=tokens,
            fingerprint=fp,
            picture_read=read_result,
            source={
                'path': str(source),
                'sha256': source_digest_before,
                'sha256_before': source_digest_before,
                'sha256_after': source_digest_before,
            },
            template=template_info,
            convert_path=CONVERT_PATH_BY_DECK_CLASS['picture_only'],
        )
    source_digest_after = _sha256(source)
    template_info['sha256_after'] = _sha256(resolve_firm_template())
    return _base_receipt(
        action='convert',
        model_started=True,
        picture_read_tokens=tokens,
        fingerprint=fp,
        picture_read=read_result,
        picture_build=build_meta,
        caps={
            'job_cap': PICTURE_READ_JOB_CAP,
            'per_slide_cap': PICTURE_READ_SLIDE_CAP,
        },
        convert_path=CONVERT_PATH_BY_DECK_CLASS['picture_only'],
        source={
            'path': str(source),
            'sha256': source_digest_after,
            'sha256_before': source_digest_before,
            'sha256_after': source_digest_after,
        },
        template=template_info,
        output=str(output),
        output_sha256=build_meta.get('output_sha256'),
    )


def convert_company(
    *,
    source_path: str | Path,
    output_path: str | Path,
    source_sha256: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    source = _require_path(source_path, INPUT_ROOTS(), 'source')
    output = _require_output(output_path, overwrite=overwrite)
    if output == source:
        raise ValueError('output must differ from source')
    template_info, template = _template_hashes()
    source_digest_before = _sha256(source)
    expected = _require_sha256(source_sha256)
    if expected and expected != source_digest_before:
        return _base_receipt(
            action='convert',
            status='blocked',
            blocker='source_sha256_mismatch',
            source_sha256=source_digest_before,
            expected_source_sha256=expected,
        )
    fp = fingerprint_deck(source)
    convert_path = fp.get('convert_path') or CONVERT_PATH_BY_DECK_CLASS.get(str(fp.get('deck_class')))
    if fp['slide_count'] > MAX_SLIDES:
        raise ValueError(f'slide count exceeds {MAX_SLIDES}')

    if fp['deck_class'] == 'picture_only':
        return _convert_picture_only_deck(
            source=source,
            output=output,
            template_info=template_info,
            source_digest_before=source_digest_before,
            fp=fp,
        )

    if fp['deck_class'] == 'text_plus_pictures':
        from tools.pd_one_ops.pd_one_pptx_picture_read import (
            PICTURE_READ_JOB_CAP,
            PICTURE_READ_SLIDE_CAP,
            can_start_picture_reader,
        )
        from tools.pd_one_ops.pd_one_pptx_text_picture import convert_text_plus_pictures

        if not can_start_picture_reader():
            return _base_receipt(
                action='convert',
                status='blocked',
                blocker='picture_reader_unavailable',
                model_started=False,
                picture_read_tokens=0,
                fingerprint=fp,
                convert_path=convert_path,
                caps={
                    'job_cap': PICTURE_READ_JOB_CAP,
                    'per_slide_cap': PICTURE_READ_SLIDE_CAP,
                },
                source={
                    'path': str(source),
                    'sha256': source_digest_before,
                    'sha256_before': source_digest_before,
                    'sha256_after': source_digest_before,
                },
                template=template_info,
            )
        extra = convert_text_plus_pictures(
            source=source,
            template=template,
            output=output,
            source_slide_count=fp['slide_count'],
        )
        source_digest_after = _sha256(source)
        template_info['sha256_after'] = _sha256(template)
        read_tokens = int(extra.pop('picture_read_tokens', 0) or 0)
        return _base_receipt(
            action='convert',
            convert_path=convert_path,
            model_started=bool(read_tokens),
            picture_read_tokens=read_tokens,
            source={
                'path': str(source),
                'sha256': source_digest_after,
                'sha256_before': source_digest_before,
                'sha256_after': source_digest_after,
            },
            template=template_info,
            output=str(output),
            output_sha256=extra['save'].get('sha256'),
            fingerprint=fp,
            **extra,
        )

    from pptx import Presentation

    fd, tmp_name = tempfile.mkstemp(prefix=f'.{output.stem}-stage-', suffix='.pptx', dir=str(output.parent))
    os.close(fd)
    staged = Path(tmp_name)
    try:
        reflow_meta = _reflow_stage(source, template, staged)
        prs = Presentation(str(staged))
        repair_meta = repair_company_presentation(
            prs,
            source_slide_count=fp['slide_count'],
            source=source,
        )
        save_receipt = save_presentation(prs, output)
        chart_restore = _restore_charts_from_source(source, output)
    finally:
        staged.unlink(missing_ok=True)

    source_digest_after = _sha256(source)
    template_info['sha256_after'] = _sha256(template)
    return _base_receipt(
        action='convert',
        convert_path=convert_path,
        source={
            'path': str(source),
            'sha256': source_digest_after,
            'sha256_before': source_digest_before,
            'sha256_after': source_digest_after,
        },
        template=template_info,
        output=str(output),
        output_sha256=save_receipt.get('sha256'),
        fingerprint=fp,
        reflow=reflow_meta,
        repair=repair_meta,
        chart_restore=chart_restore,
        save=save_receipt,
    )


def _package_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return '\n'.join(
            archive.read(name).decode('utf-8', 'replace')
            for name in archive.namelist()
            if name.endswith('.xml')
        )


def _series_names(path: Path) -> list[str]:
    return SER_NAME_RE.findall(_package_text(path))


def _min_body_pt(path: Path) -> float:
    from pptx import Presentation

    prs = Presentation(str(path))
    minimum = 999.0
    for slide in prs.slides:
        for shape in slide.shapes:
            if not getattr(shape, 'has_text_frame', False) or _shape_is_title(shape):
                continue
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    if run.font.size is not None:
                        minimum = min(minimum, _emu_to_pt(int(run.font.size)))
    return minimum if minimum < 999.0 else 0.0


def _shape_bottom_max(path: Path) -> int:
    from pptx import Presentation

    prs = Presentation(str(path))
    max_bottom = 0
    max_y = int(prs.slide_height)
    for slide in prs.slides:
        for shape in slide.shapes:
            bottom = int(shape.top) + int(shape.height)
            if int(shape.top) < max_y:
                max_bottom = max(max_bottom, bottom)
    return max_bottom


def _write_stress_fixture(name: str, dest: Path) -> Path:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches, Pt

    dest.mkdir(parents=True, exist_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    blank = prs.slide_layouts[6]

    if name == 'overlapping_pictures':
        slide = prs.slides.add_slide(blank)
        slide.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(8), Inches(0.6)).text_frame.text = 'Stress pictures'
        for idx, (x, y) in enumerate([(0.4, 1.0), (0.8, 1.2), (1.2, 0.9)]):
            slide.shapes.add_picture(
                _solid_png(dest.parent / f'.stress-pixel-{idx}.png', color=(40 + idx * 40, 80, 120)),
                Inches(x),
                Inches(y),
                width=Inches(3),
            )
        path = dest / 'fixture_overlapping_pictures.pptx'
        prs.save(str(path))
        return path

    if name == 'words_plus_picture':
        slide = prs.slides.add_slide(blank)
        slide.shapes.add_textbox(Inches(0.6), Inches(0.5), Inches(7), Inches(1)).text_frame.text = '週報摘要'
        slide.shapes.add_picture(
            _solid_png(dest.parent / '.stress-wordpic.png', color=(90, 140, 180)),
            Inches(1),
            Inches(2),
            width=Inches(4),
        )
        path = dest / 'fixture_words_plus_picture.pptx'
        prs.save(str(path))
        return path

    if name == 'off_canvas_text_picture':
        slide = prs.slides.add_slide(blank)
        off = slide.shapes.add_textbox(Inches(11), Inches(0.5), Inches(2), Inches(0.6))
        off.text_frame.text = '畫布外標題'
        slide.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(3), Inches(0.5)).text_frame.text = '內文'
        slide.shapes.add_picture(
            _solid_png(dest.parent / '.stress-offcanvas.png', color=(120, 90, 60)),
            Inches(10.5),
            Inches(4),
            width=Inches(2),
        )
        path = dest / 'fixture_off_canvas.pptx'
        prs.save(str(path))
        return path

    if name == 'overlapping_bar_charts':
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = '雙圖表'
        for idx, (series_name, x) in enumerate([('系列甲', 0.6), ('系列乙', 4.5)]):
            data = CategoryChartData()
            data.categories = ['Q1', 'Q2']
            data.add_series(series_name, (1 + idx, 2 + idx))
            slide.shapes.add_chart(
                XL_CHART_TYPE.COLUMN_CLUSTERED,
                Inches(x),
                Inches(1.5),
                Inches(3.5),
                Inches(3),
                data,
            )
        path = dest / 'fixture_two_charts.pptx'
        prs.save(str(path))
        return path

    if name == 'long_text_500':
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = '長文'
        body = slide.shapes.add_textbox(Inches(0.6), Inches(1.2), Inches(8), Inches(5))
        body.text_frame.word_wrap = True
        paragraph = body.text_frame.paragraphs[0]
        run = paragraph.add_run()
        run.text = '測' * 520
        run.font.size = Pt(14)
        path = dest / 'fixture_long_text.pptx'
        prs.save(str(path))
        return path

    raise ValueError(f'unknown stress fixture: {name}')


def _solid_png(path: Path, *, color: tuple[int, int, int]) -> str:
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError('Pillow required for stress fixtures') from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', (32, 32), color)
    img.save(path)
    return str(path)


def _evaluate_stress_fixture(name: str, converted: Path, source: Path) -> tuple[bool, str]:
    from pptx import Presentation

    from pptx.enum.shapes import MSO_SHAPE_TYPE

    if name == 'overlapping_pictures':
        prs = Presentation(str(converted))
        picture_total = 0
        for slide in prs.slides:
            pics = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
            picture_total += len(pics)
            for left_idx in range(len(pics)):
                for right_idx in range(left_idx + 1, len(pics)):
                    if _bounds_overlap(_visual_bounds(pics[left_idx]), _visual_bounds(pics[right_idx])):
                        return (False, 'overlapping pictures on one slide')
        return (picture_total >= 2, f'picture_count={picture_total}')

    if name == 'words_plus_picture':
        blob = _collect_visible_text(Presentation(str(converted)))
        has_words = '週報摘要' in blob
        has_pic = any(
            s.shape_type == MSO_SHAPE_TYPE.PICTURE for s in Presentation(str(converted)).slides[0].shapes
        )
        ok = has_words and has_pic
        return (ok, f'words={has_words} picture={has_pic}')

    if name == 'off_canvas_text_picture':
        prs = Presentation(str(converted))
        max_x = int(prs.slide_width)
        for shape in prs.slides[0].shapes:
            if getattr(shape, 'has_text_frame', False):
                if int(shape.left) + int(shape.width) > max_x + 50000:
                    return (False, 'text remains off-canvas')
                if '畫布外' in (shape.text_frame.text or '') and int(shape.left) > max_x:
                    return (False, 'off-canvas label still outside')
        return (True, 'on-canvas')

    if name == 'overlapping_bar_charts':
        names = _series_names(converted)
        ok = '系列甲' in names and '系列乙' in names
        return (ok, f'series={names}')

    if name == 'long_text_500':
        bottom = _shape_bottom_max(converted)
        prs = Presentation(str(converted))
        max_y = int(prs.slide_height)
        min_pt = _min_body_pt(converted)
        blob = _collect_visible_text(prs)
        ok = bottom <= max_y + 50000 and min_pt >= MIN_BODY_PT and len(blob) >= 500
        return (ok, f'bottom={bottom} max_y={max_y} min_pt={min_pt} chars={len(blob)}')

    return (False, 'unknown fixture')


def stress_company(*, artifacts_dir: str | Path) -> dict[str, Any]:
    root = Path(artifacts_dir).expanduser().resolve(strict=False)
    if not any(_is_within(root, out_root) for out_root in OUTPUT_ROOTS()):
        raise ValueError(f'artifacts_dir is outside approved roots: {root}')
    if ' ' in str(root):
        raise ValueError('artifacts_dir path must not contain spaces')
    fixture_root = root / 'pptx_company_convert_stress'
    fixture_root.mkdir(parents=True, exist_ok=True)
    template_info, _template = _template_hashes()
    cases = (
        'overlapping_pictures',
        'words_plus_picture',
        'off_canvas_text_picture',
        'overlapping_bar_charts',
        'long_text_500',
    )
    results: list[dict[str, Any]] = []
    for case in cases:
        source = _write_stress_fixture(case, fixture_root)
        out = fixture_root / f'converted_{case}.pptx'
        conv = convert_company(source_path=source, output_path=out, overwrite=True)
        passed, reason = _evaluate_stress_fixture(case, out, source)
        results.append(
            {
                'fixture': case,
                'pass': passed and conv.get('status') == 'ok',
                'reason': reason if passed else f'{reason}; convert_status={conv.get("status")}',
                'source': str(source),
                'output': str(out),
            }
        )
    report_path = fixture_root / 'stress_report.json'
    report_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    all_ok = all(row['pass'] for row in results)
    return _base_receipt(
        action='stress',
        status='ok' if all_ok else 'blocked',
        template=template_info,
        stress_report=str(report_path),
        results=results,
    )


def run_action(
    *,
    action: str,
    source_path: str | Path | None = None,
    output_path: str | Path | None = None,
    artifacts_dir: str | Path | None = None,
    source_sha256: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    action = str(action or 'inspect').strip().lower()
    if action == 'list':
        return list_company()
    if action == 'inspect':
        if source_path is None:
            raise ValueError('source_path is required for action=inspect')
        return inspect_company(source_path=source_path)
    if action == 'convert':
        if source_path is None or output_path is None:
            raise ValueError('source_path and output_path are required for action=convert')
        return convert_company(
            source_path=source_path,
            output_path=output_path,
            source_sha256=source_sha256,
            overwrite=overwrite,
        )
    if action == 'stress':
        if artifacts_dir is None:
            raise ValueError('artifacts_dir is required for action=stress')
        return stress_company(artifacts_dir=artifacts_dir)
    raise ValueError('action must be one of: list, inspect, convert, stress')
