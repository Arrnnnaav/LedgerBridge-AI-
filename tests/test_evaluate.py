import json

import pytest

from evaluate import evaluate


def _write(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _report(decisions):
    return {"decisions": [{"record_id": rid, **d} for rid, d in decisions.items()]}


def _truth_entry(status, label, counterpart=None):
    return {
        "expected_status": status,
        "expected_label": label,
        "expected_counterpart": counterpart,
    }


@pytest.fixture
def paths(tmp_path):
    def make(decisions, truth):
        report_path = _write(tmp_path, "report.json", _report(decisions))
        truth_rows = [{"record_id": rid, **entry} for rid, entry in truth.items()]
        truth_path = _write(tmp_path, "truth.json", truth_rows)
        return report_path, truth_path

    return make


def test_reciprocal_correct_pair_scores_as_true_positive(paths):
    decisions = {
        "a": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "b",
        },
        "b": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "a",
        },
    }
    truth = {
        "a": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b"),
        "b": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "a"),
    }
    result = evaluate(*paths(decisions, truth))
    assert result["pair_true_positive"] == 1
    assert result["pair_false_positive"] == 0
    assert result["strict_record_accuracy"] == 1.0
    assert result["missing_decisions"] == 0
    assert result["unexpected_decisions"] == 0


def test_wrong_counterpart_with_right_rule_label_fails_strict_and_pair_accuracy(paths):
    # a is MATCHED via the right rule, but to the wrong counterpart (c instead
    # of b) -- must not be silently counted correct just because the label matches.
    decisions = {
        "a": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "c",
        },
        "b": {
            "status": "UNMATCHED",
            "rule": None,
            "exception_reason": "MISSING_COUNTERPART",
            "matched_with": None,
        },
        "c": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "a",
        },
    }
    truth = {
        "a": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b"),
        "b": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "a"),
        "c": _truth_entry("UNMATCHED", "MISSING_COUNTERPART"),
    }
    result = evaluate(*paths(decisions, truth))
    assert result["strict_record_accuracy"] < 1.0
    assert result["pair_false_positive"] >= 1
    assert result["pair_false_negative"] >= 1
    # label-only accuracy still credits "a" for guessing the right rule name,
    # precisely so the strict/label-only split is visible rather than hidden.
    assert result["label_only_accuracy"] > result["strict_record_accuracy"]


def test_non_reciprocal_match_is_not_counted_as_a_valid_pair(paths):
    # a points to b, but b points to c (e.g. an engine bug) -- not a valid pair.
    decisions = {
        "a": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "b",
        },
        "b": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "c",
        },
        "c": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "b",
        },
    }
    truth = {
        "a": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b"),
        "b": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "a"),
        "c": _truth_entry("UNMATCHED", "MISSING_COUNTERPART"),
    }
    result = evaluate(*paths(decisions, truth))
    assert result["pair_true_positive"] == 0
    assert result["pair_false_negative"] >= 1


def test_missing_decision_counts_as_wrong_and_pair_false_negative_not_excluded(paths):
    # Only "a" has a decision; "b" (a's reciprocal truth counterpart) and
    # "missing" have none at all. Both must still count against accuracy --
    # a report that simply omits records must score worse, not better.
    decisions = {
        "a": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "b",
        },
    }
    truth = {
        "a": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b"),
        "b": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "a"),
        "missing": _truth_entry("UNMATCHED", "MISSING_COUNTERPART"),
    }
    result = evaluate(*paths(decisions, truth))
    assert result["evaluation_records"] == 3
    assert result["truth_records"] == 3
    assert result["missing_decisions"] == 2
    assert set(result["missing_decision_ids"]) == {"b", "missing"}
    assert result["strict_record_accuracy"] < 1.0
    # a's predicted pair isn't reciprocal (b has no decision at all), so it
    # can't be a true positive, and the truth pair a<->b is unmet.
    assert result["pair_true_positive"] == 0
    assert result["pair_false_negative"] >= 1


def test_unexpected_decisions_are_counted_not_silently_ignored(paths):
    # A decision exists for a record_id that isn't in truth at all -- e.g. the
    # wrong report was evaluated against the wrong truth file.
    decisions = {
        "a": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "b",
        },
        "b": {
            "status": "MATCHED",
            "rule": "EXACT_REFERENCE_MATCH",
            "exception_reason": None,
            "matched_with": "a",
        },
        "stray-from-another-run": {
            "status": "UNMATCHED",
            "rule": None,
            "exception_reason": "MISSING_COUNTERPART",
            "matched_with": None,
        },
    }
    truth = {
        "a": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b"),
        "b": _truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "a"),
    }
    result = evaluate(*paths(decisions, truth))
    assert result["unexpected_decisions"] == 1
    assert result["unexpected_decision_ids"] == ["stray-from-another-run"]


def test_duplicate_truth_record_id_raises(tmp_path):
    truth_rows = [
        {"record_id": "a", **_truth_entry("UNMATCHED", "MISSING_COUNTERPART")},
        {"record_id": "a", **_truth_entry("UNMATCHED", "MISSING_COUNTERPART")},
    ]
    truth_path = _write(tmp_path, "truth.json", truth_rows)
    report_path = _write(tmp_path, "report.json", _report({}))
    with pytest.raises(ValueError):
        evaluate(report_path, truth_path)


def test_duplicate_decision_record_id_raises(tmp_path):
    report = {
        "decisions": [
            {
                "record_id": "a",
                "status": "UNMATCHED",
                "rule": None,
                "exception_reason": "MISSING_COUNTERPART",
                "matched_with": None,
            },
            {
                "record_id": "a",
                "status": "UNMATCHED",
                "rule": None,
                "exception_reason": "MISSING_COUNTERPART",
                "matched_with": None,
            },
        ]
    }
    report_path = _write(tmp_path, "report.json", report)
    truth_path = _write(
        tmp_path,
        "truth.json",
        [{"record_id": "a", **_truth_entry("UNMATCHED", "MISSING_COUNTERPART")}],
    )
    with pytest.raises(ValueError):
        evaluate(report_path, truth_path)


def test_non_reciprocal_truth_counterpart_raises(tmp_path):
    # a claims counterpart b, but b's own truth entry doesn't point back --
    # this is a corpus authoring bug, not a report bug, and must be caught.
    truth_rows = [
        {"record_id": "a", **_truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "b")},
        {"record_id": "b", **_truth_entry("MATCHED", "EXACT_REFERENCE_MATCH", "c")},
        {"record_id": "c", **_truth_entry("UNMATCHED", "MISSING_COUNTERPART")},
    ]
    truth_path = _write(tmp_path, "truth.json", truth_rows)
    report_path = _write(tmp_path, "report.json", _report({}))
    with pytest.raises(ValueError):
        evaluate(report_path, truth_path)


def test_insufficient_support_flagged_below_minimum(paths):
    decisions = {
        "a": {
            "status": "UNMATCHED",
            "rule": None,
            "exception_reason": "STALE_TIMESTAMP",
            "matched_with": None,
        }
    }
    truth = {"a": _truth_entry("UNMATCHED", "STALE_TIMESTAMP")}
    result = evaluate(*paths(decisions, truth))
    assert result["per_label"]["STALE_TIMESTAMP"]["insufficient_support"] is True


def test_missing_prediction_appears_in_confusion_matrix(paths):
    decisions = {}
    truth = {"a": _truth_entry("UNMATCHED", "STALE_TIMESTAMP")}
    result = evaluate(*paths(decisions, truth))
    assert result["label_only_accuracy"] == 0.0
    assert result["evaluation_records"] == 1
    assert result["confusion_matrix"]["STALE_TIMESTAMP"]["__MISSING__"] == 1
