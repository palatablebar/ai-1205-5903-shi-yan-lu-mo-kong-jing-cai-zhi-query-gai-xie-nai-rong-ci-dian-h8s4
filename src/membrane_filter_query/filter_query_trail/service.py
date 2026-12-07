"""Service facade for query execution trail persistence and hot-release hash sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from membrane_filter_query.acid_swell_blocker.contracts import SwellBlockDecision
from membrane_filter_query.core.filter_wal_store import FilterWalStore
from membrane_filter_query.filtrate_rank_scorer.contracts import RankScoreResult
from membrane_filter_query.pore_size_tokenizer.contracts import PoreTokenResult

from .contracts import QueryTrailEntry, TrailSnapshotExport, TrailSummaryStats
from .trail_journal import TrailJournal


class FilterQueryTrailService:
    """Records version-bound query trails, manages cache invalidation, and exports snapshots."""

    def __init__(
        self,
        store: FilterWalStore,
        dict_version: str | None = None,
        config_hash: str | None = None,
    ) -> None:
        if dict_version is None or config_hash is None:
            active = store.get_active_state()
            dict_version = active.active_version
            config_hash = active.config_hash
        self._journal = TrailJournal(
            store=store,
            dict_version=dict_version,
            config_hash=config_hash,
        )

    def sync_config_version(
        self,
        version: str,
        config_hash: str,
        payload: dict[str, Any] | None = None,
    ) -> int:
        """Synchronize trail service to new dictionary version/hash and clear cache."""
        _ = payload
        return self._journal.sync_version(version=version, config_hash=config_hash)

    def get_runtime_state(self) -> dict[str, object]:
        """Return active version, config_hash, and cache telemetry."""
        return {
            "module": "filter_query_trail",
            "dict_version": self._journal.active_version,
            "config_hash": self._journal.active_config_hash,
            "cache_entries": self._journal.cache_size,
            "sync_transitions": len(self._journal.sync_history),
        }

    def lookup_cached(self, raw_query: str) -> dict[str, Any] | None:
        """Lookup cached rewrite response valid for current active_config_hash."""
        return self._journal.get_cached_response(raw_query)

    def record_pipeline_outcome(
        self,
        tokens: PoreTokenResult,
        swell: SwellBlockDecision,
        ranking: RankScoreResult,
        response_payload: dict[str, Any],
        dict_version: str | None = None,
        config_hash: str | None = None,
    ) -> QueryTrailEntry:
        """Persist pipeline outcome and cache under the request-bound config hash."""
        top_sku_id = ranking.ranked_skus[0].sku_id if ranking.ranked_skus else None
        blocked_count = len(swell.inhibition_sheet.items)
        return self._journal.record_execution(
            raw_query=tokens.raw_query,
            blocked_count=blocked_count,
            is_ood=ranking.is_ood,
            top_sku_id=top_sku_id,
            response_payload=response_payload,
            bound_version=dict_version,
            bound_config_hash=config_hash,
        )

    def recent_entries(self, limit: int = 20) -> list[QueryTrailEntry]:
        """Return recent audited query entries."""
        return self._journal.list_recent(limit=limit)

    def get_summary(self, limit: int = 100) -> TrailSummaryStats:
        """Return summary statistics across recent audited queries."""
        return self._journal.summarize(limit=limit)

    def export_snapshot(self, output_path: str | Path, limit: int = 50) -> TrailSnapshotExport:
        """Atomically export recent trail records to JSON."""
        return self._journal.export_atomic(output_path=output_path, limit=limit)
