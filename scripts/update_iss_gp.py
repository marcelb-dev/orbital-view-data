#!/usr/bin/env python3
"""CLI: fetch CelesTrak ISS GP CSV and update data files when it changes."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from iss_gp import IssGpError, fetch_iss_gp_csv, stage_iss_gp_update

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "iss-gp.csv"
META_PATH = ROOT / "data" / "iss-gp-meta.json"


def main() -> int:
    try:
        incoming = fetch_iss_gp_csv()
        changed = stage_iss_gp_update(CSV_PATH, META_PATH, incoming)
    except IssGpError as exc:
        print(f"ISS GP update rejected: {exc}", file=sys.stderr)
        return 1

    print("changed=true" if changed else "changed=false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
