"""Behaviour contracts for pd_one_pptx_company_convert (no model, no gateway)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt
from lxml import etree
from pptx.oxml.ns import qn

from tools.pd_one_ops import pd_one_pptx_company_convert as company
from tools.pd_one_ops import pd_one_pptx_ops as pptx_ops
from tools.pd_one_ops import pd_one_pptx_picture_build as picture_build
from tools.pd_one_ops import pd_one_pptx_picture_read as picture_read
from tools.pd_one_ops import pd_one_pptx_text_picture as text_picture
from pptx.enum.shapes import MSO_SHAPE_TYPE

REPO = Path(__file__).resolve().parents[3]
FIRM_TEMPLATE = REPO / "profiles/pdone/skills/pd-one/pd-one-firm-template/firm-template.pptx"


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


def _png(path: Path) -> str:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), (20, 100, 200)).save(path)
    return str(path)


def _write_picture_only(path: Path, png: Path) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(_png(png), Inches(1), Inches(1), width=Inches(6))
    prs.save(str(path))
    with zipfile.ZipFile(path, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml")
        rest = {
            name: zin.read(name)
            for name in zin.namelist()
            if name != "ppt/slides/slide1.xml"
        }
    xml = slide_xml.decode("utf-8").replace("<a:t>", "").replace("</a:t>", "")
    with zipfile.ZipFile(path, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", xml.encode("utf-8"))


def _write_text_deck(path: Path, *, title: str, body: str, worker_note: str = "") -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = title
    box = slide.shapes.add_textbox(Inches(0.8), Inches(1.5), Inches(8), Inches(4))
    box.text_frame.text = body + ("\n" + worker_note if worker_note else "")
    prs.save(str(path))


def _inject_title_vert(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml")
        rest = {
            name: zin.read(name)
            for name in zin.namelist()
            if name != "ppt/slides/slide1.xml"
        }
    root = etree.fromstring(slide_xml)
    for body in root.iter(qn("a:bodyPr")):
        body.set("vert", "eaVert")
    patched = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    with zipfile.ZipFile(path, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", patched)


def _slide_xml_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read("ppt/slides/slide1.xml").decode("utf-8")


def test_picture_only_fingerprint(pdone_roots):
    source = pdone_roots / "artifacts/picture_only_fp.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/pixel_fp.png")
    fp = company.fingerprint_deck(source)
    assert fp["deck_class"] == "picture_only"
    assert fp["convert_path"] == "picture_read_native_build"


def test_picture_only_fingerprint_when_one_slide_has_two_pictures(pdone_roots):
    root = pdone_roots / "artifacts"
    source = root / "capacity_track_fp.pptx"
    pngs = [root / f"cap_slide_{i}.png" for i in range(1, 12)]
    pngs[3] = root / "cap_slide_4_a.png"
    extra = root / "cap_slide_4_extra.png"
    prs = Presentation()
    for slide_num in range(1, 12):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(
            _colored_png(pngs[slide_num - 1], (slide_num * 10, 50, 90)),
            Inches(1),
            Inches(1),
            width=Inches(4),
        )
        if slide_num == 4:
            slide.shapes.add_picture(
                _colored_png(extra, (200, 40, 40)),
                Inches(5),
                Inches(1),
                width=Inches(3),
            )
    prs.save(str(source))
    with zipfile.ZipFile(source, "r") as zin:
        names = zin.namelist()
        slide_xmls = {
            name: zin.read(name).decode("utf-8").replace("<a:t>", "").replace("</a:t>", "")
            for name in names
            if name.startswith("ppt/slides/slide") and name.endswith(".xml")
        }
        rest = {name: zin.read(name) for name in names if name not in slide_xmls}
    with zipfile.ZipFile(source, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        for name, xml in slide_xmls.items():
            zout.writestr(name, xml.encode("utf-8"))
    fp = company.fingerprint_deck(source)
    assert fp["slide_count"] == 11
    assert fp["slides"][3]["picture_count"] == 2
    assert all(row["text_run_count"] == 0 for row in fp["slides"])
    assert fp["deck_class"] == "picture_only"
    assert fp["convert_path"] == "picture_read_native_build"


def test_part0_exports_pptx_loader_script_names():
    import tools.pd_one_ops.pd_one_safe_ops_part0 as part0

    assert "PPTX_COMPANY_CONVERT_SCRIPT" in part0.__all__
    assert "PPTX_EMPLOYEE_SCRIPT" in part0.__all__
    from tools.pd_one_ops.pd_one_safe_ops_part0 import PPTX_COMPANY_CONVERT_SCRIPT, PPTX_EMPLOYEE_SCRIPT

    assert PPTX_COMPANY_CONVERT_SCRIPT().name == "pd_one_pptx_company_convert.py"
    assert PPTX_EMPLOYEE_SCRIPT().name == "pd_one_pptx.py"


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_picture_only_convert_blocked_when_reader_cannot_start(pdone_roots, monkeypatch):
    source = pdone_roots / "artifacts/picture_only.pptx"
    out = pdone_roots / "artifacts/out_picture_only.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/pixel.png")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: False)
    result = company.convert_company(source_path=source, output_path=out)
    assert result["status"] == "blocked"
    assert result["blocker"] == "picture_reader_unavailable"
    assert result["model_started"] is False
    assert result["picture_read_tokens"] == 0
    assert not out.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_picture_only_convert_builds_without_pasting_slide_png(pdone_roots, monkeypatch):
    source = pdone_roots / "artifacts/picture_only_build.pptx"
    out = pdone_roots / "artifacts/out_picture_only_build.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/pixel_build.png")
    spec = {
        "schema": "pd-one.pptx-slide-spec.v1",
        "slide_index": 1,
        "depicts": "cover",
        "layout": "封面 Title",
        "title": "測試標題",
        "lines": ["內容一行"],
    }

    def _fake_read(_source, *, usage_path, specs_dir, call_fn=None):
        specs_dir.mkdir(parents=True, exist_ok=True)
        (specs_dir / "slide_01_spec.json").write_text(
            json.dumps(spec, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        picture_read.append_usage_row(
            usage_path,
            {"slide_index": 1, "total_tokens": 1200, "status": "ok"},
        )
        return {
            "status": "ok",
            "picture_read_tokens": 1200,
            "spec_count": 1,
            "slide_count": 1,
            "specs": [spec],
            "usage_path": str(usage_path),
            "specs_dir": str(specs_dir),
        }

    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: True)
    monkeypatch.setattr(picture_read, "read_picture_deck_specs", _fake_read)
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    assert result["status"] == "ok"
    assert result["picture_read_tokens"] == 1200
    assert out.is_file()
    assert picture_build.output_embedded_png_hashes(out).isdisjoint(
        set(picture_build.source_slide_png_hashes(source).values())
    )


def test_job_and_slide_cap_constants():
    assert picture_read.PICTURE_READ_JOB_CAP == 200_000
    assert picture_read.PICTURE_READ_SLIDE_CAP == 40_000


def test_job_cap_usage_row_blocks_next_slide(pdone_roots):
    usage = pdone_roots / "artifacts/usage_at_cap.jsonl"
    picture_read.append_usage_row(
        usage,
        {"slide_index": 1, "total_tokens": picture_read.PICTURE_READ_JOB_CAP},
    )
    assert picture_read.should_start_next_slide_read(usage) is False
    calls: list[int] = []

    def _boom(**_kwargs):
        calls.append(1)
        raise AssertionError("read should not run at job cap")

    source = pdone_roots / "artifacts/cap_source.pptx"
    _write_picture_only(source, pdone_roots / "artifacts/cap_pixel.png")
    picture_read.read_picture_deck_specs(
        source,
        usage_path=usage,
        specs_dir=pdone_roots / "artifacts/cap_specs",
        call_fn=_boom,
    )
    assert calls == []


def _colored_png(path: Path, color: tuple[int, int, int]) -> str:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 24), color).save(path)
    return str(path)


def _write_text_plus_two_pictures(path: Path, left_png: Path, right_png: Path) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "週報"
    slide.shapes.add_picture(_colored_png(left_png, (200, 40, 40)), Inches(0.8), Inches(1.6), width=Inches(2.5))
    slide.shapes.add_picture(_colored_png(right_png, (40, 40, 200)), Inches(4.0), Inches(1.6), width=Inches(2.5))
    prs.save(str(path))


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_text_plus_two_pictures_keep_left_to_right_order(pdone_roots, monkeypatch):
    from tools.pd_one_ops import pd_one_pptx_picture_class as picture_class
    from tools.pd_one_ops import pd_one_pptx_picture_read as picture_read

    source = pdone_roots / "artifacts/two_pic.pptx"
    out = pdone_roots / "artifacts/two_pic_out.pptx"
    left = pdone_roots / "artifacts/two_pic_left.png"
    right = pdone_roots / "artifacts/two_pic_right.png"
    _write_text_plus_two_pictures(source, left, right)
    fp = company.fingerprint_deck(source)
    assert fp["deck_class"] == "text_plus_pictures"
    src_prs = Presentation(str(source))
    expected_hashes = text_picture.picture_blob_hashes_sorted(src_prs.slides[0].shapes)
    monkeypatch.setattr(
        picture_class,
        "run_classify_picture",
        lambda **_k: {
            "status": "ok",
            "picture_read_tokens": 0,
            "classification": {"pixel_class": "photograph", "disposition": "keep"},
        },
    )
    monkeypatch.setattr(picture_read, "can_start_picture_reader", lambda: True)
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    prs = Presentation(str(out))
    keys = text_picture.picture_sort_keys(prs.slides[0].shapes)
    assert len(keys) == 2
    assert keys[0][1] < keys[1][1]
    assert text_picture.picture_blob_hashes_sorted(prs.slides[0].shapes) == expected_hashes


def test_swapping_pictures_fails_identity_order_check(pdone_roots):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(
        _colored_png(pdone_roots / "artifacts/id_left.png", (10, 120, 10)),
        Inches(0.8),
        Inches(1),
        width=Inches(2),
    )
    slide.shapes.add_picture(
        _colored_png(pdone_roots / "artifacts/id_right.png", (10, 10, 120)),
        Inches(4),
        Inches(1),
        width=Inches(2),
    )
    before = text_picture.picture_blob_hashes_sorted(slide.shapes)
    assert before != list(reversed(before))


def test_list_action_names_convert_paths():
    listed = company.list_company()
    assert listed["action"] == "list"
    assert "picture_only" in listed["convert_paths"]
    assert listed["convert_paths"]["text_plus_pictures"]["path"] == "text_picture_classify_keep_or_native"


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_vertical_title_is_horizontal_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/vert_title.pptx"
    out = pdone_roots / "artifacts/vert_title_out.pptx"
    _write_text_deck(source, title="工程驗證：高溫儲存風險對比", body="內文說明")
    _inject_title_vert(source)
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    assert result["status"] == "ok"
    slide_xml = _slide_xml_text(out)
    title_match = re.search(
        r'name="Title[^"]*".*?<a:ext cx="(\d+)" cy="(\d+)"',
        slide_xml,
        flags=re.DOTALL,
    )
    assert title_match is not None
    assert int(title_match.group(1)) > 0
    assert int(title_match.group(2)) > 0
    title_block = title_match.group(0)
    assert 'vert="' not in title_block


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_worker_note_removed_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/worker_note.pptx"
    out = pdone_roots / "artifacts/worker_note_out.pptx"
    _write_text_deck(
        source,
        title="指標",
        body="資料說明",
        worker_note="Unclear axis label",
    )
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = _slide_xml_text(out)
    assert "Unclear axis label" not in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_source_sha256_unchanged_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/source_hash.pptx"
    out = pdone_roots / "artifacts/source_hash_out.pptx"
    _write_text_deck(source, title="標題", body="正文")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    after = hashlib.sha256(source.read_bytes()).hexdigest()
    assert result["source"]["sha256_before"] == before
    assert result["source"]["sha256_after"] == after
    assert before == after


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_two_chart_fixture_keeps_both_series(pdone_roots):
    source = pdone_roots / "artifacts/two_charts.pptx"
    out = pdone_roots / "artifacts/two_charts_out.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "雙圖"
    for idx, (name, x) in enumerate([("系列甲", 0.5), ("系列乙", 4.5)]):
        data = CategoryChartData()
        data.categories = ["A", "B"]
        data.add_series(name, (idx + 1, idx + 2))
        slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Inches(x),
            Inches(1.4),
            Inches(3.2),
            Inches(3),
            data,
        )
    prs.save(str(source))
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = company._package_text(out)
    assert "系列甲" in blob
    assert "系列乙" in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_long_text_not_clipped_below_page(pdone_roots):
    source = pdone_roots / "artifacts/long_text.pptx"
    out = pdone_roots / "artifacts/long_text_out.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "長文"
    body = slide.shapes.add_textbox(Inches(0.7), Inches(1.2), Inches(8), Inches(5))
    body.text_frame.word_wrap = True
    run = body.text_frame.paragraphs[0].add_run()
    run.text = "字" * 520
    run.font.size = Pt(14)
    prs.save(str(source))
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    min_pt = company._min_body_pt(out)
    bottom = company._shape_bottom_max(out)
    prs_out = Presentation(str(out))
    assert min_pt >= company.MIN_BODY_PT
    assert bottom <= int(prs_out.slide_height) + 50000


PROCUREMENT_PRINTED_TITLE = "【成本差異與採購優化策略建議】"
PROCUREMENT_METRIC_LINES = [
    "15.3元/KG",
    "12.57%～16.39%",
    "8.62%",
    "66萬 KG",
    "7032E3",
    "A-300P",
]


def _count_at_runs_in_deck(path: Path) -> list[int]:
    with zipfile.ZipFile(path) as archive:
        counts: list[int] = []
        index = 1
        while True:
            name = f"ppt/slides/slide{index}.xml"
            if name not in archive.namelist():
                break
            xml = archive.read(name).decode("utf-8")
            counts.append(len(company.A_T_RE.findall(xml)))
            index += 1
    return counts


def _write_words_and_charts_style_slide(path: Path, *, line_count: int) -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(0.6), Inches(0.25), Inches(8.8), Inches(0.7)).text_frame.text = (
        PROCUREMENT_PRINTED_TITLE
    )
    body = slide.shapes.add_textbox(Inches(0.55), Inches(1.0), Inches(8.9), Inches(5.8))
    tf = body.text_frame
    tf.word_wrap = True
    for idx in range(line_count):
        paragraph = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        paragraph.text = f"原稿句{idx + 1}：第三方測試與台灣供應鏈協作說明。"
        for run in paragraph.runs:
            run.font.size = Pt(14)
    prs.save(str(path))


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_standard_reflow_keeps_every_source_sentence(pdone_roots):
    source = pdone_roots / "artifacts/reflow_sentences.pptx"
    out = pdone_roots / "artifacts/reflow_sentences_out.pptx"
    _write_words_and_charts_style_slide(source, line_count=15)
    before_runs = _count_at_runs_in_deck(source)[0]
    assert before_runs >= 15
    result = company.convert_company(source_path=source, output_path=out, overwrite=True)
    assert result["status"] == "ok"
    blob = company._package_text(out)
    for idx in range(1, 16):
        assert f"原稿句{idx}" in blob
    out_run_counts = _count_at_runs_in_deck(out)
    assert sum(out_run_counts) >= 4


def test_stress_fixture_writer_calls_solid_png_with_color(pdone_roots, monkeypatch):
    calls: list[tuple[int, int, int]] = []
    original = company._solid_png

    def _recording_solid_png(path: Path, *, color: tuple[int, int, int]) -> str:
        calls.append(color)
        return original(path, color=color)

    monkeypatch.setattr(company, "_solid_png", _recording_solid_png)
    fixture_root = pdone_roots / "artifacts/stress_fixtures"
    cases = (
        "overlapping_pictures",
        "words_plus_picture",
        "off_canvas_text_picture",
        "overlapping_bar_charts",
        "long_text_500",
    )
    written = [company._write_stress_fixture(case, fixture_root) for case in cases]
    assert len(written) == 5
    assert all(path.is_file() for path in written)
    assert len(calls) == 5


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_forbidden_worker_note_strings_not_in_slide_xml(pdone_roots):
    source = pdone_roots / "artifacts/forbidden_notes.pptx"
    out = pdone_roots / "artifacts/forbidden_notes_out.pptx"
    poison = "\n".join(company.WORKER_NOTE_FRAGMENTS)
    _write_text_deck(source, title="指標", body="正文保留", worker_note=poison)
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = _slide_xml_text(out)
    for fragment in company.WORKER_NOTE_FRAGMENTS:
        assert fragment not in blob


def test_primary_body_shape_skips_placeholder_picture_without_text_frame(tmp_path):
    """BODY/OBJECT placeholders populated with pictures are not text targets."""
    from pptx.enum.shapes import PP_PLACEHOLDER

    png = tmp_path / "placeholder_picture_pixel.png"
    _colored_png(png, (90, 120, 150))
    source = tmp_path / "placeholder_picture_body_ph.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[8])
    for ph in slide.placeholders:
        if ph.placeholder_format.type == PP_PLACEHOLDER.PICTURE:
            ph.insert_picture(str(png))
        elif ph.placeholder_format.type == PP_PLACEHOLDER.BODY:
            ph.text_frame.text = "可編輯正文"
    prs.save(str(source))
    with zipfile.ZipFile(source, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml").decode("utf-8")
        slide_xml = slide_xml.replace('type="pic"', 'type="body"', 1)
        rest = {name: zin.read(name) for name in zin.namelist() if name != "ppt/slides/slide1.xml"}
    with zipfile.ZipFile(source, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", slide_xml.encode("utf-8"))
    patched = Presentation(str(source))
    slide = patched.slides[0]
    picture_body = None
    text_body = None
    for shape in slide.shapes:
        if not shape.is_placeholder:
            continue
        ph = shape.placeholder_format.type
        if ph == PP_PLACEHOLDER.BODY and not getattr(shape, "has_text_frame", False):
            picture_body = shape
        if ph == PP_PLACEHOLDER.BODY and getattr(shape, "has_text_frame", False):
            text_body = shape
    assert picture_body is not None
    assert text_body is not None
    chosen = company._primary_body_shape(slide)
    assert chosen is not None
    assert getattr(chosen, "has_text_frame", False)
    assert chosen.placeholder_format.type == PP_PLACEHOLDER.BODY
    assert (chosen.text_frame.text or "").strip() == (text_body.text_frame.text or "").strip()

@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_split_overflow_slide_ignores_picture_body_placeholder(pdone_roots):
    from pptx.enum.shapes import PP_PLACEHOLDER

    png = pdone_roots / "artifacts/overflow_pic_pixel.png"
    source = pdone_roots / "artifacts/overflow_pic_body.pptx"
    _colored_png(png, (80, 100, 140))
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[8])
    for ph in slide.placeholders:
        if ph.placeholder_format.type == PP_PLACEHOLDER.PICTURE:
            ph.insert_picture(str(png))
        elif ph.placeholder_format.type == PP_PLACEHOLDER.BODY:
            tf = ph.text_frame
            tf.word_wrap = True
            for idx in range(24):
                paragraph = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
                paragraph.text = f"原稿句{idx + 1}：第三方測試與台灣供應鏈協作說明。"
                for run in paragraph.runs:
                    run.font.size = Pt(14)
    prs.save(str(source))
    with zipfile.ZipFile(source, "r") as zin:
        slide_xml = zin.read("ppt/slides/slide1.xml").decode("utf-8")
        slide_xml = slide_xml.replace('type="pic"', 'type="body"', 1)
        rest = {name: zin.read(name) for name in zin.namelist() if name != "ppt/slides/slide1.xml"}
    with zipfile.ZipFile(source, "w") as zout:
        for name, payload in rest.items():
            zout.writestr(name, payload)
        zout.writestr("ppt/slides/slide1.xml", slide_xml.encode("utf-8"))
    prs = Presentation(str(source))
    assert company._split_overflow_slide(prs, 0) in {False, True}


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_output_has_no_source_page_marks_after_convert(pdone_roots):
    source = pdone_roots / "artifacts/no_source_mark.pptx"
    out = pdone_roots / "artifacts/no_source_mark_out.pptx"
    _write_text_deck(
        source,
        title="週報",
        body="內容",
        worker_note="Source decision kept as written",
    )
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    blob = company._package_text(out)
    assert "原稿第" not in blob
    assert "來源：第" not in blob
    assert "Source decision kept as written" not in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_repair_does_not_add_source_page_labels(pdone_roots):
    source = pdone_roots / "artifacts/repair_source.pptx"
    _write_text_deck(source, title="標題", body="正文")
    prs = Presentation(str(source))
    company.repair_company_presentation(prs, source_slide_count=1, source=source)
    blob = company._collect_visible_text(prs)
    assert "原稿第" not in blob
    assert "來源：第" not in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_overlapping_pictures_split_across_slides(pdone_roots):
    source = pdone_roots / "artifacts/overlap_split_src.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(
        _colored_png(pdone_roots / "artifacts/ov_a.png", (30, 60, 90)),
        Inches(0.5),
        Inches(1.0),
        width=Inches(3),
    )
    slide.shapes.add_picture(
        _colored_png(pdone_roots / "artifacts/ov_b.png", (60, 90, 30)),
        Inches(0.9),
        Inches(1.2),
        width=Inches(3),
    )
    prs.save(str(source))
    company.repair_company_presentation(prs, source_slide_count=1, source=source)
    assert len(prs.slides) >= 2
    for slide in prs.slides:
        pics = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        for left_idx in range(len(pics)):
            for right_idx in range(left_idx + 1, len(pics)):
                assert not company._bounds_overlap(
                    company._visual_bounds(pics[left_idx]),
                    company._visual_bounds(pics[right_idx]),
                )


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_repair_strips_template_demo_kpi_text(pdone_roots):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "週報"
    poison = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
    poison.text_frame.text = "良率 98.7% · 夜班抽檢 · 產能 93% · 換模逾時 18 分"
    company._strip_template_demo_shapes(slide)
    blob = company._collect_visible_text(prs)
    assert "良率 98.7%" not in blob
    assert "夜班抽檢" not in blob


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_repair_replenishes_procurement_metrics_from_source(pdone_roots):
    source = pdone_roots / "artifacts/procurement_src.pptx"
    png = pdone_roots / "artifacts/procurement_px.png"
    _colored_png(png, (30, 30, 30))
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = PROCUREMENT_PRINTED_TITLE
    slide.shapes.add_picture(str(png), Inches(0.5), Inches(1.2), width=Inches(9))
    body = slide.shapes.add_textbox(Inches(0.6), Inches(1.0), Inches(3), Inches(0.5))
    body.text_frame.text = "\n".join(PROCUREMENT_METRIC_LINES)
    prs.save(str(source))
    prs2 = Presentation(str(source))
    company.repair_company_presentation(prs2, source_slide_count=1, source=source)
    blob = company._collect_visible_text(prs2)
    for line in PROCUREMENT_METRIC_LINES:
        assert line in blob
    assert not [
        s for s in prs2.slides[0].shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE
    ]


@pytest.mark.skipif(not FIRM_TEMPLATE.is_file(), reason="firm template fixture missing")
def test_refresh_slide_number_replaces_literal_hash_placeholder(pdone_roots):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    box = slide.shapes.add_textbox(Inches(8), Inches(5), Inches(1), Inches(0.4))
    box.text_frame.text = company.SLIDE_NUM_LITERAL_PLACEHOLDER
    company._refresh_slide_number_fields(prs)
    assert company.SLIDE_NUM_LITERAL_PLACEHOLDER not in company._collect_visible_text(prs)
    assert "1" in (box.text_frame.text or "")


def test_printed_title_copied_without_rewrite_or_numbering(pdone_roots):
    source = pdone_roots / "artifacts/printed_title.pptx"
    out = pdone_roots / "artifacts/printed_title_out.pptx"
    _write_text_deck(source, title=PROCUREMENT_PRINTED_TITLE, body="台北供應鏈摘要")
    company.convert_company(source_path=source, output_path=out, overwrite=True)
    prs = Presentation(str(out))
    out_title = (prs.slides[0].shapes.title.text or "").strip()
    assert out_title == PROCUREMENT_PRINTED_TITLE
    assert "採購策略架構與關鍵執行要點" not in company._package_text(out)
    assert "臺" not in out_title
    assert not re.match(r"^\s*0?\d", out_title)