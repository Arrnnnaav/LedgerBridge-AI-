import csv
import hashlib
import json
from datetime import timezone
from dateutil.parser import isoparse

from .models import Record

REQUIRED = (
    "record_id",
    "source_system",
    "reference_id",
    "amount",
    "currency",
    "posted_at",
    "description",
)
SUPPORTED_CURRENCIES = {"INR", "USD", "EUR"}


def load_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def hash_raw_rows(rows: list[dict]) -> str:
    """SHA-256 over the exact rows as received, before any validation or
    normalization -- so rejected and malformed rows stay part of run identity
    even though they never reach the matcher."""
    canonical = [{key: row.get(key) for key in sorted(row)} for row in rows]
    return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def validate_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    valid, rejects = [], []
    for index, row in enumerate(rows):
        if any(key not in row or row[key] in (None, "") for key in REQUIRED):
            rejects.append({"row": index, "reason": "missing_required_field"})
        else:
            valid.append(row)
    return valid, rejects


def normalize_row(row: dict) -> Record:
    currency = str(row["currency"]).strip().upper()
    if currency not in SUPPORTED_CURRENCIES:
        raise ValueError("unsupported currency")
    amount = round(float(str(row["amount"]).strip()), 2)
    posted = isoparse(str(row["posted_at"]).strip())
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    posted = posted.astimezone(timezone.utc)
    return Record(
        record_id=str(row["record_id"]).strip(),
        source_system=str(row["source_system"]).strip().lower(),
        reference_id=str(row["reference_id"]).strip().upper(),
        amount=amount,
        currency=currency,
        posted_at=posted.isoformat(),
        description=" ".join(str(row["description"]).strip().upper().split()),
    )
