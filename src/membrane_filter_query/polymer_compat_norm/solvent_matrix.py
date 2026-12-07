"""Order-invariant compatibility rule matrix for membrane polymers and solvents."""

from __future__ import annotations

from typing import Iterable

from .contracts import CompatRule, CompatVerdict, PolymerCompatResult, SolventChemicalProfile

SOLVENT_CLASS_REGISTRY: dict[str, SolventChemicalProfile] = {
    "ACETONE": SolventChemicalProfile("ACETONE", "KETONE", False, False, True),
    "MEK": SolventChemicalProfile("MEK", "KETONE", False, False, True),
    "ETHYL_ACETATE": SolventChemicalProfile("ETHYL_ACETATE", "ESTER", False, False, True),
    "DMSO": SolventChemicalProfile("DMSO", "POLAR_APROTIC", False, True, False),
    "DMF": SolventChemicalProfile("DMF", "POLAR_APROTIC", False, True, False),
    "THF": SolventChemicalProfile("THF", "POLAR_APROTIC", False, True, False),
    "DCM": SolventChemicalProfile("DCM", "HALOGENATED", False, False, False),
    "HCL_CONC": SolventChemicalProfile("HCL_CONC", "STRONG_ACID", True, False, False),
    "HNO3_CONC": SolventChemicalProfile("HNO3_CONC", "STRONG_ACID", True, False, False),
    "H2SO4_CONC": SolventChemicalProfile("H2SO4_CONC", "STRONG_ACID", True, False, False),
    "NAOH_1M": SolventChemicalProfile("NAOH_1M", "STRONG_BASE", False, False, False),
    "METHANOL": SolventChemicalProfile("METHANOL", "ALCOHOL", False, False, False),
    "ETHANOL": SolventChemicalProfile("ETHANOL", "ALCOHOL", False, False, False),
    "ACETONITRILE": SolventChemicalProfile("ACETONITRILE", "NITRILE", False, False, False),
    "WATER_HPLC": SolventChemicalProfile("WATER_HPLC", "AQUEOUS", False, False, False),
}

VERDICT_SEVERITY: dict[str, int] = {
    "COMPATIBLE": 0,
    "CONDITIONAL": 1,
    "FORBIDDEN": 2,
}


class SolventMatrixResolver:
    """Evaluates polymer-solvent compatibility using deterministic rule priority sorting."""

    def __init__(self, rules: Iterable[CompatRule]) -> None:
        # Sort rules canonically so evaluation is strictly invariant to input order.
        self._ordered_rules: tuple[CompatRule, ...] = tuple(
            sorted(rules, key=lambda rule: rule.sort_key())
        )

    @property
    def ordered_rules(self) -> tuple[CompatRule, ...]:
        """Expose canonically sorted compatibility rules."""
        return self._ordered_rules

    def classify_solvent(self, solvent_code: str) -> SolventChemicalProfile:
        """Map a canonical solvent code into its chemical class profile."""
        upper = solvent_code.strip().upper()
        if upper in SOLVENT_CLASS_REGISTRY:
            return SOLVENT_CLASS_REGISTRY[upper]
        return SolventChemicalProfile(
            solvent_code=upper or "UNKNOWN",
            solvent_class="UNKNOWN",
            corrosive_acid=False,
            polar_aprotic=False,
            ketone_or_ester=False,
        )

    def match_pair(self, polymer: str, solvent_code: str) -> CompatVerdict:
        """Return the highest-priority verdict for one (polymer, solvent_code) pair."""
        poly_upper = polymer.strip().upper() or "*"
        profile = self.classify_solvent(solvent_code)
        for rule in self._ordered_rules:
            poly_match = rule.polymer == "*" or rule.polymer.upper() == poly_upper
            solv_match = (
                rule.solvent_class == "*" or rule.solvent_class.upper() == profile.solvent_class
            )
            if poly_match and solv_match:
                return CompatVerdict(
                    polymer=poly_upper,
                    solvent_code=profile.solvent_code,
                    solvent_class=profile.solvent_class,
                    verdict=rule.verdict,
                    matched_rule_id=rule.rule_id,
                    matched_priority=rule.priority,
                    recommended_polymer=rule.recommended_polymer,
                    rationale=rule.rationale,
                )
        return CompatVerdict(
            polymer=poly_upper,
            solvent_code=profile.solvent_code,
            solvent_class=profile.solvent_class,
            verdict="CONDITIONAL",
            matched_rule_id="FALLBACK-DEFAULT",
            matched_priority=0,
            recommended_polymer="PTFE",
            rationale="未命中规则库，默认推荐化学惰性PTFE复核",
        )

    def resolve(
        self,
        polymers: tuple[str, ...],
        solvents: tuple[str, ...],
        unknown_solvent_hint: bool = False,
    ) -> PolymerCompatResult:
        """Evaluate all polymer-solvent combinations and derive safe polymer targets."""
        target_polymers = polymers if polymers else ("PTFE",)
        target_solvents = solvents if solvents else ("WATER_HPLC",)
        profiles = [self.classify_solvent(s) for s in target_solvents]
        solvent_classes = tuple(dict.fromkeys(p.solvent_class for p in profiles))
        has_unknown = unknown_solvent_hint or any(p.solvent_class == "UNKNOWN" for p in profiles)

        verdicts: list[CompatVerdict] = []
        forbidden_polys: list[str] = []
        recommended_polys: list[str] = []

        for poly in target_polymers:
            poly_worst_sev = -1
            poly_rec = poly
            for prof in profiles:
                verdict = self.match_pair(poly, prof.solvent_code)
                verdicts.append(verdict)
                sev = VERDICT_SEVERITY.get(verdict.verdict, 1)
                if sev > poly_worst_sev:
                    poly_worst_sev = sev
                    poly_rec = verdict.recommended_polymer
                if verdict.verdict == "FORBIDDEN" and poly not in forbidden_polys:
                    forbidden_polys.append(poly)
            if poly_worst_sev == 2:
                if poly_rec not in recommended_polys:
                    recommended_polys.append(poly_rec)
            else:
                if poly not in recommended_polys:
                    recommended_polys.append(poly)

        if has_unknown and "PTFE" not in recommended_polys:
            recommended_polys.append("PTFE")

        worst_overall = "COMPATIBLE"
        if verdicts:
            worst_sev = max(VERDICT_SEVERITY.get(v.verdict, 1) for v in verdicts)
            if worst_sev == 2:
                worst_overall = "FORBIDDEN"
            elif worst_sev == 1 or has_unknown:
                worst_overall = "CONDITIONAL"

        return PolymerCompatResult(
            requested_polymers=target_polymers,
            solvents=target_solvents,
            solvent_classes=solvent_classes,
            verdicts=tuple(verdicts),
            overall_verdict=worst_overall,
            normalized_polymers=tuple(recommended_polys),
            forbidden_polymers=tuple(forbidden_polys),
            has_unknown_solvent=has_unknown,
        )
