import argparse
import json
from pathlib import Path

from finance_controller.dashboard import build_dashboard
from finance_controller.data_generation import write_demo_data
from finance_controller.ingestion import (
    hash_raw_rows,
    load_csv,
    normalize_row,
    validate_rows,
)
from finance_controller.matcher import ReconciliationEngine
from finance_controller.metrics import (
    print_explanation,
    print_report,
    print_settlement_report,
    write_report,
)
from finance_controller.narration import DEFAULT_MODEL, explain_narrative, summarize_exceptions
from finance_controller.reporting import finalize_report
from finance_controller.settlement_matcher import reconcile_three_way
from finance_controller.three_way_demo import write_three_way_demo_data


def run(
    bank_path=None,
    ledger_path=None,
    demo=False,
    output=None,
    exceptions=None,
    explain_id=None,
    narrate=False,
    natural=False,
    dashboard=None,
    ollama_model=DEFAULT_MODEL,
):
    if demo:
        rows, _ = write_demo_data()
    else:
        if not bank_path or not ledger_path:
            raise ValueError("--bank and --ledger are required without --demo")
        rows = load_csv(bank_path) + load_csv(ledger_path)
    raw_input_hash = hash_raw_rows(rows)
    valid, rejects = validate_rows(rows)
    normalized, format_errors = [], []
    for row in valid:
        try:
            normalized.append(normalize_row(row))
        except (TypeError, ValueError, OverflowError) as exc:
            format_errors.append((row, str(exc)))
    report = ReconciliationEngine().run(
        normalized, rejects=len(rejects), seed=42 if demo else None
    )
    report = finalize_report(report, raw_input_hash, format_errors)

    narration_result = None
    if explain_id:
        print_explanation(report, explain_id)
        if natural:
            narration_result = explain_narrative(report, explain_id, model=ollama_model)
            print(f"\nNarration (source: {narration_result.source}):")
            print(narration_result.text)
    else:
        print_report(report)

    if narrate:
        narration_result = summarize_exceptions(report, model=ollama_model)
        print(f"\nNarration (source: {narration_result.source}):")
        print(narration_result.text)

    write_report(report, output, exceptions)
    if dashboard:
        Path(dashboard).write_text(
            build_dashboard(report, narration_result), encoding="utf-8"
        )
    return report


def run_three_way(
    bank_path=None, ledger_path=None, razorpay_path=None, demo=False, output=None
):
    """Bank <-> ledger stays the existing two-way pipeline (call run() for
    that separately) -- this covers the two NEW legs: razorpay <-> ledger
    (1:1) and razorpay payout batch <-> bank (many:1)."""
    if demo:
        bank_rows, ledger_rows, razorpay_rows = write_three_way_demo_data()
    else:
        if not (bank_path and ledger_path and razorpay_path):
            raise ValueError(
                "--bank, --ledger, and --razorpay are required without --three-way-demo"
            )
        bank_rows = load_csv(bank_path)
        ledger_rows = load_csv(ledger_path)
        razorpay_rows = load_csv(razorpay_path)
    report = reconcile_three_way(bank_rows, ledger_rows, razorpay_rows)
    print_settlement_report(report)
    if output:
        Path(output).write_text(
            json.dumps(report.to_dict(), indent=2), encoding="utf-8"
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Deterministic bank-ledger reconciliation"
    )
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--bank")
    parser.add_argument("--ledger")
    parser.add_argument("--output")
    parser.add_argument("--exceptions")
    parser.add_argument("--explain", dest="explain_id", help="explain one record ID")
    parser.add_argument(
        "--natural",
        action="store_true",
        help="add natural-language narration to --explain (requires --explain)",
    )
    parser.add_argument(
        "--narrate",
        action="store_true",
        help="print a natural-language exception summary",
    )
    parser.add_argument(
        "--dashboard", help="write a self-contained HTML dashboard to this path"
    )
    parser.add_argument("--ollama-model", dest="ollama_model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--razorpay",
        help="razorpay settlement CSV -- enables three-way mode (with --bank/--ledger)",
    )
    parser.add_argument(
        "--three-way-demo",
        action="store_true",
        help="run three-way reconciliation on the built-in small demo dataset",
    )
    args = parser.parse_args()
    if args.natural and not args.explain_id:
        parser.error("--natural requires --explain")
    if args.three_way_demo or args.razorpay:
        run_three_way(
            args.bank, args.ledger, args.razorpay, args.three_way_demo, args.output
        )
    else:
        run(
            args.bank,
            args.ledger,
            args.demo,
            args.output,
            args.exceptions,
            args.explain_id,
            args.narrate,
            args.natural,
            args.dashboard,
            args.ollama_model,
        )
