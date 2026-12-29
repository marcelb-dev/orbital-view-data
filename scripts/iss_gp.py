#!/usr/bin/env python3
"""Fetch, validate, and stage CelesTrak ISS GP CSV snapshots."""

from __future__ import annotations

import csv
import io
import json
import math
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

CELESTRAK_ISS_GP_CSV_URL = (
    "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=CSV"
)
USER_AGENT = (
    "orbital-view-data/1.0 "
    "(+https://github.com/marcelb-dev/orbital-view-data; ISS GP sync)"
)
ISS_NORAD_CAT_ID = "25544"
MAX_CSV_BYTES = 4096
FETCH_TIMEOUT_SECONDS = 30
FETCH_RETRIES = 3
MAX_STORED_EPOCH_AGE = timedelta(hours=24)

REQUIRED_COLUMNS = (
    "OBJECT_NAME",
    "OBJECT_ID",
    "EPOCH",
    "MEAN_MOTION",
    "ECCENTRICITY",
    "INCLINATION",
    "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER",
    "MEAN_ANOMALY",
    "NORAD_CAT_ID",
    "BSTAR",
    "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)

NUMERIC_COLUMNS = (
    "MEAN_MOTION",
    "ECCENTRICITY",
    "INCLINATION",
    "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER",
    "MEAN_ANOMALY",
    "EPHEMERIS_TYPE",
    "ELEMENT_SET_NO",
    "REV_AT_EPOCH",
    "BSTAR",
    "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)


class IssGpError(ValueError):
    """Raised when a GP CSV payload cannot be accepted."""


class TransientIssGpError(IssGpError):
    """Raised when CelesTrak returns HTTP 5xx or the request times out."""


def normalize_csv(text: str) -> str:
    """Return LF-normalized CSV with a single trailing newline."""
    lines = [
        line.rstrip()
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def csv_has_changed(existing: str | None, incoming: str) -> bool:
    """True when the normalized incoming CSV differs from the stored file."""
    if existing is None:
        return True
    return normalize_csv(existing) != normalize_csv(incoming)


def parse_iso_epoch(value: str) -> datetime:
    trimmed = value.strip()
    if not trimmed:
        raise IssGpError("EPOCH is empty")
    iso = trimmed
    if not (iso.endswith("Z") or _has_numeric_offset(iso)):
        iso = f"{iso}Z"
    try:
        parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IssGpError(f"EPOCH is not parseable ISO-8601: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _has_numeric_offset(value: str) -> bool:
    if len(value) < 6:
        return False
    tail = value[-6:]
    return tail[0] in "+-" and tail[3] == ":"


def parse_finite_number(column: str, raw: str) -> float:
    text = raw.strip()
    if text == "":
        raise IssGpError(f"{column} is empty")
    try:
        value = float(text)
    except ValueError as exc:
        raise IssGpError(f"{column} is not numeric: {raw}") from exc
    if not math.isfinite(value):
        raise IssGpError(f"{column} is not a finite number: {raw}")
    return value


def validate_iss_gp_csv(text: str) -> dict[str, str]:
    """Validate a CelesTrak ISS GP CSV and return the NORAD 25544 row."""
    if text is None:
        raise IssGpError("ISS GP CSV is missing")

    encoded = text.encode("utf-8")
    if len(encoded) >= MAX_CSV_BYTES:
        raise IssGpError(
            f"ISS GP CSV exceeds {MAX_CSV_BYTES} byte cap ({len(encoded)} bytes)"
        )

    lowered = text.lstrip().lower()
    if lowered.startswith("<!doctype") or lowered.startswith("<html") or "<html" in lowered:
        raise IssGpError("ISS GP payload looks like HTML, not CSV")

    normalized = normalize_csv(text)
    if not normalized:
        raise IssGpError("ISS GP CSV is empty")

    reader = csv.DictReader(io.StringIO(normalized))
    if reader.fieldnames is None:
        raise IssGpError("ISS GP CSV is missing a header row")

    header = [name.strip() for name in reader.fieldnames if name is not None]
    missing = [column for column in REQUIRED_COLUMNS if column not in header]
    if missing:
        raise IssGpError(f"ISS GP CSV missing required columns: {', '.join(missing)}")

    iss_row: dict[str, str] | None = None
    row_count = 0
    for raw_row in reader:
        row_count += 1
        row = {
            (key.strip() if key else key): (value.strip() if value else "")
            for key, value in raw_row.items()
        }
        if row.get("NORAD_CAT_ID") == ISS_NORAD_CAT_ID:
            iss_row = row
            break

    if row_count == 0:
        raise IssGpError("ISS GP CSV has a header but no data rows")
    if iss_row is None:
        raise IssGpError("ISS GP CSV is missing NORAD 25544")

    object_name = iss_row.get("OBJECT_NAME", "")
    if object_name == "":
        raise IssGpError("OBJECT_NAME is empty")

    parse_iso_epoch(iss_row.get("EPOCH", ""))

    for column in NUMERIC_COLUMNS:
        if column in iss_row:
            parse_finite_number(column, iss_row[column])

    parse_finite_number("NORAD_CAT_ID", iss_row["NORAD_CAT_ID"])
    return iss_row


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True
    text = str(reason if reason is not None else exc).lower()
    return "timed out" in text or "timeout" in text


def fetch_iss_gp_csv(
    url: str = CELESTRAK_ISS_GP_CSV_URL,
    timeout: int = FETCH_TIMEOUT_SECONDS,
    retries: int = FETCH_RETRIES,
) -> str:
    """Download the ISS GP CSV with a User-Agent, timeout, and retry."""
    last_error: Exception | None = None
    last_was_transient = False
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/csv,text/plain,*/*",
        },
        method="GET",
    )

    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = getattr(response, "status", 200)
                if status >= 500:
                    raise TransientIssGpError(f"CelesTrak returned HTTP {status}")
                if status != 200:
                    raise IssGpError(f"CelesTrak returned HTTP {status}")
                payload = response.read(MAX_CSV_BYTES)
                extra = response.read(1)
                if extra:
                    raise IssGpError(
                        f"ISS GP CSV exceeds {MAX_CSV_BYTES} byte cap"
                    )
            return payload.decode("utf-8")
        except urllib.error.HTTPError as exc:
            # CelesTrak asks clients to stop immediately on HTTP 5xx.
            if exc.code >= 500:
                raise TransientIssGpError(
                    f"CelesTrak returned HTTP {exc.code}"
                ) from exc
            last_error = exc
            last_was_transient = False
            if attempt == retries:
                break
            time.sleep(2 ** (attempt - 1))
        except TransientIssGpError:
            raise
        except (
            urllib.error.URLError,
            TimeoutError,
            socket.timeout,
            UnicodeDecodeError,
            IssGpError,
        ) as exc:
            last_error = exc
            last_was_transient = _is_timeout_error(exc)
            if attempt == retries:
                break
            time.sleep(2 ** (attempt - 1))

    message = f"Failed to fetch ISS GP CSV after {retries} attempts: {last_error}"
    if last_was_transient:
        raise TransientIssGpError(message)
    raise IssGpError(message)


def read_stored_epoch(csv_path: Path) -> datetime | None:
    """Return the stored ISS EPOCH, or None when the file cannot be used."""
    if not csv_path.exists():
        return None
    try:
        row = validate_iss_gp_csv(csv_path.read_text(encoding="utf-8"))
        return parse_iso_epoch(row["EPOCH"])
    except (OSError, IssGpError, KeyError):
        return None


def stored_epoch_is_too_old(
    csv_path: Path,
    *,
    now: datetime | None = None,
    max_age: timedelta = MAX_STORED_EPOCH_AGE,
) -> bool:
    """True when the stored EPOCH is missing or more than max_age old."""
    epoch = read_stored_epoch(csv_path)
    if epoch is None:
        return True
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return (current - epoch) > max_age


def utc_seconds_timestamp(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    return current.astimezone(timezone.utc).replace(microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def write_meta(path: Path, synced_at: str) -> None:
    path.write_text(
        json.dumps({"syncedAt": synced_at}, indent=2) + "\n",
        encoding="utf-8",
    )


def stage_iss_gp_update(
    csv_path: Path,
    meta_path: Path,
    incoming_csv: str,
    synced_at: str | None = None,
) -> bool:
    """Validate incoming CSV and write files only when the CSV changed.

    Returns True when data files were updated.
    """
    normalized = normalize_csv(incoming_csv)
    validate_iss_gp_csv(normalized)

    existing = csv_path.read_text(encoding="utf-8") if csv_path.exists() else None
    if not csv_has_changed(existing, normalized):
        return False

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text(normalized, encoding="utf-8")
    write_meta(meta_path, synced_at or utc_seconds_timestamp())
    return True
