"""Sandbox entrypoint for Steady Tide Capital (predicted-crypto-race-01).

The make.fun grader runs this file offline, twice, and expects a
byte-identical /output/PREDICTED.json each time.  The live trading bot
(bot.py) runs outside the sandbox on the entrant's own machine; nothing
in here touches the network, reads a secret, or depends on the clock.

The bind file is looked up in the places the harness may mount the
repository, in a fixed order, and copied byte for byte so the signed
receipt inside it is preserved exactly as predicted.gg issued it.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

CANDIDATE_DIRS = (
    Path("/bot"),
    Path(__file__).resolve().parent,
    Path.cwd(),
)

OUTPUT_PATH = Path("/output/PREDICTED.json")


def find_bind_file() -> Path:
    """Return the first PREDICTED.json found in the candidate mounts."""
    for directory in CANDIDATE_DIRS:
        candidate = directory / "PREDICTED.json"
        if candidate.is_file():
            return candidate
    searched = ", ".join(str(d) for d in CANDIDATE_DIRS)
    raise FileNotFoundError(f"PREDICTED.json not found in any of: {searched}")


def copy_bind_file(source: Path, destination: Path) -> int:
    """Copy source to destination byte for byte; return the byte count."""
    data = source.read_bytes()
    if not data.strip():
        raise ValueError(f"{source} is empty; refusing to hand in a blank bind")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Write through a temp file in the same directory, then rename, so a
    # reader never observes a half-written bind file.
    tmp_path = destination.with_suffix(".json.tmp")
    tmp_path.write_bytes(data)
    os.replace(tmp_path, destination)
    return len(data)


def main() -> int:
    source = find_bind_file()
    written = copy_bind_file(source, OUTPUT_PATH)
    print(f"copied {source} -> {OUTPUT_PATH} ({written} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError) as exc:
        print(f"entrypoint failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
