#!/usr/bin/env python3
"""Zero-dependency client for the ATRIUM OCR post-processing API (release 2.0.1-beta).

Two uses of a running instance of `service/text_api.py` (local server by default, remote via
--base-url or the ATRIUM_AP_URL env variable):

  - POST /process: an ALTO page, OCR JSON or a text-bearing file -> its lines, each with its
    language, quality score and one of five categories (Clear, Noisy, Trash, Non-text, Empty);
  - --build-record DOCPROC: POST /build_record -> the ATRIUM document record built from the docproc
    layout (digital-convert's or the ATR's), every line scored: the record builder of the pilot.

Only the Python 3 standard library is used - no pip installs required.

Usage:
    python3 scripts/atrium_postprocess.py page.alto.xml
    python3 scripts/atrium_postprocess.py page.alto.xml --reading-order alto --format csv
    python3 scripts/atrium_postprocess.py report.pdf --task-type document --format json
    python3 scripts/atrium_postprocess.py --info

    # The record from a docproc, with the AMČR seed (or --doc-id), written to a file
    python3 scripts/atrium_postprocess.py --build-record report.docproc.json --seed report.seed.json \
        --document-json-out report.document.json

    # Write one upload's lines into an existing record (one page; --page names it in the record)
    python3 scripts/atrium_postprocess.py page.alto.xml --document-json in.document.json \
        --document-json-out out.document.json

Exit codes:
    0 - success
    1 - client-side error (bad arguments, unreadable file)
    2 - server unreachable (connection refused / timeout)
    3 - server-side error (HTTP 4xx/5xx)
"""

import argparse
import csv
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

DEFAULT_BASE_URL = os.environ.get("ATRIUM_AP_URL", "http://localhost:8000")
MAX_UPLOAD_MB = 25  # mirrors the server's MAX_UPLOAD_MB default
RETRY_STATUS = {502, 503, 504}
# A 502 is retried only with one of these reasons (atrium_service.REASON_CODES); without one,
# `detail` names a cause that a retry does not change (atrium-nlp-enrich#41).
RETRY_502_REASONS = {"upstream_unavailable"}
RETRY_ATTEMPTS = 3
RETRY_WAIT_S = 10


def build_multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """Encode form fields and one or more files as multipart/form-data using only the stdlib.

    `files` maps the multipart field name to a `Path` (e.g. `{"file": page.xml,
    "document_record": baseline.json}` for the accretion contract).
    """
    boundary = uuid.uuid4().hex
    lines = []
    for name, value in fields.items():
        lines.append(f"--{boundary}".encode())
        lines.append(f'Content-Disposition: form-data; name="{name}"'.encode())
        lines.append(b"")
        lines.append(str(value).encode())

    for field_name, file_path in files.items():
        mime = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        lines.append(f"--{boundary}".encode())
        lines.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{file_path.name}"'.encode()
        )
        lines.append(f"Content-Type: {mime}".encode())
        lines.append(b"")
        lines.append(file_path.read_bytes())
    lines.append(f"--{boundary}--".encode())
    lines.append(b"")

    body = b"\r\n".join(lines)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


def is_retryable(status: int, body: str) -> bool:
    """A 503/504 is. A 502 in the service's error body is retried only with a reason in
    RETRY_502_REASONS; a 502 without that body came from a proxy in front of the service and is."""
    if status != 502:
        return True
    try:
        error = json.loads(body)
    except ValueError:
        return True  # not the service's answer: a proxy or gateway page
    if not isinstance(error, dict) or "reason" not in error:
        return True
    return error["reason"] in RETRY_502_REASONS


def http_json(url: str, data: bytes = None, content_type: str = None, timeout: int = 600) -> dict:
    """POST (or GET when data is None) and decode a JSON response, with retry on 502/503/504."""
    last_error = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        if content_type:
            request.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")
            if e.code in RETRY_STATUS and attempt < RETRY_ATTEMPTS and is_retryable(e.code, detail):
                print(
                    f"[retry {attempt}/{RETRY_ATTEMPTS}] HTTP {e.code}, waiting {RETRY_WAIT_S}s...",
                    file=sys.stderr,
                )
                time.sleep(RETRY_WAIT_S)
                last_error = f"HTTP {e.code}: {detail}"
                continue
            print(f"Server error - HTTP {e.code}: {detail}", file=sys.stderr)
            sys.exit(3)
        except (urllib.error.URLError, TimeoutError) as e:
            print(
                f"Cannot reach the API at {url} ({e}).\nIs the server running? Start it with: bash scripts/server.sh",
                file=sys.stderr,
            )
            sys.exit(2)
    print(f"Server error after {RETRY_ATTEMPTS} attempts - {last_error}", file=sys.stderr)
    sys.exit(3)


def _too_large(path: Path) -> bool:
    size = path.stat().st_size
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        print(
            f"Skipping {path}: {size} bytes exceeds the {MAX_UPLOAD_MB} MB server upload limit - split the document",
            file=sys.stderr,
        )
        return True
    return False


def process_file(base_url: str, path: Path, fields: dict, document_json: Optional[Path] = None) -> dict:
    """Upload one file (and an optional record to write its lines into) to POST /process."""
    if _too_large(path):
        return {}
    files = {"file": path}
    if document_json is not None:
        files["document_json"] = document_json
    body, content_type = build_multipart(fields, files)
    return http_json(f"{base_url}/process", data=body, content_type=content_type)


def build_record(base_url: str, docproc: Path, fields: dict, seed: Optional[Path] = None) -> dict:
    """POST /build_record: the record from a docproc (and the AMČR seed, when given)."""
    if _too_large(docproc):
        return {}
    files = {"docproc": docproc}
    if seed is not None:
        files["document_json"] = seed
    body, content_type = build_multipart(fields, files)
    return http_json(f"{base_url}/build_record", data=body, content_type=content_type)


def result_rows(name: str, lines: list) -> list[tuple]:
    """(file, page, line, lang, quality, category, text) rows from /process's `cleaned_lines` or a record's `lines`."""
    rows = []
    for line in lines or []:
        rows.append(
            (
                name,
                line.get("page"),
                line.get("line", line.get("line_num")),
                line.get("lang"),
                line.get("quality_score"),
                line.get("categ", line.get("category")),
                line.get("text", ""),
            )
        )
    return rows


def print_table(rows: list[tuple], as_csv: bool) -> None:
    header = ("FILE", "PAGE", "LINE", "LANG", "QUALITY", "CATEGORY", "TEXT")
    if as_csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(header)
        for row in rows:
            quality = "" if row[4] is None else f"{row[4]:.4f}"
            writer.writerow([row[0], row[1], row[2], row[3], quality, row[5], row[6]])
    else:
        print(f"{header[0]:<28} {header[1]:>4} {header[2]:>4} {header[3]:<5} {header[4]:>7} {header[5]:<9} {header[6]}")
        for row in rows:
            quality = "      -" if row[4] is None else f"{row[4]:>7.4f}"
            text = row[6] if len(row[6]) <= 50 else row[6][:47] + "..."
            print(f"{row[0]:<28} {str(row[1]):>4} {str(row[2]):>4} {str(row[3]):<5} {quality} {str(row[5]):<9} {text}")


class UsageParser(argparse.ArgumentParser):
    """argparse exits 2 on a usage error; the client contract keeps 2 for "server unreachable"."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = UsageParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", help="ALTO pages, OCR JSON or text-bearing files to classify (/process)")
    parser.add_argument(
        "--base-url", default=DEFAULT_BASE_URL, help=f"API base URL (default: {DEFAULT_BASE_URL}, env: ATRIUM_AP_URL)"
    )
    parser.add_argument(
        "--task-type",
        choices=["auto", "alto", "json", "text", "document"],
        default="auto",
        help="/process input kind; auto (default): .txt and .json by name, every other file by its content",
    )
    parser.add_argument(
        "--reading-order",
        choices=["layoutreader", "alto"],
        default=None,
        help="/process, ALTO: LayoutReader's order (the server's default) or the ALTO's own",
    )
    parser.add_argument("--page", help="/process with --document-json: the record's page key the upload is written under")
    parser.add_argument("--build-record", metavar="DOCPROC", type=Path, help="POST /build_record with this docproc")
    parser.add_argument("--seed", type=Path, help="--build-record: the AMČR seed of the document (document_json)")
    parser.add_argument("--doc-id", help="--build-record: the record's doc_id when no seed is sent")
    parser.add_argument("--no-score", action="store_true", help="--build-record: build without scoring the lines")
    parser.add_argument(
        "--format", choices=["table", "csv", "json"], default="table", help="output format (default: table)"
    )
    parser.add_argument("--info", action="store_true", help="print service capabilities and limits, then exit")
    parser.add_argument(
        "--document-json",
        "--document-record",
        dest="document_json",
        metavar="PATH",
        help="/process: a record to write the upload's lines into (one input file)",
    )
    parser.add_argument(
        "--document-json-out",
        "--document-record-out-file",
        dest="document_json_out",
        metavar="PATH",
        help="save the returned record to PATH",
    )
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")

    if args.info:
        print(json.dumps(http_json(f"{base_url}/info", timeout=60), indent=2))
        return

    if args.build_record is not None:
        if args.files:
            parser.error("--build-record takes the docproc only; give the files to /process in another call")
        if not args.build_record.is_file() or (args.seed is not None and not args.seed.is_file()):
            print("File not found: the docproc or the seed", file=sys.stderr)
            sys.exit(1)
        if args.seed is None and not args.doc_id:
            parser.error("--build-record needs --seed or --doc-id")
        fields = {"score": "false" if args.no_score else "true"}
        if args.doc_id:
            fields["doc_id"] = args.doc_id
        result = build_record(base_url, args.build_record, fields, seed=args.seed)
        if not result:
            sys.exit(1)
        record = result.get("document_json") or {}
        if args.document_json_out:
            Path(args.document_json_out).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Record written to {args.document_json_out}", file=sys.stderr)
        if args.format == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print_table(result_rows(args.build_record.name, record.get("lines")), as_csv=(args.format == "csv"))
        return

    if not args.files:
        parser.error("no input files given (or use --build-record or --info)")

    paths = [Path(f) for f in args.files]
    missing = [p for p in paths if not p.is_file()]
    if missing:
        print(f"File(s) not found: {', '.join(str(p) for p in missing)}", file=sys.stderr)
        sys.exit(1)

    record_path = None
    if args.document_json:
        if len(paths) != 1:
            parser.error("--document-json writes into a single record; pass exactly one input file")
        record_path = Path(args.document_json)
        if not record_path.is_file():
            print(f"--document-json file not found: {record_path}", file=sys.stderr)
            sys.exit(1)
    if args.document_json_out and record_path is None:
        parser.error("--document-json-out with /process requires --document-json")

    fields = {"task_type": args.task_type}
    if args.reading_order:
        fields["reading_order"] = args.reading_order
    if args.page:
        fields["page"] = args.page

    raw_results = {}
    rows = []
    record = None
    for path in paths:
        result = process_file(base_url, path, fields, document_json=record_path)
        if result:
            raw_results[path.name] = result
            rows.extend(result_rows(path.name, result.get("cleaned_lines")))
            record = result.get("document_json_out") or result.get("document_json") or record

    if not rows:
        print("No results produced.", file=sys.stderr)
        sys.exit(1)

    if args.document_json_out and record is not None:
        Path(args.document_json_out).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Record written to {args.document_json_out}", file=sys.stderr)

    if args.format == "json":
        print(json.dumps(raw_results, indent=2, ensure_ascii=False))
    else:
        print_table(rows, as_csv=(args.format == "csv"))


if __name__ == "__main__":
    main()
