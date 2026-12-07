"""Unit tests for acid_swell_blocker incompatibility sheet and hot-reload sync."""

from __future__ import annotations

import unittest

from membrane_filter_query.acid_swell_blocker import AcidSwellBlockerService, SwellBlockRule
from membrane_filter_query.polymer_compat_norm import CompatRule, PolymerCompatNormService
from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService
from membrane_filter_query.solvent_alias_net import SolventAliasNetService


class TestAcidSwellBlocker(unittest.TestCase):
    """Independent tests for chemical swelling detection and replacement filtering."""

    def setUp(self) -> None:
        self.tokenizer = PoreSizeTokenizerService(
            polymer_aliases={"PTFE": ["ptfe"], "PVDF": ["pvdf"], "MCE": ["mce"], "NYLON66": ["nylon66", "尼龙66"]},
            solvent_aliases={"ACETONE": ["丙酮"], "DMSO": ["dmso"], "HCL_CONC": ["浓盐酸"], "WATER_HPLC": ["纯水"]},
            mesh_to_micron={"400": 38.0},
        )
        self.compat = PolymerCompatNormService(
            [
                CompatRule("R1", 100, 90, "MCE", "KETONE", "FORBIDDEN", "PTFE", "MCE溶解"),
                CompatRule("R2", 95, 85, "PVDF", "POLAR_APROTIC", "FORBIDDEN", "PTFE", "PVDF溶胀"),
                CompatRule("R3", 50, 40, "PTFE", "*", "COMPATIBLE", "PTFE", "PTFE安全"),
            ]
        )
        self.alias_svc = SolventAliasNetService(
            solvent_aliases={"ACETONE": ["丙酮"], "DMSO": ["dmso"], "HCL_CONC": ["浓盐酸"]},
            alias_edges=[("丙酮", "acetone")],
        )
        self.rules = [
            SwellBlockRule("SW-1", "MCE", ("ACETONE",), "DISSOLVE", 9.8, 1200.0, "PTFE", "MCE在丙酮中溶解"),
            SwellBlockRule("SW-2", "PVDF", ("DMSO",), "SWELL", 2.9, 320.0, "PTFE", "PVDF在DMSO中溶胀"),
            SwellBlockRule("SW-3", "NYLON66", ("HCL_CONC",), "DEGRADE", 5.4, 760.0, "PTFE", "尼龙在浓盐酸水解"),
        ]
        self.blocker = AcidSwellBlockerService(self.rules, dict_version="v1", config_hash="hash-v1")

    def test_mce_acetone_generates_dissolve_sheet(self) -> None:
        """MCE + acetone emits DISSOLVE inhibition item with PTFE safe replacement."""
        tok = self.tokenizer.tokenize("0.22μm MCE 丙酮")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        decision = self.blocker.evaluate(tok, cmp, exp)
        self.assertTrue(decision.inhibition_sheet.has_hazard)
        self.assertEqual(decision.inhibition_sheet.blocked_polymers, ("MCE",))
        self.assertEqual(decision.inhibition_sheet.safe_replacements, ("PTFE",))
        self.assertEqual(decision.inhibition_sheet.items[0].severity, "DISSOLVE")

    def test_ptfe_acetone_has_no_hazard(self) -> None:
        """PTFE + acetone passes without any swell inhibition items."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 丙酮")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        decision = self.blocker.evaluate(tok, cmp, exp)
        self.assertFalse(decision.inhibition_sheet.has_hazard)
        self.assertEqual(decision.inhibition_sheet.items, ())
        self.assertGreaterEqual(len(decision.approved_candidate_ids), 1)

    def test_pvdf_dmso_swell_sheet_ordered_by_severity(self) -> None:
        """PVDF + DMSO detects SWELL hazard with exact ratio and extractable ppm."""
        tok = self.tokenizer.tokenize("0.45μm PVDF DMSO")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        decision = self.blocker.evaluate(tok, cmp, exp)
        self.assertTrue(decision.inhibition_sheet.has_hazard)
        item = decision.inhibition_sheet.items[0]
        self.assertEqual(item.rule_id, "SW-2")
        self.assertAlmostEqual(item.swell_ratio, 2.9, places=2)
        self.assertAlmostEqual(item.extractable_ppm, 320.0, places=1)

    def test_cached_decision_reused_for_identical_hash(self) -> None:
        """Repeated evaluation under same config_hash hits decision cache."""
        tok = self.tokenizer.tokenize("0.45μm 尼龙66 浓盐酸")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        d1 = self.blocker.evaluate(tok, cmp, exp)
        d2 = self.blocker.evaluate(tok, cmp, exp)
        self.assertFalse(d1.cache_hit)
        self.assertTrue(d2.cache_hit)

    def test_apply_config_snapshot_invalidates_and_adds_rule(self) -> None:
        """Hot-reloading swell rules updates config_hash and blocks newly added solvent pairs."""
        tok = self.tokenizer.tokenize("0.45μm PTFE 纯水")
        cmp = self.compat.normalize(tok)
        exp = self.alias_svc.expand_and_rewrite(tok, cmp)
        before = self.blocker.evaluate(tok, cmp, exp)
        self.assertFalse(before.inhibition_sheet.has_hazard)

        new_payload = {
            "swell_block_rules": [
                {
                    "rule_id": "SW-CUSTOM",
                    "polymer": "PTFE",
                    "solvents": ["WATER_HPLC"],
                    "severity": "SWELL",
                    "swell_ratio": 1.4,
                    "extractable_ppm": 55.0,
                    "replacement": "PES",
                    "reason": "疏水膜水相通量阻塞预警",
                }
            ]
        }
        self.blocker.apply_config_snapshot("v2", "hash-v2", new_payload)
        after = self.blocker.evaluate(tok, cmp, exp)
        self.assertFalse(after.cache_hit)
        self.assertEqual(after.config_hash, "hash-v2")
        self.assertTrue(after.inhibition_sheet.has_hazard)
        self.assertEqual(after.inhibition_sheet.safe_replacements, ("PES",))

    def test_runtime_state_telemetry(self) -> None:
        """Runtime telemetry exposes module name, version, hash, and rule count."""
        state = self.blocker.get_runtime_state()
        self.assertEqual(state["module"], "acid_swell_blocker")
        self.assertEqual(state["dict_version"], "v1")
        self.assertEqual(state["rule_count"], 3)


if __name__ == "__main__":
    unittest.main()
