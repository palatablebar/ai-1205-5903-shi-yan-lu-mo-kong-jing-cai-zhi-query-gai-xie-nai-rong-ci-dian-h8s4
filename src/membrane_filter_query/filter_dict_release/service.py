"""Service facade coordinating dictionary hot-releases and multi-module hash sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from membrane_filter_query.acid_swell_blocker.service import AcidSwellBlockerService
from membrane_filter_query.core.filter_wal_store import ActiveDictionaryState, FilterWalStore
from membrane_filter_query.filter_query_trail.service import FilterQueryTrailService
from membrane_filter_query.pore_size_tokenizer.service import PoreSizeTokenizerService
from membrane_filter_query.solvent_alias_net.service import SolventAliasNetService

from .contracts import HotReleaseReceipt, ReleaseSnapshotInfo
from .release_vault import ReleaseVault


class FilterDictReleaseService:
    """Publishes/rolls back dictionaries with WAL CAS and broadcasts config_hash."""

    def __init__(
        self,
        store: FilterWalStore,
        alias_service: SolventAliasNetService,
        swell_service: AcidSwellBlockerService,
        trail_service: FilterQueryTrailService,
        manifest_dir: str | Path | None = None,
        tokenizer_service: PoreSizeTokenizerService | None = None,
    ) -> None:
        self._vault = ReleaseVault(store=store, manifest_dir=manifest_dir)
        self._alias_service = alias_service
        self._swell_service = swell_service
        self._trail_service = trail_service
        # The byte-level lexer owns the raw-text alias recognition table; it must
        # learn newly published colloquial solvent names too. It is refreshed as
        # an internal broadcast side effect (not part of the advertised 3-module
        # hash-propagation contract).
        self._tokenizer_service = tokenizer_service

    def _broadcast_snapshot(self, state: ActiveDictionaryState) -> tuple[str, ...]:
        """Propagate version and config_hash to downstream modules and invalidate caches."""
        self._alias_service.apply_config_snapshot(
            version=state.active_version,
            config_hash=state.config_hash,
            payload=state.payload,
        )
        self._swell_service.apply_config_snapshot(
            version=state.active_version,
            config_hash=state.config_hash,
            payload=state.payload,
        )
        self._trail_service.sync_config_version(
            version=state.active_version,
            config_hash=state.config_hash,
            payload=state.payload,
        )
        if self._tokenizer_service is not None:
            self._tokenizer_service.refresh_aliases(
                polymer_aliases=state.payload.get("polymer_aliases"),
                solvent_aliases=state.payload.get("solvent_aliases"),
            )
        return ("solvent_alias_net", "acid_swell_blocker", "filter_query_trail")

    def sync_all_to_active(self) -> HotReleaseReceipt:
        """Synchronize all downstream services with the currently persisted active revision."""
        state = self._vault.current_state()
        propagated = self._broadcast_snapshot(state)
        return HotReleaseReceipt(
            action="BOOTSTRAP",
            previous_revision=state.active_revision,
            active_revision=state.active_revision,
            active_version=state.active_version,
            config_hash=state.config_hash,
            updated_at=state.updated_at,
            propagated_modules=propagated,
            manifest_path=None,
        )

    def get_active_state(self) -> ActiveDictionaryState:
        """Return current active dictionary state."""
        return self._vault.current_state()

    def release(
        self,
        version: str,
        payload: dict[str, Any],
        expected_revision: int | None = None,
        author: str = "dict_maintainer",
        changelog: str = "hot release update",
    ) -> HotReleaseReceipt:
        """Publish a new dictionary version and broadcast its config_hash to all modules."""
        exp_rev = (
            self._vault.current_state().active_revision
            if expected_revision is None
            else expected_revision
        )
        prev_rev, state, manifest_path = self._vault.publish(
            version=version,
            payload=payload,
            expected_revision=exp_rev,
            author=author,
            changelog=changelog,
        )
        propagated = self._broadcast_snapshot(state)
        return HotReleaseReceipt(
            action="PUBLISH",
            previous_revision=prev_rev,
            active_revision=state.active_revision,
            active_version=state.active_version,
            config_hash=state.config_hash,
            updated_at=state.updated_at,
            propagated_modules=propagated,
            manifest_path=manifest_path,
        )

    def rollback(
        self,
        target_version: str,
        expected_revision: int | None = None,
    ) -> HotReleaseReceipt:
        """Roll back to an earlier dictionary version and re-sync downstream hashes."""
        exp_rev = (
            self._vault.current_state().active_revision
            if expected_revision is None
            else expected_revision
        )
        prev_rev, state, manifest_path = self._vault.rollback(
            target_version=target_version,
            expected_revision=exp_rev,
        )
        propagated = self._broadcast_snapshot(state)
        return HotReleaseReceipt(
            action="ROLLBACK",
            previous_revision=prev_rev,
            active_revision=state.active_revision,
            active_version=state.active_version,
            config_hash=state.config_hash,
            updated_at=state.updated_at,
            propagated_modules=propagated,
            manifest_path=manifest_path,
        )

    def list_revisions(self, limit: int = 20) -> list[ReleaseSnapshotInfo]:
        """List stored dictionary revisions."""
        return self._vault.history(limit=limit)

    def inspect_module_hashes(self) -> dict[str, dict[str, object]]:
        """Collect live runtime config_hash status across all synchronized modules."""
        return {
            "solvent_alias_net": self._alias_service.get_runtime_state(),
            "acid_swell_blocker": self._swell_service.get_runtime_state(),
            "filter_query_trail": self._trail_service.get_runtime_state(),
        }
