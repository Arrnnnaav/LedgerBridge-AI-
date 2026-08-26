"""Reproducible scale benchmark. Replaces the old single-run, 77-record
129,411 records/sec headline figure (timer noise) with median/p95 timings at
realistic sizes, engine-only and end-to-end, plus a dense adversarial case
where many records share nearly the same amount (the indexed matcher's
documented worst case: O(n) candidate windows instead of O(1)).
"""

import argparse
import json
import platform
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finance_controller.benchmark_generation import generate_population
from finance_controller.ingestion import hash_raw_rows, normalize_row
from finance_controller.matcher import ReconciliationEngine


def dense_adversarial_population(n_records: int) -> list[dict]:
    """Many records clustered at nearly the same amount, so the amount-index
    range query and the final near-miss search both hit wide candidate
    windows -- the documented worst case for the indexed matcher."""
    base = datetime(2026, 3, 1, 8, tzinfo=timezone.utc)
    rows = []
    for i in range(n_records // 2):
        amount = 10000.00 + (i % 3) * 0.50  # tightly clustered amounts
        day = base + timedelta(days=i % 20)
        rows.append(
            {
                "record_id": f"bank-dense-{i:06d}",
                "source_system": "bank",
                "reference_id": f"REF-{i:06d}",
                "amount": f"{amount:.2f}",
                "currency": "INR",
                "posted_at": day.isoformat(),
                "description": "DENSE ADVERSARIAL CASE",
            }
        )
        rows.append(
            {
                "record_id": f"ledger-dense-{i:06d}",
                "source_system": "ledger",
                "reference_id": f"REF-{i:06d}-x",
                "amount": f"{amount + 0.10:.2f}",
                "currency": "INR",
                "posted_at": day.isoformat(),
                "description": "DENSE ADVERSARIAL CASE",
            }
        )
    return rows


def time_run(records, repeats, warmups):
    engine_only, end_to_end = [], []
    for i in range(warmups + repeats):
        raw_rows = [
            {
                "record_id": r.record_id,
                "source_system": r.source_system,
                "reference_id": r.reference_id,
                "amount": str(r.amount),
                "currency": r.currency,
                "posted_at": r.posted_at,
                "description": r.description,
            }
            for r in records
        ]
        started = perf_counter()
        hash_raw_rows(raw_rows)
        normalized = [normalize_row(row) for row in raw_rows]
        ReconciliationEngine().run(normalized)
        end_to_end_elapsed = perf_counter() - started

        started = perf_counter()
        ReconciliationEngine().run(normalized)
        engine_elapsed = perf_counter() - started

        if i >= warmups:
            engine_only.append(engine_elapsed)
            end_to_end.append(end_to_end_elapsed)
    return engine_only, end_to_end


def percentile(values, p):
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(len(ordered) * p))
    return ordered[index]


MIN_SAMPLES_FOR_P95 = 20


def summarize(values, n_records):
    reliable = len(values) >= MIN_SAMPLES_FOR_P95
    return {
        "sample_size": len(values),
        "median_ms": round(statistics.median(values) * 1000, 3),
        "p95_ms": round(percentile(values, 0.95) * 1000, 3) if reliable else None,
        "p95_reliable": reliable,
        "p95_note": None
        if reliable
        else f"only {len(values)} samples (<{MIN_SAMPLES_FOR_P95}); p95 omitted as unreliable",
        "min_ms": round(min(values) * 1000, 3),
        "max_ms": round(max(values) * 1000, 3),
        "throughput_records_per_second_median": round(
            n_records / statistics.median(values), 2
        ),
        "raw_ms": [round(v * 1000, 3) for v in values],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 100000])
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--output", default="scale_benchmark.json")
    parser.add_argument(
        "--dense-size",
        type=int,
        default=4000,
        help="record count for the dense adversarial (near-quadratic worst case) run",
    )
    args = parser.parse_args()

    results = {
        "environment": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python_version": platform.python_version(),
        },
        "repeats": args.repeats,
        "warmups": args.warmups,
        "sizes": {},
    }

    for size in args.sizes:
        rows, _ = generate_population(seed=1, n_records=size)
        dataset_hash = hash_raw_rows(rows)
        records = [normalize_row(r) for r in rows]
        repeats = args.repeats if size <= 10000 else max(3, args.repeats // 4)
        engine_only, end_to_end = time_run(
            records, repeats=repeats, warmups=args.warmups
        )
        results["sizes"][str(size)] = {
            "record_count": len(records),
            "dataset_hash": dataset_hash,
            "engine_only": summarize(engine_only, len(records)),
            "end_to_end": summarize(end_to_end, len(records)),
        }

    dense_rows = dense_adversarial_population(args.dense_size)
    dense_records = [normalize_row(r) for r in dense_rows]
    dense_engine_only, _ = time_run(dense_records, repeats=3, warmups=1)
    results["dense_adversarial"] = {
        "record_count": len(dense_records),
        "note": "many records clustered at nearly the same amount -- documented worst case",
        "engine_only": summarize(dense_engine_only, len(dense_records)),
    }

    Path(args.output).write_text(json.dumps(results, indent=2), encoding="utf-8")
    for size, data in results["sizes"].items():
        eo = data["engine_only"]
        p95_text = (
            f"{eo['p95_ms']} ms"
            if eo["p95_reliable"]
            else f"n/a ({eo['sample_size']} samples, <{MIN_SAMPLES_FOR_P95})"
        )
        print(
            f"{size} records: engine median {eo['median_ms']} ms (n={eo['sample_size']}), "
            f"p95 {p95_text}, "
            f"throughput (median) {eo['throughput_records_per_second_median']:.0f} rec/s"
        )
    print(
        f"dense adversarial ({results['dense_adversarial']['record_count']} records): "
        f"engine median {results['dense_adversarial']['engine_only']['median_ms']} ms"
    )


if __name__ == "__main__":
    main()
