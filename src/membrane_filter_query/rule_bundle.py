"""Version-pinned rule bundles for consistent per-request filter retrieval.

A hot dictionary release advances the active revision in SQLite and broadcasts a
new ``config_hash`` to the long-lived module facades. The SKU search index is a
separate, heavier switch (catalog rebuild) and cannot be atomically flipped for
every in-flight request. If each pipeline stage read the shared facades
independently, a release landing between stages would make one query rank with a
mix of v1 aliases/families/boundaries and v2 block rules.

This module compiles one immutable :class:`RuleBundle` per published
``config_hash``. Every retrieval request pins the bundle it started with and runs
tokenization, family classification, alias expansion, swell blocking and ranking
against that same bundle; releases only cause the registry to compile a new bundle
for subsequent requests. In-flight requests keep using their pinned bundle.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Any, Sequence

from membrane_filter_query.acid_swell_blocker.service import AcidSwellBlockerService
from membrane_filter_query.core.filter_wal_store import ActiveDictionaryState
from membrane_filter_query.filtrate_rank_scorer.contracts import MembraneSkuSpec
from membrane_filter_query.filtrate_rank_scorer.service import (
    FiltrateRankScorerService,
    parse_sku_catalog,
)
from membrane_filter_query.polymer_compat_norm.service import (
    PolymerCompatNormService,
    parse_compat_rules,
)
from membrane_filter_query.pore_size_tokenizer.service import PoreSizeTokenizerService
from membrane_filter_query.solvent_alias_net.service import SolventAliasNetService

from .acid_swell_blocker.contracts import SwellBlockDecision
from .polymer_compat_norm.contracts import PolymerCompatResult
from .pore_size_tokenizer.contracts import PoreTokenResult
from .solvent_alias_net.contracts import AliasExpansionResult

#: Preferred order when rule-declared replacements are not enough to enumerate
#: the safe recall universe (catalog polymers first by domain convention).
POLYMER_PREFERENCE: tuple[str, ...] = (
    "PTFE",
    "PES",
    "NYLON66",
    "PVDF",
    "PP",
    "CA",
    "MCE",
)

_POLICY_SCALAR_KEYS: tuple[str, ...] = (
    "beam_width",
    "softmax_temperature",
    "ood_energy_threshold",
    "min_membrane_signal",
    "sterile_threshold_um",
    "max_rewrite_candidates",
)


def compute_index_version(raw_skus: Sequence[dict[str, Any]]) -> str:
    """Deterministic content fingerprint of the SKU search index catalog."""
    canonical = json.dumps(list(raw_skus), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sku-index-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def resolve_effective_policy(policy_cfg: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Merge file policy with any policy/scalar overrides carried by a release payload.

    The dictionary payload owns the sterilization boundary via
    ``sterile_boundary_um`` (the dictionary-side key) and may also carry
    ``sterile_threshold_um`` or a nested ``policy``/``filter_policies`` block.
    """
    effective = dict(policy_cfg)
    overlay_blocks: list[dict[str, Any]] = []
    for block_key in ("policy", "policy_cfg", "filter_policies", "runtime_policy"):
        block = payload.get(block_key)
        if isinstance(block, dict):
            overlay_blocks.append(block)
    for block in overlay_blocks:
        for key, value in block.items():
            if key != "compat_rules":
                effective[key] = value
    for key in _POLICY_SCALAR_KEYS:
        if key in payload:
            effective[key] = payload[key]

    # Precedence: dictionary-side sterile_boundary_um (top level or nested policy
    # block) wins over the file policy's sterile_threshold_um.
    boundary = payload.get("sterile_boundary_um")
    if boundary is None:
        boundary = effective.get("sterile_boundary_um")
    if boundary is None:
        boundary = effective.get("sterile_threshold_um", 0.22)
    effective["sterile_threshold_um"] = float(boundary)
    effective["sterile_boundary_um"] = float(boundary)
    return effective


def merge_compat_rules(
    policy_cfg: dict[str, Any],
    payload: dict[str, Any],
) -> list[Any]:
    """Merge file compat rules with rules embedded in a released dictionary payload."""
    raw_rules: list[dict[str, Any]] = list(policy_cfg.get("compat_rules", []))
    for block_key in ("compat_rules",):
        payload_rules = payload.get(block_key)
        if isinstance(payload_rules, list):
            raw_rules.extend(item for item in payload_rules if isinstance(item, dict))
    for block_key in ("policy", "policy_cfg", "filter_policies", "runtime_policy"):
        block = payload.get(block_key)
        if isinstance(block, dict) and isinstance(block.get("compat_rules"), list):
            raw_rules.extend(item for item in block["compat_rules"] if isinstance(item, dict))
    return parse_compat_rules(raw_rules)


@dataclass(frozen=True)
class RecallPlan:
    """Version-pinned recall decision for a query under one rule bundle."""

    banned_polymers: tuple[str, ...]
    preferred_replacements: tuple[str, ...]
    recall_polymers: tuple[str, ...]
    requested_polymers: tuple[str, ...]
    expansion_triggered: bool

    def to_dict(self) -> dict[str, object]:
        """Serialize recall plan."""
        return {
            "banned_polymers": list(self.banned_polymers),
            "preferred_replacements": list(self.preferred_replacements),
            "recall_polymers": list(self.recall_polymers),
            "requested_polymers": list(self.requested_polymers),
            "expansion_triggered": self.expansion_triggered,
        }


class RuleBundle:
    """One immutable compilation of dictionary + policy + index for a config hash."""

    def __init__(
        self,
        *,
        revision: int,
        version: str,
        config_hash: str,
        payload: dict[str, Any],
        policy_cfg: dict[str, Any],
        effective_policy: dict[str, Any],
        catalog: tuple[MembraneSkuSpec, ...],
        index_version: str,
        tokenizer: PoreSizeTokenizerService,
        compat: PolymerCompatNormService,
        alias_net: SolventAliasNetService,
        swell_blocker: AcidSwellBlockerService,
        rank_scorer: FiltrateRankScorerService,
    ) -> None:
        self.revision = revision
        self.version = version
        self.config_hash = config_hash
        self.payload = payload
        self.policy_cfg = policy_cfg
        self.effective_policy = effective_policy
        self.sterile_boundary_um = float(effective_policy["sterile_threshold_um"])
        self.catalog = catalog
        self.index_version = index_version
        self.tokenizer = tokenizer
        self.compat = compat
        self.alias_net = alias_net
        self.swell_blocker = swell_blocker
        self.rank_scorer = rank_scorer

    @classmethod
    def build(
        cls,
        state: ActiveDictionaryState,
        policy_cfg: dict[str, Any],
        catalog: Sequence[MembraneSkuSpec],
        index_version: str,
    ) -> "RuleBundle":
        """Compile every pipeline stage from one persisted active dictionary state."""
        payload = state.payload
        effective_policy = resolve_effective_policy(policy_cfg, payload)
        # Family rules may be seeded by the policy file and overridden/extended by
        # the released dictionary payload (payload wins on conflicting codes).
        from membrane_filter_query.polymer_compat_norm.solvent_matrix import (
            extract_solvent_family_map,
        )

        family_map = {
            **extract_solvent_family_map(policy_cfg),
            **extract_solvent_family_map(payload),
        }
        rules = merge_compat_rules(policy_cfg, payload)

        tokenizer = PoreSizeTokenizerService.from_config(payload)
        compat = PolymerCompatNormService(rules, family_class_map=family_map)
        edges = [(str(pair[0]), str(pair[1])) for pair in payload.get("solvent_alias_edges", [])]
        alias_net = SolventAliasNetService(
            solvent_aliases=payload.get("solvent_aliases", {}),
            alias_edges=edges,
            sterile_boundary_um=cls._boundary(effective_policy),
            beam_width=int(effective_policy.get("beam_width", 3)),
            dict_version=state.active_version,
            config_hash=state.config_hash,
        )
        swell_blocker = AcidSwellBlockerService.from_snapshot(
            payload=payload,
            version=state.active_version,
            config_hash=state.config_hash,
        )
        rank_scorer = FiltrateRankScorerService(
            catalog=catalog,
            temperature=float(effective_policy.get("softmax_temperature", 0.65)),
            ood_energy_threshold=float(effective_policy.get("ood_energy_threshold", 0.45)),
            min_membrane_signal=float(effective_policy.get("min_membrane_signal", 0.25)),
            sterile_boundary_um=cls._boundary(effective_policy),
        )
        return cls(
            revision=state.active_revision,
            version=state.active_version,
            config_hash=state.config_hash,
            payload=payload,
            policy_cfg=policy_cfg,
            effective_policy=effective_policy,
            catalog=tuple(catalog),
            index_version=index_version,
            tokenizer=tokenizer,
            compat=compat,
            alias_net=alias_net,
            swell_blocker=swell_blocker,
            rank_scorer=rank_scorer,
        )

    @staticmethod
    def _boundary(effective_policy: dict[str, Any]) -> float:
        return float(
            effective_policy.get(
                "sterile_boundary_um",
                effective_policy.get("sterile_threshold_um", 0.22),
            )
        )

    def build_recall_plan(
        self,
        tokens: PoreTokenResult,
        compat_result: PolymerCompatResult,
        swell_decision: SwellBlockDecision,
    ) -> RecallPlan:
        """Compute the verified ban set and safe-substitute recall order.

        Bans are not limited to polymers named in the query: every polymer known to
        the catalog/dictionary/rule matrix is re-checked against the pinned version's
        family rules and swell pair index. A replacement that the *new* rules also
        forbid is therefore excluded instead of being blindly re-added.
        """
        solvents = tuple(compat_result.solvents)
        requested = tuple(
            dict.fromkeys(
                str(p).strip().upper()
                for p in (tokens.polymers or compat_result.requested_polymers)
                if str(p).strip()
            )
        )

        banned: set[str] = set(swell_decision.inhibition_sheet.blocked_polymers)
        banned.update(compat_result.forbidden_polymers)

        universe: list[str] = []
        for sku in self.catalog:
            universe.append(sku.polymer)
        polymer_aliases = self.payload.get("polymer_aliases")
        if isinstance(polymer_aliases, dict):
            universe.extend(str(code).upper() for code in polymer_aliases.keys())
        for rule in self.payload.get("swell_block_rules", []):
            if isinstance(rule, dict) and rule.get("polymer"):
                universe.append(str(rule["polymer"]).upper())
        for rule in self.effective_policy.get("compat_rules", []):
            if isinstance(rule, dict) and rule.get("polymer") and rule["polymer"] != "*":
                universe.append(str(rule["polymer"]).upper())
        universe = tuple(dict.fromkeys(p for p in universe if p))

        if solvents:
            compat_scan = self.compat.resolve_pairs(universe, solvents)
            banned.update(p.upper() for p in compat_scan.forbidden_polymers)
            conflict_map = self.swell_blocker.polymer_conflicts(universe, solvents)
            banned.update(p.upper() for p, conflict in conflict_map.items() if conflict)
        banned = {p for p in banned if p}

        # Rule-declared replacements are the preferred substitutes (ranked with the
        # SAFE_REPLACEMENT_POLYMER boost), after verifying each is not itself banned.
        declared: list[str] = list(swell_decision.inhibition_sheet.safe_replacements)
        declared.extend(item.replacement_polymer for item in swell_decision.inhibition_sheet.items)
        for rule in self.payload.get("swell_block_rules", []):
            if not isinstance(rule, dict) or not rule.get("replacement"):
                continue
            rule_solvents = {str(s).strip().upper() for s in rule.get("solvents", [])}
            if any(s.upper() in rule_solvents for s in solvents):
                declared.append(str(rule["replacement"]))
        declared.extend(compat_result.normalized_polymers)

        preferred: list[str] = []
        for raw_poly in declared:
            poly = str(raw_poly).strip().upper()
            if poly and poly not in banned and poly not in preferred:
                preferred.append(poly)

        recall_order: list[str] = list(preferred)
        for poly in POLYMER_PREFERENCE:
            if poly not in banned and poly not in recall_order:
                recall_order.append(poly)
        for poly in universe:
            if poly not in banned and poly not in recall_order:
                recall_order.append(poly)

        triggered = bool(requested) and all(p in banned for p in requested)
        return RecallPlan(
            banned_polymers=tuple(sorted(banned)),
            preferred_replacements=tuple(preferred),
            recall_polymers=tuple(recall_order),
            requested_polymers=requested,
            expansion_triggered=triggered,
        )


class RuleBundleRegistry:
    """Thread-safe cache of immutable rule bundles keyed by ``config_hash``."""

    def __init__(
        self,
        policy_cfg: dict[str, Any],
        raw_skus: Sequence[dict[str, Any]],
    ) -> None:
        self._policy_cfg = policy_cfg
        self._raw_skus = list(raw_skus)
        self.catalog: tuple[MembraneSkuSpec, ...] = tuple(parse_sku_catalog(self._raw_skus))
        self.index_version = compute_index_version(self._raw_skus)
        self._lock = threading.RLock()
        self._bundles: dict[str, RuleBundle] = {}

    def get(self, state: ActiveDictionaryState) -> RuleBundle:
        """Return the compiled bundle for ``state.config_hash``, compiling on demand."""
        existing = self._bundles.get(state.config_hash)
        if existing is not None:
            return existing
        with self._lock:
            existing = self._bundles.get(state.config_hash)
            if existing is not None:
                return existing
            bundle = RuleBundle.build(
                state=state,
                policy_cfg=self._policy_cfg,
                catalog=self.catalog,
                index_version=self.index_version,
            )
            self._bundles[state.config_hash] = bundle
            return bundle

    def has_hash(self, config_hash: str) -> bool:
        """Whether a bundle for the given hash has already been compiled."""
        return config_hash in self._bundles

    def compiled_hashes(self) -> tuple[str, ...]:
        """Return compiled bundle hashes (diagnostics)."""
        with self._lock:
            return tuple(self._bundles.keys())

    def index_info(self) -> dict[str, object]:
        """Expose stable search-index identity for health/observability."""
        return {
            "index_version": self.index_version,
            "catalog_size": len(self.catalog),
            "index_switch": "rule_only_until_index_rebuild",
        }
