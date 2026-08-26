"""Razorpay three-way reconciliation: bank <-> ledger (existing two-way
pipeline, untouched), razorpay settlement <-> ledger entry (1:1, reusing the
core matcher via source_pair), and razorpay settlement batch <-> bank payout
(many:1, bespoke -- a single bank credit is the aggregate of many individual
settlements within a payout window, which the pairwise Record contract can't
express).

Kept in its own module so the stable two-way matcher's tests and behavior are
never touched by this. New codes (SETTLEMENT_BATCH_MATCH as a success rule;
PAYOUT_MISSING, PAYOUT_AMOUNT_MISMATCH, PAYOUT_AMBIGUOUS as exceptions) live
in the settlement report section only -- the core 8-code taxonomy and its
REASONS tuple are untouched.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from dateutil.parser import isoparse

from .ingestion import SUPPORTED_CURRENCIES, normalize_row
from .matcher import ReconciliationEngine
from .models import Record, RunReport

BATCH_ACTIONS = {
    "PAYOUT_MISSING": (
        "LOW",
        "Check payout timing and confirm the bank credit exists for this batch",
        False,
        "Do not create a bank entry automatically",
    ),
    "PAYOUT_AMOUNT_MISMATCH": (
        "HIGH",
        "Review settlement fees/adjustments between the batch total and the bank credit",
        True,
        "Do not auto-adjust either side",
    ),
    "PAYOUT_AMBIGUOUS": (
        "HIGH",
        "Review candidate bank credits and add a discriminating reference",
        True,
        "Do not select a candidate automatically",
    ),
}


@dataclass(frozen=True)
class SettlementRecord:
    record_id: str
    payout_id: str
    reference_id: str
    amount: Decimal
    currency: str
    posted_at: str
    description: str


@dataclass
class ReconciliationLink:
    relationship_type: str  # "ONE_TO_ONE" | "MANY_TO_ONE"
    left_ids: list[str]
    right_ids: list[str]
    status: str  # "MATCHED" | "UNMATCHED"
    rule: str | None = None
    exception_reason: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "relationship_type": self.relationship_type,
            "left_ids": self.left_ids,
            "right_ids": self.right_ids,
            "status": self.status,
            "rule": self.rule,
            "exception_reason": self.exception_reason,
            "evidence": self.evidence,
        }


@dataclass
class SettlementReport:
    razorpay_ledger: RunReport
    batch_links: list[ReconciliationLink]
    batch_summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "razorpay_ledger": self.razorpay_ledger.to_dict(),
            "batch_links": [link.to_dict() for link in self.batch_links],
            "batch_summary": self.batch_summary,
        }


def normalize_settlement_row(row: dict) -> SettlementRecord:
    currency = str(row["currency"]).strip().upper()
    if currency not in SUPPORTED_CURRENCIES:
        raise ValueError("unsupported currency")
    amount = Decimal(str(row["amount"]).strip()).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    posted = isoparse(str(row["posted_at"]).strip())
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    posted = posted.astimezone(timezone.utc)
    return SettlementRecord(
        record_id=str(row["record_id"]).strip(),
        payout_id=str(row["payout_id"]).strip().upper(),
        reference_id=str(row["reference_id"]).strip().upper(),
        amount=amount,
        currency=currency,
        posted_at=posted.isoformat(),
        description=" ".join(str(row["description"]).strip().upper().split()),
    )


def _batch_tolerance(
    amount: Decimal,
    absolute: Decimal = Decimal("1.00"),
    percentage: Decimal = Decimal("0.005"),
) -> Decimal:
    return max(absolute, abs(amount) * percentage)


def _within_batch_date_window(
    batch_date: datetime, bank_date: datetime, window_days: int = 3
) -> bool:
    return abs((batch_date - bank_date).total_seconds()) <= window_days * 86400


def _exception_link(
    payout_id: str, member_ids: list[str], reason: str, evidence: dict
) -> ReconciliationLink:
    severity, action, approval, stop = BATCH_ACTIONS[reason]
    evidence = {
        **evidence,
        "severity": severity,
        "recommended_action": action,
        "approval_required": approval,
        "stop_condition": stop,
    }
    return ReconciliationLink(
        "MANY_TO_ONE",
        sorted(member_ids),
        [],
        "UNMATCHED",
        exception_reason=reason,
        evidence=evidence,
    )


def _match_batches_to_bank(
    settlements: list[SettlementRecord], bank_records: list[Record]
) -> list[ReconciliationLink]:
    groups: dict[tuple[str, str], list[SettlementRecord]] = {}
    for s in settlements:
        groups.setdefault((s.payout_id, s.currency), []).append(s)

    consumed_bank_ids: set[str] = set()
    links: list[ReconciliationLink] = []
    for (payout_id, currency), members in sorted(groups.items()):
        member_ids = [m.record_id for m in members]
        batch_total = sum((m.amount for m in members), Decimal("0.00"))
        batch_date = max(datetime.fromisoformat(m.posted_at) for m in members)
        currency_bank = [
            b
            for b in bank_records
            if b.currency == currency and b.record_id not in consumed_bank_ids
        ]

        exact_ref_candidates = [b for b in currency_bank if b.reference_id == payout_id]
        if len(exact_ref_candidates) > 1:
            links.append(
                _exception_link(
                    payout_id,
                    member_ids,
                    "PAYOUT_AMBIGUOUS",
                    {
                        "pass": "reference",
                        "candidate_count": len(exact_ref_candidates),
                        "payout_id": payout_id,
                        "batch_total": str(batch_total),
                    },
                )
            )
            continue
        if len(exact_ref_candidates) == 1:
            candidate = exact_ref_candidates[0]
            variance = abs(batch_total - Decimal(str(candidate.amount)))
            if variance <= _batch_tolerance(batch_total):
                consumed_bank_ids.add(candidate.record_id)
                links.append(
                    ReconciliationLink(
                        "MANY_TO_ONE",
                        sorted(member_ids),
                        [candidate.record_id],
                        "MATCHED",
                        rule="SETTLEMENT_BATCH_MATCH",
                        evidence={
                            "match_path": "reference",
                            "payout_id": payout_id,
                            "batch_total": str(batch_total),
                            "bank_amount": str(candidate.amount),
                        },
                    )
                )
            else:
                links.append(
                    _exception_link(
                        payout_id,
                        member_ids,
                        "PAYOUT_AMOUNT_MISMATCH",
                        {
                            "pass": "reference",
                            "payout_id": payout_id,
                            "batch_total": str(batch_total),
                            "bank_amount": str(candidate.amount),
                            "variance": str(variance),
                        },
                    )
                )
            continue

        # No exact-reference candidate: fall back to amount/date tolerance.
        tolerance_candidates = [
            b
            for b in currency_bank
            if abs(batch_total - Decimal(str(b.amount)))
            <= _batch_tolerance(batch_total)
            and _within_batch_date_window(
                batch_date, datetime.fromisoformat(b.posted_at)
            )
        ]
        if len(tolerance_candidates) > 1:
            links.append(
                _exception_link(
                    payout_id,
                    member_ids,
                    "PAYOUT_AMBIGUOUS",
                    {
                        "pass": "amount_date",
                        "candidate_count": len(tolerance_candidates),
                        "payout_id": payout_id,
                        "batch_total": str(batch_total),
                    },
                )
            )
        elif len(tolerance_candidates) == 1:
            candidate = tolerance_candidates[0]
            consumed_bank_ids.add(candidate.record_id)
            links.append(
                ReconciliationLink(
                    "MANY_TO_ONE",
                    sorted(member_ids),
                    [candidate.record_id],
                    "MATCHED",
                    rule="SETTLEMENT_BATCH_MATCH",
                    evidence={
                        "match_path": "amount_date",
                        "payout_id": payout_id,
                        "batch_total": str(batch_total),
                        "bank_amount": str(candidate.amount),
                    },
                )
            )
        else:
            links.append(
                _exception_link(
                    payout_id,
                    member_ids,
                    "PAYOUT_MISSING",
                    {"payout_id": payout_id, "batch_total": str(batch_total)},
                )
            )
    return links


def reconcile_three_way(
    bank_rows: list[dict], ledger_rows: list[dict], razorpay_rows: list[dict]
) -> SettlementReport:
    ledger_records = [normalize_row(r) for r in ledger_rows]
    bank_records = [normalize_row(r) for r in bank_rows]
    # Leg A (1:1): reuses the core matcher's 3-pass contract unmodified. Only
    # razorpay + ledger are passed -- source_pair fails fast if anything else
    # sneaks in, which is exactly the bank-contamination bug this guards against.
    razorpay_as_records = [normalize_row(r) for r in razorpay_rows]
    razorpay_ledger_report = ReconciliationEngine().run(
        razorpay_as_records + ledger_records, source_pair=("razorpay", "ledger")
    )

    # Leg B (many:1): richer SettlementRecord (Decimal amount, payout_id) against the full bank pool.
    settlements = [normalize_settlement_row(r) for r in razorpay_rows]
    batch_links = _match_batches_to_bank(settlements, bank_records)

    matched = sum(link.status == "MATCHED" for link in batch_links)
    exception_breakdown = {
        "PAYOUT_MISSING": 0,
        "PAYOUT_AMOUNT_MISMATCH": 0,
        "PAYOUT_AMBIGUOUS": 0,
    }
    for link in batch_links:
        if link.exception_reason:
            exception_breakdown[link.exception_reason] += 1
    batch_summary = {
        "total_batches": len(batch_links),
        "matched_batches": matched,
        "unmatched_batches": len(batch_links) - matched,
        "exception_breakdown": exception_breakdown,
    }
    return SettlementReport(razorpay_ledger_report, batch_links, batch_summary)
