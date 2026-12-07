"""Shifted-softmax probability calibration and Helmholtz energy OOD detector."""

from __future__ import annotations

import math
from typing import Sequence

from membrane_filter_query.acid_swell_blocker.contracts import SwellBlockDecision
from membrane_filter_query.polymer_compat_norm.contracts import PolymerCompatResult
from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult
from membrane_filter_query.solvent_alias_net.contracts import AliasExpansionResult

from .contracts import MembraneSkuSpec, RankedMembraneSku, RankScoreResult


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute max-shifted Softmax so extreme +/-500+ logits never overflow or produce NaN."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [float(x) / temperature for x in logits]
    max_val = max(scaled)
    # Subtracting local extremum guarantees exponents <= 0.
    exps = [math.exp(v - max_val) for v in scaled]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [e / denom for e in exps]


def compute_helmholtz_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute numerically stable free energy E(x) = -T * log(sum(exp(l_i / T)))."""
    if not logits:
        return 10.0
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [float(x) / temperature for x in logits]
    max_val = max(scaled)
    sum_shifted = sum(math.exp(v - max_val) for v in scaled)
    lse = max_val + math.log(max(sum_shifted, 1e-300))
    return -temperature * lse


class FiltrateRanker:
    """Scores membrane SKUs using chemical safety, pore alignment, and energy OOD gating."""

    def __init__(
        self,
        catalog: Sequence[MembraneSkuSpec],
        temperature: float = 0.65,
        ood_energy_threshold: float = 0.45,
        min_membrane_signal: float = 0.25,
        sterile_boundary_um: float = 0.22,
    ) -> None:
        self._catalog = tuple(catalog)
        self.temperature = float(temperature)
        self.ood_energy_threshold = float(ood_energy_threshold)
        self.min_membrane_signal = float(min_membrane_signal)
        self.sterile_boundary_um = float(sterile_boundary_um)

    @property
    def catalog_size(self) -> int:
        """Return total number of indexed membrane SKUs."""
        return len(self._catalog)

    def _score_sku(
        self,
        sku: MembraneSkuSpec,
        tokens: PoreTokenResult,
        compat: PolymerCompatResult,
        expansion: AliasExpansionResult,
        swell: SwellBlockDecision,
    ) -> tuple[float, list[str]]:
        reasons: list[str] = []
        if tokens.is_empty_or_whitespace or tokens.membrane_signal_score < self.min_membrane_signal:
            return -2.5 + 0.2 * sku.base_prior, ["OOD_LOW_MEMBRANE_SIGNAL"]

        logit = sku.base_prior
        blocked_polys = set(swell.inhibition_sheet.blocked_polymers) | set(compat.forbidden_polymers)
        safe_replacements = set(swell.inhibition_sheet.safe_replacements)
        approved_polys = {
            c.polymer
            for c in expansion.candidates
            if c.candidate_id in set(swell.approved_candidate_ids)
        }

        if sku.polymer in blocked_polys:
            logit -= 5.0
            reasons.append("POLYMER_SWELL_BLOCKED")
        elif sku.polymer in safe_replacements and blocked_polys:
            logit += 2.8
            reasons.append("SAFE_REPLACEMENT_POLYMER")
        elif sku.polymer in approved_polys or sku.polymer in compat.normalized_polymers:
            logit += 2.2
            reasons.append("POLYMER_COMPATIBLE")
        else:
            logit -= 0.4

        primary_pore = tokens.primary_pore_um()
        if primary_pore is not None:
            if abs(sku.pore_um - primary_pore) < 1e-6:
                logit += 2.6
                reasons.append("EXACT_PORE_MATCH")
            elif primary_pore > self.sterile_boundary_um and sku.pore_um <= self.sterile_boundary_um:
                # Penalize sterilizing-grade SKU for coarse query ( consistency)
                logit -= 3.2
                reasons.append("STERILE_REVERSE_PENALTY")
            elif primary_pore <= self.sterile_boundary_um and sku.pore_um > self.sterile_boundary_um:
                logit -= 3.5
                reasons.append("NON_STERILE_PENALTY")
            else:
                diff_ratio = abs(sku.pore_um - primary_pore) / max(primary_pore, 0.1)
                logit += max(-1.2, 1.0 - diff_ratio)
                reasons.append("SAME_TIER_PORE_NEAR")

        primary_diam = tokens.primary_diameter_mm()
        if primary_diam is not None:
            if abs(sku.diameter_mm - primary_diam) < 1e-6:
                logit += 1.1
                reasons.append("EXACT_DIAMETER_MATCH")
            else:
                logit -= 0.3

        if tokens.hydrophilicity_hint and sku.hydrophilicity == tokens.hydrophilicity_hint:
            logit += 0.7
            reasons.append("HYDROPHILICITY_MATCH")

        if compat.solvents:
            rating_set = set(sku.solvent_ratings)
            if all(s in rating_set for s in compat.solvents):
                logit += 1.3
                reasons.append("SOLVENT_RATED_SAFE")
            elif any(s != "UNKNOWN_SOLVENT" and s not in rating_set for s in compat.solvents):
                logit -= 1.6
                reasons.append("SOLVENT_UNRATED")

        return logit, reasons

    def rank(
        self,
        tokens: PoreTokenResult,
        compat: PolymerCompatResult,
        expansion: AliasExpansionResult,
        swell: SwellBlockDecision,
        top_k: int = 5,
    ) -> RankScoreResult:
        """Score SKUs, apply Helmholtz energy OOD gating, and calibrate probabilities."""
        if tokens.is_empty_or_whitespace:
            return RankScoreResult(
                is_ood=True,
                ood_reason="EMPTY_QUERY_GUARD",
                energy_score=10.0,
                energy_threshold=self.ood_energy_threshold,
                membrane_signal_score=0.0,
                temperature=self.temperature,
                ranked_skus=(),
            )

        scored: list[tuple[MembraneSkuSpec, float, list[str]]] = []
        for sku in self._catalog:
            logit, reasons = self._score_sku(sku, tokens, compat, expansion, swell)
            scored.append((sku, logit, reasons))

        logits = [item[1] for item in scored]
        energy = compute_helmholtz_energy(logits, temperature=self.temperature)
        low_signal = tokens.membrane_signal_score < self.min_membrane_signal

        # Energy-based OOD rejection for non-membrane consumables (centrifuge tubes, tips, etc.)
        if low_signal or energy > self.ood_energy_threshold:
            reason = (
                "NON_MEMBRANE_CONSUMABLE_OOD"
                if low_signal
                else "HIGH_ENERGY_OUT_OF_DISTRIBUTION"
            )
            return RankScoreResult(
                is_ood=True,
                ood_reason=reason,
                energy_score=energy,
                energy_threshold=self.ood_energy_threshold,
                membrane_signal_score=tokens.membrane_signal_score,
                temperature=self.temperature,
                ranked_skus=(),
            )

        probs = stable_softmax(logits, temperature=self.temperature)
        combined = [
            (sku, logit, prob, reasons)
            for (sku, logit, reasons), prob in zip(scored, probs)
        ]
        combined.sort(key=lambda row: (-row[1], row[0].sku_id))

        ranked_entries = tuple(
            RankedMembraneSku(
                rank=idx + 1,
                sku_id=sku.sku_id,
                title=sku.title,
                polymer=sku.polymer,
                pore_um=sku.pore_um,
                diameter_mm=sku.diameter_mm,
                raw_logit=logit,
                probability=prob,
                match_reasons=tuple(reasons),
            )
            for idx, (sku, logit, prob, reasons) in enumerate(combined[: max(1, top_k)])
        )
        return RankScoreResult(
            is_ood=False,
            ood_reason=None,
            energy_score=energy,
            energy_threshold=self.ood_energy_threshold,
            membrane_signal_score=tokens.membrane_signal_score,
            temperature=self.temperature,
            ranked_skus=ranked_entries,
        )
