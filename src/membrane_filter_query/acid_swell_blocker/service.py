"""Service facade for swelling/leaching blocking and hot-reloaded rule binding."""

from __future__ import annotations

from typing import Any, Iterable

from membrane_filter_query.polymer_compat_norm.contracts import PolymerCompatResult
from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult
from membrane_filter_query.solvent_alias_net.contracts import AliasExpansionResult

from .contracts import SwellBlockDecision, SwellBlockRule
from .swell_guard import SwellGuard


def _parse_rules(raw_rules: Iterable[dict[str, Any]]) -> list[SwellBlockRule]:
    parsed: list[SwellBlockRule] = []
    for item in raw_rules:
        parsed.append(
            SwellBlockRule(
                rule_id=str(item["rule_id"]),
                polymer=str(item["polymer"]).upper(),
                solvents=tuple(str(s).upper() for s in item.get("solvents", [])),
                severity=str(item["severity"]).upper(),
                swell_ratio=float(item["swell_ratio"]),
                extractable_ppm=float(item["extractable_ppm"]),
                replacement=str(item["replacement"]).upper(),
                reason=str(item["reason"]),
            )
        )
    return parsed


class AcidSwellBlockerService:
    """Blocks incompatible polymer-solvent pairs and syncs config_hash on hot release."""

    def __init__(
        self,
        rules: Iterable[SwellBlockRule],
        dict_version: str = "dict-2026.12.01-v1",
        config_hash: str = "bootstrap",
    ) -> None:
        self._active_version = dict_version
        self._active_config_hash = config_hash
        self._guard = SwellGuard(rules)
        self._decision_cache: dict[tuple[object, ...], SwellBlockDecision] = {}

    @classmethod
    def from_config(
        cls,
        defaults_cfg: dict[str, Any],
        config_hash: str = "bootstrap",
    ) -> "AcidSwellBlockerService":
        """Build blocker service from filter_defaults.json."""
        rules = _parse_rules(defaults_cfg.get("swell_block_rules", []))
        return cls(
            rules=rules,
            dict_version=str(defaults_cfg.get("dictionary_version", "dict-2026.12.01-v1")),
            config_hash=config_hash,
        )

    def apply_config_snapshot(
        self,
        version: str,
        config_hash: str,
        payload: dict[str, Any],
    ) -> None:
        """Hot-swap swell block rules, bind new config_hash, and clear decision cache."""
        rules = _parse_rules(payload.get("swell_block_rules", []))
        self._guard = SwellGuard(rules)
        self._active_version = version
        self._active_config_hash = config_hash
        self._decision_cache.clear()

    def get_runtime_state(self) -> dict[str, object]:
        """Expose runtime version, config_hash, rule count, and cache entries."""
        return {
            "module": "acid_swell_blocker",
            "dict_version": self._active_version,
            "config_hash": self._active_config_hash,
            "rule_count": self._guard.rule_count,
            "cache_entries": len(self._decision_cache),
        }

    def evaluate(
        self,
        tokens: PoreTokenResult,
        compat: PolymerCompatResult,
        expansion: AliasExpansionResult,
    ) -> SwellBlockDecision:
        """Filter rewrite candidates and generate the swell inhibition sheet."""
        cache_key = (
            self._active_config_hash,
            tokens.polymers,
            compat.solvents,
            tuple(c.candidate_id + ":" + c.polymer for c in expansion.candidates),
        )
        cached = self._decision_cache.get(cache_key)
        if cached is not None:
            return SwellBlockDecision(
                dict_version=cached.dict_version,
                config_hash=cached.config_hash,
                cache_hit=True,
                approved_candidate_ids=cached.approved_candidate_ids,
                blocked_candidate_ids=cached.blocked_candidate_ids,
                inhibition_sheet=cached.inhibition_sheet,
            )

        decision = self._guard.filter_candidates(
            requested_polymers=tokens.polymers or compat.requested_polymers,
            solvents=compat.solvents,
            candidates=expansion.candidates,
            dict_version=self._active_version,
            config_hash=self._active_config_hash,
        )
        self._decision_cache[cache_key] = decision
        return decision
