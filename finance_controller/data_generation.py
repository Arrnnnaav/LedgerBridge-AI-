import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

MATCH_RULES = {
    "EXACT_REFERENCE_MATCH",
    "AMOUNT_DATE_WINDOW_MATCH",
    "FUZZY_DESCRIPTION_MATCH",
}


def _row(record_id, source, reference, amount, currency, day, description):
    return {
        "record_id": record_id,
        "source_system": source,
        "reference_id": reference,
        "amount": f"{amount:.2f}",
        "currency": currency,
        "posted_at": day.isoformat(),
        "description": description,
    }


def _truth_entry(record_id, label, counterpart):
    status = "MATCHED" if label in MATCH_RULES else "UNMATCHED"
    return {
        "record_id": record_id,
        "expected_status": status,
        "expected_label": label,
        "expected_counterpart": counterpart,
    }


def generate_batch(seed: int = 42) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    base = datetime(2026, 1, 5, 10, tzinfo=timezone.utc)
    bank, ledger, truth = [], [], []
    number = 1

    def pair(
        kind,
        bank_ref,
        ledger_ref,
        bank_amount,
        ledger_amount,
        currency="INR",
        offset=0,
        bank_desc="CUSTOMER PAYMENT",
        ledger_desc="CUSTOMER PAYMENT",
    ):
        nonlocal number
        b_id, l_id = f"bank-{number:03d}", f"ledger-{number:03d}"
        day = base + timedelta(days=number % 18)
        bank.append(_row(b_id, "bank", bank_ref, bank_amount, currency, day, bank_desc))
        ledger.append(
            _row(
                l_id,
                "ledger",
                ledger_ref,
                ledger_amount,
                currency,
                day + timedelta(days=offset),
                ledger_desc,
            )
        )
        truth.extend([_truth_entry(b_id, kind, l_id), _truth_entry(l_id, kind, b_id)])
        number += 1

    for i in range(22):
        amount = rng.randint(100, 9000) + 0.25
        pair(
            "EXACT_REFERENCE_MATCH",
            f"INV-{i + 1:03d}",
            f"INV-{i + 1:03d}",
            amount,
            amount,
            bank_desc="SUBSCRIPTION COLLECTION",
            ledger_desc="SUBSCRIPTION COLLECTION",
        )
    for i in range(5):
        amount = 400 + i * 75
        pair(
            "AMOUNT_DATE_WINDOW_MATCH",
            f"BANK-{i + 1:03d}",
            f"LEDGER-{i + 1:03d}",
            amount,
            amount + 0.75,
            offset=1,
            bank_desc="SETTLEMENT BATCH",
            ledger_desc="SETTLEMENT BATCH",
        )
    for i in range(4):
        amount = 1200 + i * 100
        pair(
            "FUZZY_DESCRIPTION_MATCH",
            f"PAY-{i + 1:03d}",
            f"POST-{i + 1:03d}",
            amount,
            amount,
            offset=4,
            bank_desc="OFFICE SUPPLIES JANUARY",
            ledger_desc="JANUARY OFFICE SUPPLIES",
        )
    pair("AMOUNT_MISMATCH", "BAD-001", "BAD-001", 1000, 1500)
    pair("CURRENCY_MISMATCH", "FX-001", "FX-LEDGER-001", 500, 500, currency="USD")
    ledger[-1]["currency"] = "EUR"
    pair("STALE_TIMESTAMP", "OLD-001", "OLD-LEDGER-001", 700, 700, offset=10)
    pair(
        "DESCRIPTION_TOO_FUZZY",
        "FUZZ-001",
        "FUZZ-LEDGER-001",
        800,
        800,
        offset=4,
        bank_desc="MARKETING SERVICES",
        ledger_desc="UNRELATED FEE",
    )

    # One ambiguous Pass 2 cluster: one bank record and two equally valid ledger records.
    b_id = "bank-ambiguous"
    bank.append(_row(b_id, "bank", "AMB-BANK", 300, "INR", base, "SETTLEMENT"))
    for suffix, day in (("a", base), ("b", base + timedelta(days=1))):
        l_id = f"ledger-ambiguous-{suffix}"
        ledger.append(
            _row(l_id, "ledger", f"AMB-LEDGER-{suffix}", 300, "INR", day, "SETTLEMENT")
        )
        truth.append(_truth_entry(l_id, "AMBIGUOUS_MATCH", b_id))
    truth.append(_truth_entry(b_id, "AMBIGUOUS_MATCH", None))
    # One upstream duplicate-reference cluster: two bank rows share one reference.
    duplicate_day = base + timedelta(days=2)
    bank.extend(
        [
            _row(
                "bank-duplicate-a",
                "bank",
                "DUP-001",
                450,
                "INR",
                duplicate_day,
                "DUPLICATE SETTLEMENT",
            ),
            _row(
                "bank-duplicate-b",
                "bank",
                "DUP-001",
                450,
                "INR",
                duplicate_day,
                "DUPLICATE SETTLEMENT",
            ),
        ]
    )
    ledger.append(
        _row(
            "ledger-duplicate",
            "ledger",
            "DUP-001",
            450,
            "INR",
            duplicate_day,
            "DUPLICATE SETTLEMENT",
        )
    )
    truth.extend(
        [
            _truth_entry("bank-duplicate-a", "DUPLICATE_REFERENCE", None),
            _truth_entry("bank-duplicate-b", "DUPLICATE_REFERENCE", None),
            _truth_entry("ledger-duplicate", "DUPLICATE_REFERENCE", None),
        ]
    )
    bank.append(
        _row(
            "bank-missing", "bank", "MISSING-001", 999, "INR", base, "UNSETTLED PAYMENT"
        )
    )
    truth.append(_truth_entry("bank-missing", "MISSING_COUNTERPART", None))
    return bank + ledger, truth


def write_demo_data(
    directory: str = "data", seed: int = 42
) -> tuple[list[dict], list[dict]]:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    rows, truth = generate_batch(seed)
    for source in ("bank", "ledger"):
        import csv

        source_rows = [r for r in rows if r["source_system"] == source]
        with (path / f"{source}.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(source_rows[0]))
            writer.writeheader()
            writer.writerows(source_rows)
    (path / "ground_truth.json").write_text(
        json.dumps(truth, indent=2), encoding="utf-8"
    )
    return rows, truth
