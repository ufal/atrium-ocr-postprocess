---
name: atrium-ocr-postprocess
description: Builds the ATRIUM document record from the docproc layout (digital-convert's or the ATR's) and scores every line, and classifies the lines of ALTO pages, OCR JSON or text-bearing files - per line its language (FastText), perplexity (Qwen2.5-0.5B), a composite quality score and a Clear/Noisy/Trash/Non-text/Empty category, with LayoutReader reading order for ALTO input. Use this skill to build the record of a document and to triage digitized historical documents before NLP enrichment.
---

# ATRIUM ocr-postprocess Skill 🧹

This skill provides agent access to the **ATRIUM ocr-postprocess** service (formerly alto-postprocess): the
record builder of the ATRIUM route (`POST /build_record`, release 2.1.0-beta: the record from the docproc, every line
scored) and language identification and quality classification of document lines (`POST /process`).
It follows a **server-client** design: a FastAPI server (in `service/`) runs the
models (LayoutReader, FastText, Qwen2.5-0.5B perplexity), and a zero-dependency
client script (`scripts/atrium_postprocess.py`) is the only thing the agent
calls directly.

## Operational Requirements ⚙️

- **Server**: a running instance is required. Default `http://localhost:8000`;
  override with `--base-url` or the `ATRIUM_AP_URL` environment variable.
- **Client dependencies**: none - `scripts/atrium_postprocess.py` uses only the
  Python 3 standard library.
- **Server dependencies**: Docker (recommended, compose `api` profile) or a
  Python venv provisioned by `setup/setup_api_server.sh` (installs
  `service/requirements.txt`, fetches LayoutReader helpers and the FastText
  binary).
- **First launch**: FastText `lid.176.bin` (~130 MB), LayoutReader, and the
  perplexity model are downloaded and cached. Warmup takes minutes, not
  seconds - do **not** treat a slow first start as failure.
- **Limits**: 25 MB per part (`MAX_UPLOAD_MB`): one ALTO page or one file per `/process` request, one docproc
  per `/build_record` request.
- **Readiness**: `GET /health` is liveness (stays 200 while draining); `GET /ready` is the
  orchestrator-facing readiness probe — 503 while warming up or shutting down.

## Quality categories 🧹

| Category   | Meaning                                                        |
|------------|----------------------------------------------------------------|
| `Clear`    | clean, readable text - safe for downstream NLP                 |
| `Noisy`    | readable but degraded - usable with care                       |
| `Trash`    | OCR garbage - discard or re-OCR                                |
| `Non-text` | dates, numbers, codes - no linguistic content                  |
| `Empty`    | nothing left after cleaning                                    |

Each line also carries the raw signals behind the decision: `lang`/`lang_score`
(FastText), `perplexity` (Qwen2.5-0.5B; 0 = pre-filtered), `garbage_density`,
`sym_count`, `upper_count`, `repeated_count`, `ldl_fuses`, `gibberish`,
`word_weird`, and the composite `quality_score` [0-1] (> 0.75 Clear,
>= 0.45 Noisy, < 0.45 Trash).

## Workflows 🪄

### 1. Ensure the server is running

```bash
bash scripts/server.sh          # Docker Compose api profile (or local fallback)
bash scripts/server.sh --gpu    # Docker with GPU
bash scripts/server.sh --local  # force local uvicorn (no Docker)
```

Idempotent: exits immediately if GET /ready already answers 200; waits for
first-run warmup.

### 2. Classify

```bash
# One ALTO XML page (layout reorder + per-line classification)
python3 scripts/atrium_postprocess.py small_data_samples/CTX000000001-1.alto.xml

# Plain-text lines, machine-readable CSV
python3 scripts/atrium_postprocess.py page.txt --format csv

# Several pages, raw JSON (full per-line metrics)
python3 scripts/atrium_postprocess.py scans/*.xml --format json

# Force the handling of a non-standard suffix
python3 scripts/atrium_postprocess.py export.dat --task-type text

# Discover capabilities and limits
python3 scripts/atrium_postprocess.py --info
```

### 3. Build the record from the docproc

The pilot's route: digital-convert (or the ATR) writes the docproc layout; this service builds the ATRIUM document
record from it, page rows for every page of the original, lines linked to their docproc blocks, every line scored
(the hub's [document schema](https://github.com/ufal/atrium-project/blob/test/docs/document_schema.md)):

```bash
python3 scripts/atrium_postprocess.py --build-record report.docproc.json --seed report.seed.json \
    --document-json-out report.document.json
python3 scripts/atrium_postprocess.py --build-record report.docproc.json --doc-id C-TX-1 --no-score
```

A docproc page that needs the ATR, a page that is neither listed nor routed empty, a block whose text could not be read
or that has no reading order, a seed the record schema refuses, or a content limit that would trim the record fails
the build (422): nothing partial is returned.

### 4. Write one upload's lines into a record (optional)

```bash
python3 scripts/atrium_postprocess.py page.alto.xml --document-json in.document.json --page 3 \
    --document-json-out out.document.json
```

Only `pages[]`/`lines[]` fields this tool owns are merged in; fields owned by other tools (e.g. `page_categories`,
`lemma`/`upos`/`feats`) pass through untouched. An upload the service cannot attribute to one page of the record (a
multi-page ALTO, or a JSON or text upload without `--page` when the record has several pages) is refused (422).

### 5. Interpret output

Rows are FILE, PAGE, LINE, LANG, QUALITY, CATEGORY, TEXT (text truncated in table mode, complete in csv/json). For
an ALTO page the order is LayoutReader's unless `--reading-order alto` asks for the ALTO's own; a server without
LayoutReader refuses the former (501) rather than answer in another order.

## Agent Guidelines 🤖

1. Input kinds: with `--task-type auto` a `.txt` or `.json` is decided by its name and every other file by its
content (an ALTO root, else a text-bearing document); pass `--task-type` explicitly rather than renaming files. A
file read with content left out or repaired (records, rows or pages skipped, broken XML recovered, characters
dropped) is refused (422 `content_lost`).
2. Category use: feed only Clear (and, with care, Noisy) lines into
downstream NLP/translation; surface the quality_score when a decision is
borderline rather than asserting the category alone.
3. Prefer --format json when the result feeds further processing (it carries
every per-line metric, not just the summary columns).
4. For full request/response schemas, fetch GET /openapi.json from the
running server (Swagger UI at /docs).
5. Exit code 2 (unreachable): start the server (bash scripts/server.sh)
and retry once. Exit code 3 (server error): the client already retried
a 503 or 504, and a 502 that is not final, three times - check
GET /health?deep=true and server logs; do not loop.
6. Size limits: files over 25 MB are rejected - split multi-page ALTO exports into single pages first, and tell
the user you did so.
7. Do not bypass the API by importing the model code directly - the server is
the supported, resource-managed entry point for classification runs.

## Acknowledgements & Citations 🙏

The models and dataset are developed within the [ATRIUM](https://atrium-research.eu/)
project at ÚFAL, Charles University, with data hosted on
[LINDAT/CLARIAH-CZ](https://lindat.cz). If you use this service for research, cite the
repository's `CITATION.cff` and the LINDAT dataset record
(https://hdl.handle.net/20.500.12800/1-6184).
