"""Merges ingestion-level outcomes (structural rejects, normalization failures)
into a matcher RunReport. Kept separate from ReconciliationEngine.run() so the
matcher stays testable purely in terms of matching decisions -- it never sees
malformed rows, since they can't become Record instances in the first place.
"""

import hashlib

from .matcher import SCHEMA_VERSION
from .models import Decision, RunReport

_FORMAT_ERROR_ACTION = (
    "HIGH",
    "Correct the source field and re-run validation",
    True,
    "Do not send malformed data to matching",
)


def finalize_report(
    report: RunReport, raw_input_hash: str, format_errors: list[tuple[dict, str]]
) -> RunReport:
    severity, action, approval, stop = _FORMAT_ERROR_ACTION
    meta = report.run_metadata
    # The engine's own run_id (set inside ReconciliationEngine.run()) only
    # covers normalized_input_hash/config_hash/engine_hash -- the matcher
    # never sees raw pre-validation rows, so it can't fold raw_input_hash in.
    # This is the one place raw_input_hash is known, so this is the one place
    # the final run_id -- attached to every audit row, not just run_metadata --
    # can be derived from all four hashes together.
    final_run_id = (
        "run-"
        + hashlib.sha256(
            "".join(
                [
                    raw_input_hash,
                    meta["normalized_input_hash"],
                    meta["config_hash"],
                    meta["engine_hash"],
                ]
            ).encode()
        ).hexdigest()[:16]
    )
    meta["run_id"] = final_run_id
    for entry in report.audit_trail:
        entry["run_id"] = final_run_id
    exclusions = []
    for row, error in format_errors:
        record_id = row.get("record_id", "unknown")
        decision = Decision(
            record_id,
            "UNMATCHED",
            exception_reason="DATA_FORMAT_ERROR",
            evidence={"error": error, "raw_amount": row.get("amount")},
            severity=severity,
            recommended_action=action,
            approval_required=approval,
            stop_condition=stop,
        )
        report.decisions.append(decision)
        report.audit_trail.append(
            {
                "record_id": record_id,
                "status": "UNMATCHED",
                "rule": None,
                "exception_reason": "DATA_FORMAT_ERROR",
                "matched_with": None,
                "confidence": None,
                "evidence": decision.evidence,
                "schema_version": SCHEMA_VERSION,
                "rule_version": meta["rule_version"],
                "raw_input_hash": raw_input_hash,
                "normalized_input_hash": meta["normalized_input_hash"],
                "config_hash": meta["config_hash"],
                "engine_hash": meta["engine_hash"],
                "run_id": final_run_id,
            }
        )
        report.exception_breakdown["DATA_FORMAT_ERROR"] += 1
        exclusions.append(
            {"record_id": record_id, "raw_amount": row.get("amount"), "error": error}
        )

    for entry in report.audit_trail:
        entry.setdefault("raw_input_hash", raw_input_hash)
    meta["raw_input_hash"] = raw_input_hash

    count = len(format_errors)
    s = report.summary
    s["eligible_records"] += count
    s["unmatched_records"] += count
    s["total_records"] = s["eligible_records"] + s["data_quality_rejects"]
    s["record_match_rate"] = (
        round(s["matched_records"] / s["eligible_records"], 4)
        if s["eligible_records"]
        else 0.0
    )
    s["monetary_exclusions"] = exclusions
    return report
