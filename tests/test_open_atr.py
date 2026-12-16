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
from atrium_document import validate_document
from atrium_paradata import ParadataLogger
from docproc import is_docproc_1_1, read_docproc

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
