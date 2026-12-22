"""Deterministic sandbox publisher for the predicted-crypto-race-02 entry.

The actual limit order was placed earlier by our own trading process
against predicted.gg; its signed acceptance receipt is committed to the
repository as PREDICTED.json. This offline program (Python 3.13, standard
library only, no environment secrets) has exactly one job: verify that
the committed receipt document is structurally sound, then republish its
bytes unchanged into the grader's output directory so the submitted
artifact is byte-identical to what was committed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

RECEIPT_FILENAME = "PREDICTED.json"
REQUIRED_TOP_LEVEL_KEYS = ("handle", "order", "receipt")
MAX_RECEIPT_BYTES = 16384  # sealed gate: the published receipt must fit in 16 KiB


class ReceiptProblem(RuntimeError):
    """Raised when the committed receipt fails a structural check."""


def locate_receipt() -> Path:
    """Return the path of the committed receipt inside the mounted repo."""
    repository_root = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidate = repository_root / RECEIPT_FILENAME
    if not candidate.is_file():
        raise ReceiptProblem(
            f"committed receipt not found: {candidate} does not exist or is not a file"
        )
    return candidate


def read_and_validate(receipt_path: Path) -> bytes:
    """Read the receipt bytes and prove they carry the expected structure.

    Validation is deliberately structural, not cryptographic: the payload
    must decode as UTF-8 JSON, be a JSON object, and contain a non-empty
    string handle plus object-valued order and receipt sections. The
    original bytes are returned untouched so republication stays exact.
    """
    try:
        raw_bytes = receipt_path.read_bytes()
    except OSError as read_error:
        raise ReceiptProblem(f"cannot read {receipt_path}: {read_error}") from read_error
    if not raw_bytes.strip():
        raise ReceiptProblem(f"{receipt_path} is empty; a signed receipt was expected")
    try:
        document = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as parse_error:
        raise ReceiptProblem(
            f"{receipt_path} is not valid UTF-8 JSON: {parse_error}"
        ) from parse_error
    if not isinstance(document, dict):
        raise ReceiptProblem(
            f"{receipt_path} must contain a JSON object, got {type(document).__name__}"
        )
    missing_keys = [key for key in REQUIRED_TOP_LEVEL_KEYS if key not in document]
    if missing_keys:
        raise ReceiptProblem(
            f"{receipt_path} is missing required top-level keys: {', '.join(missing_keys)}"
        )
    handle_value = document["handle"]
    if not isinstance(handle_value, str) or not handle_value.strip():
        raise ReceiptProblem(f"{receipt_path} has an empty or non-string handle")
    for section_name in ("order", "receipt"):
        if not isinstance(document[section_name], dict) or not document[section_name]:
            raise ReceiptProblem(
                f"{receipt_path} section {section_name!r} must be a non-empty JSON object"
            )
    return raw_bytes


def publish(receipt_bytes: bytes) -> Path:
    """Atomically publish the validated bytes into the output directory.

    The sealed gate caps the receipt at MAX_RECEIPT_BYTES, so an oversized
    document is rejected before anything is written. Publication itself is
    atomic: bytes land in a sibling temporary file first and are moved
    over the destination with os.replace, so a reader can never observe a
    half-written PREDICTED.json and reruns stay byte-identical.
    """
    if len(receipt_bytes) > MAX_RECEIPT_BYTES:
        raise ReceiptProblem(
            f"receipt is {len(receipt_bytes)} bytes, exceeding the "
            f"{MAX_RECEIPT_BYTES}-byte gate; refusing to publish"
        )
    output_directory = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        output_directory.mkdir(parents=True, exist_ok=True)
    except OSError as mkdir_error:
        raise ReceiptProblem(
            f"cannot create output directory {output_directory}: {mkdir_error}"
        ) from mkdir_error
    destination = output_directory / RECEIPT_FILENAME
    staging_file = output_directory / (RECEIPT_FILENAME + ".tmp")
    try:
        staging_file.write_bytes(receipt_bytes)
        os.replace(staging_file, destination)
    except OSError as write_error:
        staging_file.unlink(missing_ok=True)
        raise ReceiptProblem(f"cannot write {destination}: {write_error}") from write_error
    return destination


def run() -> int:
    """Validate the committed receipt and republish it; 0 on success, 1 on failure."""
    try:
        receipt_path = locate_receipt()
        receipt_bytes = read_and_validate(receipt_path)
        destination = publish(receipt_bytes)
    except ReceiptProblem as problem:
        print(f"predicted-crypto-race-02: {problem}", file=sys.stderr)
        return 1
    print(f"published {len(receipt_bytes)} bytes of signed receipt to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
