"""Order-invariant compatibility rule matrix for membrane polymers and solvents."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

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

# Chemical-family attribute flags are derived from the canonical family name so a
# hot-released reclassification keeps the profile internally consistent.
_FAMILY_FLAG_HINTS: dict[str, dict[str, bool]] = {
    "STRONG_ACID": {"corrosive_acid": True},
    "STRONG_BASE": {},
    "POLAR_APROTIC": {"polar_aprotic": True},
    "KETONE": {"ketone_or_ester": True},
    "ESTER": {"ketone_or_ester": True},
}


def profile_for_family(solvent_code: str, solvent_class: str) -> SolventChemicalProfile:
    """Build a chemical profile for a canonical code classified into a family."""
    code = str(solvent_code).strip().upper() or "UNKNOWN"
    family = str(solvent_class).strip().upper() or "UNKNOWN"
    flags = _FAMILY_FLAG_HINTS.get(family, {})
    return SolventChemicalProfile(
        solvent_code=code,
        solvent_class=family,
        corrosive_acid=bool(flags.get("corrosive_acid", False)),
        polar_aprotic=bool(flags.get("polar_aprotic", False)),
        ketone_or_ester=bool(flags.get("ketone_or_ester", False)),
    )


class SolventFamilyRegistry:
    """Immutable-ish code -> chemical family registry with hot-release overrides.

    The built-in registry ships with the service; a published dictionary may carry
    ``solvent_families`` (code -> family) or ``solvent_family_rules``
    (family -> code/alias list). Every request pinned to a dictionary version
    compiles its own registry, so family-rule updates never partially apply.
    """

    def __init__(self, family_class_map: Mapping[str, str] | None = None) -> None:
        self._profiles: dict[str, SolventChemicalProfile] = {
            code: profile for code, profile in SOLVENT_CLASS_REGISTRY.items()
        }
        if family_class_map:
            for code, family in family_class_map.items():
                self.set_family(code, family)

    def set_family(self, solvent_code: str, solvent_class: str) -> None:
        key = str(solvent_code).strip().upper()
        if not key:
            return
        # Rebuild from the family name so reclassified codes (e.g. an existing
        # code moved into KETONE) pick up the correct family flags.
        self._profiles[key] = profile_for_family(key, solvent_class)

    def classify(self, solvent_code: str) -> SolventChemicalProfile:
        """Map a canonical solvent code into its (possibly hot-updated) family."""
        upper = str(solvent_code).strip().upper()
        profile = self._profiles.get(upper)
        if profile is not None:
            return profile
        return SolventChemicalProfile(
            solvent_code=upper or "UNKNOWN",
            solvent_class="UNKNOWN",
            corrosive_acid=False,
            polar_aprotic=False,
            ketone_or_ester=False,
        )

    def class_map(self) -> dict[str, str]:
        """Return a plain code -> family mapping snapshot."""
        return {code: profile.solvent_class for code, profile in self._profiles.items()}


def extract_solvent_family_map(payload: dict[str, Any] | None) -> dict[str, str]:
    """Extract hot-updatable solvent family classification from a release payload.

    Accepts several documented shapes so dictionary authors can express family
    rules either as a direct code map or as family-to-solvent rule lists. Alias
    surface forms (Chinese colloquial names / acronyms) are resolved back to
    canonical solvent codes via the payload's ``solvent_aliases`` table.
    """
    if not isinstance(payload, dict):
        return {}

    family_map: dict[str, str] = {}

    direct_keys = (
        "solvent_families",
        "solvent_family_map",
        "solvent_class_map",
        "solvent_class_overrides",
        "family_map",
    )
    for key in direct_keys:
        raw_map = payload.get(key)
        if isinstance(raw_map, Mapping):
            for code, family in raw_map.items():
                if isinstance(family, str) and family.strip():
                    family_map[str(code).strip().upper()] = family.strip().upper()

    aliases = payload.get("solvent_aliases")
    aliases_map: dict[str, list[str]] = aliases if isinstance(aliases, dict) else {}
    term_to_code: dict[str, str] = {}
    canonical_codes: set[str] = set()
    for code, terms in aliases_map.items():
        canon = str(code).strip().upper()
        canonical_codes.add(canon)
        if isinstance(terms, list):
            for term in terms:
                term_to_code[str(term).strip().lower()] = canon

    rule_lists = (
        payload.get("solvent_family_rules"),
        payload.get("solvent_class_rules"),
    )
    for raw_rules in rule_lists:
        if not isinstance(raw_rules, list):
            continue
        for item in raw_rules:
            if not isinstance(item, Mapping):
                continue
            family = item.get("solvent_class") or item.get("family") or item.get("class")
            if not isinstance(family, str) or not family.strip():
                continue
            family_upper = family.strip().upper()
            solvents: list[Any] = []
            for list_key in ("solvents", "codes", "members", "aliases"):
                value = item.get(list_key)
                if isinstance(value, list):
                    solvents.extend(value)
            if isinstance(item.get("solvent"), str):
                solvents.append(item["solvent"])
            for solvent in solvents:
                token = str(solvent).strip()
                if not token:
                    continue
                upper_token = token.upper()
                if upper_token in canonical_codes:
                    family_map[upper_token] = family_upper
                    continue
                canon = term_to_code.get(token.lower())
                family_map[canon or upper_token] = family_upper

    return family_map


class SolventMatrixResolver:
    """Evaluates polymer-solvent compatibility using deterministic rule priority sorting."""

    def __init__(
        self,
        rules: Iterable[CompatRule],
        family_registry: SolventFamilyRegistry | None = None,
    ) -> None:
        # Sort rules canonically so evaluation is strictly invariant to input order.
        self._ordered_rules: tuple[CompatRule, ...] = tuple(
            sorted(rules, key=lambda rule: rule.sort_key())
        )
        self._families = family_registry or SolventFamilyRegistry()

    @property
    def ordered_rules(self) -> tuple[CompatRule, ...]:
        """Expose canonically sorted compatibility rules."""
        return self._ordered_rules

    @property
    def family_registry(self) -> SolventFamilyRegistry:
        """Expose the active solvent family registry."""
        return self._families

    def classify_solvent(self, solvent_code: str) -> SolventChemicalProfile:
        """Map a canonical solvent code into its chemical class profile."""
        return self._families.classify(solvent_code)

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
