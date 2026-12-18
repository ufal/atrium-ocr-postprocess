"""docproc.py — the docproc reader (`atr/docproc-json`, atrium-project#84).

Since ARÚP's output contract of 12 November 2026 the record is built from docproc, the layout format the
ATR writes for scanned pages and digital-convert writes for born-digital ones (#84 §1, D20). This module
reads a docproc document into the pages and lines the record builder (`build_record.py`) writes.

**docproc 1.1** (the draft in ARUP-CAS/aiscr-docs-pipeline#21, pending #22) is told by its shape, not its
version string (digital-convert wrote "1.1" before the draft): `pageCount`, and every routing entry with
`text_layer_verdict` and `forced`. Such a docproc is validated against the vendored draft
(`schemas/docproc/1.1/docproc.schema.json`, at `7ce06fc`; a document without page geometry declares the absence,
`bboxPrecision: absent`, aiscr-docs-pipeline#21), and:

* its routing lists every page 1..`pageCount` exactly once; a page routed `empty` is not in `pages[]`,
  a page routed `digital-convert` is, and a page routed `atr` is the ATR's page. An `atr` page without a
  page is digital-convert's own docproc, not assembled: `needs_atr` (the pipeline must force the page
  and assemble the stored docproc, one source per page);
* every line's `text_source` is its page's route: `text-layer` on a `digital-convert` page, `atr` on an
  `atr` page. Nothing is matched between two layouts;
* each page keeps its routing (`route`, `text_layer_verdict`, `forced`, `forced_reason`, `reason`,
  `warnings` such as `possible_caption_loss`) and each block its links (`parent`, `children`,
  `parentBlockId`, `captionBlockId`, `readingOrderRole`) on the read document, never in the record (D26,
  D27): AMČR finds them in the stored docproc, which the record's paradata name by SHA-512.

Before 1.1 it read the ATR's schema as delivered (#84 comment 1) and digital-convert's, the same schema
with asks 3 and 13 applied (block `lines[]`, the page verdict); it still does, for the November path
(`docproc_merge.py`).

* **Pages** by `pageNumber` (the record's `page_index`); the page's size and unit become its canvas.
* **Blocks** in the order a person reads the page (#14, `_page_order`): `readingOrder` (dense per page;
  the schema requires it on every block), with three moves taken from docproc 1.1's links. A figure's
  text (`parent`, the `.t0` block) comes right after its figure. A caption (`parentBlockId`) sits next to
  the figure or table it captions, on the side its box is on (else the side its `readingOrder` gives). A
  footnote, a sidebar or a pull quote (`readingOrderRole`, or a `footnote` block without a role, as
  digital-convert writes it) comes after the body, before the page's closing footer. Headers and footers
  keep their place, but the closing footers stay last: a figure that `readingOrder` puts after them
  (digital-convert numbers a page's figures after its text and its footer) is read before them, with its
  caption. `type` decides the order only. `continuedFrom`/`continuedTo` are not read: neither
  producer writes them (aiscr-docs-pipeline#17), so a block continued on the next page is two passages.
  A block's `lines[]`, when the producer gives them, are its lines, each with its own box and its precision
  (`bboxPrecision`; the ATR's `bbox_precision` read the same; a box without one, before 1.1 only,
  `measured`). Otherwise the block's `content` split on line breaks gives the lines,
  each with the block's box (`derived`); a block with no line break is one line marked `unit: block`, a
  whole block scored as one unit and kept out of the calibrated statistics (D18 rule 5). Until the ATR
  keeps a break per visual line (ask 7), a heading of one line cannot be told from a paragraph that lost
  its breaks, so both are marked.
* **Tables**: one line per `cellGrid` row (its cells joined by a tab), with the table's box (`derived`).
  Without a grid that gives a row, the table's `content`, which the schema allows as HTML, a Markdown pipe
  table or plain lines, gives the rows the same way: an HTML table one line per `<tr>` (its `<td>`/`<th>`
  cells joined by a tab), a pipe table one line per row (its separator row dropped, `\\|` kept as text),
  plain lines as above. A cell's own line breaks and tabs (the open ATR's `cellGrid` keeps them, and an HTML
  cell may hold them) become one space, so a row stays one line and nothing in the cell is lost
  (`_cell_text`). Rule 5 is decided on the rows, so a table of several rows is never one unit.
* **Image-class blocks** (`image`, `figure`, `chart`, `seal`) give no line unless they carry text.
* **Failures fail the job** (D13): a block flagged `all_engines_failed` (its text could not be read), a
  page of the original that is neither in `pages[]` nor routed `empty` (H15), a `coordinateUnit`
  other than `pt` or `px` (D28), a block whose `readingOrder` is missing or not an integer (it would
  otherwise sort anywhere), a link (`parent`, `children`, `parentBlockId`, `captionBlockId`) that names
  no block of its page, more than one, or its own block, blocks linked in a cycle, a table whose
  markup gives no row with a cell, and a line that still holds a line break (a producer's `lines[].text`
  with `\\n`), named by page and block before language ID would refuse it (`invalid_docproc`; cluster run
  7678818 stopped nine records in fastText's "predict processes one line at a time"), or a character XML
  1.0 cannot carry (C0 controls but tab, line feed and carriage return; U+FFFE, U+FFFF), named by page,
  block and code point: the record feeds TEITOK and ALTO, and cluster run 7696912 stopped two chains in
  nlp-enrich's TEITOK on PDFium's `\\x01`-`\\x08` that the open ATR kept from a garbled text layer. The
  text is never changed here.
* **The page's blocks** are kept too, each with its box, reading order and lines, so that the merge of a
  mixed document (`docproc_merge.py`, H6) can link digital-convert's lines to the ATR's blocks.

The page verdict, `needsAtr`, the ATR's echo of the forced pages (`forced`, `forced_reason` in routing,
D27) and the decode flags on lines are read, never copied into the record (D27, D18 rule 2): the builder
decides what to do with them. The decode flags are digital-convert's verdicts on the characters
(`decode:garbled`, `decode:inverted`), a system apart from line quality; an older docproc's spelling
(`Garbage`, `Inverted`) is read as the new one (`atrium_vocab.LEGACY_DECODE_FLAGS`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from atrium_vocab import LEGACY_DECODE_FLAGS as _LEGACY_DECODE_FLAGS
except ImportError:  # no registry vendored, or one from before 2026-11-16 (atrium-project#84)
    _LEGACY_DECODE_FLAGS = {"Garbage": "decode:garbled", "Inverted": "decode:inverted"}

#: The docproc schema major this reader reads.
SUPPORTED_MAJOR = 1

#: docproc 1.1's routes (the draft in ARUP-CAS/aiscr-docs-pipeline#21).
ROUTE_DIGITAL = "digital-convert"
ROUTE_ATR = "atr"
ROUTE_EMPTY = "empty"
#: A line's `text_source` on a page of each route (D25).
SOURCE_OF_ROUTE = {ROUTE_DIGITAL: "text-layer", ROUTE_ATR: "atr"}

_SCHEMAS = Path(__file__).resolve().parent / "schemas" / "docproc" / "1.1"
#: The docproc 1.1 draft, verbatim (ARUP-CAS/aiscr-docs-pipeline@7ce06fc): every docproc 1.1 validates
#: against it, a document without page geometry included (a page without size, a block declaring
#: `bboxPrecision: absent`).
SCHEMA_1_1 = _SCHEMAS / "docproc.schema.json"

#: Block types that carry an image, not text (the schema's image class).
IMAGE_TYPES = frozenset({"image", "figure", "chart", "seal"})

#: `readingOrderRole` values of a block read after the page's body (docproc 1.1's roles, less `caption` and
#: `figure-text`, which stay with the block they belong to). A `footnote` block without a role is one too:
#: digital-convert writes the type alone, the ATR both (ocr-postprocess#14).
OUT_OF_FLOW_ROLES = frozenset({"footnote", "sidebar", "pull_quote"})

#: The ATR's producer id (`pipeline`), with or without its cloud-fallback variant.
ATR_PIPELINE = "pipeline-e2e"

#: The units a page's boxes may be in (D28): `pt` (points, the page's userUnit already applied, as the docproc 1.1
#: draft says), `px` only where no PDF size is known.
COORDINATE_UNITS = frozenset({"pt", "px"})

#: `sourceFormat` values of a born-digital original (digital-convert's): PDF, the office documents and
#: spreadsheets, and the text-only inputs digital-convert extracts as they are (TXT, CSV, TSV, JSON;
#: atrium-digital-convert#9, the hub's Q9).
DIGITAL_FORMATS = frozenset(
    {"pdf-digital", "docx", "pptx", "odt", "ods", "xlsx", "rtf", "doc", "xls", "txt", "csv", "tsv", "json"}
)


class DocprocError(ValueError):
    """A docproc the builder cannot build a complete record from; `reason` is a stable code."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(f"{reason}: {message}")


@dataclass
class ReadLine:
    """One line of a page, in reading order."""

    text: str
    block: str
    bbox: Optional[List[float]] = None
    bbox_precision: str = "absent"
    language: Optional[str] = None
    flags: List[str] = field(default_factory=list)
    #: `block` when the line is a whole block scored as one unit (D18 rule 5); None for a visual line.
    unit: Optional[str] = None
    #: Where this line's text came from (D25) when it differs per line (a merged mixed document,
    #: `docproc_merge.py`); None takes the document's `text_source`.
    text_source: Optional[str] = None


@dataclass
class ReadBlock:
    """One block of a page, as the merge needs it: its id, box, reading order and the lines it gave."""

    id: str
    type: Optional[str]
    bbox: Optional[List[float]]
    reading_order: int
    lines: List[ReadLine] = field(default_factory=list)
    #: docproc 1.1's links, kept for the reader's callers, never written into the record (D26): a figure's
    #: text block names its figure (`parent`, `readingOrderRole: figure-text`), a caption its target
    #: (`parentBlockId`, `readingOrderRole: caption`).
    parent: Optional[str] = None
    children: List[str] = field(default_factory=list)
    parent_block_id: Optional[str] = None
    caption_block_id: Optional[str] = None
    reading_order_role: Optional[str] = None


@dataclass
class ReadPage:
    page_index: int
    width: Optional[float] = None
    height: Optional[float] = None
    unit: str = "pt"
    user_unit: Optional[float] = None
    #: For an image docproc wraps into a PDF: image pixels per unit (`pixelRatio`, D28).
    pixel_ratio: Optional[float] = None
    lines: List[ReadLine] = field(default_factory=list)
    #: The page's blocks in reading order (their lines are the ones in `lines`).
    blocks: List[ReadBlock] = field(default_factory=list)
    needs_atr: bool = False
    text_layer: Optional[str] = None
    #: docproc 1.1's routing of the page (D27): kept on the read document, never in the record.
    route: Optional[str] = None
    text_layer_verdict: Optional[str] = None
    forced: bool = False
    forced_reason: Optional[str] = None
    reason: Optional[str] = None
    warnings: List[str] = field(default_factory=list)


@dataclass
class ReadDocument:
    """A docproc document as the builder needs it."""

    version: str
    source_format: Optional[str]
    producer: Optional[str]
    language: Optional[str]
    page_count: int
    #: `page_index` → its page, for every page in `pages[]`.
    pages: Dict[int, ReadPage]
    #: `page_index` → its route, for every page in `metadata.routing.pages[]`.
    routes: Dict[int, str]
    #: `page_index` → `forced_reason` for every routing entry with `forced: true`: the pages the ATR was
    #: forced to read, as it echoes them (D27, ask 5). Empty when the producer echoes none.
    forced: Dict[int, Optional[str]] = field(default_factory=dict)
    #: A docproc 1.1 (its shape, `is_docproc_1_1`): every line carries its page's `text_source`.
    assembled: bool = False
    #: `page_index` → its page warnings (docproc 1.1 routing `warnings`), for every page with one.
    warnings: Dict[int, List[str]] = field(default_factory=dict)

    @property
    def text_source(self) -> str:
        """Where the lines' text came from (D25): the ATR's docproc is `atr`; digital-convert's, of a
        born-digital format, is `text-layer` — the file's own text, a text-only input's included."""
        if self.assembled:
            return "text-layer" if ROUTE_DIGITAL in self.routes.values() else "atr"
        if (self.producer or "").startswith(ATR_PIPELINE):
            return "atr"
        if self.source_format in DIGITAL_FORMATS:
            return "text-layer"
        return "atr"

    @property
    def origin(self) -> str:
        """The record's descriptive `source.origin` (#84 §1). For a merged mixed document, whose lines
        carry their own source, `digital` when any line kept the text layer, else `atr`."""
        sources = {line.text_source for page in self.pages.values() for line in page.lines if line.text_source}
        if sources:
            return "digital" if "text-layer" in sources else "atr"
        return "digital" if self.text_source == "text-layer" else "atr"


def _box(value: Any) -> Optional[List[float]]:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [float(v) for v in value]
        except (TypeError, ValueError):
            return None
    return None


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _language(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and len(value) == 2 and value.isalpha() else None


def _reading_order(block: Dict[str, Any], page: int) -> int:
    """A block's `readingOrder`, which the schema requires as an integer on every block. Anything else
    (missing, `null`, a bool, a string, a fraction) fails the build by name, where a missing one used to
    sort first and `null` to raise `TypeError`. A whole number written as `2.0` is the integer JSON
    Schema reads it as."""
    value = block.get("readingOrder")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if "readingOrder" not in block:
        stated = "is missing"
    elif value is None:
        stated = "is null"
    else:
        stated = f"{value!r} is not an integer"
    raise DocprocError("invalid_docproc", f"page {page} block {block.get('id') or '(no id)'}: readingOrder {stated}")


def _out_of_flow(block: Dict[str, Any]) -> bool:
    role = block.get("readingOrderRole")
    return role in OUT_OF_FLOW_ROLES if role is not None else block.get("type") == "footnote"


def _above(caption: Dict[str, Any], target: Dict[str, Any], orders: Dict[int, int]) -> bool:
    """Whether a caption is read before its target: by the boxes when both have one (the caption's middle
    above the target's), else by `readingOrder`. digital-convert numbers a page's figures after its text,
    so a caption under a figure has the lower `readingOrder`."""
    caption_box, target_box = _box(caption.get("bbox")), _box(target.get("bbox"))
    if caption_box is not None and target_box is not None:
        return caption_box[1] + caption_box[3] < target_box[1] + target_box[3]
    return orders[id(caption)] < orders[id(target)]


def _page_order(blocks: List[Dict[str, Any]], orders: List[int], page: int) -> List[Dict[str, Any]]:
    """A page's blocks in the order a person reads them (ocr-postprocess#14), from `readingOrder` and
    docproc 1.1's links:

    * a nested block (`parent`: a figure's text, `.t0`) right after the block it belongs to, then its own
      nested blocks;
    * a caption (`parentBlockId`) next to the figure or table it captions, on the side it is on;
    * a footnote, a sidebar or a pull quote (`OUT_OF_FLOW_ROLES`, or a `footnote` block without a role),
      with what belongs to it, after the page's body and before its closing `footer` blocks;
    * the closing `footer` blocks (those that only footers and image-class blocks follow) last: a figure
      `readingOrder` puts after them is read before them, with its caption;
    * every other block, a header or footer included, where `readingOrder` puts it.

    A `parent`, `children`, `parentBlockId` or `captionBlockId` that names no block of the page, more
    than one, or its own block, and blocks linked in a cycle, fail the build (`invalid_docproc`)."""
    order_of = {id(block): order for order, block in zip(orders, blocks, strict=True)}
    ranked = sorted(blocks, key=lambda block: order_of[id(block)])
    by_id: Dict[str, List[Dict[str, Any]]] = {}
    for block in ranked:
        by_id.setdefault(str(block.get("id") or ""), []).append(block)

    def target(block: Dict[str, Any], key: str, value: Any) -> Dict[str, Any]:
        named = by_id.get(value, []) if isinstance(value, str) and value else []
        where = f"page {page} block {block.get('id') or '(no id)'}: {key} {value!r}"
        if len(named) != 1:
            found = f"{len(named)} blocks" if named else "no block"
            raise DocprocError("invalid_docproc", f"{where} names {found} of its page")
        if named[0] is block:
            raise DocprocError("invalid_docproc", f"{where} names the block itself")
        return named[0]

    nested: Dict[int, List[Dict[str, Any]]] = {}
    captions: Dict[int, List[Dict[str, Any]]] = {}
    top: List[Dict[str, Any]] = []
    for block in ranked:
        for child in block.get("children") or []:
            target(block, "children", child)
        if block.get("captionBlockId") is not None:
            target(block, "captionBlockId", block["captionBlockId"])
        if block.get("parent") is not None:
            nested.setdefault(id(target(block, "parent", block["parent"])), []).append(block)
        elif block.get("parentBlockId") is not None:
            captions.setdefault(id(target(block, "parentBlockId", block["parentBlockId"])), []).append(block)
        else:
            top.append(block)

    def unit(block: Dict[str, Any]) -> List[Dict[str, Any]]:
        own = captions.get(id(block), [])
        before = [caption for caption in own if _above(caption, block, order_of)]
        after = [caption for caption in own if not _above(caption, block, order_of)]
        out: List[Dict[str, Any]] = []
        for caption in before:
            out.extend(unit(caption))
        out.append(block)
        for child in nested.get(id(block), []):
            out.extend(unit(child))
        for caption in after:
            out.extend(unit(caption))
        return out

    body = [block for block in top if not _out_of_flow(block)]
    aside = [block for block in top if _out_of_flow(block)]
    # The page's closing footers: the `footer` blocks that only footers and image-class blocks follow.
    # digital-convert numbers a page's figures after its text and its footer, so such a figure, with the
    # caption it carries, is read before them (digital-convert's CTX000000004, page 9).
    closing: List[Dict[str, Any]] = []
    for block in reversed(body):
        if block.get("type") == "footer":
            closing.insert(0, block)
        elif block.get("type") not in IMAGE_TYPES:
            break
    flow = [block for block in body if not any(block is footer for footer in closing)]
    ordered = [block for head in flow + aside + closing for block in unit(head)]
    if len(ordered) != len(ranked):
        placed = {id(block) for block in ordered}
        cycle = [str(block.get("id") or "(no id)") for block in ranked if id(block) not in placed]
        raise DocprocError(
            "invalid_docproc",
            f"page {page} block(s) {cycle}: linked in a cycle (parent, parentBlockId), they belong to no block "
            "the page reads",
        )
    return ordered


#: A tag of an HTML table's structure: such a table's `content` is read as HTML.
_HTML_TABLE_TAG = re.compile(r"<\s*/?\s*(?:table|thead|tbody|tfoot|tr|td|th)\b[^>]*>", re.IGNORECASE)
#: A cell of a pipe table's separator row (`---`, `:---`, `---:`, `:---:`).
_PIPE_SEPARATOR_CELL = re.compile(r":?-+:?")


def _cell_text(text: str) -> str:
    """A cell's text on one line: whitespace (a tab, a line break, `&nbsp;`) collapsed to one space."""
    return " ".join(text.split())


class _HtmlTable(HTMLParser):
    """The rows of an HTML table's `content`, each a list of cell texts. Inline tags (`<b>`, `<span>`)
    keep their text; `<br>`, `<p>`, `<div>` and `<li>` inside a cell are a space; `colspan` is ignored.
    Text outside any cell (a `<caption>`, a title before the table) is kept as a row of its own."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: List[List[str]] = []
        self.cells = 0
        self._row: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None
        self._loose: List[str] = []

    def _close_cell(self) -> None:
        if self._cell is not None:
            self._row.append(_cell_text("".join(self._cell)))
            self._cell = None

    def _close_row(self) -> None:
        self._close_cell()
        if self._row:  # a <tr> without a cell is no row
            self.rows.append(self._row)
        self._row = None

    def _flush_loose(self) -> None:
        text = _cell_text("".join(self._loose))
        if text:
            self.rows.append([text])
        self._loose = []

    def _break(self) -> None:
        if self._cell is not None:
            self._cell.append(" ")
        else:
            self._flush_loose()

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "tr":
            self._close_row()
            self._flush_loose()
            self._row = []
        elif tag in ("td", "th"):
            self._close_cell()
            if self._row is None:
                self._flush_loose()
                self._row = []
            self._cell = []
            self.cells += 1
        elif tag in ("table", "thead", "tbody", "tfoot", "caption"):
            self._close_row()
            self._flush_loose()
        elif tag in ("br", "p", "div", "li"):
            self._break()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th"):
            self._close_cell()
        elif tag in ("tr", "table", "thead", "tbody", "tfoot", "caption"):
            self._close_row()
            self._flush_loose()
        elif tag in ("p", "div", "li"):
            self._break()

    def handle_data(self, data: str) -> None:
        (self._cell if self._cell is not None else self._loose).append(data)

    def close(self) -> None:
        super().close()
        self._close_row()
        self._flush_loose()


def _pipe_cells(line: str) -> Optional[List[str]]:
    """The cells of one pipe-table row, or None for a line without an unescaped `|`. A pipe at the
    start or end of the row encloses it; `\\|` is a `|` in the cell's text."""
    segments: List[str] = []
    current: List[str] = []
    i = 0
    while i < len(line):
        char = line[i]
        if char == "\\" and i + 1 < len(line):
            current.append("|" if line[i + 1] == "|" else line[i : i + 2])
            i += 2
            continue
        if char == "|":
            segments.append("".join(current))
            current = []
        else:
            current.append(char)
        i += 1
    if not segments:
        return None
    segments.append("".join(current))
    line = line.strip()
    if line.startswith("|"):
        segments.pop(0)
    if segments and line.endswith("|") and not segments[-1].strip():
        segments.pop()
    return [_cell_text(segment) for segment in segments]


def _table_content_rows(content: str, page: int, block_id: str) -> List[str]:
    """The rows of a table's `content` without a usable `cellGrid`: an HTML table or a pipe table one
    line per row, its cells joined by a tab as for a grid; plain lines as they are (see the module
    docstring). Markup that gives no row with a cell fails the build: it would reach the record as
    markup, or not at all."""
    if _HTML_TABLE_TAG.search(content):
        parser = _HtmlTable()
        parser.feed(content)
        parser.close()
        if not parser.cells:
            raise DocprocError(
                "invalid_docproc", f"page {page} block {block_id}: the table's HTML content has no row with a cell"
            )
        return ["\t".join(cells) for cells in parser.rows]
    lines = content.split("\n")
    parsed = [_pipe_cells(line) for line in lines]
    if not any(cells is not None for cells in parsed):
        return lines  # plain lines: as for any block
    rows = []
    for line, cells in zip(lines, parsed, strict=True):
        if cells is None:
            if line.strip():
                rows.append(_cell_text(line))  # a line without a pipe: one cell
        elif cells and not all(_PIPE_SEPARATOR_CELL.fullmatch(cell) for cell in cells):
            rows.append("\t".join(cells))
    if not rows:
        raise DocprocError(
            "invalid_docproc", f"page {page} block {block_id}: the table's pipe-table content has no row with a cell"
        )
    return rows


def _grid_rows(grid: Any) -> Optional[List[str]]:
    """A table's `cellGrid` rows, each its cells joined by a tab, a cell on one line (`_cell_text`: the
    ATR's grid keeps a cell's line breaks); None when the grid gives no row with text, so that the
    table's `content` is read instead."""
    if not isinstance(grid, dict):
        return None
    texts = [
        "\t".join(_cell_text(str(cell.get("text") or "")) for cell in row.get("cells") or [] if isinstance(cell, dict))
        for row in grid.get("rows") or []
        if isinstance(row, dict)
    ]
    return texts if any(text.strip() for text in texts) else None


#: What XML 1.0 cannot carry, even as a character reference: C0 controls but tab, line feed and carriage
#: return, and the noncharacters U+FFFE and U+FFFF (PDFium's text API writes `\\x02` and U+FFFE for a
#: hyphen at a line end, and a font without /ToUnicode gives other C0 codes). A set of code points, not a
#: regex range (CodeQL's py/overly-large-range reads `\\x0e-\\x1f` as suspicious).
_NOT_XML = frozenset([chr(code) for code in range(0x20) if code not in (0x09, 0x0A, 0x0D)] + ["\ufffe", "\uffff"])


def _one_line_each(lines: List[ReadLine], page: int, block_id: str) -> None:
    """Every read line is one line of text: a line break left in one fails the build here, naming its page
    and block, never later in language ID (fastText refuses it; the record's line is a visual line); so does
    a character XML cannot carry, never later in nlp-enrich's TEITOK or an ALTO export (cluster run
    7696912: the open ATR kept PDFium's control characters from a garbled text layer). Nothing is replaced:
    the producer has to read that text again."""
    for line in lines:
        if "\n" in line.text:
            raise DocprocError(
                "invalid_docproc",
                f"page {page} block {block_id}: a line holds a line break ({line.text[:60]!r}); "
                "a record line is one visual line",
            )
        found = sorted({char for char in line.text if char in _NOT_XML})
        if found:
            codes = ", ".join(f"U+{ord(c):04X}" for c in found)
            raise DocprocError(
                "invalid_docproc",
                f"page {page} block {block_id}: a line holds characters XML cannot carry ({codes}) in "
                f"{line.text[:60]!r}; a garbled text layer is read again by OCR, not stored",
            )


def _block_lines(block: Dict[str, Any], page: int) -> List[ReadLine]:
    """The lines of one block on page `page` (see the module docstring)."""
    block_id = str(block.get("id") or "")
    flags = [str(f) for f in block.get("flags") or []]
    if "all_engines_failed" in flags:
        raise DocprocError("all_engines_failed", f"block {block_id}: the producer could not read its text")
    box = _box(block.get("bbox"))
    language = _language(block.get("language"))
    precision = "derived" if box else "absent"

    own = block.get("lines")
    if isinstance(own, list) and own:
        out = []
        for row in own:
            if not isinstance(row, dict) or not str(row.get("text") or "").strip():
                continue
            line_box = _box(row.get("bbox"))
            stated = row.get("bboxPrecision", row.get("bbox_precision"))  # the ATR's spelling, until 1.1
            if line_box is None:
                line_precision = "absent"
            elif stated in ("measured", "derived"):
                line_precision = stated
            else:
                line_precision = "measured"
            out.append(
                ReadLine(
                    text=str(row["text"]),
                    block=block_id,
                    bbox=line_box,
                    bbox_precision=line_precision,
                    language=_language(row.get("language")) or language,
                    flags=[_LEGACY_DECODE_FLAGS.get(str(f), str(f)) for f in row.get("flags") or []],
                )
            )
        return out

    table = block.get("type") == "table"
    texts = _grid_rows(block.get("cellGrid")) if table else None
    if texts is None:
        content = block.get("content")
        if not isinstance(content, str) or not content.strip():
            return []  # an image-class block, or an empty one: no line
        texts = _table_content_rows(content, page, block_id) if table else content.split("\n")
    rows = [text for text in texts if text.strip()]
    # Rule 5: content with no line break at all (a table: a single row) is the whole block as one unit.
    unit = "block" if len(texts) == 1 and rows else None
    return [
        ReadLine(text=text, block=block_id, bbox=box, bbox_precision=precision, language=language, unit=unit)
        for text in rows
    ]


def is_docproc_1_1(data: Any) -> bool:
    """Whether `data` has docproc 1.1's shape: `pageCount`, and every routing entry with
    `text_layer_verdict` and `forced` (the version string alone does not tell: digital-convert wrote
    "1.1" before the draft)."""
    if not isinstance(data, dict) or "pageCount" not in data:
        return False
    rows = ((data.get("metadata") or {}).get("routing") or {}).get("pages")
    return bool(rows) and all(isinstance(r, dict) and "text_layer_verdict" in r and "forced" in r for r in rows)


@lru_cache(maxsize=2)
def _validator(path: str):
    import json  # noqa: PLC0415

    import jsonschema  # noqa: PLC0415  (requirements: the gate never passes without it)

    return jsonschema.Draft202012Validator(json.loads(Path(path).read_text(encoding="utf-8")))


def schema_problems(data: Dict[str, Any]) -> List[str]:
    """A docproc 1.1's problems against the draft."""
    return [
        f"{'/'.join(str(p) for p in error.absolute_path) or '(root)'}: {error.message[:160]}"
        for error in sorted(_validator(str(SCHEMA_1_1)).iter_errors(data), key=lambda e: list(e.absolute_path))
    ]


def _routing_1_1(data: Dict[str, Any], pages: Dict[int, "ReadPage"], unassembled: bool) -> Dict[int, Dict[str, Any]]:
    """docproc 1.1's routing, checked (see the module docstring): `page_index` → its entry."""
    count = data["pageCount"]
    rows = [r for r in data["metadata"]["routing"]["pages"]]
    numbers = [r["page"] for r in rows]
    if sorted(numbers) != list(range(1, count + 1)):
        raise DocprocError(
            "invalid_docproc",
            f"the routing lists pages {sorted(numbers)}, not each of 1..{count} (pageCount) once",
        )
    outside = sorted(n for n in pages if not 1 <= n <= count)
    if outside:
        raise DocprocError("invalid_docproc", f"page(s) {outside} are outside 1..{count} (pageCount)")
    by_page = {r["page"]: r for r in rows}
    listed_empty = sorted(n for n, r in by_page.items() if r["route"] == ROUTE_EMPTY and n in pages)
    if listed_empty:
        raise DocprocError("invalid_docproc", f"page(s) {listed_empty} are routed empty but listed in pages[] (H15)")
    unread = sorted(n for n, r in by_page.items() if r["route"] == ROUTE_DIGITAL and n not in pages)
    if unread:
        raise DocprocError(
            "unread_pages",
            f"page(s) {unread} are routed digital-convert but not in pages[]: the record would be partial",
        )
    waiting = sorted(n for n, r in by_page.items() if r["route"] == ROUTE_ATR and n not in pages)
    if waiting and not unassembled:
        raise DocprocError(
            "needs_atr",
            f"page(s) {waiting} are routed to the ATR but the docproc holds no page of theirs: digital-convert's own "
            "docproc, not assembled. The pipeline forces those pages and stores one docproc, one source per page "
            "(docproc 1.1)",
        )
    return by_page


def read_docproc(data: Dict[str, Any], unassembled: bool = False) -> ReadDocument:
    """Read a docproc document (see the module docstring). Raises `DocprocError` for a docproc of
    another major, a block whose text could not be read, a page that is neither listed nor routed
    `empty` (H15), a block without an integer `readingOrder`, a broken block link, or a table whose markup
    gives no row; for a
    docproc 1.1 also one that does not validate, a gap in its routing, and an `atr` page without a page
    (`needs_atr`) unless `unassembled` (digital-convert's own docproc, read for the November merge)."""
    if not isinstance(data, dict):
        raise DocprocError("invalid_docproc", "a docproc document is a JSON object")
    assembled = is_docproc_1_1(data)
    if assembled:
        found = schema_problems(data)
        if found:
            raise DocprocError("invalid_docproc", "docproc 1.1 does not validate: " + "; ".join(found[:3]))
    version = str(data.get("version") or "")
    try:
        major = int(version.split(".")[0])
    except ValueError:
        raise DocprocError("invalid_docproc", f"version {version!r} is not MAJOR.MINOR") from None
    if major != SUPPORTED_MAJOR:
        raise DocprocError("invalid_docproc", f"docproc {version}: this reader reads {SUPPORTED_MAJOR}.x")

    pages: Dict[int, ReadPage] = {}
    for raw in data.get("pages") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("pageNumber"), int):
            raise DocprocError("invalid_docproc", "a page has no pageNumber")
        index = raw["pageNumber"]
        if index in pages:
            raise DocprocError("invalid_docproc", f"page {index} is listed twice")
        unit = str(raw.get("coordinateUnit") or "pt")
        if unit not in COORDINATE_UNITS:
            raise DocprocError("invalid_docproc", f"page {index}: coordinateUnit {unit!r} is not pt or px (D28)")
        page = ReadPage(
            page_index=index,
            width=_positive(raw.get("width")),
            height=_positive(raw.get("height")),
            unit=unit,
            user_unit=_positive(raw.get("userUnit")),
            pixel_ratio=_positive(raw.get("pixelRatio")),
            needs_atr=bool(raw.get("needsAtr")),
            text_layer=raw.get("textLayer"),
        )
        blocks = [b for b in raw.get("blocks") or [] if isinstance(b, dict)]
        orders = [_reading_order(block, index) for block in blocks]  # every block checked before any is read
        order_of = {id(block): order for order, block in zip(orders, blocks, strict=True)}
        for block in _page_order(blocks, orders, index):
            order = order_of[id(block)]
            lines = _block_lines(block, index)
            _one_line_each(lines, index, str(block.get("id") or ""))
            page.blocks.append(
                ReadBlock(
                    id=str(block.get("id") or ""),
                    type=block.get("type"),
                    bbox=_box(block.get("bbox")),
                    reading_order=order,
                    lines=lines,
                    parent=block.get("parent"),
                    children=[str(c) for c in block.get("children") or []],
                    parent_block_id=block.get("parentBlockId"),
                    caption_block_id=block.get("captionBlockId"),
                    reading_order_role=block.get("readingOrderRole"),
                )
            )
            page.lines.extend(lines)
        pages[index] = page

    if assembled:
        by_page = _routing_1_1(data, pages, unassembled)
        warnings: Dict[int, List[str]] = {}
        for index, row in by_page.items():
            page = pages.get(index)
            if row.get("warnings"):
                warnings[index] = [str(w) for w in row["warnings"]]
            if page is None:
                continue
            page.route = row["route"]
            page.text_layer_verdict = row["text_layer_verdict"]
            page.forced = row["forced"] is True
            page.forced_reason = row.get("forced_reason")
            page.reason = row.get("reason")
            page.warnings = list(warnings.get(index, []))
            page.needs_atr = row["route"] == ROUTE_ATR
            page.text_layer = row["text_layer_verdict"]
            for line in page.lines:
                line.text_source = SOURCE_OF_ROUTE[row["route"]]
        return ReadDocument(
            version=version,
            source_format=None,
            producer=None,
            language=_language(data.get("documentLanguage")),
            page_count=int(data["pageCount"]),
            pages=pages,
            routes={n: str(r["route"]) for n, r in by_page.items()},
            forced={n: r.get("forced_reason") for n, r in by_page.items() if r["forced"] is True},
            assembled=True,
            warnings=warnings,
        )

    routes: Dict[int, str] = {}
    forced: Dict[int, Optional[str]] = {}
    routing = ((data.get("metadata") or {}).get("routing") or {}).get("pages") or []
    for row in routing:
        if isinstance(row, dict) and isinstance(row.get("page"), int):
            routes[row["page"]] = str(row.get("route") or "")
            if row.get("forced") is True:
                reason = row.get("forced_reason")
                forced[row["page"]] = str(reason) if reason else None
    page_count = max([*pages, *routes, 0])
    missing = [n for n in range(1, page_count + 1) if n not in pages and routes.get(n) != "empty"]
    if missing:
        raise DocprocError(
            "unread_pages",
            f"page(s) {missing} are neither in pages[] nor routed `empty` (H15): the record would be partial",
        )
    return ReadDocument(
        version=version,
        source_format=data.get("sourceFormat"),
        producer=data.get("pipeline"),
        language=_language(data.get("documentLanguage")),
        page_count=page_count,
        pages=pages,
        routes=routes,
        forced=forced,
    )
