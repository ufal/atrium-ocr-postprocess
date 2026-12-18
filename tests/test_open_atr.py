"""The open ATR's output as it writes it today (ARUP-CAS/aiscr-atr at 91214a1), read without the pipeline's 1.1
assembly: a scanned document's or an image's stored docproc is the ATR's own.

`fixtures/docproc/open-atr-91214a1.docproc.json` and `.paradata.json` were written by the ATR itself
(`python -m atr convert … --forced 1=no_text_layer --paradata …`, its fake layout and recognizers) on an invented
two-page PDF: page 1 forced (OCR'd text, an HTML table, a figure), page 2 kept on its text layer (a paragraph and a
table the text layer gives as lines, without a grid). Its shape is not the 1.1 draft's: routes `forced`, `ocr` and
`digital`, a `text_layer` boolean and no `forced` key, and `bbox_precision` on lines. The repository keeps the
docproc with a final newline (end-of-file-fixer); the ATR hashed it without one.

Run: pytest tests/test_open_atr.py
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import atrium_paradata as ap
import build_record
import docproc
from atrium_document import validate_document
from atrium_paradata import ParadataLogger
from docproc import DocprocError, is_docproc_1_1, read_docproc

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "docproc"
DOCPROC = FIXTURES / "open-atr-91214a1.docproc.json"
CRATE = FIXTURES / "open-atr-91214a1.paradata.json"
SEED = {
    "doc_id": "C-TEST-OPEN-ATR",
    "source": {"sha512": "b" * 128, "filename": "invented.pdf", "media_type": "application/pdf"},
}


def _atr_bytes() -> bytes:
    """The bytes the ATR wrote and hashed: the file without the newline the repository adds."""
    return DOCPROC.read_bytes().rstrip(b"\n")


def test_its_shape_is_the_atrs_own_not_the_drafts():
    data = json.loads(_atr_bytes())
    routing = data["metadata"]["routing"]["pages"]
    assert [(r["route"], r["text_layer"]) for r in routing] == [("forced", False), ("digital", True)]
    assert all("forced" not in r for r in routing) and not is_docproc_1_1(data)


def test_it_is_read_page_by_page_with_the_atrs_box_precision():
    document = read_docproc(json.loads(_atr_bytes()))
    assert (document.origin, document.page_count, sorted(document.pages)) == ("atr", 2, [1, 2])
    page1, page2 = document.pages[1].lines, document.pages[2].lines
    assert {line.bbox_precision for line in page1} == {"derived"}, "OCR'd lines keep the ATR's `derived`"
    assert ("Sonda\tNálezy" in [line.text for line in page1]) and ("S1\tkeramika" in [line.text for line in page1]), (
        "the HTML table: one line per cellGrid row"
    )
    assert {line.bbox_precision for line in page2} == {"measured"}, "text-layer lines keep the ATR's `measured`"
    assert len([line for line in page2 if line.block == "p2-b1"]) == 3, "a table without a grid: its own lines"


def test_a_grid_cell_with_a_line_break_is_one_line():
    """The chain run of 2026-12-16 (CTX202200566, the ATR's docproc stored whole): a `cellGrid` cell of the
    open ATR kept its line break, the row became a line with `\\n`, and scoring refused it ("predict processes
    one line at a time"). A cell is one line; a tab inside it cannot split the row either."""
    data = json.loads(_atr_bytes())
    table = next(b for p in data["pages"] for b in p["blocks"] if b.get("cellGrid"))
    table["cellGrid"]["rows"][0]["cells"][0]["text"] = "Sonda\nč.\t1"
    page = read_docproc(data).pages[int(table["id"].split("-")[0][1:])]
    texts = [line.text for line in page.lines if line.block == table["id"]]
    assert "Sonda č. 1\tNálezy" in texts
    assert not any("\n" in text for text in texts)


def _classify_like_fasttext(texts):
    """A stand-in for scoring with fastText's one rule that matters here: it refuses a line holding `\\n`."""
    out = []
    for text in texts:
        if "\n" in text:
            raise ValueError("predict processes one line at a time (remove '\\n')")
        out.append({"category": "Clear", "quality_score": 0.9, "lang": "ces_Latn"})
    return out


#: A plan's title block in a table cell, its line break kept, as cluster run 7678818 (16 December) met one in the
#: open ATR's output of an AMČR report. The text is not the report's: it is the title block of the plan in
#: digital-convert's synthetic CTX000000004 (page 7), as the open ATR reads it (`CTX000000004.open-atr-6f2082b`).
PLAN_CELL = "Sonda II — plán objektů 1-3\nM 1:50"


def _table(data):
    return next(b for p in data["pages"] for b in p["blocks"] if b.get("type") == "table")


def test_the_run_s_plan_cell_is_one_row_line_in_a_grid_and_in_html(tmp_path):
    """A cell like the one the run stopped on, as a `cellGrid` cell and as an HTML `<td>` (a table without a grid):
    one row line, its cells joined by a tab, the line break a space; the record builds and every line is scored."""
    grid = json.loads(_atr_bytes())
    table = _table(grid)
    table["cellGrid"]["rows"][0]["cells"][0]["text"] = PLAN_CELL
    html = json.loads(_atr_bytes())
    table_html = _table(html)
    table_html.pop("cellGrid", None)
    table_html["content"] = (
        f"<table><tr><td>{PLAN_CELL}</td><td>9. 7. 2024</td></tr><tr><td>Sonda</td><td>II</td></tr></table>"
    )
    for name, data, block in (("grid", grid, table), ("html", html, table_html)):
        page = read_docproc(data).pages[int(block["id"].split("-")[0][1:])]
        rows = [line.text for line in page.lines if line.block == block["id"]]
        assert any(row.startswith("Sonda II — plán objektů 1-3 M 1:50\t") for row in rows), (name, rows)
        assert not any("\n" in row for row in rows), name
        built = build_record.build(
            json.dumps(data).encode("utf-8"),
            str(tmp_path / name),
            seed=copy.deepcopy(SEED),
            classify=_classify_like_fasttext,
        )
        record = json.loads(built.data)
        assert all(line.get("lang") for line in record["lines"]), f"{name}: every line has its language"


def test_a_line_with_a_line_break_fails_by_page_and_block():
    """A producer's line that still holds a line break fails the read, naming page and block, before language ID."""
    data = json.loads(_atr_bytes())
    block = next(b for p in data["pages"] for b in p["blocks"] if b.get("lines"))
    block["lines"][0]["text"] = "první\ndruhá"
    try:
        read_docproc(data)
    except DocprocError as exc:
        assert exc.reason == "invalid_docproc"
        assert f"block {block['id']}" in str(exc) and "line break" in str(exc)
    else:
        raise AssertionError("a line with a line break must fail the read")


def test_a_line_with_control_characters_fails_by_page_block_and_code_point():
    """A line holding a character XML cannot carry fails the read, naming page, block and code point, before
    nlp-enrich's TEITOK would write XML that is not well-formed (cluster run 7696912, CTX202000362: the open ATR
    kept PDFium's codes from a garbled text layer). PDFium's end-of-line hyphen (`\\x02`, U+FFFE) is one of them."""
    cases = (
        ("Archeologick\x02", "U+0002"),
        ("v\x05zkum", "U+0005"),
        ("roz\ufffe", "U+FFFE"),
        ("\x00a", "U+0000"),
        ("a\x0bb", "U+000B"),
        ("a\x1fb", "U+001F"),
        ("a\uffffb", "U+FFFF"),
    )
    for text, code in cases:
        data = json.loads(_atr_bytes())
        block = next(b for p in data["pages"] for b in p["blocks"] if b.get("lines"))
        block["lines"][0]["text"] = text
        try:
            read_docproc(data)
        except DocprocError as exc:
            assert exc.reason == "invalid_docproc"
            assert f"block {block['id']}" in str(exc) and code in str(exc), str(exc)
        else:
            raise AssertionError(f"a line with {code} must fail the read")


def test_tabs_and_ordinary_text_pass_the_xml_check():
    """Table rows join their cells with a tab, which XML carries: the check leaves them, and lines with letters,
    U+FFFD (a lost letter) or a soft hyphen, alone."""
    data = json.loads(_atr_bytes())
    block = next(b for p in data["pages"] for b in p["blocks"] if b.get("lines"))
    block["lines"][0]["text"] = "Sonda\tNálezy \ufffd po\u00adkračování"
    page = read_docproc(data).pages[int(block["id"].split("-")[0][1:])]
    assert "Sonda\tNálezy \ufffd po\u00adkračování" in [line.text for line in page.lines]


def test_the_refused_characters_are_exactly_those_xml_cannot_carry():
    """The C0 controls but tab, line feed and carriage return, and U+FFFE and U+FFFF: 31 code points, no more."""
    assert docproc._NOT_XML == frozenset(chr(c) for c in [*range(0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0xFFFE, 0xFFFF])
    assert not {"\t", "\n", "\r", " ", "\u007f", "\ufffd", "\u00ad"} & docproc._NOT_XML


def test_the_record_builds_from_it_and_validates(tmp_path):
    run = ParadataLogger(program="ocr-postprocess", config={}, paradata_dir=None)
    built = build_record.build(_atr_bytes(), str(tmp_path), seed=copy.deepcopy(SEED), logger=run)
    record = json.loads(built.data)
    validate_document(record)
    assert [(p["page_index"], p["content_status"]) for p in record["pages"]] == [(1, "text"), (2, "text")]
    assert {(row["page"], row["bbox_precision"]) for row in record["lines"]} == {("1", "derived"), ("2", "measured")}
    run.finalize()
    assert run.record["inputs"][0] == {
        "name": "atr/docproc-json",
        "sha512": hashlib.sha512(_atr_bytes()).hexdigest(),
        "media_type": "application/json",
        "stored": True,
    }


def test_its_run_joins_the_job_crate_as_the_stored_docprocs(tmp_path):
    """aiscr-docs-pipeline#13: the ATR's own crate becomes a paradata record (`--job-add-atr`); its command line
    names the original without a SHA-512, so the caller gives it."""
    crate = json.loads(CRATE.read_text(encoding="utf-8"))
    record = ap.atr_run_record(crate, _atr_bytes(), stored=True, original_sha512=SEED["source"]["sha512"])
    assert (record["program"], record["tool_version"]) == ("atr", "0.1.0.dev0")
    assert [(o["name"], o["stored"], o["sha512"]) for o in record["outputs"]] == [
        ("atr/docproc-json", True, hashlib.sha512(_atr_bytes()).hexdigest())
    ]
    assert record["parameters"]["forced_pages"] == {"1": "no_text_layer"}
    assert len(record["components"]) == len(crate["@graph"][0]["instrument"])
