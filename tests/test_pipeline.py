import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from finance_controller.data_generation import generate_batch
from finance_controller.ingestion import normalize_row
from finance_controller.matcher import ReconciliationEngine


def normalized_batch():
    rows, truth = generate_batch()
    return [normalize_row(row) for row in rows], truth


def test_demo_has_more_than_fifty_records_and_all_are_accounted_for():
    records, _ = normalized_batch()
    report = ReconciliationEngine().run(records)
    assert len(records) > 50
    assert report.summary["matched_records"] + report.summary[
        "unmatched_records"
    ] == len(records)
    assert (
        sum(report.exception_breakdown.values()) == report.summary["unmatched_records"]
    )


def test_expected_passes_and_exceptions_are_present():
    records, _ = normalized_batch()
    report = ReconciliationEngine().run(records)
    assert report.summary["matches_by_rule"]["EXACT_REFERENCE_MATCH"] == 22
    assert report.summary["matches_by_rule"]["AMOUNT_DATE_WINDOW_MATCH"] == 5
    assert report.summary["matches_by_rule"]["FUZZY_DESCRIPTION_MATCH"] == 4
    for reason in (
        "AMOUNT_MISMATCH",
        "CURRENCY_MISMATCH",
        "STALE_TIMESTAMP",
        "DESCRIPTION_TOO_FUZZY",
        "DUPLICATE_REFERENCE",
        "AMBIGUOUS_MATCH",
        "MISSING_COUNTERPART",
    ):
        assert report.exception_breakdown[reason] >= 1


def test_exceptions_have_bounded_actions_and_money_metrics():
    records, _ = normalized_batch()
    report = ReconciliationEngine().run(records)
    metrics = report.summary["monetary_metrics"]
    inr = metrics["INR"]
    assert Decimal(inr["gross_record_value"]) > Decimal(inr["matched_record_value"]) > 0
    assert Decimal(inr["unresolved_record_value"]) > 0
    for currency, m in metrics.items():
        gross = Decimal(m["gross_record_value"])
        matched = Decimal(m["matched_record_value"])
        unresolved = Decimal(m["unresolved_record_value"])
        assert matched + unresolved == gross, (
            f"{currency}: {matched} + {unresolved} != {gross}"
        )
        assert 0 <= m["record_value_coverage_rate"] <= 1
        assert 0 <= m["economic_cash_coverage_rate"] <= 1
    exceptions = [d for d in report.decisions if d.status == "UNMATCHED"]
    assert all(
        d.severity and d.recommended_action and d.stop_condition for d in exceptions
    )
    assert any(d.approval_required for d in exceptions)


def test_run_is_deterministic_except_for_timing():
    records, _ = normalized_batch()
    left = ReconciliationEngine().run(records).to_dict()
    right = ReconciliationEngine().run(records).to_dict()
    left["summary"].pop("processing_time_ms")
    right["summary"].pop("processing_time_ms")
    assert left == right


def test_pair_removal_prevents_double_matching():
    rows = [
        {
            "record_id": "b1",
            "source_system": "bank",
            "reference_id": "x",
            "amount": "10",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "PAYMENT",
        },
        {
            "record_id": "l1",
            "source_system": "ledger",
            "reference_id": "y",
            "amount": "10",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "PAYMENT",
        },
    ]
    report = ReconciliationEngine().run([normalize_row(r) for r in rows])
    assert report.summary["matched_pairs"] == 1
    assert len([d for d in report.decisions if d.status == "MATCHED"]) == 2


def test_out_of_pair_records_fail_fast_not_silently_excluded():
    rows = [
        {
            "record_id": "b1",
            "source_system": "bank",
            "reference_id": "x",
            "amount": "10",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "PAYMENT",
        },
        {
            "record_id": "l1",
            "source_system": "ledger",
            "reference_id": "y",
            "amount": "10",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "PAYMENT",
        },
        {
            "record_id": "r1",
            "source_system": "razorpay",
            "reference_id": "z",
            "amount": "10",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "PAYOUT",
        },
    ]
    records = [normalize_row(r) for r in rows]
    with pytest.raises(ValueError):
        ReconciliationEngine().run(records, source_pair=("bank", "ledger"))


def test_exact_amount_tie_in_final_loop_becomes_ambiguous_not_arbitrary():
    # Two ledger records equidistant (by amount) from a lone bank record, both
    # outside amount tolerance so neither passes 2/3 ever fire -- the closest
    # candidate is a genuine tie. Locked behavior: AMBIGUOUS_MATCH, never an
    # arbitrary pick of one side.
    rows = [
        {
            "record_id": "b1",
            "source_system": "bank",
            "reference_id": "unique-b",
            "amount": "1000.00",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "TIE CASE",
        },
        {
            "record_id": "l1",
            "source_system": "ledger",
            "reference_id": "unique-l1",
            "amount": "1500.00",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "TIE CASE A",
        },
        {
            "record_id": "l2",
            "source_system": "ledger",
            "reference_id": "unique-l2",
            "amount": "500.00",
            "currency": "INR",
            "posted_at": "2026-01-01T00:00:00Z",
            "description": "TIE CASE B",
        },
    ]
    records = [normalize_row(r) for r in rows]
    report = ReconciliationEngine().run(records)
    decisions = {d.record_id: d for d in report.decisions}
    assert decisions["b1"].exception_reason == "AMBIGUOUS_MATCH"
    assert set(decisions["b1"].evidence["candidate_ids"]) == {"l1", "l2"}


def test_decisions_identical_across_process_hash_seeds():
    # Regression test for the set-iteration-order tie-break bug: run the demo
    # batch in two subprocesses with different PYTHONHASHSEED values and
    # assert identical non-timing decisions and evidence.
    script = (
        "import json, os\n"
        "from finance_controller.data_generation import generate_batch\n"
        "from finance_controller.ingestion import normalize_row\n"
        "from finance_controller.matcher import ReconciliationEngine\n"
        "rows, _ = generate_batch()\n"
        "records = [normalize_row(r) for r in rows]\n"
        "report = ReconciliationEngine().run(records).to_dict()\n"
        "report['summary'].pop('processing_time_ms')\n"
        "print(json.dumps(report, sort_keys=True))\n"
    )

    repo_root = Path(__file__).resolve().parent.parent
    outputs = []
    for seed in ("0", "1"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.append(result.stdout.strip())
    assert outputs[0] == outputs[1]
