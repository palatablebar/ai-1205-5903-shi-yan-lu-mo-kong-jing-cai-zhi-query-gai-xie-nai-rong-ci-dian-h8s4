"""Data contracts for audit trail records, summary metrics, and atomic JSON exports."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class QueryTrailEntry:
    """Single audited membrane filter query execution record."""

    event_id: int
    query_hash: str
    raw_query: str
    dict_version: str
    config_hash: str
    blocked_count: int
    is_ood: bool
    top_sku_id: str | None
    created_at: str

    def to_dict(self) -> dict[str, object]:
        """Serialize audit trail entry."""
        return {
            "event_id": self.event_id,
            "query_hash": self.query_hash,
            "raw_query": self.raw_query,
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "blocked_count": self.blocked_count,
            "is_ood": self.is_ood,
            "top_sku_id": self.top_sku_id,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class TrailSummaryStats:
    """Aggregated statistics across audited query events."""

    dict_version: str
    config_hash: str
    total_events: int
    ood_rejected_events: int
    swell_blocked_events: int
    cached_query_results: int

    def to_dict(self) -> dict[str, object]:
        """Serialize trail summary statistics."""
        return {
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "total_events": self.total_events,
            "ood_rejected_events": self.ood_rejected_events,
            "swell_blocked_events": self.swell_blocked_events,
            "cached_query_results": self.cached_query_results,
        }


@dataclass(frozen=True)
class TrailSnapshotExport:
    """Metadata describing an atomically written audit snapshot file."""

    export_path: str
    dict_version: str
    config_hash: str
    exported_count: int
    entries: tuple[QueryTrailEntry, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        """Serialize export summary."""
        return {
            "export_path": self.export_path,
            "dict_version": self.dict_version,
            "config_hash": self.config_hash,
            "exported_count": self.exported_count,
            "entries": [e.to_dict() for e in self.entries],
        }
