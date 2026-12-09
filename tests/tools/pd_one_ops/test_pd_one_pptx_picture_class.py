"""Picture keep/convert disposition (no vision model)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.util import Inches

from tools.pd_one_ops import pd_one_pptx as unified
from tools.pd_one_ops import pd_one_pptx_company_convert as company
from tools.pd_one_ops import pd_one_pptx_ops as pptx_ops
from tools.pd_one_ops import pd_one_pptx_picture_build as picture_build
from tools.pd_one_ops import pd_one_pptx_picture_class as picture_class
from tools.pd_one_ops import pd_one_pptx_picture_read as picture_read
from tools.pd_one_ops import pd_one_pptx_text_picture as text_picture

REPO = Path(__file__).resolve().parents[3]
FIRM_TEMPLATE = REPO / "profiles/pdone/skills/pd-one/pd-one-firm-template/firm-template.pptx"

PROCUREMENT_TITLE = "成本差異與採購優化策略建議"
PROCUREMENT_LINES = [
    "15.3元/KG",
    "12.57%～16.39%",
    "8.62%",
    "66萬 KG",
    "7032E3",
    "A-300P",
]


@pytest.mark.parametrize(
    ("pixel_class", "critical", "unclear", "expected"),
    [
        ("photograph", False, False, "keep"),
        ("annotated_photograph", False, False, "keep"),
        ("screenshot", False, False, "convert"),
        ("table_chart_diagram", False, False, "convert"),
        ("designed_non_photo", False, False, "convert"),
        ("generated_graphic", False, False, "convert"),
        ("designed_non_photo", True, False, "keep"),
        ("table_chart_diagram", False, True, "keep"),
        ("unclear", False, False, "keep"),
    ],
)
def test_decide_picture_disposition_contract(pixel_class, critical, unclear, expected):
    assert (
        picture_class.decide_picture_disposition(
            pixel_class,
            critical_labels_present=critical,
            values_unclear=unclear,
        )
        == expected
    )


@pytest.fixture()
def pdone_roots(tmp_path, monkeypatch):
    profile = tmp_path / "pdone"
    (profile / "artifacts").mkdir(parents=True)
    (profile / "tmp").mkdir(parents=True)
    (profile / "cache/documents").mkdir(parents=True)
    (profile / "templates").mkdir(parents=True)
    if FIRM_TEMPLATE.is_file():
        shutil.copy2(FIRM_TEMPLATE, profile / "templates/firm-template.pptx")
    monkeypatch.setattr(pptx_ops, "ROOT", lambda: profile)
    monkeypatch.setattr(company, "INPUT_ROOTS", pptx_ops.INPUT_ROOTS)
    monkeypatch.setattr(company, "OUTPUT_ROOTS", pptx_ops.OUTPUT_ROOTS)
    monkeypatch.setattr(
        pptx_ops,
        "FIRM_TEMPLATE",
        lambda: profile / "templates/firm-template.pptx",
    )
    monkeypatch.setattr(
        company,
        "resolve_firm_template",
        lambda: profile / "templates/firm-template.pptx",
    )
    ok_sanitize = lambda *_a, **_k: {"status": "ok"}
    monkeypatch.setattr(pptx_ops, "_run_sanitize", ok_sanitize)
    monkeypatch.setattr(pptx_ops, "_run_no_corruption_gate", ok_sanitize)
    monkeypatch.setattr(company, "_run_sanitize", ok_sanitize)
    monkeypatch.setattr(company, "_run_no_corruption_gate", ok_sanitize)
    return profile


def _png(path: Path, color: tuple[int, int, int] = (20, 100, 200)) -> str:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), color).save(path)
    return str(path)


def _write_text_plus_picture(path: Path, png: Path) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "週報標題"
    slide.shapes.add_picture(_png(png), Inches(1), Inches(1.5), width=Inches(5))
    prs.save(str(path))


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_classify_picture_refuses_when_reader_unavailable(pdone_roots, monkeypatch):
    source = pdone_roots / "artifacts/classify_src.pptx"
    _write_text_plus_picture(source, pdone_roots / "artifacts/classify_px.png")
    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: False)
    result = unified.action_classify_picture(
        source_path=source,
        slide_index=1,
        picture_index=1,
    )
    assert result["status"] == "blocked"
    assert result["blocker"] == "picture_reader_unavailable"
    assert result["picture_read_tokens"] == 0


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_build_picture_deck_does_not_start_model(pdone_roots):
    spec = {
        "schema": "pd-one.pptx-slide-spec.v1",
        "slide_index": 1,
        "depicts": "cards",
        "layout": "內文 Content",
        "title": PROCUREMENT_TITLE,
        "lines": PROCUREMENT_LINES,
    }
    source = pdone_roots / "artifacts/build_src.pptx"
    out = pdone_roots / "artifacts/build_out.pptx"
    _write_text_plus_picture(source, pdone_roots / "artifacts/build_px.png")
    meta = picture_build.build_picture_deck([spec], output=out, source=source)
    assert meta.get("output_sha256")
    blob = company._package_text(out)
    assert PROCUREMENT_TITLE in blob
    for line in PROCUREMENT_LINES:
        assert line in blob
    prs = Presentation(str(out))
    assert prs.slides[0].shapes.title.text == PROCUREMENT_TITLE


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_text_plus_designed_picture_converts_without_pasting_png(pdone_roots, monkeypatch):
    source = pdone_roots / "artifacts/mixed_designed.pptx"
    out = pdone_roots / "artifacts/mixed_designed_out.pptx"
    png = pdone_roots / "artifacts/mixed_designed_px.png"
    _write_text_plus_picture(source, png)
    src_hash = hashlib.sha256(png.read_bytes()).hexdigest()

    def _classify(**_kwargs):
        return {
            "status": "ok",
            "picture_read_tokens": 1,
            "classification": {
                "pixel_class": "designed_non_photo",
                "disposition": "convert",
                "slide_index": 1,
                "picture_index": 1,
            },
        }

    def _read_once(*, slide_index, png_bytes, call_fn=None):
        spec = {
            "schema": "pd-one.pptx-slide-spec.v1",
            "slide_index": slide_index,
            "depicts": "procurement cards",
            "layout": "內文 Content",
            "title": PROCUREMENT_TITLE,
            "lines": PROCUREMENT_LINES,
        }
        return spec, 2, None

    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: True)
    monkeypatch.setattr(picture_class, "run_classify_picture", _classify)
    monkeypatch.setattr(picture_read, "read_slide_spec_once", _read_once)
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    assert result["status"] == "ok"
    assert result["picture_disposition"][0]["status"] == "converted"
    prs = Presentation(str(out))
    assert prs.slides[0].shapes.title.text == PROCUREMENT_TITLE
    assert text_picture.picture_blob_hashes_sorted(prs.slides[0].shapes) == []
    blob = company._package_text(out)
    for line in PROCUREMENT_LINES:
        assert line in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_text_plus_photograph_keeps_picture_bytes(pdone_roots, monkeypatch):
    source = pdone_roots / "artifacts/mixed_photo.pptx"
    out = pdone_roots / "artifacts/mixed_photo_out.pptx"
    png = pdone_roots / "artifacts/mixed_photo_px.png"
    _write_text_plus_picture(source, png)
    before = hashlib.sha256(png.read_bytes()).hexdigest()

    monkeypatch.setattr(
        picture_class,
        "run_classify_picture",
        lambda **_k: {
            "status": "ok",
            "picture_read_tokens": 1,
            "classification": {
                "pixel_class": "photograph",
                "disposition": "keep",
                "slide_index": 1,
                "picture_index": 1,
            },
        },
    )
    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: True)

    def _fail_read(**_kwargs):
        raise AssertionError("read_slide_spec_once must not run for keep disposition")

    monkeypatch.setattr(picture_read, "read_slide_spec_once", _fail_read)
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    prs = Presentation(str(out))
    digests = text_picture.picture_blob_hashes_sorted(prs.slides[0].shapes)
    assert len(digests) == 1
    assert digests[0] == before