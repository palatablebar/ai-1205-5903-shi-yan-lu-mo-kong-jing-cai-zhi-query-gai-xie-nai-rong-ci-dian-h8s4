"""Unit tests for polymer_compat_norm including  rule order invariance."""

from __future__ import annotations

import random
import unittest

from membrane_filter_query.polymer_compat_norm import CompatRule, PolymerCompatNormService
from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService


class TestPolymerCompatNorm(unittest.TestCase):
    """Independent tests for deterministic polymer-solvent compatibility normalization."""

    def setUp(self) -> None:
        self.tokenizer = PoreSizeTokenizerService(
            polymer_aliases={
                "PTFE": ["ptfe"],
                "PVDF": ["pvdf"],
                "NYLON66": ["nylon66", "尼龙66"],
                "PES": ["pes", "聚醚砜"],
                "MCE": ["mce", "混合纤维素酯"],
            },
            solvent_aliases={
                "ACETONE": ["丙酮", "acetone"],
                "HCL_CONC": ["浓盐酸", "hcl"],
                "DMSO": ["dmso", "二甲亚砜"],
                "WATER_HPLC": ["纯水", "缓冲液"],
            },
            mesh_to_micron={"400": 38.0},
        )
        self.rules = [
            CompatRule("R-MCE-KETONE", 100, 90, "MCE", "KETONE", "FORBIDDEN", "PTFE", "MCE溶解"),
            CompatRule("R-NYLON-ACID", 98, 88, "NYLON66", "STRONG_ACID", "FORBIDDEN", "PTFE", "尼龙酸解"),
            CompatRule("R-PTFE-ANY", 50, 40, "PTFE", "*", "COMPATIBLE", "PTFE", "PTFE惰性"),
            CompatRule("R-PTFE-WATER", 70, 75, "PTFE", "AQUEOUS", "CONDITIONAL", "PES", "疏水需润湿"),
            CompatRule("R-PES-WATER", 65, 72, "PES", "AQUEOUS", "COMPATIBLE", "PES", "PES水相适配"),
            CompatRule("R-WILDCARD", 10, 10, "*", "*", "CONDITIONAL", "PTFE", "默认谨慎"),
        ]

    def test_rule_order_invariance(self) -> None:
        """Reversing or shuffling rules produces identical compatibility verdicts."""
        baseline_svc = PolymerCompatNormService(self.rules)
        reversed_svc = PolymerCompatNormService(list(reversed(self.rules)))
        shuffled_rules = list(self.rules)
        random.Random(42).shuffle(shuffled_rules)
        shuffled_svc = PolymerCompatNormService(shuffled_rules)

        queries = [
            "0.22μm MCE 丙酮",
            "0.45μm 尼龙66 浓盐酸",
            "0.22μm PTFE 纯水",
            "0.22μm PES 缓冲液",
        ]
        for q in queries:
            tok = self.tokenizer.tokenize(q)
            b_res = baseline_svc.normalize(tok).to_dict()
            r_res = reversed_svc.normalize(tok).to_dict()
            s_res = shuffled_svc.normalize(tok).to_dict()
            self.assertEqual(b_res, r_res)
            self.assertEqual(b_res, s_res)
        self.assertEqual(baseline_svc.get_ordered_rule_ids(), shuffled_svc.get_ordered_rule_ids())

    def test_specific_rule_beats_wildcard_priority(self) -> None:
        """Higher-priority PTFE+AQUEOUS rule preempts generic PTFE+* rule."""
        svc = PolymerCompatNormService(self.rules)
        tok = self.tokenizer.tokenize("0.22μm PTFE 纯水")
        res = svc.normalize(tok)
        self.assertEqual(res.overall_verdict, "CONDITIONAL")
        self.assertEqual(res.verdicts[0].matched_rule_id, "R-PTFE-WATER")
        self.assertEqual(res.verdicts[0].recommended_polymer, "PES")

    def test_forbidden_polymer_rewritten_to_ptfe(self) -> None:
        """MCE with acetone is forbidden and normalized to PTFE."""
        svc = PolymerCompatNormService(self.rules)
        tok = self.tokenizer.tokenize("0.22μm MCE 丙酮")
        res = svc.normalize(tok)
        self.assertEqual(res.overall_verdict, "FORBIDDEN")
        self.assertEqual(res.forbidden_polymers, ("MCE",))
        self.assertEqual(res.normalized_polymers, ("PTFE",))

    def test_unknown_solvent_triggers_conditional_caution(self) -> None:
        """Unregistered solvent yields CONDITIONAL verdict and preserves PTFE fallback."""
        svc = PolymerCompatNormService(self.rules)
        tok = self.tokenizer.tokenize("0.22μm 尼龙66 未知溶剂XYZ")
        res = svc.normalize(tok)
        self.assertTrue(res.has_unknown_solvent)
        self.assertEqual(res.overall_verdict, "CONDITIONAL")
        self.assertIn("PTFE", res.normalized_polymers)

    def test_explicit_solvent_override_merged(self) -> None:
        """Explicit solvents passed by caller are merged into compatibility check."""
        svc = PolymerCompatNormService(self.rules)
        tok = self.tokenizer.tokenize("0.45μm 尼龙66")
        res = svc.normalize(tok, explicit_solvents=("HCL_CONC",))
        self.assertEqual(res.overall_verdict, "FORBIDDEN")
        self.assertIn("HCL_CONC", res.solvents)

    def test_reload_rules_updates_evaluation(self) -> None:
        """Reloading rules dynamically updates normalized recommendations."""
        svc = PolymerCompatNormService(self.rules)
        new_rule = CompatRule(
            "R-PES-DMSO", 99, 95, "PES", "POLAR_APROTIC", "FORBIDDEN", "PTFE", "PES溶解"
        )
        svc.reload_rules([*self.rules, new_rule])
        tok = self.tokenizer.tokenize("0.22μm PES DMSO")
        res = svc.normalize(tok)
        self.assertEqual(res.overall_verdict, "FORBIDDEN")
        self.assertEqual(res.verdicts[0].matched_rule_id, "R-PES-DMSO")


if __name__ == "__main__":
    unittest.main()
