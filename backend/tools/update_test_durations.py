"""Refresh `backend/.test_durations` from the artifacts of a CI run.

Each backend shard uploads `test-durations-K` (its own tests' durations, written by
`pytest --store-durations --clean-durations`). This merges them into the committed file
that pytest-split reads to balance the shards:

    python tools/update_test_durations.py <run-id>      # needs the `gh` CLI, logged in

Keys are sorted and durations rounded to 3 decimals, so the diff of a refresh is small.
"""

import json
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

DURATIONS_FILE = Path(__file__).resolve().parents[1] / ".test_durations"
ARTIFACT_PATTERN = "test-durations-*"


def merge_durations(
    parts: Iterable[Mapping[str, float]], existing: Mapping[str, float] | None = None
) -> dict[str, float]:
    """Merge shard files over `existing` (a later part wins), sorted and rounded."""
    merged: dict[str, float] = dict(existing or {})
    for part in parts:
        merged.update(part)
    return {key: round(float(merged[key]), 3) for key in sorted(merged)}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: update_test_durations.py <run-id>", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            ["gh", "run", "download", argv[1], "--pattern", ARTIFACT_PATTERN, "--dir", tmp],
            check=True,
        )
        files = sorted(Path(tmp).glob("*/.test_durations"))
        if not files:
            print(f"no {ARTIFACT_PATTERN} artifacts in run {argv[1]}", file=sys.stderr)
            return 1
        parts = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    merged = merge_durations(parts)
    DURATIONS_FILE.write_text(json.dumps(merged, indent=4, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(merged)} test durations from {len(files)} shards -> {DURATIONS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
