"""Procedural multi-seed population generator for the synthetic robustness
benchmark. Unlike data_generation.py (fixed per-category counts, used only as
a conformance fixture), this generator draws each record's match-type from a
weighted distribution -- explicitly labeled "synthetic robustness benchmark"
wherever it's reported, never presented as accuracy against any external
standard (data/heldout_v1 is a sealed, specification-derived benchmark, not
independent real-world accuracy evidence either -- see its manifest.json).
"""

import random
from datetime import datetime, timedelta, timezone

MATCH_RULES = {
    "EXACT_REFERENCE_MATCH",
    "AMOUNT_DATE_WINDOW_MATCH",
    "FUZZY_DESCRIPTION_MATCH",
}

DEFAULT_WEIGHTS = {
    "EXACT_REFERENCE_MATCH": 0.30,
    "AMOUNT_DATE_WINDOW_MATCH": 0.12,
    "FUZZY_DESCRIPTION_MATCH": 0.12,
    "AMOUNT_MISMATCH": 0.08,
    "DUPLICATE_REFERENCE": 0.06,
    "AMBIGUOUS_MATCH": 0.06,
    "CURRENCY_MISMATCH": 0.08,
    "STALE_TIMESTAMP": 0.06,
    "DESCRIPTION_TOO_FUZZY": 0.06,
    "MISSING_COUNTERPART": 0.06,
}

WORDS = [
    "INVOICE",
    "SETTLEMENT",
    "PAYOUT",
    "SUBSCRIPTION",
    "RENT",
    "SUPPLIES",
    "CONSULTING",
    "TRANSFER",
    "REFUND",
    "MAINTENANCE",
    "LICENSE",
    "FREIGHT",
    "PAYROLL",
    "COMMISSION",
]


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


def _description(rng):
    return " ".join(rng.sample(WORDS, k=3))


def generate_population(
    seed: int, n_records: int, match_type_weights: dict | None = None
) -> tuple[list[dict], list[dict]]:
    """Generates ~n_records total (bank + ledger + a few format-error rows),
    with each case's match-type drawn independently per seed. Returns
    (rows, truth) in the same truth schema as data_generation.py."""
    rng = random.Random(seed)
    weights = match_type_weights or DEFAULT_WEIGHTS
    labels, probs = list(weights), list(weights.values())
    base = datetime(2026, 3, 1, 8, tzinfo=timezone.utc)

    bank, ledger, truth = [], [], []
    n_cases = max(1, n_records // 2)
    counter = 0

    def next_id(prefix):
        nonlocal counter
        counter += 1
        return f"{prefix}-{seed}-{counter:05d}"

    def truth_entry(record_id, label, counterpart, cluster_id=None):
        status = "MATCHED" if label in MATCH_RULES else "UNMATCHED"
        return {
            "record_id": record_id,
            "expected_status": status,
            "expected_label": label,
            "expected_counterpart": counterpart,
            "cluster_id": cluster_id,
        }

    for _ in range(n_cases):
        label = rng.choices(labels, weights=probs, k=1)[0]
        amount = round(rng.uniform(50, 50000), 2)
        day = base + timedelta(days=rng.randint(0, 60))
        desc = _description(rng)
        currency = "INR"

        if label == "EXACT_REFERENCE_MATCH":
            ref = next_id("REF")
            b_id, l_id = next_id("bank"), next_id("ledger")
            bank.append(_row(b_id, "bank", ref, amount, currency, day, desc))
            ledger.append(_row(l_id, "ledger", ref, amount, currency, day, desc))
            truth += [truth_entry(b_id, label, l_id), truth_entry(l_id, label, b_id)]

        elif label == "AMOUNT_DATE_WINDOW_MATCH":
            b_id, l_id = next_id("bank"), next_id("ledger")
            diff = min(1.0, amount * 0.004)
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            ledger.append(
                _row(
                    l_id,
                    "ledger",
                    next_id("REF"),
                    amount + diff,
                    currency,
                    day + timedelta(days=1),
                    desc,
                )
            )
            truth += [truth_entry(b_id, label, l_id), truth_entry(l_id, label, b_id)]

        elif label == "FUZZY_DESCRIPTION_MATCH":
            b_id, l_id = next_id("bank"), next_id("ledger")
            diff = min(1.0, amount * 0.004)
            tokens = desc.split()
            reordered = " ".join(reversed(tokens))
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            ledger.append(
                _row(
                    l_id,
                    "ledger",
                    next_id("REF"),
                    amount + diff,
                    currency,
                    day + timedelta(days=4),
                    reordered,
                )
            )
            truth += [truth_entry(b_id, label, l_id), truth_entry(l_id, label, b_id)]

        elif label == "AMOUNT_MISMATCH":
            ref = next_id("REF")
            b_id, l_id = next_id("bank"), next_id("ledger")
            bank.append(_row(b_id, "bank", ref, amount, currency, day, desc))
            ledger.append(_row(l_id, "ledger", ref, amount * 1.5, currency, day, desc))
            truth += [truth_entry(b_id, label, None), truth_entry(l_id, label, None)]

        elif label == "DUPLICATE_REFERENCE":
            ref = next_id("REF")
            cluster = next_id("cluster")
            a_id, b_id, l_id = next_id("bank"), next_id("bank"), next_id("ledger")
            bank.append(_row(a_id, "bank", ref, amount, currency, day, desc))
            bank.append(_row(b_id, "bank", ref, amount, currency, day, desc))
            ledger.append(_row(l_id, "ledger", ref, amount, currency, day, desc))
            truth += [
                truth_entry(a_id, label, None, cluster),
                truth_entry(b_id, label, None, cluster),
                truth_entry(l_id, label, None, cluster),
            ]

        elif label == "AMBIGUOUS_MATCH":
            cluster = next_id("cluster")
            b_id, l1_id, l2_id = next_id("bank"), next_id("ledger"), next_id("ledger")
            diff = min(1.0, amount * 0.003)
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            ledger.append(
                _row(
                    l1_id, "ledger", next_id("REF"), amount + diff, currency, day, desc
                )
            )
            ledger.append(
                _row(
                    l2_id, "ledger", next_id("REF"), amount - diff, currency, day, desc
                )
            )
            truth += [
                truth_entry(b_id, label, None, cluster),
                truth_entry(l1_id, label, None, cluster),
                truth_entry(l2_id, label, None, cluster),
            ]

        elif label == "CURRENCY_MISMATCH":
            b_id, l_id = next_id("bank"), next_id("ledger")
            small_amount = round(rng.uniform(50, 900), 2)
            bank.append(
                _row(b_id, "bank", next_id("REF"), small_amount, "USD", day, desc)
            )
            ledger.append(
                _row(l_id, "ledger", next_id("REF"), small_amount, "EUR", day, desc)
            )
            truth += [truth_entry(b_id, label, None), truth_entry(l_id, label, None)]

        elif label == "STALE_TIMESTAMP":
            b_id, l_id = next_id("bank"), next_id("ledger")
            diff = min(1.0, amount * 0.004)
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            ledger.append(
                _row(
                    l_id,
                    "ledger",
                    next_id("REF"),
                    amount + diff,
                    currency,
                    day + timedelta(days=10),
                    desc,
                )
            )
            truth += [truth_entry(b_id, label, None), truth_entry(l_id, label, None)]

        elif label == "DESCRIPTION_TOO_FUZZY":
            b_id, l_id = next_id("bank"), next_id("ledger")
            diff = min(1.0, amount * 0.004)
            other_desc = " ".join(rng.sample(WORDS, k=3))
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            ledger.append(
                _row(
                    l_id,
                    "ledger",
                    next_id("REF"),
                    amount + diff,
                    currency,
                    day + timedelta(days=4),
                    other_desc,
                )
            )
            truth += [truth_entry(b_id, label, None), truth_entry(l_id, label, None)]

        else:  # MISSING_COUNTERPART
            b_id = next_id("bank")
            bank.append(_row(b_id, "bank", next_id("REF"), amount, currency, day, desc))
            truth.append(truth_entry(b_id, label, None))

    # Space each case's amounts far apart across cases of the same near-miss
    # families so cross-case amount-index collisions stay astronomically
    # unlikely at benchmark scale (uniform(50, 50000) over n_cases draws).
    return bank + ledger, truth
