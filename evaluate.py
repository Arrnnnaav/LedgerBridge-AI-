"""Independent evaluation against a truth corpus -- never used by the matcher.

Truth schema (per record): record_id, expected_status ("MATCHED"/"UNMATCHED"),
expected_label (rule name or exception code), expected_counterpart (record_id
or null). Supports both data/heldout_v1/truth.json (sealed,
specification-derived -- see data/heldout_v1/manifest.json for exactly what
that means and does not mean) and data/ground_truth.json
(data_generation.py's conformance fixture) -- same schema, different
provenance, neither is real-world data.

The evaluation denominator is EVERY truth record, always -- a decision the
report never produced for a truth record is scored as wrong (and, where
applicable, as a pair false negative), never silently excluded. A report
call against the wrong truth file (or vice versa) produces near-zero
accuracy with a loud unexpected_decisions/missing_decisions count, not a
quiet empty-intersection pass.
"""

import hashlib
import json
import sys
from pathlib import Path

MATCH_RULES = {
    "EXACT_REFERENCE_MATCH",
    "AMOUNT_DATE_WINDOW_MATCH",
    "FUZZY_DESCRIPTION_MATCH",
}
MIN_SUPPORT = 8
MISSING = "__MISSING__"


def _load_truth(truth_path: str) -> dict[str, dict]:
    rows = json.loads(Path(truth_path).read_text(encoding="utf-8"))
    ids = [row["record_id"] for row in rows]
    if len(ids) != len(set(ids)):
        duplicates = sorted({rid for rid in ids if ids.count(rid) > 1})
        raise ValueError(f"duplicate record_id(s) in truth corpus: {duplicates}")
    truth = {row["record_id"]: row for row in rows}
    for rid, entry in truth.items():
        if entry.get("expected_status") == "MATCHED" and entry.get(
            "expected_counterpart"
        ):
            partner_id = entry["expected_counterpart"]
            partner = truth.get(partner_id)
            if partner is None:
                raise ValueError(
                    f"truth corpus integrity: {rid} points to {partner_id}, which doesn't exist"
                )
            if (
                partner.get("expected_status") != "MATCHED"
                or partner.get("expected_counterpart") != rid
            ):
                raise ValueError(
                    f"truth corpus integrity: {rid} <-> {partner_id} counterpart is not reciprocal"
                )
    return truth


def _load_decisions(report: dict) -> dict[str, dict]:
    rows = report["decisions"]
    ids = [row["record_id"] for row in rows]
    if len(ids) != len(set(ids)):
        duplicates = sorted({rid for rid in ids if ids.count(rid) > 1})
        raise ValueError(f"duplicate record_id(s) in report decisions: {duplicates}")
    return {row["record_id"]: row for row in rows}


def _load_manifest(truth_path: str) -> tuple[str, str | None]:
    """Returns (corpus_name, manifest_sha256). The hash is of manifest.json
    itself -- the provenance/seal record -- not of truth.json, so it actually
    attests to what it claims to attest to."""
    manifest_path = Path(truth_path).parent / "manifest.json"
    if not manifest_path.exists():
        return Path(truth_path).parent.name, None
    manifest_bytes = manifest_path.read_bytes()
    try:
        corpus_name = json.loads(manifest_bytes).get(
            "corpus", Path(truth_path).parent.name
        )
    except json.JSONDecodeError:
        corpus_name = Path(truth_path).parent.name
    return corpus_name, hashlib.sha256(manifest_bytes).hexdigest()


def _pair_scores(truth_ids: list[str], truth: dict, decisions: dict) -> dict:
    """A predicted pair counts only when both sides reciprocally reference each
    other. A wrong, non-reciprocal, or entirely missing counterpart is a false
    positive for the predicted pair (if any) and a false negative for the
    truth pair it should have been."""
    true_positive = false_positive = false_negative = 0
    scored_truth_pairs = set()
    scored_pred_pairs = set()
    for rid in truth_ids:
        truth_entry = truth[rid]
        decision = decisions.get(rid)
        predicted_pair = None
        if (
            decision
            and decision.get("status") == "MATCHED"
            and decision.get("matched_with")
        ):
            other = decision["matched_with"]
            other_decision = decisions.get(other)
            reciprocal = (
                other_decision
                and other_decision.get("status") == "MATCHED"
                and other_decision.get("matched_with") == rid
            )
            if reciprocal:
                predicted_pair = frozenset((rid, other))
        truth_pair = None
        if truth_entry.get("expected_status") == "MATCHED" and truth_entry.get(
            "expected_counterpart"
        ):
            truth_pair = frozenset((rid, truth_entry["expected_counterpart"]))

        if predicted_pair is not None and predicted_pair not in scored_pred_pairs:
            scored_pred_pairs.add(predicted_pair)
            if predicted_pair == truth_pair:
                true_positive += 1
            else:
                false_positive += 1
        if truth_pair is not None and truth_pair not in scored_truth_pairs:
            scored_truth_pairs.add(truth_pair)
            if predicted_pair != truth_pair:
                false_negative += 1

    precision = (
        round(true_positive / (true_positive + false_positive), 4)
        if (true_positive + false_positive)
        else 0.0
    )
    recall = (
        round(true_positive / (true_positive + false_negative), 4)
        if (true_positive + false_negative)
        else 0.0
    )
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if (precision + recall)
        else 0.0
    )
    return {
        "pair_precision": precision,
        "pair_recall": recall,
        "pair_f1": f1,
        "pair_true_positive": true_positive,
        "pair_false_positive": false_positive,
        "pair_false_negative": false_negative,
    }


def _predicted_label(decision: dict | None) -> str:
    if decision is None:
        return MISSING
    return (
        decision.get("rule")
        if decision.get("status") == "MATCHED"
        else (decision.get("exception_reason") or MISSING)
    )


def _per_label_metrics(truth_ids: list[str], truth: dict, decisions: dict) -> dict:
    labels = sorted(
        {truth[rid]["expected_label"] for rid in truth_ids}
        | {_predicted_label(decisions.get(rid)) for rid in truth_ids}
    )
    confusion = {actual: {predicted: 0 for predicted in labels} for actual in labels}
    for rid in truth_ids:
        actual = truth[rid]["expected_label"]
        predicted = _predicted_label(decisions.get(rid))
        confusion[actual][predicted] += 1

    per_label = {}
    for label in labels:
        if label == MISSING:
            continue  # MISSING is a confusion-matrix column (what got predicted), not a scored class
        tp = fp = fn = support = 0
        for rid in truth_ids:
            actual = truth[rid]["expected_label"]
            predicted = _predicted_label(decisions.get(rid))
            if actual == label:
                support += 1
            if predicted == label and actual == label:
                tp += 1
            elif predicted == label and actual != label:
                fp += 1
            elif predicted != label and actual == label:
                fn += 1
        precision = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
        recall = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
        f1 = (
            round(2 * precision * recall / (precision + recall), 4)
            if (precision + recall)
            else 0.0
        )
        per_label[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": support,
            "insufficient_support": support < MIN_SUPPORT,
        }
    macro_f1 = (
        round(sum(m["f1"] for m in per_label.values()) / len(per_label), 4)
        if per_label
        else 0.0
    )
    return {"per_label": per_label, "macro_f1": macro_f1, "confusion_matrix": confusion}


def evaluate(report_path: str, truth_path: str) -> dict:
    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
    truth = _load_truth(truth_path)
    decisions = _load_decisions(report)

    truth_ids = sorted(truth)
    unexpected_decisions = sorted(set(decisions) - set(truth))
    missing_decisions = sorted(rid for rid in truth_ids if rid not in decisions)

    strict_correct = 0
    label_correct = 0
    for rid in truth_ids:
        truth_entry = truth[rid]
        decision = decisions.get(rid)
        predicted_label = _predicted_label(decision)
        label_ok = predicted_label == truth_entry["expected_label"]
        status_ok = bool(decision) and decision.get("status") == truth_entry.get(
            "expected_status"
        )
        counterpart_ok = True
        if truth_entry.get("expected_status") == "MATCHED":
            counterpart_ok = bool(decision) and decision.get(
                "matched_with"
            ) == truth_entry.get("expected_counterpart")
        if label_ok:
            label_correct += 1
        if label_ok and status_ok and counterpart_ok:
            strict_correct += 1

    denominator = len(truth_ids)
    result = {
        "truth_records": denominator,
        "reported_decisions": len(decisions),
        "missing_decisions": len(missing_decisions),
        "missing_decision_ids": missing_decisions,
        "unexpected_decisions": len(unexpected_decisions),
        "unexpected_decision_ids": unexpected_decisions,
        "evaluation_records": denominator,
        "strict_record_accuracy": round(strict_correct / denominator, 4)
        if denominator
        else 0.0,
        "label_only_accuracy": round(label_correct / denominator, 4)
        if denominator
        else 0.0,
    }
    result.update(_pair_scores(truth_ids, truth, decisions))
    result.update(_per_label_metrics(truth_ids, truth, decisions))

    result["corpus"], result["corpus_manifest_hash"] = _load_manifest(truth_path)
    report.setdefault("summary", {})["evaluation"] = {
        k: v for k, v in result.items() if k not in ("per_label", "confusion_matrix")
    }
    return result


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: python evaluate.py REPORT.json TRUTH.json")
    print(json.dumps(evaluate(sys.argv[1], sys.argv[2]), indent=2))
