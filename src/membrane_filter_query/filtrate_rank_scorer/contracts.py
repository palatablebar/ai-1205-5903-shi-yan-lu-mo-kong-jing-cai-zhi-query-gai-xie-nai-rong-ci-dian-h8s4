"""Data contracts for membrane SKU specifications, ranked candidates, and OOD gating."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MembraneSkuSpec:
    """Catalog specification for a laboratory membrane filter SKU."""

    sku_id: str
    title: str
    polymer: str
    hydrophilicity: str
    pore_um: float
    diameter_mm: float
    sterile: bool
    solvent_ratings: tuple[str, ...]
    stock_status: str
    base_prior: float

    def to_dict(self) -> dict[str, object]:
        """Serialize SKU specification."""
        return {
            "sku_id": self.sku_id,
            "title": self.title,
            "polymer": self.polymer,
            "hydrophilicity": self.hydrophilicity,
            "pore_um": self.pore_um,
            "diameter_mm": self.diameter_mm,
            "sterile": self.sterile,
            "solvent_ratings": list(self.solvent_ratings),
            "stock_status": self.stock_status,
            "base_prior": self.base_prior,
        }


@dataclass(frozen=True)
class RankedMembraneSku:
    """Single scored and probability-calibrated membrane filter SKU."""

    rank: int
    sku_id: str
    title: str
    polymer: str
    pore_um: float
    diameter_mm: float
    raw_logit: float
    probability: float
    match_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize ranked SKU entry."""
        return {
            "rank": self.rank,
            "sku_id": self.sku_id,
            "title": self.title,
            "polymer": self.polymer,
            "pore_um": self.pore_um,
            "diameter_mm": self.diameter_mm,
            "raw_logit": round(self.raw_logit, 4),
            "probability": round(self.probability, 6),
            "match_reasons": list(self.match_reasons),
        }


@dataclass(frozen=True)
class RankScoreResult:
    """Ranking and energy-OOD gating result for a rewritten filter query."""

    is_ood: bool
    ood_reason: str | None
    energy_score: float
    energy_threshold: float
    membrane_signal_score: float
    temperature: float
    ranked_skus: tuple[RankedMembraneSku, ...] = field(default_factory=tuple)
    sterile_boundary_um: float = 0.22
    banned_polymers: tuple[str, ...] = field(default_factory=tuple)
    replacement_polymers: tuple[str, ...] = field(default_factory=tuple)
    recall_polymers: tuple[str, ...] = field(default_factory=tuple)
    recalled_sku_ids: tuple[str, ...] = field(default_factory=tuple)
    recall_expansion_triggered: bool = False
    dict_version: str | None = None
    config_hash: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize ranking result."""
        return {
            "is_ood": self.is_ood,
            "ood_reason": self.ood_reason,
            "energy_score": round(self.energy_score, 4),
            "energy_threshold": round(self.energy_threshold, 4),
            "membrane_signal_score": round(self.membrane_signal_score, 4),
            "temperature": round(self.temperature, 4),
            "ranked_skus": [item.to_dict() for item in self.ranked_skus],
            "sterile_boundary_um": self.sterile_boundary_um,
            "banned_polymers": list(self.banned_polymers),
            "replacement_polymers": list(self.replacement_polymers),
            "recall_polymers": list(self.recall_polymers),
            "recalled_sku_ids": list(self.recalled_sku_ids),
            "recall_expansion_triggered": self.recall_expansion_triggered,
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
        }
