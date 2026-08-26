"""Synthetic robustness benchmark: runs the matcher across many seeds of the
procedural benchmark_generation population and reports mean +/- stdev
accuracy. This is explicitly NOT independent accuracy evidence -- the labels
come from the same generation logic under test's own assumptions about what
each case should resolve to, at a scale where occasional cross-case amount
collisions are expected and left in deliberately as noise. Independent
accuracy comes from data/heldout_v1 (hand-authored, evaluated separately, not
run by this script).
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evaluate import evaluate
from finance_controller.benchmark_generation import generate_population
from finance_controller.ingestion import normalize_row
from finance_controller.matcher import ReconciliationEngine


def run_one_seed(seed: int, n_records: int, tmp_dir: Path) -> dict:
    rows, truth = generate_population(seed, n_records)
    records = [normalize_row(r) for r in rows]
    report = ReconciliationEngine().run(records, seed=seed)

    report_path = tmp_dir / f"report-{seed}.json"
    truth_path = tmp_dir / f"truth-{seed}.json"
    report_path.write_text(json.dumps(report.to_dict()), encoding="utf-8")
    truth_path.write_text(json.dumps(truth), encoding="utf-8")
    result = evaluate(str(report_path), str(truth_path))
    report_path.unlink()
    truth_path.unlink()
    return result


def summarize(field: str, results: list[dict]) -> dict:
    values = [r[field] for r in results]
    return {
        "mean": round(statistics.mean(values), 4),
        "stdev": round(statistics.stdev(values), 4) if len(values) > 1 else 0.0,
        "min": round(min(values), 4),
        "max": round(max(values), 4),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Synthetic robustness benchmark (not independent accuracy)"
    )
    parser.add_argument("--seeds", type=int, default=50)
    parser.add_argument("--records", type=int, default=500)
    parser.add_argument("--output", default="benchmark_report.json")
    args = parser.parse_args()

    tmp_dir = Path(__file__).resolve().parent.parent / ".benchmark_tmp"
    tmp_dir.mkdir(exist_ok=True)
    results = []
    for seed in range(args.seeds):
        results.append(run_one_seed(seed, args.records, tmp_dir))
    tmp_dir.rmdir()

    summary = {
        "label": "synthetic robustness benchmark -- NOT independent accuracy evidence",
        "seeds": args.seeds,
        "records_per_seed": args.records,
        "strict_record_accuracy": summarize("strict_record_accuracy", results),
        "label_only_accuracy": summarize("label_only_accuracy", results),
        "pair_precision": summarize("pair_precision", results),
        "pair_recall": summarize("pair_recall", results),
        "pair_f1": summarize("pair_f1", results),
        "macro_f1": summarize("macro_f1", results),
    }
    Path(args.output).write_text(
        json.dumps({"summary": summary, "per_seed": results}, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
