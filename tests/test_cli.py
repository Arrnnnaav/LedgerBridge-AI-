import csv
import json
from pathlib import Path

import pytest

from main import run, run_three_way


def test_demo_exports_json_and_exceptions():
    report_path = Path(".test-report.json")
    exceptions_path = Path(".test-exceptions.csv")
    try:
        report = run(
            demo=True, output=str(report_path), exceptions=str(exceptions_path)
        )
        assert report_path.exists()
        assert exceptions_path.exists()
        payload = json.loads(report_path.read_text())
        assert payload["summary"]["eligible_records"] > 50
        assert payload["summary"]["record_match_rate"] > 0
    finally:
        report_path.unlink(missing_ok=True)
        exceptions_path.unlink(missing_ok=True)


FIELDS = [
    "record_id",
    "source_system",
    "reference_id",
    "amount",
    "currency",
    "posted_at",
    "description",
]


def _write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def bank_ledger_with_format_error(tmp_path):
    bank_path, ledger_path = tmp_path / "bank.csv", tmp_path / "ledger.csv"
    _write_csv(
        bank_path,
        [
            {
                "record_id": "b1",
                "source_system": "bank",
                "reference_id": "R1",
                "amount": "100.00",
                "currency": "INR",
                "posted_at": "2026-01-01T00:00:00Z",
                "description": "PAYMENT",
            },
            {
                "record_id": "b2",
                "source_system": "bank",
                "reference_id": "R2",
                "amount": "not-a-number",
                "currency": "INR",
                "posted_at": "2026-01-01T00:00:00Z",
                "description": "BAD AMOUNT",
            },
            {
                "record_id": "b3",
                "source_system": "bank",
                "reference_id": "R3",
                "amount": "50.00",
                "currency": "INR",
                "posted_at": "not-a-date",
                "description": "BAD DATE, PARSEABLE AMOUNT",
            },
        ],
    )
    _write_csv(
        ledger_path,
        [
            {
                "record_id": "l1",
                "source_system": "ledger",
                "reference_id": "R1",
                "amount": "100.00",
                "currency": "INR",
                "posted_at": "2026-01-01T00:00:00Z",
                "description": "PAYMENT",
            },
        ],
    )
    return str(bank_path), str(ledger_path)


def test_format_errors_land_in_exclusions_with_complete_audit_hashes(
    bank_ledger_with_format_error,
):
    bank_path, ledger_path = bank_ledger_with_format_error
    report = run(bank_path=bank_path, ledger_path=ledger_path)
    exclusions = report.summary["monetary_exclusions"]
    excluded_ids = {e["record_id"] for e in exclusions}
    assert excluded_ids == {"b2", "b3"}, (
        "malformed amount AND malformed-but-otherwise-valid-amount rows both excluded"
    )
    hash_fields = (
        "raw_input_hash",
        "normalized_input_hash",
        "config_hash",
        "engine_hash",
        "rule_version",
        "schema_version",
        "run_id",
    )
    for entry in report.audit_trail:
        for field in hash_fields:
            assert entry.get(field), f"{entry['record_id']} missing {field}"
    run_ids = {entry["run_id"] for entry in report.audit_trail}
    assert run_ids == {report.run_metadata["run_id"]}, (
        "every audit row must share the run's final run_id"
    )


def test_format_error_amounts_never_enter_monetary_totals(
    bank_ledger_with_format_error,
):
    bank_path, ledger_path = bank_ledger_with_format_error
    report = run(bank_path=bank_path, ledger_path=ledger_path)
    inr = report.summary["monetary_metrics"]["INR"]
    # Only b1/l1 (100.00 each side) were valid; b2/b3 must not appear in gross.
    assert inr["gross_record_value"] == "200.00"


def test_three_way_demo_covers_every_batch_outcome():
    report = run_three_way(demo=True)
    reasons = {
        link.exception_reason for link in report.batch_links if link.exception_reason
    }
    assert reasons == {"PAYOUT_MISSING", "PAYOUT_AMOUNT_MISMATCH", "PAYOUT_AMBIGUOUS"}
    match_paths = {
        link.evidence.get("match_path")
        for link in report.batch_links
        if link.status == "MATCHED"
    }
    assert match_paths == {"reference", "amount_date"}
    # leg A (razorpay<->ledger) ran too, independently of leg B's batch outcomes.
    assert report.razorpay_ledger.summary["matched_pairs"] >= 1
