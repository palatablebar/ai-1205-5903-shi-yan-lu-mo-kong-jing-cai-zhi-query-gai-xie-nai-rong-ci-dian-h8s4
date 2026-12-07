"""Release vault enforcing SQLite WAL BEGIN IMMEDIATE optimistic locking and validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from membrane_filter_query.core.filter_wal_store import (
    ActiveDictionaryState,
    FilterWalStore,
    WalRevisionConflictError,
    atomic_write_json,
)

from .contracts import (
    DictionaryValidationError,
    OptimisticLockConflictError,
    ReleaseSnapshotInfo,
)

REQUIRED_DICT_KEYS: tuple[str, ...] = (
    "solvent_aliases",
    "solvent_alias_edges",
    "swell_block_rules",
)


class ReleaseVault:
    """Validates and commits hot-swappable filter dictionaries via WAL CAS transactions."""

    def __init__(self, store: FilterWalStore, manifest_dir: str | Path | None = None) -> None:
        self._store = store
        self._manifest_dir = Path(manifest_dir) if manifest_dir is not None else None

    def validate_payload(self, payload: dict[str, Any]) -> None:
        """Ensure dictionary payload contains required structures and valid swell rules."""
        if not isinstance(payload, dict):
            raise DictionaryValidationError("Dictionary payload must be a JSON object")
        for key in REQUIRED_DICT_KEYS:
            if key not in payload:
                raise DictionaryValidationError(f"Missing required dictionary key: {key}")
        if not isinstance(payload["solvent_aliases"], dict):
            raise DictionaryValidationError("solvent_aliases must be a mapping")
        if not isinstance(payload["solvent_alias_edges"], list):
            raise DictionaryValidationError("solvent_alias_edges must be a list of pairs")
        for edge in payload["solvent_alias_edges"]:
            if not isinstance(edge, (list, tuple)) or len(edge) != 2:
                raise DictionaryValidationError(f"Invalid alias edge entry: {edge!r}")
        if not isinstance(payload["swell_block_rules"], list):
            raise DictionaryValidationError("swell_block_rules must be a list")
        for rule in payload["swell_block_rules"]:
            if not isinstance(rule, dict) or "rule_id" not in rule or "polymer" not in rule:
                raise DictionaryValidationError(f"Invalid swell block rule entry: {rule!r}")

    def current_state(self) -> ActiveDictionaryState:
        """Read current active dictionary revision and config_hash."""
        return self._store.get_active_state()

    def publish(
        self,
        version: str,
        payload: dict[str, Any],
        expected_revision: int,
        author: str = "dict_maintainer",
        changelog: str = "hot release update",
    ) -> tuple[int, ActiveDictionaryState, str | None]:
        """Publish a validated dictionary revision under BEGIN IMMEDIATE CAS guard."""
        if not version or not version.strip():
            raise DictionaryValidationError("version must be non-empty")
        self.validate_payload(payload)
        before = self._store.get_active_state()
        enriched = dict(payload)
        enriched["dictionary_version"] = version.strip()
        try:
            after = self._store.commit_new_revision(
                expected_revision=expected_revision,
                version=version.strip(),
                payload=enriched,
                author=author,
                changelog=changelog,
            )
        except WalRevisionConflictError as exc:
            raise OptimisticLockConflictError(str(exc)) from exc

        manifest_path = self._write_manifest("PUBLISH", after)
        return before.active_revision, after, manifest_path

    def rollback(
        self,
        target_version: str,
        expected_revision: int,
    ) -> tuple[int, ActiveDictionaryState, str | None]:
        """Roll back active dictionary pointer to an existing revision with CAS guard."""
        if not target_version or not target_version.strip():
            raise DictionaryValidationError("target_version must be non-empty")
        before = self._store.get_active_state()
        try:
            after = self._store.rollback_to_version(
                target_version=target_version.strip(),
                expected_revision=expected_revision,
            )
        except WalRevisionConflictError as exc:
            raise OptimisticLockConflictError(str(exc)) from exc

        manifest_path = self._write_manifest("ROLLBACK", after)
        return before.active_revision, after, manifest_path

    def history(self, limit: int = 20) -> list[ReleaseSnapshotInfo]:
        """Return historical dictionary revisions newest first."""
        return [
            ReleaseSnapshotInfo(
                revision=rec.revision,
                version=rec.version,
                config_hash=rec.config_hash,
                author=rec.author,
                changelog=rec.changelog,
                created_at=rec.created_at,
            )
            for rec in self._store.list_revisions(limit=limit)
        ]

    def _write_manifest(self, action: str, state: ActiveDictionaryState) -> str | None:
        if self._manifest_dir is None:
            return None
        target = self._manifest_dir / "active_release_manifest.json"
        atomic_write_json(
            target,
            {
                "action": action,
                "active_revision": state.active_revision,
                "active_version": state.active_version,
                "config_hash": state.config_hash,
                "updated_at": state.updated_at,
            },
        )
        return str(target)
