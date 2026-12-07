"""Service facade for shifted-softmax SKU scoring and Helmholtz energy OOD gating."""

from __future__ import annotations

from typing import Any, Sequence

from membrane_filter_query.acid_swell_blocker.contracts import SwellBlockDecision
from membrane_filter_query.polymer_compat_norm.contracts import PolymerCompatResult
from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult
from membrane_filter_query.solvent_alias_net.contracts import AliasExpansionResult

from .contracts import MembraneSkuSpec, RankScoreResult
from .filtrate_ranker import FiltrateRanker, compute_helmholtz_energy, stable_softmax


def parse_sku_catalog(raw_skus: Sequence[dict[str, Any]]) -> list[MembraneSkuSpec]:
    """Parse SKU catalog records from sample_data/membrane_skus.json."""
    parsed: list[MembraneSkuSpec] = []
    for item in raw_skus:
        parsed.append(
            MembraneSkuSpec(
                sku_id=str(item["sku_id"]),
                title=str(item["title"]),
                polymer=str(item["polymer"]).upper(),
                hydrophilicity=str(item["hydrophilicity"]).upper(),
                pore_um=float(item["pore_um"]),
                diameter_mm=float(item["diameter_mm"]),
                sterile=bool(item["sterile"]),
                solvent_ratings=tuple(str(s).upper() for s in item.get("solvent_ratings", [])),
                stock_status=str(item.get("stock_status", "IN_STOCK")),
                base_prior=float(item.get("base_prior", 1.0)),
            )
        )
    return parsed


class FiltrateRankScorerService:
    """Provides stabilized probability ranking and OOD rejection for membrane filter search."""

    def __init__(
        self,
        catalog: Sequence[MembraneSkuSpec],
        temperature: float = 0.65,
        ood_energy_threshold: float = 0.45,
        min_membrane_signal: float = 0.25,
        sterile_boundary_um: float = 0.22,
    ) -> None:
        self._ranker = FiltrateRanker(
            catalog=catalog,
            temperature=temperature,
            ood_energy_threshold=ood_energy_threshold,
            min_membrane_signal=min_membrane_signal,
            sterile_boundary_um=sterile_boundary_um,
        )

    @classmethod
    def from_config(
        cls,
        raw_skus: Sequence[dict[str, Any]],
        policy_cfg: dict[str, Any],
    ) -> "FiltrateRankScorerService":
        """Build scorer service from catalog records and filter_policies.json."""
        return cls(
            catalog=parse_sku_catalog(raw_skus),
            temperature=float(policy_cfg.get("softmax_temperature", 0.65)),
            ood_energy_threshold=float(policy_cfg.get("ood_energy_threshold", 0.45)),
            min_membrane_signal=float(policy_cfg.get("min_membrane_signal", 0.25)),
            sterile_boundary_um=float(policy_cfg.get("sterile_threshold_um", 0.22)),
        )

    @property
    def catalog(self) -> tuple[MembraneSkuSpec, ...]:
        """Expose the parsed SKU index catalog."""
        return self._ranker.catalog

    def score_and_rank(
        self,
        tokens: PoreTokenResult,
        compat: PolymerCompatResult,
        expansion: AliasExpansionResult,
        swell: SwellBlockDecision,
        top_k: int = 5,
        banned_polymers: tuple[str, ...] | list[str] | None = None,
        replacement_polymers: tuple[str, ...] | list[str] | None = None,
        recall_polymers: tuple[str, ...] | list[str] | None = None,
        dict_version: str | None = None,
        config_hash: str | None = None,
    ) -> RankScoreResult:
        """Rank compatible filter SKUs or reject OOD non-membrane queries."""
        return self._ranker.rank(
            tokens,
            compat,
            expansion,
            swell,
            top_k=top_k,
            banned_polymers=banned_polymers,
            replacement_polymers=replacement_polymers,
            recall_polymers=recall_polymers,
            dict_version=dict_version,
            config_hash=config_hash,
        )

    def calibrate_logits(self, logits: Sequence[float], temperature: float | None = None) -> list[float]:
        """Expose max-shifted Softmax directly for diagnostics and unit verification."""
        temp = self._ranker.temperature if temperature is None else temperature
        return stable_softmax(logits, temperature=temp)

    def evaluate_energy(self, logits: Sequence[float], temperature: float | None = None) -> float:
        """Expose Helmholtz free energy calculation for OOD threshold verification."""
        temp = self._ranker.temperature if temperature is None else temperature
        return compute_helmholtz_energy(logits, temperature=temp)
