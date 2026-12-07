"""Journal persistence, version-bound memoization, and atomic JSON trail export."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from membrane_filter_query.core.filter_wal_store import FilterWalStore, atomic_write_json

from .contracts import QueryTrailEntry, TrailSnapshotExport, TrailSummaryStats


class TrailJournal:
    """Binds query execution trails to active config_hash and writes atomic exports."""

    def __init__(
        self,
        store: FilterWalStore,
        dict_version: str,
        config_hash: str,
    ) -> None:
        self._store = store
        self._active_version = dict_version
        self._active_config_hash = config_hash
        self._result_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._sync_history: list[tuple[str, str]] = [(dict_version, config_hash)]

    @property
    def active_version(self) -> str:
        """Return synchronized dictionary version."""
        return self._active_version

    @property
    def active_config_hash(self) -> str:
        """Return synchronized dictionary config_hash."""
        return self._active_config_hash

    @property
    def cache_size(self) -> int:
        """Return number of cached query results under current config_hash."""
        return len(self._result_cache)

    @property
    def sync_history(self) -> tuple[tuple[str, str], ...]:
        """Return chronological list of synchronized (version, config_hash) pairs."""
        return tuple(self._sync_history)

    def sync_version(self, version: str, config_hash: str) -> int:
        """Update active version/hash and invalidate stale cached trail responses."""
        evicted = len(self._result_cache)
        self._result_cache.clear()
        self._active_version = version
        self._active_config_hash = config_hash
        self._sync_history.append((version, config_hash))
        return evicted

    def make_query_hash(self, raw_query: str) -> str:
        """Compute deterministic hash for a raw query string."""
        return hashlib.sha256(raw_query.encode("utf-8")).hexdigest()[:16]

    def get_cached_response(self, raw_query: str) -> dict[str, Any] | None:
        """Retrieve cached query response strictly scoped to active_config_hash."""
        key = (self._active_config_hash, raw_query)
        cached = self._result_cache.get(key)
        if cached is None:
            return None
        return dict(cached)

    def record_execution(
        self,
        raw_query: str,
        blocked_count: int,
        is_ood: bool,
        top_sku_id: str | None,
        response_payload: dict[str, Any],
        bound_version: str | None = None,
        bound_config_hash: str | None = None,
    ) -> QueryTrailEntry:
        """Persist query event to SQLite WAL store and store version-bound cache entry.

        ``bound_version``/``bound_config_hash`` pin the audit row to the exact rule
        bundle that executed the request; when omitted the journal's synchronized
        active version is used (preserving standalone behavior).
        """
        record_version = bound_version or self._active_version
        record_hash = bound_config_hash or self._active_config_hash
        q_hash = self.make_query_hash(raw_query)
        enriched = dict(response_payload)
        enriched["dict_version"] = record_version
        enriched["config_hash"] = record_hash
        enriched["top_sku_id"] = top_sku_id

        event_id = self._store.append_query_event(
            query_hash=q_hash,
            raw_query=raw_query,
            dict_version=record_version,
            config_hash=record_hash,
            blocked_count=blocked_count,
            is_ood=is_ood,
            result_payload=enriched,
        )
        self._result_cache[(record_hash, raw_query)] = enriched
        recent = self._store.fetch_recent_events(limit=1)
        created_at = str(recent[0]["created_at"]) if recent else ""
        return QueryTrailEntry(
            event_id=event_id,
            query_hash=q_hash,
            raw_query=raw_query,
            dict_version=record_version,
            config_hash=record_hash,
            blocked_count=blocked_count,
            is_ood=is_ood,
            top_sku_id=top_sku_id,
            created_at=created_at,
        )

    def list_recent(self, limit: int = 20) -> list[QueryTrailEntry]:
        """Return recent trail entries from SQLite store."""
        rows = self._store.fetch_recent_events(limit=limit)
        entries: list[QueryTrailEntry] = []
        for row in rows:
            res = row.get("result", {})
            entries.append(
                QueryTrailEntry(
                    event_id=int(row["event_id"]),
                    query_hash=str(row["query_hash"]),
                    raw_query=str(row["raw_query"]),
                    dict_version=str(row["dict_version"]),
                    config_hash=str(row["config_hash"]),
                    blocked_count=int(row["blocked_count"]),
                    is_ood=bool(row["is_ood"]),
                    top_sku_id=res.get("top_sku_id"),
                    created_at=str(row["created_at"]),
                )
            )
        return entries

    def summarize(self, limit: int = 100) -> TrailSummaryStats:
        """Compute summary counts across recent trail records."""
        entries = self.list_recent(limit=limit)
        return TrailSummaryStats(
            dict_version=self._active_version,
            config_hash=self._active_config_hash,
            total_events=len(entries),
            ood_rejected_events=sum(1 for e in entries if e.is_ood),
            swell_blocked_events=sum(1 for e in entries if e.blocked_count > 0),
            cached_query_results=len(self._result_cache),
        )

    def export_atomic(self, output_path: str | Path, limit: int = 50) -> TrailSnapshotExport:
        """Atomically write recent trail records and active hash metadata to JSON."""
        entries = tuple(self.list_recent(limit=limit))
        summary = self.summarize(limit=limit)
        payload = {
            "summary": summary.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        written = atomic_write_json(output_path, payload)
        return TrailSnapshotExport(
            export_path=str(written),
            dict_version=self._active_version,
            config_hash=self._active_config_hash,
            exported_count=len(entries),
            entries=entries,
        )
