"""Unit tests for solvent_alias_net covering , , and ."""

from __future__ import annotations

import unittest

from membrane_filter_query.polymer_compat_norm import CompatRule, PolymerCompatNormService
from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService
from membrane_filter_query.solvent_alias_net import (
    SolventAliasNetService,
    StaleDictionaryHashError,
)


class TestSolventAliasNet(unittest.TestCase):
    """Independent tests for Tarjan cycle condensation and sterile-guarded beam search."""

    def setUp(self) -> None:
        self.aliases = {
            "ACETONE": ["丙酮", "阿西酮", "acetone", "dmk"],
            "ETHYL_ACETATE": ["乙酸乙酯", "醋酸乙酯", "etoac"],
            "DMSO": ["dmso", "二甲亚砜", "二甲基亚砜"],
        }
        self.cyclic_edges = [
            ("丙酮", "阿西酮"),
            ("阿西酮", "dmk"),
            ("dmk", "acetone"),
            ("acetone", "丙酮"),
            ("乙酸乙酯", "醋酸乙酯"),
            ("醋酸乙酯", "etoac"),
            ("etoac", "乙酸乙酯"),
            ("dmso", "二甲亚砜"),
            ("二甲亚砜", "dmso"),
        ]
        self.tokenizer = PoreSizeTokenizerService(
            polymer_aliases={"PTFE": ["ptfe"], "MCE": ["mce"], "NYLON66": ["nylon", "尼龙66"]},
            solvent_aliases=self.aliases,
            mesh_to_micron={"400": 38.0},
        )
        self.compat = PolymerCompatNormService(
            [
                CompatRule("R1", 100, 90, "MCE", "KETONE", "FORBIDDEN", "PTFE", "MCE不耐酮"),
                CompatRule("R2", 50, 40, "PTFE", "*", "COMPATIBLE", "PTFE", "PTFE通用"),
                CompatRule("R3", 60, 60, "NYLON66", "ESTER", "COMPATIBLE", "NYLON66", "尼龙耐酯"),
            ]
        )
        self.svc = SolventAliasNetService(
            solvent_aliases=self.aliases,
            alias_edges=self.cyclic_edges,
            sterile_boundary_um=0.22,
            beam_width=3,
            dict_version="v1",
            config_hash="hash-v1",
        )

    def test_tarjan_cycle_condensation(self) -> None:
        """Multi-node cyclic solvent synonym graphs collapse cleanly via Tarjan SCC."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 阿西酮")
        cmp = self.compat.normalize(tok)
        res = self.svc.expand_and_rewrite(tok, cmp)
        self.assertGreaterEqual(res.cycle_count_detected, 3)
        self.assertTrue(any(c.had_cycle for c in res.scc_components_used))
        self.assertEqual(res.scc_components_used[0].canonical_term, "丙酮")
        self.assertEqual(set(res.scc_components_used[0].members), {"丙酮", "阿西酮", "acetone", "dmk"})

    def test_beam_search_blocks_sterile_reverse_relaxation(self) -> None:
        """Coarse 0.45um query must never relax downward to 0.22um sterilizing grade."""
        tok = self.tokenizer.tokenize("0.45μm 尼龙66 乙酸乙酯 能否用0.22μm替代")
        cmp = self.compat.normalize(tok)
        res = self.svc.expand_and_rewrite(tok, cmp)
        for cand in res.candidates:
            self.assertIsNotNone(cand.pore_um)
            self.assertGreater(cand.pore_um or 0.0, 0.22)
        self.assertTrue(
            any(b.reason_code == "REVERSE_STERILE_RELAXATION_BLOCKED" for b in res.blocked_transitions)
        )

    def test_sterile_query_blocks_non_sterile_widening(self) -> None:
        """Sterile 0.22um query blocks secondary widening to 0.45um."""
        tok = self.tokenizer.tokenize("0.22μm PTFE 乙酸乙酯 0.45μm")
        cmp = self.compat.normalize(tok)
        res = self.svc.expand_and_rewrite(tok, cmp)
        for cand in res.candidates:
            self.assertLessEqual(cand.pore_um or 0.0, 0.22)
        self.assertTrue(
            any(b.reason_code == "STERILE_GRADE_DOWNGRADE_BLOCKED" for b in res.blocked_transitions)
        )

    def test_stale_hash_detection(self) -> None:
        """Calling rewrite with outdated config_hash raises StaleDictionaryHashError."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 丙酮")
        cmp = self.compat.normalize(tok)
        with self.assertRaises(StaleDictionaryHashError):
            self.svc.expand_and_rewrite(tok, cmp, expected_config_hash="hash-expired")

    def test_cache_hit_and_invalidation_on_snapshot(self) -> None:
        """Applying a new config snapshot updates config_hash and invalidates rewrite cache."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 丙酮")
        cmp = self.compat.normalize(tok)
        first = self.svc.expand_and_rewrite(tok, cmp)
        second = self.svc.expand_and_rewrite(tok, cmp)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        self.svc.apply_config_snapshot(
            version="v2",
            config_hash="hash-v2",
            payload={"solvent_aliases": self.aliases, "solvent_alias_edges": self.cyclic_edges},
        )
        third = self.svc.expand_and_rewrite(tok, cmp)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "hash-v2")
        self.assertEqual(third.dict_version, "v2")

    def test_beam_width_bound_enforced(self) -> None:
        """Candidate pool size is strictly bounded by configured beam_width."""
        tok = self.tokenizer.tokenize("0.45μm MCE 丙酮")
        cmp = self.compat.normalize(tok)
        res = self.svc.expand_and_rewrite(tok, cmp)
        self.assertLessEqual(len(res.candidates), 3)
        self.assertGreaterEqual(len(res.candidates), 1)


if __name__ == "__main__":
    unittest.main()
