"""Small, hand-designed demo dataset for the three-way (bank / ledger /
razorpay) reconciliation path -- separate from data/bank.csv, data/ledger.csv
so it never perturbs the core two-way demo's known record counts. Not an
accuracy corpus (too small, not sealed) -- purely to make Item 6 demoable.
"""

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = datetime(2026, 5, 1, 9, tzinfo=timezone.utc)


def _row(
    record_id, source, reference, amount, currency, day, description, payout_id=None
):
    row = {
        "record_id": record_id,
        "source_system": source,
        "reference_id": reference,
        "amount": f"{amount:.2f}",
        "currency": currency,
        "posted_at": day.isoformat(),
        "description": description,
    }
    if payout_id is not None:
        row["payout_id"] = payout_id
    return row


def generate_three_way_demo() -> tuple[list[dict], list[dict], list[dict]]:
    bank, ledger, razorpay = [], [], []

    # 1: razorpay <-> ledger, 1:1 exact match (leg A).
    ledger.append(
        _row(
            "l-inv-001",
            "ledger",
            "RP-INV-001",
            1200,
            "INR",
            BASE,
            "SETTLEMENT COLLECTION",
        )
    )
    razorpay.append(
        _row(
            "rp-inv-001",
            "razorpay",
            "RP-INV-001",
            1200,
            "INR",
            BASE,
            "SETTLEMENT COLLECTION",
            payout_id="PAY-001",
        )
    )

    # 2: three settlements in PAY-002, bank credit references PAY-002 exactly.
    for i in range(3):
        razorpay.append(
            _row(
                f"rp-002-{i}",
                "razorpay",
                f"RP-002-{i}",
                500,
                "INR",
                BASE + timedelta(days=1),
                "PAYOUT SETTLEMENT",
                payout_id="PAY-002",
            )
        )
    bank.append(
        _row(
            "bank-002",
            "bank",
            "PAY-002",
            1500,
            "INR",
            BASE + timedelta(days=2),
            "RAZORPAY PAYOUT",
        )
    )

    # 3: two settlements in PAY-003, bank credit has no reference match -- amount/date fallback.
    for i in range(2):
        razorpay.append(
            _row(
                f"rp-003-{i}",
                "razorpay",
                f"RP-003-{i}",
                900,
                "INR",
                BASE + timedelta(days=3),
                "PAYOUT SETTLEMENT",
                payout_id="PAY-003",
            )
        )
    bank.append(
        _row(
            "bank-003",
            "bank",
            "SETTLEMENT-BATCH-UTR9981",
            1800,
            "INR",
            BASE + timedelta(days=3),
            "RAZORPAY PAYOUT",
        )
    )

    # 4: PAY-004, bank credit references it but the amount is off by more than tolerance.
    razorpay.append(
        _row(
            "rp-004",
            "razorpay",
            "RP-004",
            1000,
            "INR",
            BASE + timedelta(days=4),
            "PAYOUT SETTLEMENT",
            payout_id="PAY-004",
        )
    )
    bank.append(
        _row(
            "bank-004",
            "bank",
            "PAY-004",
            400,
            "INR",
            BASE + timedelta(days=4),
            "RAZORPAY PAYOUT",
        )
    )

    # 5: PAY-005, no plausible bank credit at all.
    razorpay.append(
        _row(
            "rp-005",
            "razorpay",
            "RP-005",
            750,
            "INR",
            BASE + timedelta(days=5),
            "PAYOUT SETTLEMENT",
            payout_id="PAY-005",
        )
    )

    # 6: PAY-006, two bank rows both reference it -- ambiguous.
    razorpay.append(
        _row(
            "rp-006",
            "razorpay",
            "RP-006",
            600,
            "INR",
            BASE + timedelta(days=6),
            "PAYOUT SETTLEMENT",
            payout_id="PAY-006",
        )
    )
    bank.append(
        _row(
            "bank-006a",
            "bank",
            "PAY-006",
            600,
            "INR",
            BASE + timedelta(days=6),
            "RAZORPAY PAYOUT A",
        )
    )
    bank.append(
        _row(
            "bank-006b",
            "bank",
            "PAY-006",
            600,
            "INR",
            BASE + timedelta(days=6),
            "RAZORPAY PAYOUT B DUPLICATE",
        )
    )

    return bank, ledger, razorpay


def write_three_way_demo_data(
    directory: str = "data/razorpay_demo",
) -> tuple[list[dict], list[dict], list[dict]]:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    bank, ledger, razorpay = generate_three_way_demo()
    for name, rows, extra_fields in (
        ("bank", bank, ()),
        ("ledger", ledger, ()),
        ("razorpay", razorpay, ("payout_id",)),
    ):
        fieldnames = [
            "record_id",
            "source_system",
            "reference_id",
            "amount",
            "currency",
            "posted_at",
            "description",
        ] + list(extra_fields)
        with (path / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
    return bank, ledger, razorpay
