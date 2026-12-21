#!/usr/bin/env python3
"""Tests for ISS GP CSV validation and change detection."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from iss_gp import (  # noqa: E402
    IssGpError,
    csv_has_changed,
    normalize_csv,
    stage_iss_gp_update,
    validate_iss_gp_csv,
)

VALID_CSV = """\
OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,BSTAR,MEAN_MOTION_DOT,MEAN_MOTION_DDOT
ISS (ZARYA),1998-067A,2026-12-20T19:15:34.786944,15.49933219,.0006895,51.6321,96.4588,150.0174,210.1211,0,U,25544,999,60068,.61201E-4,.303E-4,0
"""


class ValidateIssGpCsvTests(unittest.TestCase):
    def test_accepts_current_iss_snapshot(self) -> None:
        row = validate_iss_gp_csv(VALID_CSV)
        self.assertEqual(row["NORAD_CAT_ID"], "25544")
        self.assertEqual(row["OBJECT_NAME"], "ISS (ZARYA)")
        self.assertEqual(row["EPOCH"], "2026-12-20T19:15:34.786944")

    def test_accepts_crlf_celestrak_payload(self) -> None:
        row = validate_iss_gp_csv(VALID_CSV.replace("\n", "\r\n"))
        self.assertEqual(row["MEAN_MOTION"], "15.49933219")

    def test_accepts_seed_file(self) -> None:
        seed = (ROOT / "data" / "iss-gp.csv").read_text(encoding="utf-8")
        row = validate_iss_gp_csv(seed)
        self.assertEqual(row["NORAD_CAT_ID"], "25544")

    def test_rejects_missing_required_header(self) -> None:
        broken = VALID_CSV.replace("MEAN_MOTION,", "")
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv(broken)
        self.assertIn("MEAN_MOTION", str(ctx.exception))

    def test_rejects_wrong_norad_id(self) -> None:
        broken = VALID_CSV.replace(",25544,", ",99999,")
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv(broken)
        self.assertIn("25544", str(ctx.exception))

    def test_rejects_unparseable_epoch(self) -> None:
        broken = VALID_CSV.replace("2026-12-20T19:15:34.786944", "yesterday")
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv(broken)
        self.assertIn("EPOCH", str(ctx.exception))

    def test_rejects_non_finite_mean_motion(self) -> None:
        broken = VALID_CSV.replace("15.49933219", "NaN")
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv(broken)
        self.assertIn("MEAN_MOTION", str(ctx.exception))
        self.assertIn("finite", str(ctx.exception))

    def test_rejects_non_numeric_inclination(self) -> None:
        broken = VALID_CSV.replace("51.6321", "nope")
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv(broken)
        self.assertIn("INCLINATION", str(ctx.exception))

    def test_rejects_html_error_page(self) -> None:
        with self.assertRaises(IssGpError) as ctx:
            validate_iss_gp_csv("<html><body>rate limited</body></html>")
        self.assertIn("HTML", str(ctx.exception))

    def test_rejects_empty_payload(self) -> None:
        with self.assertRaises(IssGpError):
            validate_iss_gp_csv("\n")


class ChangeDetectionTests(unittest.TestCase):
    def test_identical_csv_is_not_a_change(self) -> None:
        self.assertFalse(csv_has_changed(VALID_CSV, VALID_CSV))

    def test_crlf_and_lf_are_the_same_snapshot(self) -> None:
        self.assertFalse(csv_has_changed(VALID_CSV, VALID_CSV.replace("\n", "\r\n")))

    def test_updated_epoch_is_a_change(self) -> None:
        updated = VALID_CSV.replace(
            "2026-12-20T19:15:34.786944", "2026-12-21T01:15:34.786944"
        )
        self.assertTrue(csv_has_changed(VALID_CSV, updated))

    def test_stage_skips_meta_when_csv_is_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "iss-gp.csv"
            meta_path = Path(tmp) / "iss-gp-meta.json"
            csv_path.write_text(normalize_csv(VALID_CSV), encoding="utf-8")
            meta_path.write_text(
                json.dumps({"syncedAt": "2026-12-21T12:51:19Z"}, indent=2) + "\n",
                encoding="utf-8",
            )

            changed = stage_iss_gp_update(
                csv_path,
                meta_path,
                VALID_CSV.replace("\n", "\r\n"),
                synced_at="2026-12-21T18:00:00Z",
            )

            self.assertFalse(changed)
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["syncedAt"], "2026-12-21T12:51:19Z")

    def test_stage_updates_csv_and_meta_when_elements_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "iss-gp.csv"
            meta_path = Path(tmp) / "iss-gp-meta.json"
            csv_path.write_text(normalize_csv(VALID_CSV), encoding="utf-8")
            meta_path.write_text(
                json.dumps({"syncedAt": "2026-12-21T12:51:19Z"}, indent=2) + "\n",
                encoding="utf-8",
            )
            updated = VALID_CSV.replace("15.49933219", "15.50000000")

            changed = stage_iss_gp_update(
                csv_path,
                meta_path,
                updated,
                synced_at="2026-12-21T18:00:00Z",
            )

            self.assertTrue(changed)
            self.assertIn("15.50000000", csv_path.read_text(encoding="utf-8"))
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["syncedAt"], "2026-12-21T18:00:00Z")

    def test_stage_does_not_write_invalid_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "iss-gp.csv"
            meta_path = Path(tmp) / "iss-gp-meta.json"
            csv_path.write_text(normalize_csv(VALID_CSV), encoding="utf-8")
            meta_path.write_text(
                json.dumps({"syncedAt": "2026-12-21T12:51:19Z"}, indent=2) + "\n",
                encoding="utf-8",
            )

            with self.assertRaises(IssGpError):
                stage_iss_gp_update(
                    csv_path,
                    meta_path,
                    VALID_CSV.replace("15.49933219", "Inf"),
                    synced_at="2026-12-21T18:00:00Z",
                )

            self.assertEqual(
                csv_path.read_text(encoding="utf-8"), normalize_csv(VALID_CSV)
            )
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["syncedAt"], "2026-12-21T12:51:19Z")


if __name__ == "__main__":
    unittest.main()
