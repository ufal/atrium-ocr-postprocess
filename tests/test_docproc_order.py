"""tests/test_docproc_order.py — the order within a page from docproc 1.1's links (ocr-postprocess#14).

`tests/fixtures/docproc/roles.docproc.json` is hand-written, a valid docproc 1.1 that exercises each rule
rather than one producer's output:

* page 1, an ATR page: a header; a footnote (`type` and `readingOrderRole: footnote`, as the open ATR
  writes it) between two paragraphs in `readingOrder`; a table with its caption above it; a figure with
  its caption under it, though the caption's `readingOrder` is lower (as digital-convert numbers figures
  after the text); the figure's text (`.t0`, `figure-text`) last in `readingOrder`; a sidebar; a footer;
* page 2, a digital-convert page: a `footnote` block without a role (as digital-convert writes it)
  before a paragraph in `readingOrder`, then a footer.

Neither producer writes `continuedFrom`/`continuedTo` (aiscr-docs-pipeline#17, 8 December), so the
reader does not read them: a block continued on the next page is two passages.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import build_record
from atrium_document import validate_document
from docproc import DocprocError, read_docproc

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "docproc"
SEED = {
    "doc_id": "TST2026014",
    "source": {"sha512": "e" * 128, "filename": "TST2026014.pdf", "media_type": "application/pdf"},
}


def _roles() -> dict:
    return json.loads((FIXTURES / "roles.docproc.json").read_text(encoding="utf-8"))


def _bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _blocks(data: dict, page: int) -> dict:
    return {block["id"]: block for block in data["pages"][page - 1]["blocks"]}


# ── the order ──────────────────────────────────────────────────────────────────────────────────


def test_the_body_comes_first_then_footnotes_and_sidebars_then_the_footer():
    page = read_docproc(_roles()).pages[1]
    assert [block.id for block in page.blocks] == [
        "p1-b0",  # the header keeps its place
        "p1-b1",
        "p1-b3",  # the footnote no longer splits the body
        "p1-b4",  # the table's caption, above it
        "p1-b5",
        "p1-b8",  # the figure, its text right after it, then its caption under it
        "p1-b8.t0",
        "p1-b6",
        "p1-b2",  # the footnote and the sidebar after the body, in their own reading order
        "p1-b7",
        "p1-b9",  # the footer closes the page
    ]
    assert [block.reading_order for block in page.blocks][:3] == [0, 1, 3], "each block keeps its own number"


def test_the_lines_follow_their_blocks():
    page = read_docproc(_roles()).pages[1]
    assert [(line.block, line.text) for line in page.lines] == [
        ("p1-b0", "Hradiště u Nové Vsi — nálezová zpráva"),
        ("p1-b1", "Sonda S1 byla vyhloubena u jižní brány."),
        ("p1-b1", "Výplň objektu obsahovala keramiku.¹"),
        ("p1-b3", "Nálezy ze sondy shrnuje tabulka 1."),
        ("p1-b4", "Tab. 1: Nálezy ze sondy S1"),
        ("p1-b5", "Vrstva\tNálezy"),
        ("p1-b5", "1\tkeramika"),
        ("p1-b8.t0", "S1"),
        ("p1-b8.t0", "M 1:50"),
        ("p1-b6", "Obr. 1: Plán sondy S1"),
        ("p1-b2", "¹ Keramika je uložena v depozitáři muzea."),
        ("p1-b7", "Pozn. red.: plán je zjednodušen."),
        ("p1-b9", "strana 1"),
    ], "the figure gives no line; its labels stay its text block's"


def test_a_footnote_without_a_role_moves_too():
    """digital-convert writes a footnote's type, not its role."""
    page = read_docproc(_roles()).pages[2]
    assert [block.id for block in page.blocks] == ["p2-b0", "p2-b2", "p2-b1", "p2-b3"]


def test_a_role_decides_over_the_type():
    data = _roles()
    _blocks(data, 2)["p2-b1"]["readingOrderRole"] = "pull_quote"
    assert [b.id for b in read_docproc(data).pages[2].blocks] == ["p2-b0", "p2-b2", "p2-b1", "p2-b3"]
    data = _roles()
    _blocks(data, 1)["p1-b2"]["type"] = "paragraph"  # the role alone, as the ATR could write it
    assert [b.id for b in read_docproc(data).pages[1].blocks][-3:] == ["p1-b2", "p1-b7", "p1-b9"]


def test_a_footnote_on_the_last_line_of_a_page_without_a_footer_stays_last():
    data = _roles()
    blocks = data["pages"][1]["blocks"]
    data["pages"][1]["blocks"] = [b for b in blocks if b["id"] != "p2-b3"]
    assert [b.id for b in read_docproc(data).pages[2].blocks] == ["p2-b0", "p2-b2", "p2-b1"]


def test_a_figure_numbered_after_the_footer_is_read_before_it_with_its_caption():
    """digital-convert numbers a page's figures after its text and its footer (its CTX000000004, page 9): the
    caption linked to such a figure goes with it, and the footer still closes the page."""
    data = _roles()
    blocks = data["pages"][1]["blocks"]
    blocks.append(
        {"id": "p2-b4", "type": "figure", "bbox": [72, 300, 523, 600], "readingOrder": 4, "captionBlockId": "p2-b5"}
    )
    blocks.append(
        {
            "id": "p2-b5",
            "type": "caption",
            "bbox": [72, 610, 300, 622],
            "readingOrder": 5,
            "readingOrderRole": "caption",
            "parentBlockId": "p2-b4",
            "content": "Obr. 2: Profil sondy S2",
        }
    )
    page = read_docproc(data).pages[2]
    assert [block.id for block in page.blocks] == ["p2-b0", "p2-b2", "p2-b4", "p2-b5", "p2-b1", "p2-b3"]
    assert [line.text for line in page.lines][-3:] == ["Obr. 2: Profil sondy S2", "² Viz plán v příloze.", "strana 2"]


def test_a_caption_without_boxes_takes_the_side_its_reading_order_gives():
    """Before docproc 1.1 a block may have no box: the caption's `readingOrder` then says on which side
    of its target it is read."""
    data = {
        "version": "1.0",
        "pages": [
            {
                "pageNumber": 1,
                "blocks": [
                    {
                        "id": "p1-b0",
                        "type": "caption",
                        "readingOrder": 0,
                        "content": "Tab. 1",
                        "parentBlockId": "p1-b2",
                    },
                    {"id": "p1-b1", "type": "text", "readingOrder": 1, "content": "Text mezi."},
                    {"id": "p1-b2", "type": "table", "readingOrder": 2, "content": "A | B"},
                    {"id": "p1-b3", "type": "text", "readingOrder": 3, "content": "Další text."},
                    {"id": "p1-b4", "type": "caption", "readingOrder": 4, "content": "Pod.", "parentBlockId": "p1-b2"},
                ],
            }
        ],
    }
    page = read_docproc(data).pages[1]
    assert [b.id for b in page.blocks] == ["p1-b1", "p1-b0", "p1-b2", "p1-b4", "p1-b3"]


def test_the_record_reads_in_that_order(tmp_path):
    record = json.loads(build_record.build(_bytes(_roles()), str(tmp_path), seed=SEED).data)
    validate_document(record)
    assert record["content"]["text"] == (
        "Hradiště u Nové Vsi — nálezová zpráva\n\n"
        "Sonda S1 byla vyhloubena u jižní brány.\nVýplň objektu obsahovala keramiku.¹\n\n"
        "Nálezy ze sondy shrnuje tabulka 1.\n\n"
        "Tab. 1: Nálezy ze sondy S1\n\n"
        "Vrstva\tNálezy\n1\tkeramika\n\n"
        "S1\nM 1:50\n\n"
        "Obr. 1: Plán sondy S1\n\n"
        "¹ Keramika je uložena v depozitáři muzea.\n\n"
        "Pozn. red.: plán je zjednodušen.\n\n"
        "strana 1\n\n"
        "Druhá strana pokračuje popisem sondy S2.\n\n"
        "Sonda S2 zachytila zahloubený objekt.²\n\n"
        "² Viz plán v příloze.\n\n"
        "strana 2"
    )
    rows = [(row["page"], row["line"], row["block"], row["text_source"]) for row in record["lines"]]
    assert rows[10] == ("1", 11, "p1-b2", "atr"), "lines are numbered in the new order"
    assert rows[13:] == [
        ("2", 1, "p2-b0", "text-layer"),
        ("2", 2, "p2-b2", "text-layer"),
        ("2", 3, "p2-b1", "text-layer"),
        ("2", 4, "p2-b3", "text-layer"),
    ]
    assert not {"readingOrderRole", "parentBlockId", "parent"} & {k for row in record["lines"] for k in row}, (
        "the links stay in the docproc (D26)"
    )


# ── the neighbour passes (task 5) ──────────────────────────────────────────────────────────────


def _trash_page(footnote: bool) -> dict:
    """One ATR page: a heading, then two garbled paragraphs with a note between them in `readingOrder`.
    The heading keeps the page from counting as garbage, whose own pass would pull the note down."""
    note = {"id": "p1-b2", "type": "paragraph", "bbox": [72, 780, 523, 800], "readingOrder": 2, "content": "Poznámka"}
    if footnote:
        note.update(type="footnote", readingOrderRole="footnote")
    return {
        "version": "1.1",
        "pageCount": 1,
        "metadata": {
            "routing": {"pages": [{"page": 1, "route": "atr", "text_layer_verdict": "none", "forced": False}]}
        },
        "pages": [
            {
                "pageNumber": 1,
                "width": 595.28,
                "height": 841.89,
                "coordinateUnit": "pt",
                "blocks": [
                    {
                        "id": "p1-b0",
                        "type": "heading",
                        "level": 1,
                        "bbox": [72, 40, 523, 60],
                        "readingOrder": 0,
                        "content": "Zpráva o sondě",
                    },
                    {
                        "id": "p1-b1",
                        "type": "paragraph",
                        "bbox": [72, 70, 523, 110],
                        "readingOrder": 1,
                        "content": "x1\nx2",
                    },
                    note,
                    {
                        "id": "p1-b3",
                        "type": "paragraph",
                        "bbox": [72, 120, 523, 160],
                        "readingOrder": 3,
                        "content": "x3\nx4",
                    },
                ],
            }
        ],
    }


def _scored(text: str) -> dict:
    category, score = (
        ("Trash", 0.1) if text.startswith("x") else ("Clear", 0.9) if text.startswith("Z") else ("Noisy", 0.6)
    )
    return {
        "text": text,
        "category": category,
        "quality_score": score,
        "lang": "ces",
        "lang_score": 0.95,
        "original_lang": "cs",
        "perplexity": 40.0,
        "word_weird": 0.0,
    }


@pytest.mark.parametrize(
    ("footnote", "categories"),
    [
        (
            True,
            [
                ("Zpráva o sondě", "Clear"),
                ("x1", "Trash"),
                ("x2", "Trash"),
                ("x3", "Trash"),
                ("x4", "Trash"),
                ("Poznámka", "Noisy"),
            ],
        ),
        (
            False,
            [
                ("Zpráva o sondě", "Clear"),
                ("x1", "Trash"),
                ("x2", "Trash"),
                ("Poznámka", "Trash"),
                ("x3", "Trash"),
                ("x4", "Trash"),
            ],
        ),
    ],
    ids=["footnote-after-the-body", "paragraph-inside-trash"],
)
def test_the_neighbour_passes_read_the_new_order(tmp_path, footnote, categories):
    """A Noisy line inside four Trash lines turns Trash ("Noisy surrounded by Trash"). A footnote read
    after the body is no longer inside them, so it keeps its own category."""

    def classify(texts, notes=None):
        return [_scored(text) for text in texts]

    data = _bytes(_trash_page(footnote))
    record = json.loads(build_record.build(data, str(tmp_path), seed=SEED, classify=classify).data)
    assert [(row["text"], row["categ"]) for row in record["lines"]] == categories


# ── broken links fail the build ────────────────────────────────────────────────────────────────


def _dangling_parent(data):
    _blocks(data, 1)["p1-b8.t0"]["parent"] = "p1-b99"


def _dangling_caption(data):
    _blocks(data, 1)["p1-b4"]["parentBlockId"] = "p1-b99"


def _caption_on_another_page(data):
    _blocks(data, 1)["p1-b4"]["parentBlockId"] = "p2-b0"


def _dangling_caption_block(data):
    _blocks(data, 1)["p1-b5"]["captionBlockId"] = "p1-b99"


def _dangling_child(data):
    _blocks(data, 1)["p1-b8"]["children"] = ["p1-b8.t1"]


def _self_link(data):
    _blocks(data, 1)["p1-b4"]["parentBlockId"] = "p1-b4"


def _cycle(data):
    blocks = _blocks(data, 1)
    blocks["p1-b4"]["parentBlockId"] = "p1-b6"
    blocks["p1-b6"]["parentBlockId"] = "p1-b4"


def _shared_id(data):
    _blocks(data, 1)["p1-b7"]["id"] = "p1-b6"


BROKEN_LINKS = [
    (_dangling_parent, "block p1-b8.t0: parent 'p1-b99' names no block of its page"),
    (_dangling_caption, "block p1-b4: parentBlockId 'p1-b99' names no block of its page"),
    (_caption_on_another_page, "block p1-b4: parentBlockId 'p2-b0' names no block of its page"),
    (_dangling_caption_block, "block p1-b5: captionBlockId 'p1-b99' names no block of its page"),
    (_dangling_child, "block p1-b8: children 'p1-b8.t1' names no block of its page"),
    (_self_link, "block p1-b4: parentBlockId 'p1-b4' names the block itself"),
    (_cycle, "block(s) ['p1-b4', 'p1-b6']: linked in a cycle"),
    (_shared_id, "block p1-b8: captionBlockId 'p1-b6' names 2 blocks of its page"),
]


@pytest.mark.parametrize(
    ("change", "message"), BROKEN_LINKS, ids=[change.__name__.strip("_") for change, _ in BROKEN_LINKS]
)
def test_a_broken_link_fails_the_build(tmp_path, change, message):
    data = copy.deepcopy(_roles())
    change(data)
    with pytest.raises(DocprocError) as caught:
        build_record.build(_bytes(data), str(tmp_path), seed=SEED)
    assert caught.value.reason == "invalid_docproc"
    assert f"page 1 {message}" in str(caught.value)
    assert not list(tmp_path.iterdir()), "no record is written"
