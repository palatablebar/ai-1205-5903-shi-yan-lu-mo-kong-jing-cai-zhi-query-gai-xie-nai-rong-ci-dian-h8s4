"""Data contracts for polymer-solvent compatibility rules and normalized decisions."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CompatRule:
    """Explicitly prioritized polymer-vs-solvent compatibility rule."""

    rule_id: str
    priority: int
    specificity: int
    polymer: str
    solvent_class: str
    verdict: str  # COMPATIBLE | CONDITIONAL | FORBIDDEN
    recommended_polymer: str
    rationale: str

    def sort_key(self) -> tuple[int, int, int, str]:
        """Deterministic total-order precedence key invariant to input list order."""
        poly_exact = 1 if self.polymer != "*" else 0
        solv_exact = 1 if self.solvent_class != "*" else 0
        return (-self.priority, -self.specificity, -(poly_exact + solv_exact), self.rule_id)

    def to_dict(self) -> dict[str, object]:
        """Serialize compatibility rule."""
        return {
            "rule_id": self.rule_id,
            "priority": self.priority,
            "specificity": self.specificity,
            "polymer": self.polymer,
            "solvent_class": self.solvent_class,
            "verdict": self.verdict,
            "recommended_polymer": self.recommended_polymer,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class SolventChemicalProfile:
    """Classified solvent entity mapped to chemical family and hazard flags."""

    solvent_code: str
    solvent_class: str
    corrosive_acid: bool
    polar_aprotic: bool
    ketone_or_ester: bool


@dataclass(frozen=True)
class CompatVerdict:
    """Single rule verdict for one (polymer, solvent) pair."""

    polymer: str
    solvent_code: str
    solvent_class: str
    verdict: str
    matched_rule_id: str
    matched_priority: int
    recommended_polymer: str
    rationale: str

    def to_dict(self) -> dict[str, object]:
        """Serialize verdict entry."""
        return {
            "polymer": self.polymer,
            "solvent_code": self.solvent_code,
            "solvent_class": self.solvent_class,
            "verdict": self.verdict,
            "matched_rule_id": self.matched_rule_id,
            "matched_priority": self.matched_priority,
            "recommended_polymer": self.recommended_polymer,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class PolymerCompatResult:
    """Aggregated compatibility normalization output across query polymers and solvents."""

    requested_polymers: tuple[str, ...]
    solvents: tuple[str, ...]
    solvent_classes: tuple[str, ...]
    verdicts: tuple[CompatVerdict, ...] = field(default_factory=tuple)
    overall_verdict: str = "COMPATIBLE"
    normalized_polymers: tuple[str, ...] = field(default_factory=tuple)
    forbidden_polymers: tuple[str, ...] = field(default_factory=tuple)
    has_unknown_solvent: bool = False
    dict_version: str | None = None
    config_hash: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize aggregated compatibility result."""
        return {
            "requested_polymers": list(self.requested_polymers),
            "solvents": list(self.solvents),
            "solvent_classes": list(self.solvent_classes),
            "verdicts": [v.to_dict() for v in self.verdicts],
            "overall_verdict": self.overall_verdict,
            "normalized_polymers": list(self.normalized_polymers),
            "forbidden_polymers": list(self.forbidden_polymers),
            "has_unknown_solvent": self.has_unknown_solvent,
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
        }
