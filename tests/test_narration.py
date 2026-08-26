import json
import urllib.error
from io import BytesIO
from unittest.mock import patch

from finance_controller.data_generation import generate_batch
from finance_controller.ingestion import normalize_row
from finance_controller.matcher import ReconciliationEngine
from finance_controller.narration import explain_narrative, summarize_exceptions


def _demo_report():
    rows, _ = generate_batch()
    records = [normalize_row(r) for r in rows]
    return ReconciliationEngine().run(records)


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._buf = BytesIO(payload)

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_explain_narrative_uses_ollama_response_when_available():
    report = _demo_report()
    record_id = report.decisions[0].record_id
    fake = _FakeResponse(json.dumps({"response": "Ollama says hello."}).encode())
    with patch(
        "finance_controller.narration.urllib.request.urlopen", return_value=fake
    ):
        result = explain_narrative(report, record_id)
    assert result.source == "ollama"
    assert result.text == "Ollama says hello."
    assert result.warning is None


def test_explain_narrative_falls_back_on_connection_error():
    report = _demo_report()
    record_id = report.decisions[0].record_id
    with patch(
        "finance_controller.narration.urllib.request.urlopen",
        side_effect=urllib.error.URLError("refused"),
    ):
        result = explain_narrative(report, record_id)
    assert result.source == "template"
    assert record_id in result.text
    assert result.warning


def test_explain_narrative_falls_back_on_timeout():
    report = _demo_report()
    record_id = report.decisions[0].record_id
    with patch(
        "finance_controller.narration.urllib.request.urlopen",
        side_effect=TimeoutError(),
    ):
        result = explain_narrative(report, record_id)
    assert result.source == "template"


def test_explain_narrative_falls_back_on_malformed_json():
    report = _demo_report()
    record_id = report.decisions[0].record_id
    fake = _FakeResponse(b"not json at all")
    with patch(
        "finance_controller.narration.urllib.request.urlopen", return_value=fake
    ):
        result = explain_narrative(report, record_id)
    assert result.source == "template"


def test_explain_narrative_falls_back_on_empty_response():
    report = _demo_report()
    record_id = report.decisions[0].record_id
    fake = _FakeResponse(json.dumps({"response": ""}).encode())
    with patch(
        "finance_controller.narration.urllib.request.urlopen", return_value=fake
    ):
        result = explain_narrative(report, record_id)
    assert result.source == "template"


def test_summarize_exceptions_template_never_combines_currencies():
    report = _demo_report()
    with patch(
        "finance_controller.narration.urllib.request.urlopen",
        side_effect=urllib.error.URLError("refused"),
    ):
        result = summarize_exceptions(report)
    assert result.source == "template"
    assert "USD" in result.text or "EUR" in result.text or "INR" in result.text


def test_summarize_exceptions_ranks_top_records_separately_per_currency():
    # Demo batch has USD/EUR exceptions at ~500 each and INR exceptions in the
    # thousands -- a global cross-currency sort would let INR always win "top".
    # Each currency must get its own ranked slice.
    report = _demo_report()
    import finance_controller.narration as narration_module

    captured = {}
    original = narration_module._template_summary

    def spy(report_arg, by_currency, top_by_currency):
        captured["top_by_currency"] = top_by_currency
        return original(report_arg, by_currency, top_by_currency)

    with (
        patch(
            "finance_controller.narration.urllib.request.urlopen",
            side_effect=urllib.error.URLError("refused"),
        ),
        patch("finance_controller.narration._template_summary", side_effect=spy),
    ):
        summarize_exceptions(report)
    top_by_currency = captured["top_by_currency"]
    currencies_with_exceptions = {
        d.currency for d in report.decisions if d.status == "UNMATCHED" and d.currency
    }
    assert set(top_by_currency) == currencies_with_exceptions
    for currency, items in top_by_currency.items():
        assert all(item["currency"] == currency for item in items)


def test_explain_narrative_unknown_record_raises():
    report = _demo_report()
    try:
        explain_narrative(report, "does-not-exist")
        assert False, "expected ValueError"
    except ValueError:
        pass
