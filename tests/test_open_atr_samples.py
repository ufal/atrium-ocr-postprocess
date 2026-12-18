"""tests/test_open_atr_samples.py — the open ATR's real output on digital-convert's synthetic samples: the acceptance
of ocr-postprocess#14 (motyc, 17 December: fixtures in this public repository come from the open ATR run on the
samples whose outputs digital-convert publishes, not from AMČR reports, whose text stays internal).

`fixtures/docproc/CTX00000000{4,5}.open-atr-6f2082b.{docproc,paradata}.json` were written on 17 December by the ATR's
command line, `python -m atr convert X.pdf --forced … --paradata …`:

* the ATR: ARUP-CAS/aiscr-atr `6f2082b` (its `test` branch, the docproc 1.1 writer of the ATR pull requests asked
  for on aiscr-docs-pipeline#22; not merged yet), with PP-DocLayoutV3 (`e4f489dc5365`, ONNX Runtime) and
  PaddleOCR-VL-1.6 (`132c45f`, vLLM 0.35.0, bfloat16 on an RTX A4000);
* the input: digital-convert's published PDF at `a941eaf` (`data_samples/pdf/`), the whole document, with the
  pages digital-convert routes `atr` forced (`atrium_assemble.default_forced`): page 7 of CTX000000004, every page
  of CTX000000005.

What each page shows is in digital-convert's `data_samples/README.md`. They are not this repository's
`data_samples/TEXT/CTX000000004.txt` and `CTX000000005.md`. `CTX000000004.digital-convert.docproc.json` is
digital-convert's published docproc of the same PDF (`data_samples/docproc/light/`, `a941eaf`), byte for byte.
The repository keeps the ATR's docprocs with a final newline (end-of-file-fixer); the ATR hashed them without one.
Once the ATR's pull requests merge, the same cluster job writes them again at the merged commit.

Where the ATR, not the reader, departs from how a person reads a page, a test keeps the ATR's output and says
so: those findings go to the ATR's pull requests.

Run: pytest tests/test_open_atr_samples.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import atrium_paradata as ap
import build_record
from atrium_assemble import assemble, default_forced, document_bytes, validate
from atrium_document import validate_document
from docproc import is_docproc_1_1, read_docproc, schema_problems
from tests.test_open_atr import _classify_like_fasttext

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "docproc"
SCHEMA_1_1 = ROOT / "schemas" / "docproc" / "1.1" / "docproc.schema.json"
RUN = "open-atr-6f2082b"
DIGITAL = FIXTURES / "CTX000000004.digital-convert.docproc.json"
#: digital-convert's PDFs at `a941eaf`, as the ATR read them.
PDF_SHA512 = {
    "CTX000000004": "327d9c5c01db34d119b46a21163793cc999cf970efb1c6d6dd0f106a8fb3e2ab"
    "6984020b4e52012600d348bb39e43be8686a7a448a182cc04dfe5476c330f832",
    "CTX000000005": "47f45b4479bf35aa4b4d435b22752f384c2661b4a42fa11e192e4d88eb99fae7"
    "870e8012ac4ecce7b493b0ded6eff6e2d0ea4178cf21795090eb95ff932edf7d",
}
#: The pages digital-convert routes `atr`, with their reasons: the pages forced to the ATR.
FORCED = {
    "CTX000000004": {7: "furniture_only"},
    "CTX000000005": {1: "suspected_ocr_layer", 2: "suspected_ocr_layer", 3: "no_text_layer", 4: "furniture_only"},
}
DOCS = sorted(FORCED)
HEADER = "Hradiště u Horní Mezí — zpráva o výzkumu 2024"


def _atr_bytes(doc: str) -> bytes:
    """The bytes the ATR wrote and hashed: the file without the newline the repository adds."""
    return (FIXTURES / f"{doc}.{RUN}.docproc.json").read_bytes().rstrip(b"\n")


def _atr(doc: str) -> dict:
    return json.loads(_atr_bytes(doc))


def _crate(doc: str) -> dict:
    return json.loads((FIXTURES / f"{doc}.{RUN}.paradata.json").read_text(encoding="utf-8"))


def _run(doc: str) -> dict:
    return next(entry for entry in _crate(doc)["@graph"] if entry.get("@type") == "CreateAction")


def _record(data: bytes, doc: str, tmp_path: Path) -> dict:
    seed = {
        "doc_id": doc,
        "source": {"sha512": PDF_SHA512[doc], "filename": f"{doc}.pdf", "media_type": "application/pdf"},
    }
    built = build_record.build(data, str(tmp_path / doc), seed=seed, classify=_classify_like_fasttext)
    record = json.loads(built.data)
    validate_document(record)
    return record


def _texts(page) -> list:
    return [line.text for line in page.lines]


def _page_texts(record: dict, page: int) -> list:
    return [line["text"] for line in record["lines"] if line["page"] == str(page)]


@pytest.fixture(scope="module")
def ctx4():
    return read_docproc(_atr("CTX000000004"))


# ── the run: what the ATR read, with what, and what it wrote ──────────────────────────────────────────


@pytest.mark.parametrize("doc", DOCS)
def test_the_crate_hashes_the_bytes_and_names_the_original_and_the_real_models(doc):
    run = _run(doc)
    result = run["result"][0]
    assert (result["sha512"], result["contentSize"]) == (
        hashlib.sha512(_atr_bytes(doc)).hexdigest(),
        len(_atr_bytes(doc)),
    )
    assert [entry["name"] for entry in run["object"]] == [f"{doc}.pdf"]
    models = {(c.get("additionalType"), c["name"]) for c in run["instrument"]}
    assert ("layout", "PP-DocLayoutV3") in models, "the layout model, not the fake adapter"
    assert ("recognizer", "PaddlePaddle/PaddleOCR-VL-1.6") in models, "the recognizer, not the fake adapter"
    assert run["wfrun:summary"]["forced_pages"] == {str(n): reason for n, reason in FORCED[doc].items()}


@pytest.mark.parametrize("doc", DOCS)
def test_its_run_joins_the_job_crate_by_the_originals_sha512(doc):
    """aiscr-docs-pipeline#13: the ATR's crate becomes a paradata record; the caller gives the original's SHA-512."""
    record = ap.atr_run_record(_crate(doc), _atr_bytes(doc), stored=True, original_sha512=PDF_SHA512[doc])
    assert record["program"] == "atr"
    assert [(o["name"], o["stored"], o["sha512"]) for o in record["outputs"]] == [
        ("atr/docproc-json", True, hashlib.sha512(_atr_bytes(doc)).hexdigest())
    ]
    assert record["parameters"]["forced_pages"] == {str(n): reason for n, reason in FORCED[doc].items()}


@pytest.mark.parametrize("doc", DOCS)
def test_it_is_docproc_1_1_with_digital_converts_forced_pages(doc):
    data = _atr(doc)
    assert is_docproc_1_1(data) and schema_problems(data) == []
    routing = data["metadata"]["routing"]["pages"]
    assert {row["route"] for row in routing} == {"atr"}, "the ATR's own docproc: every page is the ATR's"
    assert {row["page"]: row["forced_reason"] for row in routing if row["forced"]} == FORCED[doc]


def test_the_forced_pages_are_those_digital_convert_routes_atr():
    assert default_forced(json.loads(DIGITAL.read_bytes())) == FORCED["CTX000000004"]


@pytest.mark.parametrize(
    "doc, derived",
    [("CTX000000004", {7}), ("CTX000000005", {1, 2, 3, 4})],
)
def test_a_box_is_measured_on_the_text_layer_and_derived_where_the_atr_recognised(doc, derived):
    document = read_docproc(_atr(doc))
    precision = {n: {line.bbox_precision for line in page.lines} for n, page in document.pages.items() if page.lines}
    assert {n for n, kinds in precision.items() if kinds == {"derived"}} == derived & set(precision)
    assert {n for n, kinds in precision.items() if kinds == {"measured"}} == set(precision) - derived


# ── CTX000000004 as the ATR reads it: the order a person reads each page in ────────────────────────────


def test_the_running_header_is_read_first_and_the_page_number_last(ctx4):
    for page, number in ((3, "1"), (4, "2"), (5, "3"), (6, "4"), (8, "6"), (9, "7")):
        texts = _texts(ctx4.pages[page])
        assert (texts[0], texts[-1]) == (HEADER, number), page
    # Page 7, the plan forced to the ATR: its header OCR'd, and no page number. The layout model finds no block
    # on the "5" that digital-convert reads in the text layer (the ATR's, for its pull requests).
    plan = _texts(ctx4.pages[7])
    assert plan[0].startswith("Hradiště u Horní Me") and "5" not in plan


def test_two_columns_are_read_left_then_right(ctx4):
    middle = _atr("CTX000000004")["pages"][3]["width"] / 2
    body = [line for line in ctx4.pages[4].lines if line.block not in ("p4-b0", "p4-b1", "p4-b6")]
    sides = ["left" if line.bbox[2] < middle else "right" for line in body]
    assert sides == ["left"] * 8 + ["right"] * 7
    assert body[0].text.startswith("Sonda I (5 × 4 m)") and body[8].text.startswith("Sonda II (6 × 5 m)")


def test_a_tables_caption_is_read_above_it_and_each_row_is_one_line(ctx4):
    texts = _texts(ctx4.pages[5])
    assert texts[1:4] == ["4. Soupis objektů", "Tab. 1. Soupis objektů ze sond I a II.", texts[3]]
    assert texts[3].startswith("Objekt Sonda Typ")
    rows = [line.text for line in ctx4.pages[5].lines if line.block == "p5-b3"]
    # A table on a text-layer page: the ATR gives its text layer's lines and no `cellGrid`, so its cells are not
    # told apart (one space, not a tab); digital-convert's grid gives them (the mixed route below).
    assert len(rows) == 6 and not any("\t" in row for row in rows)


def test_a_caption_is_read_with_its_figure_before_the_page_number(ctx4):
    assert _texts(ctx4.pages[9]) == [
        HEADER,
        "Příloha 1: Fotodokumentace",
        "Obr. 2. Sonda I, západní profil s vrstvou hnědé hlinité výplně.",
        "7",
    ]
    # Page 6: the layout model takes the photograph's letter-spaced caption for a footnote, not linked to the
    # figure (the ATR's, for its pull requests). Read after the page's body and before its page number, it is
    # still read where the caption is.
    footnote = next(b for b in _atr("CTX000000004")["pages"][5]["blocks"] if b["id"] == "p6-b2")
    assert (footnote["type"], footnote.get("readingOrderRole"), footnote.get("parentBlockId")) == (
        "footnote",
        "footnote",
        None,
    )
    assert _texts(ctx4.pages[6]) == [HEADER, "Obr. 1. Sonda II, pohled na objekt 3 od jihu.", "4"]


def test_the_plans_title_block_is_read_after_the_header(ctx4):
    """Page 7 has no text layer under the plan: the recognizer reads the labels inside the image."""
    assert _texts(ctx4.pages[7])[1:] == [
        "Hradište u Horní Mezi, akce A123/2024",
        "Sonda II — plán objektů 1-3, M 1:50",
        "Kreslila: E. Procházková, 9. 7. 2024",
    ]


# ── the pipeline's routes: CTX000000004 assembled, CTX000000005 stored as the ATR wrote it ────────────────


def test_the_mixed_pdf_is_assembled_with_digital_converts_docproc_and_reads_in_order(tmp_path):
    digital = json.loads(DIGITAL.read_bytes())
    document, report = assemble(digital, _atr("CTX000000004"), default_forced(digital))
    assert validate(document, json.loads(SCHEMA_1_1.read_text(encoding="utf-8"))) == []
    assert report["pages"] == {"digital-convert": [1, 2, 3, 4, 5, 6, 8, 9], "atr": [7], "empty": []}
    assert report["warnings"] == {}
    record = _record(document_bytes(document), "CTX000000004", tmp_path)
    assert record["source"]["origin"] == "digital"
    assert {line["page"] for line in record["lines"] if line["text_source"] == "atr"} == {"7"}
    assert "Objekt\tSonda\tTyp\tRozměry (cm)\tHloubka (cm)\tDatace" in _page_texts(record, 5), "the grid's cells"
    # digital-convert numbers a page's figures after its text and its footer: the caption it links to the
    # figure is read with the figure, before the page number, not after it.
    assert _page_texts(record, 9) == [
        HEADER,
        "Příloha 1: Fotodokumentace",
        "Obr. 2. Sonda I, západní profil s vrstvou hnědé hlinité výplně.",
        "7",
    ]


def test_a_scan_is_stored_as_the_atr_wrote_it(tmp_path):
    record = _record(_atr_bytes("CTX000000005"), "CTX000000005", tmp_path)
    assert record["source"]["origin"] == "atr"
    assert [(page["page_index"], page["content_status"]) for page in record["pages"]] == [
        (1, "text"),
        (2, "text"),
        (3, "empty"),
        (4, "text"),
    ], "page 3, the sketch, holds a figure and no text"
    assert {(line["text_source"], line["bbox_precision"]) for line in record["lines"]} == {("atr", "derived")}
    assert _page_texts(record, 4)[-1] == "4", "the stamped page number, read last"
    # The recognizer returns a typewritten paragraph as one line, its visual lines not kept (ask 7; the ATR's).
    paragraph = _page_texts(record, 1)[-1]
    assert paragraph.startswith("Při výkopu jámy") and paragraph.endswith("Eva Procházková.")
