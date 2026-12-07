"""Data contracts for Tarjan alias condensation, constrained beam search, and hash binding."""

from __future__ import annotations

from dataclasses import dataclass, field


class StaleDictionaryHashError(RuntimeError):
    """Raised when a caller supplies an outdated dictionary config_hash."""


@dataclass(frozen=True)
class AliasComponent:
    """Strongly connected component in the solvent synonym graph."""

    component_id: int
    canonical_term: str
    solvent_code: str
    members: tuple[str, ...]
    had_cycle: bool

    def to_dict(self) -> dict[str, object]:
        """Serialize SCC component summary."""
        return {
            "component_id": self.component_id,
            "canonical_term": self.canonical_term,
            "solvent_code": self.solvent_code,
            "members": list(self.members),
            "had_cycle": self.had_cycle,
        }


@dataclass(frozen=True)
class RewriteCandidate:
    """Single beam-search query rewrite candidate."""

    candidate_id: str
    polymer: str
    pore_um: float | None
    diameter_mm: float | None
    solvents: tuple[str, ...]
    expanded_terms: tuple[str, ...]
    rewritten_query: str
    score: float
    tag: str

    def to_dict(self) -> dict[str, object]:
        """Serialize rewrite candidate."""
        return {
            "candidate_id": self.candidate_id,
            "polymer": self.polymer,
            "pore_um": self.pore_um,
            "diameter_mm": self.diameter_mm,
            "solvents": list(self.solvents),
            "expanded_terms": list(self.expanded_terms),
            "rewritten_query": self.rewritten_query,
            "score": round(self.score, 4),
            "tag": self.tag,
        }


@dataclass(frozen=True)
class BlockedTransition:
    """Audit record of a beam transition pruned by sterile pore-boundary rules."""

    source_pore_um: float
    proposed_pore_um: float
    reason_code: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        """Serialize blocked transition record."""
        return {
            "source_pore_um": self.source_pore_um,
            "proposed_pore_um": self.proposed_pore_um,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AliasExpansionResult:
    """Complete output of Tarjan alias normalization and constrained beam rewrite."""

    dict_version: str
    config_hash: str
    cache_hit: bool
    scc_components_used: tuple[AliasComponent, ...] = field(default_factory=tuple)
    cycle_count_detected: int = 0
    candidates: tuple[RewriteCandidate, ...] = field(default_factory=tuple)
    blocked_transitions: tuple[BlockedTransition, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        """Serialize alias expansion result."""
        return {
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "scc_components_used": [c.to_dict() for c in self.scc_components_used],
            "cycle_count_detected": self.cycle_count_detected,
            "candidates": [c.to_dict() for c in self.candidates],
            "blocked_transitions": [b.to_dict() for b in self.blocked_transitions],
        }
