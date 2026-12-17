"""tests/test_docproc_1_1.py — the record from docproc 1.1 (the draft in ARUP-CAS/aiscr-docs-pipeline#21,
pending #22): one docproc per document, assembled one source per page.

`tests/fixtures/docproc/mixed-six-pages.docproc.json` is the draft's own example, verbatim: pages 1 and 3
digital-convert's, pages 2, 4 and 5 the ATR's (forced), page 6 blank, and on page 4 the warning
`possible_caption_loss`. `schemas/docproc/1.1/` holds the vendored draft (`7ce06fc`).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

import build_record
import docproc
from atrium_document import validate_document
from atrium_paradata import ParadataLogger
from docproc import DocprocError, read_docproc
from docproc_merge import merge

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "docproc"
SCHEMAS = Path(__file__).resolve().parent.parent / "schemas" / "docproc" / "1.1"
SEED = {
    "doc_id": "C-MIXED-6",
    "source": {"sha512": "c" * 128, "filename": "C-MIXED-6.pdf", "media_type": "application/pdf"},
}


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.docproc.json").read_text(encoding="utf-8"))


def _bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def test_the_vendored_draft_is_the_one_of_7ce06fc_and_the_example_is_its_own():
    data = (SCHEMAS / "docproc.schema.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == "70398f2727139b82c074116e753103c138ce511c9fc025db907110da73f49e47"
    assert (SCHEMAS / "examples" / "mixed-six-pages.json").read_bytes() == (
        FIXTURES / "mixed-six-pages.docproc.json"
    ).read_bytes()


def test_a_1_1_docproc_is_told_by_its_shape_not_its_version():
    assert docproc.is_docproc_1_1(_load("mixed-six-pages"))
    assert not docproc.is_docproc_1_1(_load("mixed.digital-convert")), "digital-convert's 1.1 before the draft"
    assert not docproc.is_docproc_1_1(_load("scan.atr"))


def test_each_page_is_read_from_its_own_source():
    """The bug the draft's example showed: digital-convert's pages are `text-layer`, the ATR's `atr`."""
    document = read_docproc(_load("mixed-six-pages"))
    assert document.assembled and document.page_count == 6
    assert document.routes == {1: "digital-convert", 2: "atr", 3: "digital-convert", 4: "atr", 5: "atr", 6: "empty"}
    sources = {n: {line.text_source for line in page.lines} for n, page in document.pages.items()}
    assert sources == {1: {"text-layer"}, 2: {"atr"}, 3: {"text-layer"}, 4: {"atr"}, 5: {"atr"}}
    assert document.origin == "digital" and document.text_source == "text-layer"
    assert document.forced == {2: "figure_with_limited_text", 4: "figure_with_limited_text", 5: "suspected_ocr_layer"}


def test_the_figure_and_caption_links_and_the_page_warning_are_kept_on_the_read_document():
    document = read_docproc(_load("mixed-six-pages"))
    page3 = {b.id: b for b in document.pages[3].blocks}
    assert (page3["p3-b1"].parent, page3["p3-b1"].reading_order_role) == ("p3-b0", "figure-text")
    assert page3["p3-b0"].children == ["p3-b1"]
    page1 = {b.id: b for b in document.pages[1].blocks}
    assert (page1["p1-b2"].parent_block_id, page1["p1-b2"].reading_order_role) == ("p1-b1", "caption")
    assert page1["p1-b1"].caption_block_id == "p1-b2"
    assert document.warnings == {4: ["possible_caption_loss"]}
    assert document.pages[4].warnings == ["possible_caption_loss"] and document.pages[4].forced
    assert (document.pages[5].text_layer_verdict, document.pages[5].forced_reason) == ("ocr", "suspected_ocr_layer")


def test_the_record_is_built_from_the_one_file_and_the_warning_stays_in_the_docproc(tmp_path):
    """Q5 of aiscr-docs-pipeline#22: the warning is not in the record (no field for it, D27); the record's
    paradata name the stored docproc by its SHA-512, and that docproc's routing holds the warning."""
    data = _bytes(_load("mixed-six-pages"))
    run = ParadataLogger(program="ocr-postprocess", config={}, paradata_dir=None)
    built = build_record.build(data, str(tmp_path), seed=SEED, logger=run)
    run.finalize()
    record = json.loads(built.data)
    validate_document(record)
    assert [(p["page_index"], p["content_status"]) for p in record["pages"]] == [
        (1, "text"),
        (2, "text"),
        (3, "text"),
        (4, "text"),
        (5, "text"),
        (6, "empty"),
    ]
    by_page = {}
    for line in record["lines"]:
        by_page.setdefault(line["page"], set()).add(line["text_source"])
    assert by_page == {"1": {"text-layer"}, "2": {"atr"}, "3": {"text-layer"}, "4": {"atr"}, "5": {"atr"}}
    assert "possible_caption_loss" not in built.data.decode("utf-8")
    (docproc_input,) = [i for i in run.record["inputs"] if i["name"] == "atr/docproc-json"]
    assert docproc_input["sha512"] == hashlib.sha512(data).hexdigest() and docproc_input.get("stored", True)
    stored = json.loads(data)
    warned = [
        r["page"] for r in stored["metadata"]["routing"]["pages"] if "possible_caption_loss" in r.get("warnings", [])
    ]
    assert warned == [4]
    assert run.record["parameters"]["docproc_version"] == "1.1" and "atr_pages" not in run.record["parameters"]


def _digital_1_1() -> dict:
    """digital-convert's own docproc 1.1 of the November fixtures' document: page 2 routed `atr`, in the
    routing only."""
    legacy = _load("mixed.digital-convert")
    pages = []
    for page in legacy["pages"]:
        if page.get("needsAtr"):
            continue
        page = {k: v for k, v in page.items() if k not in ("textLayer", "needsAtr", "needsAtrReason")}
        pages.append(page)
    rows = []
    for row in legacy["metadata"]["routing"]["pages"]:
        route = {"text-layer": "digital-convert"}.get(row["route"], row["route"])
        verdict = {"digital-convert": "digital", "empty": "blank"}.get(route, "none")
        entry = {"page": row["page"], "route": route, "text_layer_verdict": verdict, "forced": False}
        if route == "atr":
            entry["reason"] = "no_text_layer: no text layer: the page draws one image"
        rows.append(entry)
    return {
        "version": "1.1",
        "pageCount": len(rows),
        "documentLanguage": legacy.get("documentLanguage"),
        "metadata": {"routing": {"pages": rows}},
        "pages": pages,
    }


def test_digital_converts_own_docproc_with_an_atr_page_is_not_built_alone(tmp_path):
    digital = _digital_1_1()
    assert docproc.schema_problems(digital) == []
    with pytest.raises(DocprocError) as caught:
        build_record.build(_bytes(digital), str(tmp_path), seed=SEED)
    assert caught.value.reason == "needs_atr"


def test_the_november_merge_reads_digital_converts_1_1_docproc():
    """Until #22 confirms 1.1: the ATR's docproc stored, digital-convert's beside it; its `atr` pages are
    in the routing only, and the merge takes them from there."""
    merged, atr_pages = merge(read_docproc(_load("mixed.atr")), read_docproc(_digital_1_1(), unassembled=True))
    assert atr_pages == [2]
    sources = {n: {line.text_source for line in page.lines} for n, page in merged.pages.items()}
    assert sources[2] == {"atr"} and "text-layer" in sources[1]


def test_an_assembled_docproc_is_built_alone(tmp_path):
    with pytest.raises(DocprocError) as caught:
        build_record.build(
            _bytes(_load("mixed-six-pages")),
            str(tmp_path),
            seed=SEED,
            text_layer_docproc_data=_bytes(_digital_1_1()),
        )
    assert caught.value.reason == "assembled_docproc"


@pytest.mark.parametrize(
    "change, reason, message",
    [
        (lambda d: d.update(pageCount=7), "invalid_docproc", "not each of 1..7"),
        (lambda d: d["metadata"]["routing"]["pages"].pop(), "invalid_docproc", "not each of 1..6"),
        (lambda d: d.update(sourceFormat="pdf-digital"), "invalid_docproc", "does not validate"),
        (lambda d: d["pages"].pop(0), "unread_pages", "routed digital-convert but not in pages[]"),
        (lambda d: d["pages"].pop(1), "needs_atr", "holds no page of theirs"),
    ],
)
def test_every_gap_or_invalid_field_fails_the_job(change, reason, message):
    data = copy.deepcopy(_load("mixed-six-pages"))
    change(data)
    with pytest.raises(DocprocError, match=re.escape(message)) as caught:
        read_docproc(data)
    assert caught.value.reason == reason


def _without_geometry(block_precision="absent"):
    """A text-only input as digital-convert writes it since 7ce06fc: no page size, the absence declared."""
    block = {
        "id": "p1-b0",
        "type": "paragraph",
        "readingOrder": 0,
        "content": "a,b",
        "lines": [{"text": "a,b", "bboxPrecision": "absent"}],
    }
    if block_precision is not None:
        block["bboxPrecision"] = block_precision
    return {
        "version": "1.1",
        "pageCount": 1,
        "metadata": {
            "routing": {
                "pages": [{"page": 1, "route": "digital-convert", "text_layer_verdict": "digital", "forced": False}]
            }
        },
        "pages": [{"pageNumber": 1, "blocks": [block]}],
    }


def test_a_document_without_geometry_declares_the_absence():
    """aiscr-docs-pipeline#21 (7ce06fc): a page without size validates against the draft itself when its
    blocks and lines declare `bboxPrecision: absent`; a block that says nothing of its missing box fails."""
    document = read_docproc(_without_geometry())
    assert [(line.text, line.bbox_precision, line.bbox) for line in document.pages[1].lines] == [
        ("a,b", "absent", None)
    ]
    with pytest.raises(DocprocError) as caught:
        read_docproc(_without_geometry(block_precision=None))
    assert caught.value.reason == "invalid_docproc"


def test_a_document_without_geometry_reads_against_the_draft():
    data = {
        "version": "1.1",
        "pageCount": 1,
        "metadata": {
            "routing": {
                "pages": [{"page": 1, "route": "digital-convert", "text_layer_verdict": "digital", "forced": False}]
            }
        },
        "pages": [
            {
                "pageNumber": 1,
                "blocks": [
                    {
                        "id": "p1-b0",
                        "type": "paragraph",
                        "readingOrder": 0,
                        "content": "a,b",
                        "bboxPrecision": "absent",
                        "lines": [{"text": "a,b", "bboxPrecision": "absent"}],
                    }
                ],
            }
        ],
    }
    document = read_docproc(data)
    assert [(line.text, line.bbox_precision, line.text_source) for line in document.pages[1].lines] == [
        ("a,b", "absent", "text-layer")
    ]


def test_the_atrs_snake_case_precision_is_read_before_1_1():
    """The open ATR writes `bbox_precision` today; its derived boxes are never read as measured."""
    data = _load("scan.atr")
    block = data["pages"][0]["blocks"][0]
    block["lines"] = [{"text": "Zpráva", "bbox": block["bbox"], "bbox_precision": "derived"}]
    (line, *_) = read_docproc(data).pages[1].lines
    assert line.bbox_precision == "derived"
