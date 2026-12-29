#!/usr/bin/env python3
"""Tests for ISS GP CSV validation and change detection."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import update_iss_gp  # noqa: E402
from iss_gp import (  # noqa: E402
    IssGpError,
    TransientIssGpError,
    csv_has_changed,
    fetch_iss_gp_csv,
    normalize_csv,
    stage_iss_gp_update,
    stored_epoch_is_too_old,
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


def _csv_with_epoch(epoch: datetime) -> str:
    stamp = epoch.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return VALID_CSV.replace("2026-12-20T19:15:34.786944", stamp)


class TransientFetchTests(unittest.TestCase):
    def test_http_503_is_transient_and_not_retried(self) -> None:
        error = urllib.error.HTTPError(
            "https://example.test/gp.csv",
            503,
            "Service Unavailable",
            hdrs=None,
            fp=io.BytesIO(b"unavailable"),
        )
        with patch("iss_gp.urllib.request.urlopen", side_effect=error) as mocked:
            with patch("iss_gp.time.sleep") as sleeper:
                with self.assertRaises(TransientIssGpError) as ctx:
                    fetch_iss_gp_csv(url="https://example.test/gp.csv", retries=3)
        self.assertIn("503", str(ctx.exception))
        self.assertEqual(mocked.call_count, 1)
        sleeper.assert_not_called()

    def test_timeout_is_transient_after_retries(self) -> None:
        with patch(
            "iss_gp.urllib.request.urlopen",
            side_effect=TimeoutError("timed out"),
        ):
            with self.assertRaises(TransientIssGpError) as ctx:
                fetch_iss_gp_csv(url="https://example.test/gp.csv", retries=1)
        self.assertIn("timed out", str(ctx.exception))

    def test_http_403_is_not_transient(self) -> None:
        error = urllib.error.HTTPError(
            "https://example.test/gp.csv",
            403,
            "Forbidden",
            hdrs=None,
            fp=io.BytesIO(b"blocked"),
        )
        with patch("iss_gp.urllib.request.urlopen", side_effect=error):
            with patch("iss_gp.time.sleep"):
                with self.assertRaises(IssGpError) as ctx:
                    fetch_iss_gp_csv(url="https://example.test/gp.csv", retries=1)
        self.assertNotIsInstance(ctx.exception, TransientIssGpError)
        self.assertIn("403", str(ctx.exception))


class StoredEpochAgeTests(unittest.TestCase):
    def test_epoch_within_24h_is_fresh(self) -> None:
        now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "iss-gp.csv"
            csv_path.write_text(
                normalize_csv(_csv_with_epoch(now - timedelta(hours=23))),
                encoding="utf-8",
            )
            self.assertFalse(stored_epoch_is_too_old(csv_path, now=now))

    def test_epoch_older_than_24h_is_stale(self) -> None:
        now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "iss-gp.csv"
            csv_path.write_text(
                normalize_csv(_csv_with_epoch(now - timedelta(hours=24, seconds=1))),
                encoding="utf-8",
            )
            self.assertTrue(stored_epoch_is_too_old(csv_path, now=now))


class TransientCliTests(unittest.TestCase):
    def _run_cli(self, csv_text: str, fetch_error: Exception) -> tuple[int, str, str, Path, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        csv_path = Path(tmp.name) / "iss-gp.csv"
        meta_path = Path(tmp.name) / "iss-gp-meta.json"
        csv_path.write_text(normalize_csv(csv_text), encoding="utf-8")
        meta_path.write_text(
            json.dumps({"syncedAt": "2026-12-28T07:08:31Z"}, indent=2) + "\n",
            encoding="utf-8",
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(update_iss_gp, "CSV_PATH", csv_path), patch.object(
            update_iss_gp, "META_PATH", meta_path
        ), patch.object(
            update_iss_gp, "fetch_iss_gp_csv", side_effect=fetch_error
        ), patch(
            "sys.stdout", stdout
        ), patch("sys.stderr", stderr):
            code = update_iss_gp.main()
        return code, stdout.getvalue(), stderr.getvalue(), csv_path, meta_path

    def test_http_503_warns_and_keeps_fresh_data(self) -> None:
        fresh = _csv_with_epoch(datetime.now(timezone.utc) - timedelta(hours=2))
        code, stdout, stderr, csv_path, meta_path = self._run_cli(
            fresh,
            TransientIssGpError("CelesTrak returned HTTP 503"),
        )
        self.assertEqual(code, 0)
        self.assertIn("::warning::", stdout)
        self.assertIn("503", stdout)
        self.assertIn("changed=false", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(csv_path.read_text(encoding="utf-8"), normalize_csv(fresh))
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["syncedAt"], "2026-12-28T07:08:31Z")

    def test_http_503_fails_when_stored_epoch_is_older_than_24h(self) -> None:
        stale = _csv_with_epoch(datetime.now(timezone.utc) - timedelta(hours=25))
        code, stdout, stderr, csv_path, meta_path = self._run_cli(
            stale,
            TransientIssGpError("CelesTrak returned HTTP 503"),
        )
        self.assertEqual(code, 1)
        self.assertIn("more than 24h old", stderr)
        self.assertNotIn("::warning::", stdout)
        self.assertEqual(csv_path.read_text(encoding="utf-8"), normalize_csv(stale))
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["syncedAt"], "2026-12-28T07:08:31Z")

    def test_timeout_warns_and_keeps_fresh_data(self) -> None:
        fresh = _csv_with_epoch(datetime.now(timezone.utc) - timedelta(hours=1))
        code, stdout, _stderr, csv_path, _meta_path = self._run_cli(
            fresh,
            TransientIssGpError("Failed to fetch ISS GP CSV after 3 attempts: timed out"),
        )
        self.assertEqual(code, 0)
        self.assertIn("::warning::", stdout)
        self.assertEqual(csv_path.read_text(encoding="utf-8"), normalize_csv(fresh))


if __name__ == "__main__":
    unittest.main()
