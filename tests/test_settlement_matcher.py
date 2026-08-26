from finance_controller.settlement_matcher import reconcile_three_way

ANCHOR = "2026-04-01T09:00:00+00:00"


def _row(
    record_id, source, reference, amount, currency, day, description, payout_id=None
):
    row = {
        "record_id": record_id,
        "source_system": source,
        "reference_id": reference,
        "amount": f"{amount:.2f}",
        "currency": currency,
        "posted_at": day,
        "description": description,
    }
    if payout_id is not None:
        row["payout_id"] = payout_id
    return row


def test_leg_a_razorpay_ledger_one_to_one_match():
    ledger = [_row("l1", "ledger", "RP-INV-1", 500, "INR", ANCHOR, "SETTLEMENT")]
    razorpay = [
        _row(
            "r1",
            "razorpay",
            "RP-INV-1",
            500,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAY-001",
        )
    ]
    bank = []
    report = reconcile_three_way(bank, ledger, razorpay)
    decisions = {d.record_id: d for d in report.razorpay_ledger.decisions}
    assert decisions["r1"].status == "MATCHED"
    assert decisions["r1"].rule == "EXACT_REFERENCE_MATCH"
    assert decisions["l1"].matched_with == "r1"


def test_leg_a_never_lets_bank_records_in():
    # source_pair=("razorpay","ledger") must fail fast if a bank row leaks in
    # -- this is exactly the cross-contamination bug the design guards against.
    ledger = [_row("l1", "ledger", "X", 500, "INR", ANCHOR, "SETTLEMENT")]
    razorpay = [
        _row(
            "r1", "razorpay", "X", 500, "INR", ANCHOR, "SETTLEMENT", payout_id="PAY-001"
        )
    ]
    bank = [_row("b1", "bank", "X", 500, "INR", ANCHOR, "SETTLEMENT")]
    # reconcile_three_way itself must not accidentally feed bank rows into leg A.
    report = reconcile_three_way(bank, ledger, razorpay)
    decisions = {d.record_id: d for d in report.razorpay_ledger.decisions}
    assert "b1" not in decisions


def test_leg_b_batch_matches_bank_via_reference():
    # Three settlements in one payout batch, referenced exactly by the bank credit.
    razorpay = [
        _row(
            f"s{i}",
            "razorpay",
            f"RP-REF-{i}",
            300,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-A",
        )
        for i in range(3)
    ]
    bank = [_row("b1", "bank", "PAYOUT-A", 900, "INR", ANCHOR, "PAYOUT CREDIT")]
    report = reconcile_three_way(bank, [], razorpay)
    assert report.batch_summary["matched_batches"] == 1
    link = report.batch_links[0]
    assert link.status == "MATCHED"
    assert link.rule == "SETTLEMENT_BATCH_MATCH"
    assert link.right_ids == ["b1"]
    assert set(link.left_ids) == {"s0", "s1", "s2"}


def test_leg_b_batch_matches_bank_via_amount_date_fallback_when_no_reference():
    razorpay = [
        _row(
            f"s{i}",
            "razorpay",
            f"RP-REF-{i}",
            300,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-B",
        )
        for i in range(3)
    ]
    bank = [_row("b1", "bank", "UNRELATED-REF", 900, "INR", ANCHOR, "PAYOUT CREDIT")]
    report = reconcile_three_way(bank, [], razorpay)
    link = report.batch_links[0]
    assert link.status == "MATCHED"
    assert link.evidence["match_path"] == "amount_date"


def test_leg_b_amount_mismatch_when_unique_reference_candidate_out_of_tolerance():
    razorpay = [
        _row(
            "s1",
            "razorpay",
            "RP-1",
            900,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-C",
        )
    ]
    bank = [
        _row("b1", "bank", "PAYOUT-C", 500, "INR", ANCHOR, "PAYOUT CREDIT")
    ]  # far off
    report = reconcile_three_way(bank, [], razorpay)
    link = report.batch_links[0]
    assert link.status == "UNMATCHED"
    assert link.exception_reason == "PAYOUT_AMOUNT_MISMATCH"
    assert link.evidence["severity"] == "HIGH"


def test_leg_b_missing_when_no_candidate_at_all():
    razorpay = [
        _row(
            "s1",
            "razorpay",
            "RP-1",
            900,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-D",
        )
    ]
    report = reconcile_three_way([], [], razorpay)
    link = report.batch_links[0]
    assert link.status == "UNMATCHED"
    assert link.exception_reason == "PAYOUT_MISSING"


def test_leg_b_ambiguous_when_multiple_reference_candidates():
    razorpay = [
        _row(
            "s1",
            "razorpay",
            "RP-1",
            900,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-E",
        )
    ]
    bank = [
        _row("b1", "bank", "PAYOUT-E", 900, "INR", ANCHOR, "PAYOUT CREDIT"),
        _row("b2", "bank", "PAYOUT-E", 900, "INR", ANCHOR, "PAYOUT CREDIT DUPLICATE"),
    ]
    report = reconcile_three_way(bank, [], razorpay)
    link = report.batch_links[0]
    assert link.status == "UNMATCHED"
    assert link.exception_reason == "PAYOUT_AMBIGUOUS"


def test_leg_b_bank_record_consumed_by_one_batch_not_reused():
    # Two payout batches both plausibly matching the same single bank record --
    # only the first (deterministic payout_id order) may consume it.
    razorpay = [
        _row(
            "s1",
            "razorpay",
            "RP-1",
            500,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-F1",
        )
    ] + [
        _row(
            "s2",
            "razorpay",
            "RP-2",
            500,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-F2",
        )
    ]
    bank = [_row("b1", "bank", "PAYOUT-F1", 500, "INR", ANCHOR, "PAYOUT CREDIT")]
    report = reconcile_three_way(bank, [], razorpay)
    statuses = {tuple(link.left_ids): link.status for link in report.batch_links}
    matched_count = sum(link.status == "MATCHED" for link in report.batch_links)
    assert matched_count == 1  # only one batch can consume the single bank record


def test_batches_grouped_by_payout_id_and_currency_independently():
    razorpay = [
        _row(
            "s1",
            "razorpay",
            "RP-1",
            200,
            "INR",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-G",
        ),
        _row(
            "s2",
            "razorpay",
            "RP-2",
            300,
            "USD",
            ANCHOR,
            "SETTLEMENT",
            payout_id="PAYOUT-G",
        ),
    ]
    bank = [
        _row("b1", "bank", "PAYOUT-G", 200, "INR", ANCHOR, "PAYOUT CREDIT"),
        _row("b2", "bank", "PAYOUT-G", 300, "USD", ANCHOR, "PAYOUT CREDIT"),
    ]
    report = reconcile_three_way(bank, [], razorpay)
    assert report.batch_summary["total_batches"] == 2
    assert report.batch_summary["matched_batches"] == 2
