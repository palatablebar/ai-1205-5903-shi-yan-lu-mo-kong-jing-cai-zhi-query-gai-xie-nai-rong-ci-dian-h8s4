"""Data contracts for optimistic-locked dictionary hot releases and rollbacks."""

from __future__ import annotations

from dataclasses import dataclass, field


class OptimisticLockConflictError(RuntimeError):
    """Raised when concurrent dictionary release or rollback collides on revision."""


class DictionaryValidationError(ValueError):
    """Raised when a candidate dictionary payload fails structural validation."""


@dataclass(frozen=True)
class ReleaseSnapshotInfo:
    """Summary of an immutable dictionary revision stored in SQLite WAL."""

    revision: int
    version: str
    config_hash: str
    author: str
    changelog: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        """Serialize revision metadata."""
        return {
            "revision": self.revision,
            "version": self.version,
            "config_hash": self.config_hash,
            "author": self.author,
            "changelog": self.changelog,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class HotReleaseReceipt:
    """Receipt returned after atomic publish/rollback and downstream hash broadcast."""

    action: str  # PUBLISH | ROLLBACK | BOOTSTRAP
    previous_revision: int
    active_revision: int
    active_version: str
    config_hash: str
    updated_at: str
    propagated_modules: tuple[str, ...] = field(default_factory=tuple)
    manifest_path: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize release receipt."""
        return {
            "action": self.action,
            "previous_revision": self.previous_revision,
            "active_revision": self.active_revision,
            "active_version": self.active_version,
            "config_hash": self.config_hash,
            "updated_at": self.updated_at,
            "propagated_modules": list(self.propagated_modules),
            "manifest_path": self.manifest_path,
        }
