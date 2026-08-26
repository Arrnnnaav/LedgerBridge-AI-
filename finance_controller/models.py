from dataclasses import asdict, dataclass, field
from typing import Any


REASONS = (
    "MISSING_COUNTERPART", "AMOUNT_MISMATCH", "DUPLICATE_REFERENCE",
    "AMBIGUOUS_MATCH", "CURRENCY_MISMATCH", "STALE_TIMESTAMP",
    "DESCRIPTION_TOO_FUZZY", "DATA_FORMAT_ERROR",
)


@dataclass(frozen=True)
class Record:
    record_id: str
    source_system: str
    reference_id: str
    amount: float
    currency: str
    posted_at: str
    description: str


@dataclass
class Decision:
    record_id: str
    status: str
    rule: str | None = None
    confidence: float | None = None
    matched_with: str | None = None
    exception_reason: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    amount: float | None = None
    currency: str | None = None
    severity: str | None = None
    recommended_action: str | None = None
    approval_required: bool = False
    stop_condition: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunReport:
    run_metadata: dict[str, Any]
    summary: dict[str, Any]
    exception_breakdown: dict[str, int]
    decisions: list[Decision]
    audit_trail: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_metadata": self.run_metadata,
            "summary": self.summary,
            "exception_breakdown": self.exception_breakdown,
            "decisions": [d.to_dict() for d in self.decisions],
            "audit_trail": self.audit_trail,
        }
