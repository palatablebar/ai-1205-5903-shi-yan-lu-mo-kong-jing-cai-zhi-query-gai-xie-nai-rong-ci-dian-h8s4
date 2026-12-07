"""Unit tests for filter_dict_release covering  and ."""

from __future__ import annotations

import copy
import tempfile
import threading
import unittest
from pathlib import Path

from membrane_filter_query.acid_swell_blocker import AcidSwellBlockerService
from membrane_filter_query.core import FilterWalStore
from membrane_filter_query.filter_dict_release import (
    DictionaryValidationError,
    FilterDictReleaseService,
    OptimisticLockConflictError,
)
from membrane_filter_query.filter_query_trail import FilterQueryTrailService
from membrane_filter_query.solvent_alias_net import SolventAliasNetService


def _base_dict_payload() -> dict[str, object]:
    return {
        "dictionary_version": "dict-v1",
        "sterile_boundary_um": 0.22,
        "solvent_aliases": {
            "ACETONE": ["丙酮", "acetone"],
            "DMSO": ["dmso", "二甲亚砜"],
        },
        "solvent_alias_edges": [["丙酮", "acetone"], ["acetone", "丙酮"]],
        "swell_block_rules": [
            {
                "rule_id": "SW-1",
                "polymer": "MCE",
                "solvents": ["ACETONE"],
                "severity": "DISSOLVE",
                "swell_ratio": 9.8,
                "extractable_ppm": 1200.0,
                "replacement": "PTFE",
                "reason": "MCE溶解",
            }
        ],
    }


class TestFilterDictRelease(unittest.TestCase):
    """Independent tests for SQLite WAL BEGIN IMMEDIATE CAS and hash propagation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.store = FilterWalStore(self.tmp_dir / "release_test.db")
        self.v1_payload = _base_dict_payload()
        active = self.store.bootstrap_default_dictionary("dict-v1", self.v1_payload)

        self.alias_svc = SolventAliasNetService(
            solvent_aliases=self.v1_payload["solvent_aliases"],  # type: ignore[arg-type]
            alias_edges=[tuple(e) for e in self.v1_payload["solvent_alias_edges"]],  # type: ignore[misc]
            dict_version=active.active_version,
            config_hash=active.config_hash,
        )
        self.swell_svc = AcidSwellBlockerService.from_config(
            self.v1_payload, config_hash=active.config_hash
        )
        self.trail_svc = FilterQueryTrailService(
            self.store, dict_version=active.active_version, config_hash=active.config_hash
        )
        self.release_svc = FilterDictReleaseService(
            store=self.store,
            alias_service=self.alias_svc,
            swell_service=self.swell_svc,
            trail_service=self.trail_svc,
            manifest_dir=self.tmp_dir,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_optimistic_lock_collision(self) -> None:
        """Stale expected_revision is rejected under SQLite WAL BEGIN IMMEDIATE."""
        state = self.release_svc.get_active_state()
        self.assertEqual(state.active_revision, 1)

        p2 = copy.deepcopy(self.v1_payload)
        p2["solvent_aliases"]["THIONYL"] = ["亚硫酰氯"]  # type: ignore[index]
        receipt = self.release_svc.release(
            version="dict-v2",
            payload=p2,
            expected_revision=1,
            author="chemist_a",
        )
        self.assertEqual(receipt.active_revision, 2)

        p3 = copy.deepcopy(self.v1_payload)
        with self.assertRaises(OptimisticLockConflictError):
            self.release_svc.release(
                version="dict-v2-stale",
                payload=p3,
                expected_revision=1,
                author="chemist_b",
            )
        self.assertEqual(self.release_svc.get_active_state().active_version, "dict-v2")

    def test_concurrent_thread_publish_single_winner(self) -> None:
        """Concurrent threads racing on expected_revision=1 yield 1 winner and 1 CAS conflict."""
        results: list[str] = []
        errors: list[Exception] = []
        barrier = threading.Barrier(2)

        def worker(idx: int) -> None:
            payload = copy.deepcopy(self.v1_payload)
            barrier.wait()
            try:
                self.release_svc.release(
                    version=f"dict-race-{idx}",
                    payload=payload,
                    expected_revision=1,
                )
                results.append(f"winner-{idx}")
            except OptimisticLockConflictError as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(1,))
        t2 = threading.Thread(target=worker, args=(2,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)

    def test_multi_module_hash_sync_and_rollback(self) -> None:
        """Publish and rollback synchronize config_hash across 3 modules."""
        initial_hash = self.release_svc.get_active_state().config_hash
        p2 = copy.deepcopy(self.v1_payload)
        p2["swell_block_rules"].append(  # type: ignore[attr-defined]
            {
                "rule_id": "SW-2",
                "polymer": "PVDF",
                "solvents": ["DMSO"],
                "severity": "SWELL",
                "swell_ratio": 2.9,
                "extractable_ppm": 320.0,
                "replacement": "PTFE",
                "reason": "PVDF溶胀",
            }
        )
        r_pub = self.release_svc.release("dict-v2", p2, expected_revision=1)
        self.assertNotEqual(r_pub.config_hash, initial_hash)
        self.assertEqual(
            set(r_pub.propagated_modules),
            {"solvent_alias_net", "acid_swell_blocker", "filter_query_trail"},
        )
        hashes_v2 = self.release_svc.inspect_module_hashes()
        for mod_state in hashes_v2.values():
            self.assertEqual(mod_state["config_hash"], r_pub.config_hash)
            self.assertEqual(mod_state["dict_version"], "dict-v2")

        r_rb = self.release_svc.rollback("dict-v1", expected_revision=r_pub.active_revision)
        self.assertEqual(r_rb.config_hash, initial_hash)
        hashes_v1 = self.release_svc.inspect_module_hashes()
        for mod_state in hashes_v1.values():
            self.assertEqual(mod_state["config_hash"], initial_hash)
            self.assertEqual(mod_state["dict_version"], "dict-v1")

    def test_invalid_payload_rejected_before_commit(self) -> None:
        """Malformed dictionary payload raises DictionaryValidationError without advancing rev."""
        with self.assertRaises(DictionaryValidationError):
            self.release_svc.release(
                version="dict-bad",
                payload={"solvent_aliases": {}},
                expected_revision=1,
            )
        self.assertEqual(self.release_svc.get_active_state().active_revision, 1)

    def test_manifest_file_atomically_written(self) -> None:
        """Hot release writes an atomic JSON manifest file on disk."""
        p2 = copy.deepcopy(self.v1_payload)
        receipt = self.release_svc.release("dict-v2", p2, expected_revision=1)
        self.assertIsNotNone(receipt.manifest_path)
        self.assertTrue(Path(receipt.manifest_path or "").exists())

    def test_revision_history_ordering(self) -> None:
        """Revision history returns newest published revisions first."""
        p2 = copy.deepcopy(self.v1_payload)
        self.release_svc.release("dict-v2", p2, expected_revision=1)
        hist = self.release_svc.list_revisions(limit=10)
        self.assertEqual([h.version for h in hist], ["dict-v2", "dict-v1"])


if __name__ == "__main__":
    unittest.main()
