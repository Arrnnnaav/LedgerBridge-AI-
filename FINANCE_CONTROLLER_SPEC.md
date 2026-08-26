# AI Finance Controller — Razorpay Buildathon Specification

## Objective

Close one finance-ops loop across a deterministic synthetic batch of at least 50 bank and ledger records. The system must match what it can explain, report measured coverage and accuracy, and list every unresolved item with a useful reason.

## Scope and principles

- Initial scope: bank-versus-ledger reconciliation.
- Financial decisions use deterministic rules; an LLM may only narrate structured results.
- All records follow the same pipeline. No cherry-picking or arbitrary tie-breaking.
- Ground truth is used only by the independent evaluator, never by the matcher.
- `data/heldout_v1/` is a sealed, specification-derived benchmark (SHA-256-hashed manifest, frozen before the matcher ever ran against it) — not independent real-world accuracy evidence, since the same person who wrote the matcher wrote its expected labels from the same spec. It demonstrates spec/implementation consistency on records not hard-coded into the conformance fixture the matcher was tuned against. Synthetic multi-seed testing is reported separately, labeled a robustness benchmark, never presented as accuracy against any external standard.

## Normalized record

```python
{
  "record_id": "unique_id",
  "source_system": "bank|ledger",
  "reference_id": "invoice_or_payment_reference",
  "amount": 1234.56,
  "currency": "INR|USD|EUR",
  "posted_at": "ISO-8601 UTC timestamp",
  "description": "normalized transaction description"
}
```

Structural rejects are counted as `data_quality_rejects`. Structurally valid records with unparseable values enter the eligible set and become `DATA_FORMAT_ERROR`.

## Matching contract

Passes run against remaining records in this order:

1. Exact reference: exactly one cross-source candidate with the same normalized reference and amount variance within 10%. Confidence `1.00`.
2. Amount/date: same currency, amount difference within `max(₹1.00, 0.5%)`, and posted date within three days. Confidence `0.90`.
3. Fuzzy description: same currency and amount tolerance, a date window of up to five days, plus normalized token similarity of at least `0.80`. Confidence `0.75`. The wider fuzzy window ensures date-shifted descriptions reach Pass 3 instead of being silently accepted by Pass 2.

After a successful match, both IDs are removed from every later pass. Multiple qualifying candidates produce `DUPLICATE_REFERENCE` in Pass 1 or `AMBIGUOUS_MATCH` in Pass 2/3; no candidate is selected.

If exactly one same-reference candidate exists but its amount differs by more than 10%, the pair is terminally classified as `AMOUNT_MISMATCH`. Duplicate-reference ambiguity takes precedence when several same-reference candidates exist.

Records unresolved after all three passes receive a near-miss classification against the globally closest opposite-source record (by amount), found once against a frozen candidate pool — never against a pool that shrinks as other records in the same batch are classified, which would make the result depend on iteration order. **If two or more candidates tie exactly on closest distance, the record is classified `AMBIGUOUS_MATCH`, not resolved to an arbitrary one of them.** The engine takes an explicit `source_pair` (default bank/ledger) and fails fast — raises, never silently drops — if given a record from outside that pair.

## Exception contract

- `MISSING_COUNTERPART`: no plausible opposite-source near miss.
- `AMOUNT_MISMATCH`: unique same-reference candidate exceeds the 10% sanity limit.
- `DUPLICATE_REFERENCE`: multiple same-reference candidates in Pass 1.
- `AMBIGUOUS_MATCH`: multiple candidates satisfy a later pass.
- `CURRENCY_MISMATCH`: closest otherwise-plausible candidate uses another currency.
- `STALE_TIMESTAMP`: same currency and amount, but outside the date window.
- `DESCRIPTION_TOO_FUZZY`: amount/date/currency fit, but description similarity is below threshold.
- `DATA_FORMAT_ERROR`: structural record accepted but normalization failed.

Every unresolved record receives exactly one code and evidence describing the failed condition.

Every exception also receives a severity, recommended action, approval requirement, and stop condition. Recommendations are advisory: the system never mutates source data or initiates a financial transaction automatically.

## Metrics

```text
record_match_rate = matched_records / eligible_records
pair_match_rate = matched_pairs / min(bank_records, ledger_records)
```

The report also includes matched pairs, unmatched records, rejects, pass counts, and exception counts. `processing_time_ms` is diagnostic only — real throughput comes from `scripts/benchmark_scale.py`, not a single small-batch run.

Monetary metrics are reported per currency under `monetary_metrics[CURRENCY]` — **never aggregated across currencies** — using `Decimal`/minor-unit arithmetic: `gross_record_value`, `matched_record_value`, `unresolved_record_value`, `record_value_coverage_rate` (both-sides), and `bank_gross_value`, `bank_matched_value`, `economic_cash_coverage_rate` (bank-side only, so one economic event booked on both sides isn't counted twice). `matched_record_value + unresolved_record_value == gross_record_value` holds exactly per currency. Records that fail normalization are excluded from every monetary total and listed under `monetary_exclusions`.

Every audit row — including `DATA_FORMAT_ERROR` rows — carries `raw_input_hash` (hashed before validation, so rejects and malformed rows stay part of run identity), `normalized_input_hash`, `config_hash`, `engine_hash` (hash of the matcher implementation itself), `rule_version`, `schema_version`, and `run_id`.

`evaluate.py` reports, against whichever truth corpus it's pointed at: strict record accuracy (status + label + counterpart), label-only accuracy, reciprocal pair precision/recall/F1 (a pair counts only if both decisions point back at each other), per-label precision/recall/F1/support with an `insufficient_support` flag below 8 samples, macro-F1, a confusion matrix, and the corpus's manifest hash.

## Demo acceptance criteria

- `python main.py --demo` works after documented dependency installation.
- The generated batch contains more than 50 records and is stable with seed `42`.
- Output visibly includes match rate, denominator, exceptions, processing time (diagnostic only), and rule-level audit evidence. Real throughput comes from `scripts/benchmark_scale.py`'s committed artifact, not demo output.
- JSON and CSV exports are available.
- `python main.py --demo --explain RECORD_ID` explains one decision and its safety gate; `--natural` adds narration (Ollama if running, deterministic template fallback otherwise — never a hard failure).
- `python main.py --demo --dashboard report.html` produces a self-contained, escaped, offline HTML dashboard.
- Tests cover all passes, exception paths, pair removal, determinism (including across different `PYTHONHASHSEED` values), tie-break-to-`AMBIGUOUS_MATCH`, currency-safe metric invariants, audit-hash completeness, and evaluator pair/label correctness.

## Multi-source reconciliation (Razorpay settlement)

Extends the two-way pipeline with a third source without altering the core matching contract:

- **razorpay ↔ ledger (1:1)**: the identical 3-pass matcher, called with `source_pair=("razorpay", "ledger")`. `source_pair` fails fast on any record outside the pair, so a stray bank row can never become an accidental candidate here.
- **razorpay settlement batch ↔ bank credit (many:1)**: settlements grouped by `(payout_id, currency)`, summed in `Decimal`, matched to a bank credit by exact payout-reference match first, then unique amount/date tolerance (same `max(₹1.00, 0.5%)` formula, 3-day window) if no reference match exists. A bank credit consumed by one batch is removed from the candidate pool for every later batch.
  - `SETTLEMENT_BATCH_MATCH`: success rule.
  - `PAYOUT_MISSING`: no reference or tolerance candidate at all.
  - `PAYOUT_AMOUNT_MISMATCH`: unique reference candidate, amount outside tolerance.
  - `PAYOUT_AMBIGUOUS`: multiple candidates (by reference or by tolerance).

These new codes live in a separate `SettlementReport` section (`ReconciliationLink` records, not `Decision`s) — the core 8-code `REASONS` taxonomy is untouched. `engine_hash` covers both `matcher.py` and `settlement_matcher.py` (a sorted manifest of both files' bytes), so the audit trail attests to the full rule set actually in the codebase, not just the pairwise matcher.
