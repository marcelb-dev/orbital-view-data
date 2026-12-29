#!/usr/bin/env python3
"""CLI: fetch CelesTrak ISS GP CSV and update data files when it changes."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from iss_gp import (
    IssGpError,
    TransientIssGpError,
    fetch_iss_gp_csv,
    stage_iss_gp_update,
    stored_epoch_is_too_old,
)

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "iss-gp.csv"
META_PATH = ROOT / "data" / "iss-gp-meta.json"


def main() -> int:
    try:
        incoming = fetch_iss_gp_csv()
        changed = stage_iss_gp_update(CSV_PATH, META_PATH, incoming)
    except TransientIssGpError as exc:
        if stored_epoch_is_too_old(CSV_PATH):
            print(
                f"ISS GP update rejected: {exc}; stored EPOCH is more than 24h old",
                file=sys.stderr,
            )
            return 1
        print(
            f"::warning::CelesTrak fetch failed ({exc}); keeping last good ISS GP data"
        )
        print("changed=false")
        return 0
    except IssGpError as exc:
        print(f"ISS GP update rejected: {exc}", file=sys.stderr)
        return 1

    print("changed=true" if changed else "changed=false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
