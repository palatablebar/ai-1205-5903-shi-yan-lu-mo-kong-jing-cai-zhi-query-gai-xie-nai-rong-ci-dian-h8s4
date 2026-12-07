"""Service facade for deterministic polymer-solvent compatibility normalization."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable

from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult

from .contracts import CompatRule, PolymerCompatResult
from .solvent_matrix import SolventFamilyRegistry, SolventMatrixResolver, extract_solvent_family_map

UNKNOWN_SOLVENT_MARKERS: tuple[str, ...] = ("未知溶剂", "神秘", "unknown solvent")


def parse_compat_rules(raw_rules: Iterable[dict[str, Any]]) -> list[CompatRule]:
    """Parse raw compatibility rule dictionaries into ordered-domain rule objects."""
    return [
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


class PolymerCompatNormService:
    """Normalizes membrane polymer queries against solvent resistance matrices."""

    def __init__(
        self,
        rules: Iterable[CompatRule],
        family_class_map: dict[str, str] | None = None,
    ) -> None:
        self._family_registry = SolventFamilyRegistry(family_class_map)
        self._resolver = SolventMatrixResolver(rules, family_registry=self._family_registry)

    @classmethod
    def from_config(
        cls,
        policy_cfg: dict[str, Any],
        dictionary_cfg: dict[str, Any] | None = None,
    ) -> "PolymerCompatNormService":
        """Construct service from filter_policies.json plus optional hot dictionary.

        Family classification may be seeded by the policy file and extended or
        overridden by a released dictionary payload's ``solvent_families`` /
        ``solvent_family_rules`` so family reclassification takes effect for the
        exact rule bundle that released it.
        """
        raw_rules = policy_cfg.get("compat_rules", [])
        parsed = parse_compat_rules(raw_rules)
        family_map = extract_solvent_family_map(policy_cfg)
        if dictionary_cfg:
            family_map = {**family_map, **extract_solvent_family_map(dictionary_cfg)}
        return cls(parsed, family_class_map=family_map)

    def reload_rules(self, rules: Iterable[CompatRule]) -> None:
        """Replace rule matrix while preserving canonical precedence ordering."""
        self._resolver = SolventMatrixResolver(rules, family_registry=self._family_registry)

    def apply_family_snapshot(self, family_class_map: dict[str, str] | None) -> None:
        """Hot-swap the solvent family classification registry without touching rules."""
        self._family_registry = SolventFamilyRegistry(family_class_map or {})
        self._resolver = SolventMatrixResolver(
            self._resolver.ordered_rules,
            family_registry=self._family_registry,
        )

    def get_family_class_map(self) -> dict[str, str]:
        """Return the active code -> family classification snapshot."""
        return self._family_registry.class_map()

    def get_ordered_rule_ids(self) -> list[str]:
        """Return rule IDs in canonical evaluation priority order."""
        return [r.rule_id for r in self._resolver.ordered_rules]

    def resolve_pairs(
        self,
        polymers: tuple[str, ...] | list[str],
        solvents: tuple[str, ...] | list[str],
        unknown_solvent_hint: bool = False,
    ) -> PolymerCompatResult:
        """Evaluate an explicit polymer/solvent matrix (used by recall safety planning)."""
        return self._resolver.resolve(
            polymers=tuple(polymers),
            solvents=tuple(solvents),
            unknown_solvent_hint=unknown_solvent_hint,
        )

    def normalize(
        self,
        tokens: PoreTokenResult,
        explicit_solvents: tuple[str, ...] = (),
        dict_version: str | None = None,
        config_hash: str | None = None,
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
        result = self._resolver.resolve(
            polymers=tokens.polymers,
            solvents=combined_solvents,
            unknown_solvent_hint=unknown_hint,
        )
        if dict_version is not None or config_hash is not None:
            result = replace(result, dict_version=dict_version, config_hash=config_hash)
        return result
