"""Service facade for cycle-safe solvent alias expansion and version-bound caching."""

from __future__ import annotations

from typing import Any

from membrane_filter_query.polymer_compat_norm.contracts import PolymerCompatResult
from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult

from .alias_lattice import AliasLattice
from .contracts import AliasExpansionResult, StaleDictionaryHashError


class SolventAliasNetService:
    """Manages Tarjan alias lattice, constrained beam search, and hash-bound memoization."""

    def __init__(
        self,
        solvent_aliases: dict[str, list[str]],
        alias_edges: list[tuple[str, str]],
        sterile_boundary_um: float = 0.22,
        beam_width: int = 3,
        dict_version: str = "dict-2026.12.01-v1",
        config_hash: str = "bootstrap",
    ) -> None:
        self._sterile_boundary_um = float(sterile_boundary_um)
        self._beam_width = int(beam_width)
        self._active_version = dict_version
        self._active_config_hash = config_hash
        self._lattice = AliasLattice(
            solvent_aliases=solvent_aliases,
            alias_edges=alias_edges,
            sterile_boundary_um=self._sterile_boundary_um,
            beam_width=self._beam_width,
        )
        self._rewrite_cache: dict[tuple[object, ...], AliasExpansionResult] = {}

    @classmethod
    def from_config(
        cls,
        defaults_cfg: dict[str, Any],
        policy_cfg: dict[str, Any],
        config_hash: str = "bootstrap",
    ) -> "SolventAliasNetService":
        """Construct service from default dictionary and policy configuration."""
        edges = [(str(pair[0]), str(pair[1])) for pair in defaults_cfg.get("solvent_alias_edges", [])]
        return cls(
            solvent_aliases=defaults_cfg.get("solvent_aliases", {}),
            alias_edges=edges,
            sterile_boundary_um=float(policy_cfg.get("sterile_threshold_um", 0.22)),
            beam_width=int(policy_cfg.get("beam_width", 3)),
            dict_version=str(defaults_cfg.get("dictionary_version", "dict-2026.12.01-v1")),
            config_hash=config_hash,
        )

    def apply_config_snapshot(
        self,
        version: str,
        config_hash: str,
        payload: dict[str, Any],
    ) -> None:
        """Hot-swap alias dictionary, update config_hash, and invalidate cached rewrites."""
        edges = [(str(pair[0]), str(pair[1])) for pair in payload.get("solvent_alias_edges", [])]
        self._lattice = AliasLattice(
            solvent_aliases=payload.get("solvent_aliases", {}),
            alias_edges=edges,
            sterile_boundary_um=float(payload.get("sterile_boundary_um", self._sterile_boundary_um)),
            beam_width=self._beam_width,
        )
        self._active_version = version
        self._active_config_hash = config_hash
        self._rewrite_cache.clear()

    def get_runtime_state(self) -> dict[str, object]:
        """Expose active version, hash, cycle count, and cache occupancy."""
        return {
            "module": "solvent_alias_net",
            "dict_version": self._active_version,
            "config_hash": self._active_config_hash,
            "cycle_count_detected": self._lattice.cycle_count,
            "cache_entries": len(self._rewrite_cache),
        }

    def expand_and_rewrite(
        self,
        tokens: PoreTokenResult,
        compat: PolymerCompatResult,
        expected_config_hash: str | None = None,
    ) -> AliasExpansionResult:
        """Run Tarjan alias lookup and constrained beam search with hash-bound caching."""
        if expected_config_hash is not None and expected_config_hash != self._active_config_hash:
            raise StaleDictionaryHashError(
                f"Stale config_hash={expected_config_hash}; active={self._active_config_hash}"
            )

        cache_key = (
            self._active_config_hash,
            tokens.normalized_query,
            compat.normalized_polymers,
            compat.forbidden_polymers,
            compat.solvents,
        )
        cached = self._rewrite_cache.get(cache_key)
        if cached is not None:
            return AliasExpansionResult(
                dict_version=cached.dict_version,
                config_hash=cached.config_hash,
                cache_hit=True,
                scc_components_used=cached.scc_components_used,
                cycle_count_detected=cached.cycle_count_detected,
                candidates=cached.candidates,
                blocked_transitions=cached.blocked_transitions,
            )

        components = self._lattice.resolve_solvent_components(compat.solvents)
        candidates, blocked = self._lattice.constrained_beam_rewrite(
            primary_pore_um=tokens.primary_pore_um(),
            all_pore_mentions=tokens.pore_um_values,
            diameter_mm=tokens.primary_diameter_mm(),
            normalized_polymers=compat.normalized_polymers,
            forbidden_polymers=compat.forbidden_polymers,
            solvents=compat.solvents,
            components=components,
        )
        result = AliasExpansionResult(
            dict_version=self._active_version,
            config_hash=self._active_config_hash,
            cache_hit=False,
            scc_components_used=tuple(components),
            cycle_count_detected=self._lattice.cycle_count,
            candidates=candidates,
            blocked_transitions=blocked,
        )
        self._rewrite_cache[cache_key] = result
        return result
