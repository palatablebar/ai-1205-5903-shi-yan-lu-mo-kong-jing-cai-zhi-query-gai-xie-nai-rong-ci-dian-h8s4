"""Chemical swelling guard and replacement recommendation evaluator."""

from __future__ import annotations

from typing import Iterable

from membrane_filter_query.solvent_alias_net.contracts import RewriteCandidate

from .contracts import (
    SwellBlockDecision,
    SwellBlockRule,
    SwellInhibitionItem,
    SwellInhibitionSheet,
)

SEVERITY_ORDER: dict[str, int] = {
    "DISSOLVE": 3,
    "DEGRADE": 2,
    "SWELL": 1,
}


class SwellGuard:
    """Indexes swelling/leaching hazards and filters unsafe membrane candidates."""

    def __init__(self, rules: Iterable[SwellBlockRule]) -> None:
        self._rules = tuple(
            sorted(
                rules,
                key=lambda r: (-SEVERITY_ORDER.get(r.severity, 0), -r.swell_ratio, r.rule_id),
            )
        )
        self._pair_index: dict[tuple[str, str], SwellBlockRule] = {}
        for rule in self._rules:
            poly = rule.polymer.strip().upper()
            for solv in rule.solvents:
                key = (poly, solv.strip().upper())
                if key not in self._pair_index:
                    self._pair_index[key] = rule

    @property
    def rule_count(self) -> int:
        """Return total loaded swell guard rules."""
        return len(self._rules)

    def has_conflict(self, polymer: str, solvents: tuple[str, ...]) -> bool:
        """Return whether a candidate polymer has any swell rule for the solvents."""
        p_upper = polymer.strip().upper()
        return any((p_upper, s.strip().upper()) in self._pair_index for s in solvents)

    def conflict_polymers(
        self,
        polymers: tuple[str, ...] | list[str],
        solvents: tuple[str, ...],
    ) -> dict[str, bool]:
        """Evaluate conflict status for every candidate polymer against query solvents."""
        return {polymer: self.has_conflict(polymer, solvents) for polymer in polymers}

    def inspect_pairs(
        self,
        polymers: tuple[str, ...],
        solvents: tuple[str, ...],
        dict_version: str,
        config_hash: str,
    ) -> SwellInhibitionSheet:
        """Build a chemical incompatibility sheet for requested (polymer, solvent) pairs."""
        items: list[SwellInhibitionItem] = []
        blocked_polys: list[str] = []
        replacements: list[str] = []

        for poly in polymers:
            p_upper = poly.strip().upper()
            for solv in solvents:
                s_upper = solv.strip().upper()
                rule = self._pair_index.get((p_upper, s_upper))
                if rule is not None:
                    items.append(
                        SwellInhibitionItem(
                            rule_id=rule.rule_id,
                            polymer=p_upper,
                            solvent_code=s_upper,
                            severity=rule.severity,
                            swell_ratio=rule.swell_ratio,
                            extractable_ppm=rule.extractable_ppm,
                            replacement_polymer=rule.replacement,
                            reason=rule.reason,
                        )
                    )
                    if p_upper not in blocked_polys:
                        blocked_polys.append(p_upper)
                    if rule.replacement not in replacements:
                        replacements.append(rule.replacement)

        items.sort(
            key=lambda it: (-SEVERITY_ORDER.get(it.severity, 0), -it.swell_ratio, it.rule_id)
        )
        # Filter out any replacement that itself conflicts with the queried solvents
        safe_replacements = [
            rep
            for rep in replacements
            if not any((rep.upper(), s.strip().upper()) in self._pair_index for s in solvents)
        ]
        if items and not safe_replacements:
            safe_replacements = ["PTFE"]

        return SwellInhibitionSheet(
            dict_version=dict_version,
            config_hash=config_hash,
            has_hazard=len(items) > 0,
            items=tuple(items),
            blocked_polymers=tuple(blocked_polys),
            safe_replacements=tuple(safe_replacements),
        )

    def filter_candidates(
        self,
        requested_polymers: tuple[str, ...],
        solvents: tuple[str, ...],
        candidates: tuple[RewriteCandidate, ...],
        dict_version: str,
        config_hash: str,
    ) -> SwellBlockDecision:
        """Evaluate requested polymers and prune unsafe rewrite candidates."""
        sheet = self.inspect_pairs(
            polymers=requested_polymers,
            solvents=solvents,
            dict_version=dict_version,
            config_hash=config_hash,
        )
        approved_ids: list[str] = []
        blocked_ids: list[str] = []
        for cand in candidates:
            cand_poly = cand.polymer.strip().upper()
            cand_conflict = any(
                (cand_poly, s.strip().upper()) in self._pair_index for s in cand.solvents
            )
            if cand_conflict:
                blocked_ids.append(cand.candidate_id)
            else:
                approved_ids.append(cand.candidate_id)

        return SwellBlockDecision(
            dict_version=dict_version,
            config_hash=config_hash,
            cache_hit=False,
            approved_candidate_ids=tuple(approved_ids),
            blocked_candidate_ids=tuple(blocked_ids),
            inhibition_sheet=sheet,
        )
