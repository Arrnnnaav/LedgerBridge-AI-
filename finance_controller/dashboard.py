"""Single self-contained offline HTML dashboard rendered from a RunReport.
No external assets, no scripts -- inline CSS/SVG only. Every report-derived
or user-controlled string (descriptions come from CSV input) is passed
through html.escape() before being placed in the page; a restrictive CSP
meta tag is defense in depth on top of that.
"""

import json
from html import escape

from .models import RunReport
from .narration import NarrationResult

_SEVERITY_COLOR = {"HIGH": "#b3261e", "MEDIUM": "#8a6d00", "LOW": "#1b5e20"}

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'"
)


def _bar(label: str, value: int, max_value: int, color: str) -> str:
    width = round((value / max_value) * 100, 2) if max_value else 0
    return (
        f'<div class="bar-row"><span class="bar-label">{escape(str(label))}</span>'
        f'<svg width="100%" height="14" class="bar-track"><rect width="{width}%" height="14" fill="{color}"></rect></svg>'
        f'<span class="bar-value">{value}</span></div>'
    )


def build_dashboard(report: RunReport, narration: NarrationResult | None = None) -> str:
    s = report.summary
    meta = report.run_metadata
    monetary_rows = "".join(
        f"<tr><td>{escape(currency)}</td><td>{escape(m['gross_record_value'])}</td>"
        f"<td>{escape(m['matched_record_value'])}</td><td>{escape(m['unresolved_record_value'])}</td>"
        f"<td>{m['record_value_coverage_rate']:.1%}</td><td>{m['economic_cash_coverage_rate']:.1%}</td></tr>"
        for currency, m in s["monetary_metrics"].items()
    )
    max_rule = max(s["matches_by_rule"].values(), default=0)
    rule_bars = "".join(
        _bar(rule, count, max_rule, "#2e7d32")
        for rule, count in s["matches_by_rule"].items()
    )
    max_exc = max(report.exception_breakdown.values(), default=0)
    exception_bars = "".join(
        _bar(reason, count, max_exc, "#8a6d00")
        for reason, count in report.exception_breakdown.items()
    )

    unresolved_rows = "".join(
        f"<tr><td>{escape(d.record_id)}</td><td>{escape(d.exception_reason or '')}</td>"
        f'<td style="color:{_SEVERITY_COLOR.get(d.severity, "#333")}">{escape(d.severity or "")}</td>'
        f"<td>{escape(d.recommended_action or '')}</td><td>{'yes' if d.approval_required else 'no'}</td>"
        f'<td class="meta">{escape(json.dumps(d.evidence, sort_keys=True, ensure_ascii=False))}</td></tr>'
        for d in report.decisions
        if d.status == "UNMATCHED"
    )

    exclusions = s.get("monetary_exclusions") or []
    exclusions_rows = "".join(
        f"<tr><td>{escape(str(e.get('record_id', '')))}</td><td>{escape(str(e.get('raw_amount', '')))}</td>"
        f"<td>{escape(str(e.get('error', '')))}</td></tr>"
        for e in exclusions
    )

    narration_html = ""
    if narration is not None:
        narration_html = (
            f'<section><h2>Narration</h2><p class="narration-source">source: '
            f"{escape(narration.source)} ({escape(narration.model)})"
            f"{' — ' + escape(narration.warning) if narration.warning else ''}</p>"
            f"<p>{escape(narration.text)}</p></section>"
        )

    evaluation = s.get("evaluation")
    evaluation_html = ""
    if evaluation:
        evaluation_html = (
            f"<section><h2>Evaluation provenance</h2>"
            f"<p>corpus: {escape(str(evaluation.get('corpus', '')))} "
            f"(manifest hash {escape(str(evaluation.get('corpus_manifest_hash', ''))[:16])}...)</p>"
            f"<p>strict record accuracy: {evaluation.get('strict_record_accuracy')} · "
            f"pair F1: {evaluation.get('pair_f1')} · macro F1: {evaluation.get('macro_f1')}</p></section>"
        )

    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<title>AI Finance Controller — Reconciliation Dashboard</title>
<style>
body {{ font-family: -apple-system, Segoe UI, sans-serif; margin: 2rem; color: #1a1a1a; background: #fafafa; }}
h1 {{ font-size: 1.4rem; }} h2 {{ font-size: 1.1rem; margin-top: 2rem; }}
table {{ border-collapse: collapse; width: 100%; margin-top: 0.5rem; }}
td, th {{ border: 1px solid #ddd; padding: 4px 8px; text-align: left; font-size: 0.9rem; }}
.bar-row {{ display: grid; grid-template-columns: 220px 1fr 50px; align-items: center; gap: 8px; margin: 4px 0; }}
.bar-track {{ background: #eee; }}
.kpi {{ display: inline-block; margin-right: 2rem; }}
.kpi b {{ display: block; font-size: 1.3rem; }}
.narration-source {{ font-size: 0.8rem; color: #666; }}
.meta {{ font-size: 0.75rem; color: #888; word-break: break-all; }}
</style></head>
<body>
<h1>AI Finance Controller — Reconciliation Dashboard</h1>
<div>
  <div class="kpi"><b>{s["record_match_rate"]:.1%}</b>record match rate</div>
  <div class="kpi"><b>{s["pair_match_rate"]:.1%}</b>pair match rate</div>
  <div class="kpi"><b>{s["matched_pairs"]}</b>matched pairs</div>
  <div class="kpi"><b>{s["eligible_records"]}</b>eligible records</div>
</div>

<section><h2>Monetary metrics by currency (never aggregated)</h2>
<table><tr><th>Currency</th><th>Gross</th><th>Matched</th><th>Unresolved</th>
<th>Record-value coverage</th><th>Economic cash coverage</th></tr>{monetary_rows}</table>
{f"<h3>Monetary exclusions (format errors)</h3><table><tr><th>Record</th><th>Raw amount</th><th>Error</th></tr>{exclusions_rows}</table>" if exclusions else ""}
</section>

<section><h2>Matches by rule</h2>{rule_bars}</section>
<section><h2>Exceptions</h2>{exception_bars}</section>

<section><h2>Unresolved records</h2>
<table><tr><th>Record</th><th>Reason</th><th>Severity</th><th>Recommended action</th><th>Approval required</th><th>Evidence</th></tr>
{unresolved_rows}</table></section>

{evaluation_html}
{narration_html}

<section><h2>Audit</h2>
<p class="meta">run_id: {escape(str(meta.get("run_id", "")))} · schema_version: {escape(str(meta.get("schema_version", "")))} ·
rule_version: {escape(str(meta.get("rule_version", "")))}<br>
engine_hash: {escape(str(meta.get("engine_hash", "")))}<br>
config_hash: {escape(str(meta.get("config_hash", "")))}<br>
normalized_input_hash: {escape(str(meta.get("normalized_input_hash", "")))}<br>
raw_input_hash: {escape(str(meta.get("raw_input_hash", "")))}</p>
</section>
</body></html>"""
