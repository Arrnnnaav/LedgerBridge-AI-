from finance_controller.dashboard import build_dashboard
from finance_controller.data_generation import generate_batch
from finance_controller.ingestion import normalize_row
from finance_controller.matcher import ReconciliationEngine
from finance_controller.narration import NarrationResult


def _demo_report():
    rows, _ = generate_batch()
    records = [normalize_row(r) for r in rows]
    return ReconciliationEngine().run(records)


def test_dashboard_renders_without_error_and_contains_kpis():
    report = _demo_report()
    html = build_dashboard(report)
    assert "<html>" in html
    assert "record match rate" in html
    assert "Content-Security-Policy" in html


def test_dashboard_escapes_hostile_description():
    report = _demo_report()
    unresolved = next(d for d in report.decisions if d.status == "UNMATCHED")
    unresolved.evidence = {"note": "<script>alert(1)</script>"}
    html = build_dashboard(report)
    assert "<script>alert(1)</script>" not in html


def test_dashboard_escapes_hostile_exception_reason_and_action():
    report = _demo_report()
    for d in report.decisions:
        if d.status == "UNMATCHED":
            d.recommended_action = '"><img src=x onerror=alert(1)>'
            break
    html = build_dashboard(report)
    assert "<img src=x onerror=alert(1)>" not in html


def test_dashboard_handles_missing_optional_values():
    report = _demo_report()
    report.summary["monetary_exclusions"] = []
    html = build_dashboard(report, narration=None)
    assert "<html>" in html


def test_dashboard_includes_escaped_narration():
    report = _demo_report()
    hostile = NarrationResult(
        text="<b>bold</b> claim", source="template", model="none", warning=None
    )
    html = build_dashboard(report, narration=hostile)
    assert "<b>bold</b>" not in html
    assert "&lt;b&gt;bold&lt;/b&gt;" in html


def test_dashboard_handles_unicode_description():
    report = _demo_report()
    unresolved = next(d for d in report.decisions if d.status == "UNMATCHED")
    unresolved.evidence = {"note": "पेमेंट रसीद — café résumé"}
    html = build_dashboard(report)
    assert "café résumé" in html
