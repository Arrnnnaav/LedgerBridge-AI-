# Implementation Details

## Structure

```text
main.py
evaluate.py                     independent evaluator: pair-level, per-label, confusion matrix
finance_controller/
  models.py                     records, decisions, reports
  data_generation.py            conformance fixture (fixed per-category counts) -- not accuracy evidence
  benchmark_generation.py       procedural population for the synthetic robustness benchmark
  ingestion.py                  loading, validation, normalization, raw-input hashing
  matcher.py                    indexed 3-pass matcher, currency-safe metrics, audit hashing
  settlement_matcher.py         three-way: razorpay<->ledger (1:1) + payout batch<->bank (many:1)
  three_way_demo.py             small hand-designed dataset covering every batch outcome
  reporting.py                  merges ingestion-level outcomes (rejects, format errors) into a report
  narration.py                  Ollama narration with deterministic template fallback
  dashboard.py                  self-contained, escaped HTML dashboard
  metrics.py                    terminal report printing and JSON/CSV export
scripts/
  author_heldout_v1.py          one-time authoring script for the sealed benchmark corpus
  run_multiseed_eval.py         synthetic robustness benchmark (many seeds, procedural data)
  benchmark_scale.py            reproducible 1k/10k/100k + dense-adversarial timing
data/
  heldout_v1/                   sealed, specification-derived benchmark (not real-world accuracy evidence)
tests/
  test_pipeline.py
  test_cli.py
  test_evaluate.py
  test_narration.py
  test_dashboard.py
  test_settlement_matcher.py
```

## Defaults

- Seed: `42`
- Generated records: 77 total, including deliberately unresolved cases (conformance fixture)
- Supported currencies: INR, USD, EUR
- Pass 1 amount sanity limit: 10%
- Pass 2/3 amount tolerance: `max(1.00, 0.5% of amount)`
- Date window: 3 days for Pass 2; 5 days for Pass 3
- Fuzzy algorithm: token-set similarity normalized to `0.0–1.0`
- Minimum support for a reliable per-label evaluator metric: 8 samples (below this, `insufficient_support: true`)

## Ground truth and accuracy evidence

Two separate corpora, with different purposes, never conflated:

- `data/ground_truth.json` (written by `--demo`) is `data_generation.py`'s fixed conformance fixture. It is useful for regression tests and the demo walkthrough, but its accuracy numbers are **not** independent evidence — the matcher's tolerances were built against this exact fixture.
- `data/heldout_v1/` is a **specification-derived benchmark** — not independent real-world accuracy evidence, since the same person who wrote the matcher also wrote these expected labels from the same spec. Every case's scenario and expected label were decided by direct reasoning about the published matching contract (`scripts/author_heldout_v1.py`), not by running the generator or the matcher. It was frozen (file hashes recorded in `manifest.json`) before the matcher ever ran against it or any rule was tuned against it. That release-candidate stage has since been reached and the corpus deliberately evaluated once (`heldout_report.json`, committed) — it is not to be re-tuned against retroactively. What it demonstrates: spec/implementation consistency on records not hard-coded into the conformance fixture the matcher was tuned against.

`scripts/run_multiseed_eval.py` adds a third, explicitly-labeled category: a *synthetic robustness benchmark* over many procedurally-generated seeds, reporting mean ± stdev accuracy. This measures robustness under randomized (occasionally colliding) conditions, not independent accuracy — the label distinction is preserved in every place these numbers are reported.

`evaluate.py` accepts either corpus (same truth schema: `expected_status`, `expected_label`, `expected_counterpart`, optional `cluster_id`) and computes strict/label-only accuracy, reciprocal pair precision/recall/F1, per-label precision/recall/F1/support, macro-F1, and a confusion matrix, independently of the matcher.

## Verification cases

The tests cover exact matches, amount mismatches, duplicate references, tolerance matches, fuzzy matches, currency mismatches, stale timestamps, fuzzy failures, missing counterparts, malformed values, ambiguous candidates (including an exact closest-distance tie, which resolves to `AMBIGUOUS_MATCH` rather than an arbitrary pick), pair removal, deterministic output (including across different `PYTHONHASHSEED` process runs — a regression test for a real ordering bug found during hardening: the near-miss classification pool must be frozen before classification starts, not mutated as records are classified), currency-safe monetary-metric invariants, complete audit-hash coverage (including `DATA_FORMAT_ERROR` rows), `source_pair` fail-fast behavior, evaluator pair/label/reciprocal-counterpart correctness, narration fallback behavior (mocked HTTP — no live model required), and dashboard HTML-escaping.

## Design constraints

The matcher is pure, deterministic, and indexed (reference-keyed lookup for Pass 1; amount-sorted, bisect-queried ranges for Passes 2/3 and final classification — not a full active-set scan per record). Every run carries a raw-input hash (computed before validation, so rejects and malformed rows stay part of run identity), a normalized-input hash, a configuration hash, an `engine_hash` (hash of the matcher implementation itself), a rule version, a schema version, and a run ID — attached to every audit row, with no exceptions for format-error rows. Every unresolved record is represented in both the summary counts and the detailed exception export. Recommendations are gated and advisory; narration is read-only and never influences a decision; no source or payment mutation is performed.
