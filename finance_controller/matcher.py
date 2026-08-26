import hashlib
import json
from bisect import bisect_left, bisect_right
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from time import perf_counter

from rapidfuzz.fuzz import token_set_ratio

from .models import Decision, REASONS, Record, RunReport

SCHEMA_VERSION = 2
# Every file that carries reconciliation rules, not just the pairwise matcher.
# Read as raw file bytes (never a Python import of settlement_matcher) so this
# stays a one-directional dependency: settlement_matcher imports matcher, not
# the other way around.
_ENGINE_FILES = ("matcher.py", "settlement_matcher.py")


def engine_hash() -> str:
    """SHA-256 of a sorted manifest of every rule-carrying module's bytes, so
    the audit trail can attest to *which rules ran*, not just which config
    values and inputs were used. A file in _ENGINE_FILES that doesn't exist
    yet is skipped, not an error -- lets this be defined once even though
    settlement_matcher.py may not always be present."""
    parts = []
    for name in sorted(_ENGINE_FILES):
        path = Path(__file__).resolve().parent / name
        if path.exists():
            parts.append(name.encode() + b":" + path.read_bytes())
    return hashlib.sha256(b"\n".join(parts)).hexdigest()


def _date(record: Record) -> datetime:
    return datetime.fromisoformat(record.posted_at)


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class _AmountIndex:
    """Sorted-by-amount view over a fixed record set, queried by bisect. Removal
    from the matching pool is lazy: callers check `active` membership on results,
    so the index itself never needs to be rebuilt mid-run."""

    def __init__(self, records: list[Record]):
        ordered = sorted(records, key=lambda r: (r.amount, r.posted_at, r.record_id))
        self.ids = [r.record_id for r in ordered]
        self.amounts = [r.amount for r in ordered]

    def range(self, lo: float, hi: float) -> list[str]:
        return self.ids[bisect_left(self.amounts, lo) : bisect_right(self.amounts, hi)]

    def nearest_tied(
        self, target_amount: float, active: set[str], exclude_id: str | None = None
    ) -> list[str]:
        """All active record_ids at the minimal abs(amount - target_amount), via a
        merge walk outward from the insertion point -- O(log n + k)."""
        n = len(self.ids)
        pos = bisect_left(self.amounts, target_amount)
        left, right = pos - 1, pos
        best_diff, tied = None, []
        while left >= 0 or right < n:
            left_diff = abs(self.amounts[left] - target_amount) if left >= 0 else None
            right_diff = abs(self.amounts[right] - target_amount) if right < n else None
            if left_diff is not None and (
                right_diff is None or left_diff <= right_diff
            ):
                candidate_id, candidate_diff, direction = (
                    self.ids[left],
                    left_diff,
                    "left",
                )
            else:
                candidate_id, candidate_diff, direction = (
                    self.ids[right],
                    right_diff,
                    "right",
                )
            if best_diff is not None and candidate_diff > best_diff:
                break
            if candidate_id != exclude_id and candidate_id in active:
                if best_diff is None:
                    best_diff, tied = candidate_diff, [candidate_id]
                elif candidate_diff == best_diff:
                    tied.append(candidate_id)
                else:
                    break
            if direction == "left":
                left -= 1
            else:
                right += 1
        return tied


class ReconciliationEngine:
    def __init__(
        self,
        amount_sanity=0.10,
        amount_absolute=1.0,
        amount_percentage=0.005,
        date_window_days=3,
        fuzzy_threshold=0.80,
    ):
        self.amount_sanity = amount_sanity
        self.amount_absolute = amount_absolute
        self.amount_percentage = amount_percentage
        self.date_window_days = date_window_days
        self.fuzzy_threshold = fuzzy_threshold

    def within_amount(self, a: Record, b: Record) -> bool:
        return abs(a.amount - b.amount) <= max(
            self.amount_absolute,
            max(abs(a.amount), abs(b.amount)) * self.amount_percentage,
        )

    def _bisect_radius(self, amount: float) -> float:
        # Coarse overestimate for the index range query; within_amount() re-verifies
        # exactly afterward, so this only needs to never *exclude* a true candidate.
        return (
            max(self.amount_absolute, amount * self.amount_percentage) * 2
            + self.amount_absolute
        )

    def run(
        self,
        records: list[Record],
        rejects: int = 0,
        seed: int | None = 42,
        source_pair: tuple[str, str] = ("bank", "ledger"),
    ) -> RunReport:
        started = perf_counter()
        offenders = [r.record_id for r in records if r.source_system not in source_pair]
        if offenders:
            raise ValueError(f"records outside source_pair {source_pair}: {offenders}")

        by_id = {r.record_id: r for r in records}
        active = set(by_id)
        decisions: dict[str, Decision] = {}
        pass_counts = {
            "EXACT_REFERENCE_MATCH": 0,
            "AMOUNT_DATE_WINDOW_MATCH": 0,
            "FUZZY_DESCRIPTION_MATCH": 0,
        }

        actions = {
            "MISSING_COUNTERPART": (
                "LOW",
                "Check settlement timing and confirm the counterpart exists in the other source",
                False,
                "Do not create a ledger entry automatically",
            ),
            "AMOUNT_MISMATCH": (
                "HIGH",
                "Review source entries and confirm whether a partial settlement or data-entry error occurred",
                True,
                "Do not auto-adjust either source",
            ),
            "DUPLICATE_REFERENCE": (
                "HIGH",
                "Deduplicate the source records before reconciliation",
                True,
                "Block automatic reconciliation for this reference",
            ),
            "AMBIGUOUS_MATCH": (
                "HIGH",
                "Review candidate records and add a discriminating field",
                True,
                "Do not select a candidate automatically",
            ),
            "CURRENCY_MISMATCH": (
                "HIGH",
                "Verify FX treatment and source currency configuration",
                True,
                "Do not compare or adjust amounts across currencies",
            ),
            "STALE_TIMESTAMP": (
                "MEDIUM",
                "Check posting-date lag between the bank and ledger systems",
                False,
                "Do not close the exception until timing is confirmed",
            ),
            "DESCRIPTION_TOO_FUZZY": (
                "MEDIUM",
                "Request manual confirmation of the transaction description",
                True,
                "Do not match on description alone",
            ),
            "DATA_FORMAT_ERROR": (
                "HIGH",
                "Correct the source field and re-run validation",
                True,
                "Do not send malformed data to matching",
            ),
        }

        def exception_decision(record, reason, evidence):
            severity, action, approval, stop = actions[reason]
            return Decision(
                record.record_id,
                "UNMATCHED",
                exception_reason=reason,
                evidence=evidence,
                amount=record.amount,
                currency=record.currency,
                severity=severity,
                recommended_action=action,
                approval_required=approval,
                stop_condition=stop,
            )

        def set_pair(a, b, rule, confidence, evidence):
            decisions[a.record_id] = Decision(
                a.record_id,
                "MATCHED",
                rule,
                confidence,
                b.record_id,
                evidence=evidence,
                amount=a.amount,
                currency=a.currency,
            )
            decisions[b.record_id] = Decision(
                b.record_id,
                "MATCHED",
                rule,
                confidence,
                a.record_id,
                evidence=evidence,
                amount=b.amount,
                currency=b.currency,
            )
            active.discard(a.record_id)
            active.discard(b.record_id)
            pass_counts[rule] += 1

        def unresolved_cluster(ids, reason, evidence):
            for item in ids:
                if item in active:
                    decisions[item] = exception_decision(by_id[item], reason, evidence)
                    active.discard(item)

        # --- indices, built once -------------------------------------------------
        by_source_ref: dict[tuple[str, str], list[str]] = {}
        for record in records:
            by_source_ref.setdefault(
                (record.source_system, record.reference_id), []
            ).append(record.record_id)

        by_source_currency_amount: dict[tuple[str, str], _AmountIndex] = {}
        by_source_amount: dict[str, _AmountIndex] = {}
        for source in source_pair:
            source_records = [r for r in records if r.source_system == source]
            by_source_amount[source] = _AmountIndex(source_records)
            for currency in {r.currency for r in source_records}:
                by_source_currency_amount[(source, currency)] = _AmountIndex(
                    [r for r in source_records if r.currency == currency]
                )

        def opposite_source(source: str) -> str:
            return source_pair[1] if source == source_pair[0] else source_pair[0]

        # Detect source-side duplicate references before attempting any exact match.
        for (source, reference), group_ids in by_source_ref.items():
            if len(group_ids) > 1:
                candidate_ids = by_source_ref.get(
                    (opposite_source(source), reference), []
                )
                unresolved_cluster(
                    group_ids + candidate_ids,
                    "DUPLICATE_REFERENCE",
                    {
                        "candidate_count": len(candidate_ids),
                        "duplicate_count": len(group_ids),
                        "reference_id": reference,
                    },
                )

        # Pass 1: exact reference match, using the reference index directly.
        for record in list(by_id.values()):
            if record.record_id not in active:
                continue
            candidate_ids = [
                c
                for c in by_source_ref.get(
                    (opposite_source(record.source_system), record.reference_id), []
                )
                if c in active
            ]
            if len(candidate_ids) > 1:
                unresolved_cluster(
                    [record.record_id] + candidate_ids,
                    "DUPLICATE_REFERENCE",
                    {
                        "candidate_count": len(candidate_ids),
                        "reference_id": record.reference_id,
                    },
                )
            elif len(candidate_ids) == 1:
                candidate = by_id[candidate_ids[0]]
                variance = abs(record.amount - candidate.amount) / max(
                    abs(record.amount), abs(candidate.amount), 0.01
                )
                if variance > self.amount_sanity:
                    unresolved_cluster(
                        [record.record_id, candidate.record_id],
                        "AMOUNT_MISMATCH",
                        {
                            "amounts": [record.amount, candidate.amount],
                            "variance": round(variance, 4),
                        },
                    )
                else:
                    set_pair(
                        record,
                        candidate,
                        "EXACT_REFERENCE_MATCH",
                        1.0,
                        {
                            "reference_id": record.reference_id,
                            "amount_variance": round(variance, 4),
                        },
                    )

        def within_date(a, b, window_days):
            return abs((_date(a) - _date(b)).total_seconds()) <= window_days * 86400

        # Passes 2 and 3: currency-scoped amount-index range query, then exact
        # amount/date(/description) verification on the (small) candidate set.
        for pass_number in (2, 3):
            window_days = self.date_window_days if pass_number == 2 else 5
            for record in list(by_id.values()):
                if record.record_id not in active:
                    continue
                index = by_source_currency_amount.get(
                    (opposite_source(record.source_system), record.currency)
                )
                if index is None:
                    continue
                radius = self._bisect_radius(record.amount)
                nearby = index.range(record.amount - radius, record.amount + radius)
                candidates = [
                    by_id[c]
                    for c in nearby
                    if c in active
                    and self.within_amount(record, by_id[c])
                    and within_date(record, by_id[c], window_days)
                ]
                if pass_number == 3:
                    candidates = [
                        c
                        for c in candidates
                        if token_set_ratio(record.description, c.description) / 100
                        >= self.fuzzy_threshold
                    ]
                if len(candidates) > 1:
                    unresolved_cluster(
                        [record.record_id] + [c.record_id for c in candidates],
                        "AMBIGUOUS_MATCH",
                        {"pass": pass_number, "candidate_count": len(candidates)},
                    )
                elif len(candidates) == 1:
                    candidate = candidates[0]
                    rule = (
                        "AMOUNT_DATE_WINDOW_MATCH"
                        if pass_number == 2
                        else "FUZZY_DESCRIPTION_MATCH"
                    )
                    evidence = {
                        "amount_difference": round(
                            abs(record.amount - candidate.amount), 2
                        ),
                        "date_difference_days": round(
                            abs((_date(record) - _date(candidate)).total_seconds())
                            / 86400,
                            2,
                        ),
                    }
                    if pass_number == 3:
                        evidence["description_similarity"] = round(
                            token_set_ratio(record.description, candidate.description)
                            / 100,
                            3,
                        )
                    set_pair(
                        record,
                        candidate,
                        rule,
                        0.90 if pass_number == 2 else 0.75,
                        evidence,
                    )

        # Remaining records receive a single deterministic near-miss reason, found
        # via the all-currency amount index for the opposite source (so "closest"
        # is a true global nearest-neighbor search, not a full active-set scan).
        # An exact tie on closest distance is reported as AMBIGUOUS_MATCH: the
        # engine never silently picks one candidate by index/id order.
        #
        # The candidate pool is frozen once, before any record in this loop is
        # classified. Every record here ends up UNMATCHED -- being classified
        # doesn't remove it from existence, so it must stay a valid nearest-
        # candidate for every *other* record processed later in this same loop.
        # Mutating `active` while iterating (as earlier code did) makes a
        # record's classification depend on which other records this same
        # loop happened to process first -- a second, independent source of
        # nondeterminism on top of the tie-break issue.
        final_pool = frozenset(active)
        for record_id in list(final_pool):
            record = by_id[record_id]
            same_ref_ids = [
                c
                for c in by_source_ref.get(
                    (opposite_source(record.source_system), record.reference_id), []
                )
                if c in final_pool
            ]
            if len(same_ref_ids) == 1:
                reason, evidence = "AMOUNT_MISMATCH", {"candidate_id": same_ref_ids[0]}
                decisions[record_id] = exception_decision(record, reason, evidence)
                active.discard(record_id)
                continue
            index = by_source_amount.get(opposite_source(record.source_system))
            tied = (
                index.nearest_tied(record.amount, final_pool, exclude_id=record_id)
                if index
                else []
            )
            if not tied:
                reason, evidence = "MISSING_COUNTERPART", {}
            elif len(tied) > 1:
                reason, evidence = (
                    "AMBIGUOUS_MATCH",
                    {"phase": "near_miss_tie", "candidate_ids": sorted(tied)},
                )
            else:
                closest = by_id[tied[0]]
                if closest.currency != record.currency:
                    reason, evidence = (
                        "CURRENCY_MISMATCH",
                        {
                            "candidate_id": closest.record_id,
                            "currencies": [record.currency, closest.currency],
                        },
                    )
                elif (
                    self.within_amount(record, closest)
                    and abs((_date(record) - _date(closest)).total_seconds())
                    > 5 * 86400
                ):
                    reason, evidence = (
                        "STALE_TIMESTAMP",
                        {"candidate_id": closest.record_id},
                    )
                elif (
                    self.within_amount(record, closest)
                    and abs((_date(record) - _date(closest)).total_seconds())
                    <= 5 * 86400
                ):
                    similarity = (
                        token_set_ratio(record.description, closest.description) / 100
                    )
                    reason, evidence = (
                        "DESCRIPTION_TOO_FUZZY",
                        {
                            "candidate_id": closest.record_id,
                            "description_similarity": round(similarity, 3),
                        },
                    )
                else:
                    reason, evidence = (
                        "MISSING_COUNTERPART",
                        {"closest_candidate_id": closest.record_id},
                    )
            decisions[record_id] = exception_decision(record, reason, evidence)
            active.discard(record_id)

        elapsed_ms = round((perf_counter() - started) * 1000, 3)
        exception_breakdown = {
            reason: sum(d.exception_reason == reason for d in decisions.values())
            for reason in REASONS
        }
        matched_records = sum(d.status == "MATCHED" for d in decisions.values())
        matched_pairs = matched_records // 2
        source_counts = {
            source: sum(r.source_system == source for r in records)
            for source in source_pair
        }
        min_source_count = min(source_counts.values()) if source_counts.values() else 0

        # Schema v2 money metrics: never aggregated across currencies. Two
        # families per currency -- record-value coverage (both sides) and
        # economic cash coverage (the bank-equivalent side only, so a single
        # economic event booked on both sides isn't counted twice).
        currencies = sorted({r.currency for r in records})
        monetary_metrics = {}
        for currency in currencies:
            currency_records = [r for r in records if r.currency == currency]
            gross = sum((_money(r.amount) for r in currency_records), Decimal("0.00"))
            matched_value = sum(
                (
                    _money(r.amount)
                    for r in currency_records
                    if decisions[r.record_id].status == "MATCHED"
                ),
                Decimal("0.00"),
            )
            unresolved_value = sum(
                (
                    _money(r.amount)
                    for r in currency_records
                    if decisions[r.record_id].status == "UNMATCHED"
                ),
                Decimal("0.00"),
            )
            bank_records = [
                r for r in currency_records if r.source_system == source_pair[0]
            ]
            bank_gross = sum((_money(r.amount) for r in bank_records), Decimal("0.00"))
            bank_matched = sum(
                (
                    _money(r.amount)
                    for r in bank_records
                    if decisions[r.record_id].status == "MATCHED"
                ),
                Decimal("0.00"),
            )
            monetary_metrics[currency] = {
                "gross_record_value": str(gross),
                "matched_record_value": str(matched_value),
                "unresolved_record_value": str(unresolved_value),
                "record_value_coverage_rate": round(float(matched_value / gross), 4)
                if gross
                else 0.0,
                "bank_gross_value": str(bank_gross),
                "bank_matched_value": str(bank_matched),
                "economic_cash_coverage_rate": round(
                    float(bank_matched / bank_gross), 4
                )
                if bank_gross
                else 0.0,
            }

        config_hash = hashlib.sha256(
            json.dumps(self.__dict__, sort_keys=True).encode()
        ).hexdigest()
        input_hash = hashlib.sha256(
            json.dumps([r.__dict__ for r in records], sort_keys=True).encode()
        ).hexdigest()
        run_engine_hash = engine_hash()
        summary = {
            "schema_version": SCHEMA_VERSION,
            "total_records": len(records) + rejects,
            "eligible_records": len(records),
            "data_quality_rejects": rejects,
            "matched_pairs": matched_pairs,
            "matched_records": matched_records,
            "unmatched_records": len(records) - matched_records,
            "record_match_rate": round(matched_records / len(records), 4)
            if records
            else 0.0,
            "pair_match_rate": round(matched_pairs / min_source_count, 4)
            if min_source_count
            else 0.0,
            "matches_by_rule": pass_counts,
            "monetary_metrics": monetary_metrics,
            # Diagnostic only: single-run timing on whatever batch size this
            # happened to be. Never cite this as a throughput number -- use
            # scripts/benchmark_scale.py's committed, multi-run, warmed-up
            # median/p95 artifact instead.
            "processing_time_ms": elapsed_ms,
        }
        ordered = [decisions[r.record_id] for r in records]
        audit = [
            {
                "record_id": d.record_id,
                "status": d.status,
                "rule": d.rule,
                "exception_reason": d.exception_reason,
                "matched_with": d.matched_with,
                "confidence": d.confidence,
                "evidence": d.evidence,
                "schema_version": SCHEMA_VERSION,
                "rule_version": "2.0",
                "normalized_input_hash": input_hash,
                "config_hash": config_hash,
                "engine_hash": run_engine_hash,
            }
            for d in ordered
        ]
        return RunReport(
            {
                "seed": seed,
                "record_count": len(records),
                "run_id": f"run-{input_hash[:16]}",
                "rule_version": "2.0",
                "schema_version": SCHEMA_VERSION,
                "normalized_input_hash": input_hash,
                "config_hash": config_hash,
                "engine_hash": run_engine_hash,
                "source_pair": list(source_pair),
            },
            summary,
            exception_breakdown,
            ordered,
            audit,
        )
