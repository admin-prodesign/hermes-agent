#!/usr/bin/env python3
"""Employee-facing unified PPTX tool: list, convert, classify_picture, generate, edit.

convert and generate avoid vision; classify_picture uses one bounded vision call per request.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from tools.pd_one_ops.pd_one_pptx_ops import (
    INPUT_ROOTS,
    OUTPUT_ROOTS,
    _is_within,
    _require_path,
    _require_sha256,
    _sha256,
    inspect_or_stage_many,
    load_firm_presentation,
    load_prepare_deck_module,
    resolve_firm_template,
    save_presentation,
)

CAPABILITY = 'pd_one_pptx'
MODEL_STARTED = False
PICTURE_READ_TOKENS = 0
MAX_SLIDES = 20
MIN_BODY_PT = 14.0
MIN_TITLE_PT = 28.0
SAMPLE_SUBTITLE_STRINGS = (
    '成型部 · Injection Molding',
    '週會 Weekly review · 內部使用 Internal',
)
LAYOUT_COVER = '封面 Title'
LAYOUT_CONTENT = '內文 Content'

ACTION_REGISTRY: dict[str, dict[str, str]] = {
    'list': {
        'purpose': 'Return available action names and one-line descriptions (no paths).',
    },
    'convert': {
        'purpose': 'Stage company-template conversion from an approved source PPTX (never overwrites source).',
    },
    'classify_picture': {
        'purpose': 'Classify one embedded picture (one vision call) and return keep vs convert disposition.',
    },
    'generate': {
        'purpose': 'Author a new deck from a caller-supplied JSON spec via the firm template.',
    },
    'edit': {
        'purpose': 'Stage 1–8 unique exact visible-text replacements; source is never overwritten.',
    },
}

_LOGGER = logging.getLogger('pd_one_ops')


def _base_receipt(*, action: str, status: str = 'ok', **extra: Any) -> dict[str, Any]:
    return {
        'status': status,
        'capability': CAPABILITY,
        'action': action,
        'model_started': MODEL_STARTED,
        'picture_read_tokens': PICTURE_READ_TOKENS,
        **extra,
    }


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


def _prepare_deck_module() -> Any:
    return load_prepare_deck_module('pd_one_prepare_deck')


def _begin_authoring_presentation() -> tuple[Any, Any]:
    helper = _prepare_deck_module()
    prs = load_firm_presentation()
    helper._drop_all_slides(prs)
    helper._strip_sample_shapes(prs)
    helper._clear_all_subtitle_list_styles(prs)
    return prs, helper


def _layout_by_name(presentation: Any, helper: Any, layout_key: str) -> Any:
    if layout_key == 'cover':
        return helper.layout_by_name(presentation, LAYOUT_COVER)
    if layout_key == 'content':
        return helper.layout_by_name(presentation, LAYOUT_CONTENT)
    raise ValueError('slide layout must be cover or content')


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


def _fix_title_horizontal(shape: Any) -> None:
    from pptx.oxml.ns import qn

    for body in shape._element.iter(qn('a:bodyPr')):
        body.attrib.pop('vert', None)


def _fill_body_placeholder(slide: Any, lines: list[str]) -> None:
    from pptx.enum.shapes import PP_PLACEHOLDER

    skip = {
        PP_PLACEHOLDER.TITLE,
        PP_PLACEHOLDER.CENTER_TITLE,
        PP_PLACEHOLDER.SUBTITLE,
        PP_PLACEHOLDER.DATE,
        PP_PLACEHOLDER.FOOTER,
        PP_PLACEHOLDER.SLIDE_NUMBER,
        PP_PLACEHOLDER.CHART,
    }
    text = '\n'.join(line for line in lines if line)
    for shape in slide.placeholders:
        if shape.placeholder_format.type in skip:
            continue
        if shape.has_text_frame:
            shape.text = text
            _set_font_floor(shape, is_title=False)
            return
    raise ValueError('content slide has no body placeholder for text')


def _add_table(slide: Any, headers: list[str], rows: list[list[str]]) -> None:
    from pptx.util import Inches

    if not headers:
        raise ValueError('table headers must be a non-empty list of strings')
    ncol = len(headers)
    nrow = len(rows) + 1
    if nrow > 30 or ncol > 12:
        raise ValueError('table exceeds supported dimensions')
    for row in rows:
        if len(row) != ncol:
            raise ValueError('each table row must match header column count')
    left, top, width, height = Inches(0.8), Inches(2.2), Inches(8.5), Inches(3.5)
    table_shape = slide.shapes.add_table(nrow, ncol, left, top, width, height)
    table = table_shape.table
    for col, value in enumerate(headers):
        cell = table.cell(0, col)
        cell.text = value
        if cell.text_frame.paragraphs[0].runs:
            _set_font_floor(cell, is_title=False)
    for rindex, row in enumerate(rows, start=1):
        for cindex, value in enumerate(row):
            cell = table.cell(rindex, cindex)
            cell.text = value
            if cell.text_frame.paragraphs[0].runs:
                _set_font_floor(cell, is_title=False)


def _parse_generate_spec(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, str):
        spec = json.loads(raw)
    elif isinstance(raw, dict):
        spec = raw
    else:
        raise ValueError('spec must be a JSON object or JSON string')
    if not isinstance(spec, dict):
        raise ValueError('spec must be a JSON object')
    title = spec.get('title')
    if not isinstance(title, str) or not title.strip():
        raise ValueError('spec.title must be a non-empty string')
    subtitle = spec.get('subtitle')
    if subtitle is not None and not isinstance(subtitle, str):
        raise ValueError('spec.subtitle must be a string when provided')
    slides = spec.get('slides')
    if not isinstance(slides, list) or not 1 <= len(slides) <= MAX_SLIDES:
        raise ValueError(f'spec.slides must contain 1-{MAX_SLIDES} slide objects')
    parsed_slides: list[dict[str, Any]] = []
    for index, slide in enumerate(slides):
        if not isinstance(slide, dict):
            raise ValueError(f'slides[{index}] must be an object')
        layout = str(slide.get('layout') or '').strip().lower()
        if layout not in {'cover', 'content'}:
            raise ValueError(f'slides[{index}].layout must be cover or content')
        slide_title = slide.get('title')
        if not isinstance(slide_title, str) or not slide_title.strip():
            raise ValueError(f'slides[{index}].title must be a non-empty string')
        body = slide.get('body', [])
        if not isinstance(body, list) or not all(isinstance(line, str) for line in body):
            raise ValueError(f'slides[{index}].body must be a list of strings')
        table = slide.get('table')
        parsed_table = None
        if table is not None:
            if not isinstance(table, dict):
                raise ValueError(f'slides[{index}].table must be an object')
            headers = table.get('headers')
            rows = table.get('rows')
            if not isinstance(headers, list) or not all(isinstance(h, str) for h in headers):
                raise ValueError(f'slides[{index}].table.headers must be a list of strings')
            if not isinstance(rows, list) or not all(
                isinstance(row, list) and all(isinstance(cell, str) for cell in row) for row in rows
            ):
                raise ValueError(f'slides[{index}].table.rows must be a list of string rows')
            parsed_table = {'headers': headers, 'rows': rows}
        parsed_slides.append(
            {'layout': layout, 'title': slide_title.strip(), 'body': list(body), 'table': parsed_table}
        )
    return {'title': title.strip(), 'subtitle': subtitle.strip() if isinstance(subtitle, str) else None, 'slides': parsed_slides}


def action_list() -> dict[str, Any]:
    actions = {
        name: {'purpose': meta['purpose']}
        for name, meta in ACTION_REGISTRY.items()
    }
    return _base_receipt(action='list', actions=actions)


def action_convert(
    *,
    source_path: str | Path,
    output_path: str | Path,
    source_sha256: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    from tools.pd_one_ops import pd_one_pptx_company_convert as company

    source = _require_path(source_path, INPUT_ROOTS(), 'source')
    fp = company.fingerprint_deck(source)
    if fp.get('deck_class') == 'picture_only':
        return _base_receipt(
            action='convert',
            status='blocked',
            blocker='picture_deck_needs_spec',
            fingerprint=fp,
            convert_path=fp.get('convert_path'),
            guidance='Classify and read each slide picture, save slide specs, then build natively without repasting slide PNGs.',
            source={'path': str(source), 'sha256': _sha256(source)},
        )
    result = company.run_action(
        action='convert',
        source_path=source_path,
        output_path=output_path,
        source_sha256=source_sha256,
        overwrite=overwrite,
    )
    result['capability'] = CAPABILITY
    result['delegated_from'] = company.CAPABILITY
    return result


def action_classify_picture(
    *,
    source_path: str | Path,
    slide_index: int,
    picture_index: int = 1,
    usage_path: str | Path | None = None,
) -> dict[str, Any]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    from tools.pd_one_ops.pd_one_pptx_picture_class import (
        picture_png_bytes,
        run_classify_picture,
        sorted_picture_shapes,
    )

    source = _require_path(source_path, INPUT_ROOTS(), 'source')
    if source.suffix.lower() != '.pptx':
        raise ValueError('source must be a .pptx')
    if slide_index < 1 or picture_index < 1:
        raise ValueError('slide_index and picture_index must be >= 1')
    prs = Presentation(str(source))
    if slide_index > len(prs.slides):
        raise ValueError(f'slide_index {slide_index} exceeds slide_count {len(prs.slides)}')
    slide = prs.slides[slide_index - 1]
    pictures = sorted_picture_shapes(slide)
    if picture_index > len(pictures):
        raise ValueError(f'picture_index {picture_index} exceeds picture_count {len(pictures)}')
    shape = pictures[picture_index - 1]
    if shape.shape_type != MSO_SHAPE_TYPE.PICTURE:
        raise ValueError('shape is not a picture')
    usage = str(usage_path) if usage_path else None
    result = run_classify_picture(
        slide_index=slide_index,
        picture_index=picture_index,
        png_bytes=picture_png_bytes(shape),
        usage_path=usage,
    )
    receipt = _base_receipt(
        action='classify_picture',
        status=result.get('status', 'blocked'),
        source={'path': str(source), 'sha256': _sha256(source)},
        slide_index=slide_index,
        picture_index=picture_index,
        model_started=bool(result.get('picture_read_tokens')),
        picture_read_tokens=int(result.get('picture_read_tokens') or 0),
    )
    if result.get('blocker'):
        receipt['blocker'] = result['blocker']
    if result.get('classification'):
        receipt['classification'] = result['classification']
    if result.get('warning'):
        receipt['warning'] = result['warning']
    return receipt


def action_generate(
    *,
    spec: str | dict[str, Any],
    output_path: str | Path,
    overwrite: bool = False,
) -> dict[str, Any]:
    parsed = _parse_generate_spec(spec)
    output = _require_output(output_path, overwrite=overwrite)
    presentation, helper = _begin_authoring_presentation()

    for slide_spec in parsed['slides']:
        layout = _layout_by_name(presentation, helper, slide_spec['layout'])
        slide = presentation.slides.add_slide(layout)
        title_shape = slide.shapes.title
        title_shape.text = slide_spec['title']
        _fix_title_horizontal(title_shape)
        _set_font_floor(title_shape, is_title=True)
        if slide_spec['layout'] == 'cover' and parsed.get('subtitle'):
            helper.set_cover_subtitle(slide, parsed['subtitle'])
        if slide_spec['layout'] == 'content':
            if slide_spec['body']:
                _fill_body_placeholder(slide, slide_spec['body'])
            if slide_spec['table']:
                _add_table(slide, slide_spec['table']['headers'], slide_spec['table']['rows'])

    helper.finish_authoring(presentation)
    save_receipt = save_presentation(presentation, output)
    return _base_receipt(
        action='generate',
        output=str(output),
        output_sha256=save_receipt.get('sha256'),
        slide_count=len(presentation.slides),
        template=str(resolve_firm_template()),
        save=save_receipt,
        safety={
            'source_never_overwritten': True,
            'sealed_template_never_overwritten': True,
            'caller_supplied_text_only': True,
            'external_delivery': False,
        },
    )


def _employee_edit_receipt(raw: dict[str, Any]) -> dict[str, Any]:
    receipt = dict(raw)
    receipt['capability'] = CAPABILITY
    safety = dict(receipt.get('safety') or {})
    safety['admin_only'] = False
    receipt['safety'] = safety
    return receipt


def action_edit(
    *,
    input_path: str | Path,
    replacements: list[list[str]] | list[tuple[str, str]],
    output_path: str | Path,
    source_sha256: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    source = _require_path(input_path, INPUT_ROOTS(), 'input')
    before = _sha256(source)
    staged = _require_output(output_path, overwrite=overwrite)
    if staged == source:
        raise ValueError('output must be a separate .pptx under an approved staged artifact root')
    result = inspect_or_stage_many(
        action='stage',
        input_path=source,
        replacements=replacements,
        output_path=staged,
        source_sha256=source_sha256,
        overwrite=overwrite,
    )
    receipt = _employee_edit_receipt(result)
    if _sha256(source) != before:
        raise RuntimeError('source file changed during edit staging')
    return receipt


def run_action(
    *,
    action: str,
    source_path: str | Path | None = None,
    output_path: str | Path | None = None,
    spec: str | dict[str, Any] | None = None,
    input_path: str | Path | None = None,
    replacements: list[list[str]] | None = None,
    source_sha256: str | None = None,
    overwrite: bool = False,
    slide_index: int | None = None,
    picture_index: int = 1,
    usage_path: str | Path | None = None,
) -> dict[str, Any]:
    action = str(action or '').strip().lower()
    if action not in ACTION_REGISTRY:
        raise ValueError(f'action must be one of: {", ".join(ACTION_REGISTRY)}')
    _require_sha256(source_sha256)
    if action == 'list':
        return action_list()
    if action == 'classify_picture':
        if source_path is None or slide_index is None:
            raise ValueError('source_path and slide_index are required for action=classify_picture')
        return action_classify_picture(
            source_path=source_path,
            slide_index=int(slide_index),
            picture_index=int(picture_index),
            usage_path=usage_path,
        )
    if action == 'convert':
        if source_path is None or output_path is None:
            raise ValueError('source_path and output_path are required for action=convert')
        return action_convert(
            source_path=source_path,
            output_path=output_path,
            source_sha256=source_sha256,
            overwrite=overwrite,
        )
    if action == 'generate':
        if spec is None or output_path is None:
            raise ValueError('spec and output_path are required for action=generate')
        return action_generate(spec=spec, output_path=output_path, overwrite=overwrite)
    if action == 'edit':
        if input_path is None or output_path is None or not replacements:
            raise ValueError('input_path, output_path, and replacements are required for action=edit')
        return action_edit(
            input_path=input_path,
            replacements=replacements,
            output_path=output_path,
            source_sha256=source_sha256,
            overwrite=overwrite,
        )
    raise ValueError(f'unsupported action: {action}')


__all__ = ['ACTION_REGISTRY', 'CAPABILITY', 'run_action']