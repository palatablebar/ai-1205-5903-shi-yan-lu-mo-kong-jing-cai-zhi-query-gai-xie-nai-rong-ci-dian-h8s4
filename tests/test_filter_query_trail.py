"""Unit tests for filter_query_trail audit logging, cache sync, and atomic export."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from membrane_filter_query.acid_swell_blocker.contracts import (
    SwellBlockDecision,
    SwellInhibitionSheet,
)
from membrane_filter_query.core import FilterWalStore
from membrane_filter_query.filter_query_trail import FilterQueryTrailService
from membrane_filter_query.filtrate_rank_scorer.contracts import (
    RankedMembraneSku,
    RankScoreResult,
)
from membrane_filter_query.pore_size_tokenizer.contracts import (
    PoreTokenResult,
    RawTextNormalizationInfo,
)


def _dummy_tokens(raw_query: str) -> PoreTokenResult:
    info = RawTextNormalizationInfo(
        raw_text=raw_query,
        normalized_text=raw_query.lower(),
        raw_utf8_bytes=len(raw_query.encode("utf-8")),
        had_fullwidth=False,
        had_greek_micro=False,
        had_superscript=False,
    )
    return PoreTokenResult(raw_query=raw_query, normalized_query=raw_query.lower(), norm_info=info)


class TestFilterQueryTrail(unittest.TestCase):
    """Independent tests for audit trail persistence, hash-bound caching, and JSON export."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.store = FilterWalStore(self.tmp_dir / "trail.db")
        self.store.bootstrap_default_dictionary(
            "dict-v1",
            {"solvent_aliases": {}, "solvent_alias_edges": [], "swell_block_rules": []},
        )
        self.trail = FilterQueryTrailService(self.store, dict_version="dict-v1", config_hash="hash-1")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_record_and_fetch_recent_entries(self) -> None:
        """Recording pipeline outcome persists audit record to SQLite WAL."""
        tok = _dummy_tokens("0.22μm MCE 丙酮")
        sheet = SwellInhibitionSheet("dict-v1", "hash-1", True, (), ("MCE",), ("PTFE",))
        swell = SwellBlockDecision("dict-v1", "hash-1", False, ("RW-01",), (), sheet)
        rank = RankScoreResult(
            is_ood=False,
            ood_reason=None,
            energy_score=-4.2,
            energy_threshold=0.45,
            membrane_signal_score=0.9,
            temperature=0.65,
            ranked_skus=(
                RankedMembraneSku(1, "FLT-PTFE-022-13", "PTFE", "PTFE", 0.22, 13.0, 5.1, 0.99, ()),
            ),
        )
        entry = self.trail.record_pipeline_outcome(tok, swell, rank, {"ok": True})
        self.assertGreaterEqual(entry.event_id, 1)
        self.assertEqual(entry.top_sku_id, "FLT-PTFE-022-13")
        recent = self.trail.recent_entries(limit=5)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].raw_query, "0.22μm MCE 丙酮")

    def test_version_bound_cache_hit_and_sync_eviction(self) -> None:
        """Syncing a new config_hash clears cached responses immediately."""
        tok = _dummy_tokens("0.45μm PTFE 丙酮")
        sheet = SwellInhibitionSheet("dict-v1", "hash-1", False)
        swell = SwellBlockDecision("dict-v1", "hash-1", False, ("RW-01",), (), sheet)
        rank = RankScoreResult(False, None, -3.5, 0.45, 0.85, 0.65, ())
        self.trail.record_pipeline_outcome(tok, swell, rank, {"answer": "v1"})
        self.assertIsNotNone(self.trail.lookup_cached("0.45μm PTFE 丙酮"))

        evicted = self.trail.sync_config_version("dict-v2", "hash-2")
        self.assertEqual(evicted, 1)
        self.assertIsNone(self.trail.lookup_cached("0.45μm PTFE 丙酮"))
        self.assertEqual(self.trail.get_runtime_state()["config_hash"], "hash-2")

    def test_summary_counts_ood_events(self) -> None:
        """Trail summary accurately counts OOD rejections and total logged events."""
        tok = _dummy_tokens("50ml 离心管")
        sheet = SwellInhibitionSheet("dict-v1", "hash-1", False)
        swell = SwellBlockDecision("dict-v1", "hash-1", False, (), (), sheet)
        rank = RankScoreResult(True, "NON_MEMBRANE_CONSUMABLE_OOD", 1.8, 0.45, 0.0, 0.65, ())
        self.trail.record_pipeline_outcome(tok, swell, rank, {"ood": True})
        summary = self.trail.get_summary()
        self.assertEqual(summary.total_events, 1)
        self.assertEqual(summary.ood_rejected_events, 1)

    def test_atomic_snapshot_export_valid_json(self) -> None:
        """Atomic snapshot export writes valid JSON containing summary and entries."""
        tok = _dummy_tokens("0.22μm PES 纯水")
        sheet = SwellInhibitionSheet("dict-v1", "hash-1", False)
        swell = SwellBlockDecision("dict-v1", "hash-1", False, ("RW-01",), (), sheet)
        rank = RankScoreResult(False, None, -4.0, 0.45, 0.9, 0.65, ())
        self.trail.record_pipeline_outcome(tok, swell, rank, {"ok": True})

        out_file = self.tmp_dir / "exports" / "trail_snapshot.json"
        exported = self.trail.export_snapshot(out_file)
        self.assertEqual(exported.exported_count, 1)
        parsed = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(parsed["summary"]["config_hash"], "hash-1")
        self.assertEqual(len(parsed["entries"]), 1)

    def test_query_hash_deterministic(self) -> None:
        """Identical queries produce identical SHA-256 prefix query_hash values."""
        tok = _dummy_tokens("0.22μm PES 纯水")
        sheet = SwellInhibitionSheet("dict-v1", "hash-1", False)
        swell = SwellBlockDecision("dict-v1", "hash-1", False, (), (), sheet)
        rank = RankScoreResult(False, None, -3.0, 0.45, 0.8, 0.65, ())
        e1 = self.trail.record_pipeline_outcome(tok, swell, rank, {"n": 1})
        e2 = self.trail.record_pipeline_outcome(tok, swell, rank, {"n": 2})
        self.assertEqual(e1.query_hash, e2.query_hash)

    def test_sync_transitions_increment(self) -> None:
        """Each sync_config_version call increments sync_transitions telemetry."""
        self.trail.sync_config_version("dict-v2", "hash-2")
        self.trail.sync_config_version("dict-v3", "hash-3")
        state = self.trail.get_runtime_state()
        self.assertEqual(state["sync_transitions"], 3)
        self.assertEqual(state["dict_version"], "dict-v3")


if __name__ == "__main__":
    unittest.main()
