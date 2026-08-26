import csv
import json
from pathlib import Path

from .models import RunReport
from .settlement_matcher import SettlementReport


def write_report(
    report: RunReport, output: str | None = None, exceptions: str | None = None
):
    if output:
        Path(output).write_text(
            json.dumps(report.to_dict(), indent=2), encoding="utf-8"
        )
    if exceptions:
        rows = [d.to_dict() for d in report.decisions if d.status == "UNMATCHED"]
        with Path(exceptions).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "record_id",
                    "amount",
                    "currency",
                    "exception_reason",
                    "severity",
                    "recommended_action",
                    "approval_required",
                    "stop_condition",
                    "evidence",
                ],
            )
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {key: row.get(key) for key in writer.fieldnames}
                    | {"evidence": json.dumps(row["evidence"])}
                )


def print_report(report: RunReport):
    s = report.summary
    print("AI Finance Controller — reconciliation report")
    print(
        f"Records: {s['eligible_records']} eligible ({s['data_quality_rejects']} rejected)"
    )
    print(f"Matched: {s['matched_pairs']} pairs / {s['matched_records']} records")
    print(
        f"Record match rate: {s['record_match_rate']:.1%} ({s['matched_records']}/{s['eligible_records']})"
    )
    print(f"Pair match rate: {s['pair_match_rate']:.1%}")
    print("\nMonetary metrics by currency (never aggregated across currencies):")
    for currency, m in s["monetary_metrics"].items():
        print(
            f"  {currency}: gross {m['gross_record_value']} / matched {m['matched_record_value']} / "
            f"unresolved {m['unresolved_record_value']} — record-value coverage {m['record_value_coverage_rate']:.1%}, "
            f"economic cash coverage {m['economic_cash_coverage_rate']:.1%}"
        )
    if s.get("monetary_exclusions"):
        print(
            f"Monetary exclusions (format errors, excluded from all totals above): {len(s['monetary_exclusions'])}"
        )
    print(
        f"Processing: {s['processing_time_ms']:.3f} ms (diagnostic only, not a throughput claim)"
    )
    print("\nMatches by rule:")
    for rule, count in s["matches_by_rule"].items():
        print(f"  {rule}: {count}")
    print("\nExceptions:")
    for reason, count in report.exception_breakdown.items():
        print(f"  {reason}: {count}")
    print("\nUnresolved records:")
    for d in report.decisions:
        if d.status == "UNMATCHED":
            print(
                f"  {d.record_id}: {d.exception_reason} [{d.severity}] — {d.recommended_action}"
            )


def print_explanation(report: RunReport, record_id: str):
    decision = next((d for d in report.decisions if d.record_id == record_id), None)
    if decision is None:
        raise ValueError(f"record not found: {record_id}")
    print(f"Record: {decision.record_id}")
    print(f"Status: {decision.status}")
    print(f"Rule: {decision.rule or 'none'}")
    print(f"Matched with: {decision.matched_with or 'none'}")
    if decision.exception_reason:
        print(f"Reason: {decision.exception_reason}")
        print(f"Amount at risk: {decision.currency or ''} {decision.amount or 0:,.2f}")
        print(f"Severity: {decision.severity}")
        print(f"Recommended action: {decision.recommended_action}")
        print(
            f"Human approval required: {'yes' if decision.approval_required else 'no'}"
        )
        print(f"Stop condition: {decision.stop_condition}")
    print(f"Evidence: {json.dumps(decision.evidence, sort_keys=True)}")


def print_settlement_report(report: SettlementReport):
    print("\n=== Razorpay <-> Ledger (1:1) ===")
    print_report(report.razorpay_ledger)

    print("\n=== Razorpay payout batches <-> Bank (many:1) ===")
    bs = report.batch_summary
    print(f"Batches: {bs['matched_batches']} matched / {bs['total_batches']} total")
    for reason, count in bs["exception_breakdown"].items():
        print(f"  {reason}: {count}")
    print("\nBatch links:")
    for link in report.batch_links:
        if link.status == "MATCHED":
            print(
                f"  {'+'.join(link.left_ids)} -> {link.right_ids[0]}: {link.rule} "
                f"(match_path={link.evidence.get('match_path')})"
            )
        else:
            print(
                f"  {'+'.join(link.left_ids)}: {link.exception_reason} "
                f"[{link.evidence.get('severity')}] — {link.evidence.get('recommended_action')}"
            )
