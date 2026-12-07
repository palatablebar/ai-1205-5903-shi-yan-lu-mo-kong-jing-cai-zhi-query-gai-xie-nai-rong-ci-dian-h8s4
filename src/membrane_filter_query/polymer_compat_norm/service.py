"""Service facade for deterministic polymer-solvent compatibility normalization."""

from __future__ import annotations

from typing import Any, Iterable

from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult

from .contracts import CompatRule, PolymerCompatResult
from .solvent_matrix import SolventMatrixResolver

UNKNOWN_SOLVENT_MARKERS: tuple[str, ...] = ("未知溶剂", "神秘", "unknown solvent")


class PolymerCompatNormService:
    """Normalizes membrane polymer queries against solvent resistance matrices."""

    def __init__(self, rules: Iterable[CompatRule]) -> None:
        self._resolver = SolventMatrixResolver(rules)

    @classmethod
    def from_config(cls, policy_cfg: dict[str, Any]) -> "PolymerCompatNormService":
        """Construct service from filter_policies.json configuration."""
        raw_rules = policy_cfg.get("compat_rules", [])
        parsed = [
            CompatRule(
                rule_id=str(item["rule_id"]),
                priority=int(item["priority"]),
                specificity=int(item["specificity"]),
                polymer=str(item["polymer"]),
                solvent_class=str(item["solvent_class"]),
                verdict=str(item["verdict"]),
                recommended_polymer=str(item["recommended_polymer"]),
                rationale=str(item["rationale"]),
            )
            for item in raw_rules
        ]
        return cls(parsed)

    def reload_rules(self, rules: Iterable[CompatRule]) -> None:
        """Replace rule matrix while preserving canonical precedence ordering."""
        self._resolver = SolventMatrixResolver(rules)

    def get_ordered_rule_ids(self) -> list[str]:
        """Return rule IDs in canonical evaluation priority order."""
        return [r.rule_id for r in self._resolver.ordered_rules]

    def normalize(
        self,
        tokens: PoreTokenResult,
        explicit_solvents: tuple[str, ...] = (),
    ) -> PolymerCompatResult:
        """Evaluate polymer and solvent compatibility from parsed tokens."""
        combined_solvents = tuple(
            dict.fromkeys([*tokens.solvent_terms, *[s.upper() for s in explicit_solvents]])
        )
        unknown_hint = any(
            marker in tokens.normalized_query for marker in UNKNOWN_SOLVENT_MARKERS
        )
        if not combined_solvents and unknown_hint:
            combined_solvents = ("UNKNOWN_SOLVENT",)
        return self._resolver.resolve(
            polymers=tokens.polymers,
            solvents=combined_solvents,
            unknown_solvent_hint=unknown_hint,
        )
