"""Unit tests for filtrate_rank_scorer covering  and ."""

from __future__ import annotations

import math
import unittest

from membrane_filter_query.acid_swell_blocker import AcidSwellBlockerService, SwellBlockRule
from membrane_filter_query.filtrate_rank_scorer import (
    FiltrateRankScorerService,
    MembraneSkuSpec,
    compute_helmholtz_energy,
    stable_softmax,
)
from membrane_filter_query.polymer_compat_norm import CompatRule, PolymerCompatNormService
from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService
from membrane_filter_query.solvent_alias_net import SolventAliasNetService


class TestFiltrateRankScorer(unittest.TestCase):
    """Independent tests for shifted-softmax stability and energy OOD gating."""

    def setUp(self) -> None:
        self.skus = [
            MembraneSkuSpec(
                "SKU-PTFE-022", "疏水PTFE 0.22μm 25mm", "PTFE", "HYDROPHOBIC",
                0.22, 25.0, True, ("ACETONE", "HCL_CONC", "DMSO"), "IN_STOCK", 1.5,
            ),
            MembraneSkuSpec(
                "SKU-PTFE-045", "疏水PTFE 0.45μm 25mm", "PTFE", "HYDROPHOBIC",
                0.45, 25.0, False, ("ACETONE", "HCL_CONC", "DMSO"), "IN_STOCK", 1.6,
            ),
            MembraneSkuSpec(
                "SKU-PES-022", "PES 0.22μm 33mm", "PES", "HYDROPHILIC",
                0.22, 33.0, True, ("WATER_HPLC",), "IN_STOCK", 1.55,
            ),
            MembraneSkuSpec(
                "SKU-MCE-045", "MCE 0.45μm 47mm", "MCE", "HYDROPHILIC",
                0.45, 47.0, True, ("WATER_HPLC",), "IN_STOCK", 1.2,
            ),
        ]
        self.tokenizer = PoreSizeTokenizerService(
            polymer_aliases={"PTFE": ["ptfe"], "PES": ["pes"], "MCE": ["mce"], "PP": ["pp", "聚丙烯"]},
            solvent_aliases={"ACETONE": ["丙酮"], "WATER_HPLC": ["纯水", "缓冲液"]},
            mesh_to_micron={"400": 38.0},
        )
        self.compat = PolymerCompatNormService(
            [
                CompatRule("R1", 100, 90, "MCE", "KETONE", "FORBIDDEN", "PTFE", "MCE不耐酮"),
                CompatRule("R2", 70, 72, "PES", "AQUEOUS", "COMPATIBLE", "PES", "PES适配水相"),
                CompatRule("R3", 50, 40, "PTFE", "*", "COMPATIBLE", "PTFE", "PTFE通用"),
            ]
        )
        self.alias_svc = SolventAliasNetService(
            solvent_aliases={"ACETONE": ["丙酮"], "WATER_HPLC": ["纯水", "缓冲液"]},
            alias_edges=[("丙酮", "acetone")],
        )
        self.blocker = AcidSwellBlockerService(
            [SwellBlockRule("SW-1", "MCE", ("ACETONE",), "DISSOLVE", 9.8, 1200.0, "PTFE", "溶解")]
        )
        self.scorer = FiltrateRankScorerService(self.skus)

    def test_shifted_softmax_extreme_logits(self) -> None:
        """Shifted Softmax remains finite and normalized at +/-500 and +/-1200 logits."""
        high_probs = stable_softmax([500.0, 499.0, -500.0], temperature=0.5)
        self.assertTrue(all(math.isfinite(p) for p in high_probs))
        self.assertAlmostEqual(sum(high_probs), 1.0, places=9)
        self.assertGreater(high_probs[0], high_probs[1])
        self.assertEqual(high_probs[2], 0.0)

        extreme_probs = self.scorer.calibrate_logits([1200.0, 1198.5, -1200.0], temperature=0.65)
        self.assertTrue(all(math.isfinite(p) for p in extreme_probs))
        self.assertAlmostEqual(sum(extreme_probs), 1.0, places=9)

        low_probs = stable_softmax([-500.0, -501.0, -502.0], temperature=0.65)
        self.assertTrue(all(math.isfinite(p) for p in low_probs))
        self.assertAlmostEqual(sum(low_probs), 1.0, places=9)
        self.assertGreater(low_probs[0], low_probs[1])

    def test_energy_ood_rejection(self) -> None:
        """Non-membrane consumables trigger high free energy and OOD rejection."""
        for ood_query in ("50ml 聚丙烯离心管 带刻度", "1000ul 移液器吸头 盒装", "玻璃烧杯 500ml"):
            tok = self.tokenizer.tokenize(ood_query)
            cmp = self.compat.normalize(tok)
            exp = self.alias_svc.expand_and_rewrite(tok, cmp)
            swl = self.blocker.evaluate(tok, cmp, exp)
            res = self.scorer.score_and_rank(tok, cmp, exp, swl)
            self.assertTrue(res.is_ood)
            self.assertEqual(res.ranked_skus, ())
            self.assertGreater(res.energy_score, res.energy_threshold)

    def test_helmholtz_energy_separation(self) -> None:
        """High-logit in-distribution vectors yield negative energy below threshold."""
        in_dist_energy = compute_helmholtz_energy([5.4, 3.8, 1.2], temperature=0.65)
        ood_energy = compute_helmholtz_energy([-1.8, -2.2, -2.9], temperature=0.65)
        self.assertLess(in_dist_energy, 0.0)
        self.assertGreater(ood_energy, 0.45)

    def test_safe_replacement_outranks_blocked_polymer(self) -> None:
        """MCE + acetone ranks PTFE 0.22um SKU above blocked MCE SKU."""
        tok = self.tokenizer.tokenize("0.22μm MCE 25mm 丙酮")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        swl = self.blocker.evaluate(tok, cmp, exp)
        res = self.scorer.score_and_rank(tok, cmp, exp, swl)
        self.assertFalse(res.is_ood)
        self.assertEqual(res.ranked_skus[0].sku_id, "SKU-PTFE-022")

    def test_coarse_pore_prefers_non_sterile_match(self) -> None:
        """0.45um organic query ranks 0.45um PTFE ahead of 0.22um sterile PTFE."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 25mm 丙酮")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        swl = self.blocker.evaluate(tok, cmp, exp)
        res = self.scorer.score_and_rank(tok, cmp, exp, swl)
        self.assertFalse(res.is_ood)
        self.assertEqual(res.ranked_skus[0].sku_id, "SKU-PTFE-045")

    def test_empty_query_rejected_gracefully(self) -> None:
        """Whitespace-only query returns EMPTY_QUERY_GUARD without raising."""
        tok = self.tokenizer.tokenize("   ")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        swl = self.blocker.evaluate(tok, cmp, exp)
        res = self.scorer.score_and_rank(tok, cmp, exp, swl)
        self.assertTrue(res.is_ood)
        self.assertEqual(res.ood_reason, "EMPTY_QUERY_GUARD")


if __name__ == "__main__":
    unittest.main()
