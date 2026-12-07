"""Data contracts for chemical swelling rules and membrane incompatibility sheets."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SwellBlockRule:
    """Rule governing polymer swelling, dissolution, or extractable failure."""

    rule_id: str
    polymer: str
    solvents: tuple[str, ...]
    severity: str  # DISSOLVE | DEGRADE | SWELL
    swell_ratio: float
    extractable_ppm: float
    replacement: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Serialize swell block rule."""
        return {
            "rule_id": self.rule_id,
            "polymer": self.polymer,
            "solvents": list(self.solvents),
            "severity": self.severity,
            "swell_ratio": self.swell_ratio,
            "extractable_ppm": self.extractable_ppm,
            "replacement": self.replacement,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SwellInhibitionItem:
    """Single blocked (polymer, solvent) chemical hazard item."""

    rule_id: str
    polymer: str
    solvent_code: str
    severity: str
    swell_ratio: float
    extractable_ppm: float
    replacement_polymer: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Serialize inhibition line item."""
        return {
            "rule_id": self.rule_id,
            "polymer": self.polymer,
            "solvent_code": self.solvent_code,
            "severity": self.severity,
            "swell_ratio": self.swell_ratio,
            "extractable_ppm": self.extractable_ppm,
            "replacement_polymer": self.replacement_polymer,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SwellInhibitionSheet:
    """Structured chemical incompatibility notice attached to rewritten queries."""

    dict_version: str
    config_hash: str
    has_hazard: bool
    items: tuple[SwellInhibitionItem, ...] = field(default_factory=tuple)
    blocked_polymers: tuple[str, ...] = field(default_factory=tuple)
    safe_replacements: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        """Serialize inhibition sheet."""
        return {
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "has_hazard": self.has_hazard,
            "items": [item.to_dict() for item in self.items],
            "blocked_polymers": list(self.blocked_polymers),
            "safe_replacements": list(self.safe_replacements),
        }


@dataclass(frozen=True)
class SwellBlockDecision:
    """Filtered rewrite candidate list paired with the generated swell inhibition sheet."""

    dict_version: str
    config_hash: str
    cache_hit: bool
    approved_candidate_ids: tuple[str, ...]
    blocked_candidate_ids: tuple[str, ...]
    inhibition_sheet: SwellInhibitionSheet

    def to_dict(self) -> dict[str, object]:
        """Serialize swell block decision."""
        return {
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "approved_candidate_ids": list(self.approved_candidate_ids),
            "blocked_candidate_ids": list(self.blocked_candidate_ids),
            "inhibition_sheet": self.inhibition_sheet.to_dict(),
        }
