"""Unit tests for pore_size_tokenizer including  byte-offset alignment."""

from __future__ import annotations

import unittest

from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService


class TestPoreSizeTokenizer(unittest.TestCase):
    """Independent tests for mixed micron/mesh/diameter tokenization."""

    def setUp(self) -> None:
        self.svc = PoreSizeTokenizerService(
            polymer_aliases={
                "PTFE": ["ptfe", "聚四氟乙烯", "疏水ptfe", "亲水ptfe"],
                "MCE": ["mce", "混合纤维素酯", "混纤"],
                "NYLON66": ["nylon66", "尼龙66", "尼龙"],
                "PES": ["pes", "聚醚砜"],
                "PP": ["pp", "聚丙烯"],
            },
            solvent_aliases={
                "ACETONE": ["丙酮", "阿西酮", "acetone"],
                "ETHYL_ACETATE": ["乙酸乙酯", "etoac"],
                "HCL_CONC": ["浓盐酸", "hcl"],
            },
            mesh_to_micron={"200": 75.0, "400": 38.0},
        )

    def test_byte_offset_multibyte_fullwidth(self) -> None:
        """Fullwidth digits, Greek micro, superscript, and CJK keep exact UTF-8 offsets."""
        raw = "０．４５μｍ² 混合纤维素酯 ２５㎜ 过滤阿西酮"
        res = self.svc.tokenize(raw)
        self.assertTrue(res.norm_info.had_fullwidth)
        self.assertTrue(res.norm_info.had_greek_micro)
        self.assertTrue(res.norm_info.had_superscript)
        self.assertIn(0.45, res.pore_um_values)
        self.assertIn(25.0, res.diameter_mm_values)
        self.assertEqual(res.polymers, ("MCE",))
        self.assertEqual(res.solvent_terms, ("ACETONE",))
        self.assertTrue(self.svc.verify_byte_alignment(raw, res.spans))
        raw_bytes = raw.encode("utf-8")
        for span in res.spans:
            self.assertEqual(
                raw_bytes[span.raw_byte_start:span.raw_byte_end].decode("utf-8"),
                raw[span.raw_char_start:span.raw_char_end],
            )

    def test_micro_sign_u00b5_and_greek_u03bc(self) -> None:
        """Both U+00B5 micro sign and U+03BC Greek mu map to micrometer values."""
        res_u00b5 = self.svc.tokenize("0.22\u00b5m PES 33mm")
        res_u03bc = self.svc.tokenize("0.22\u03bcm PES 33mm")
        self.assertEqual(res_u00b5.primary_pore_um(), 0.22)
        self.assertEqual(res_u03bc.primary_pore_um(), 0.22)
        self.assertTrue(res_u00b5.sterile_requested)
        self.assertEqual(res_u00b5.primary_diameter_mm(), 33.0)

    def test_scientific_exponent_and_nanometer_conversion(self) -> None:
        """Scientific notation 1.0x10^-7m and nanometer 220nm normalize to um."""
        res_sci = self.svc.tokenize("1.0×10⁻⁷m PTFE 13mm EtOAc")
        self.assertAlmostEqual(res_sci.primary_pore_um() or 0.0, 0.1, places=6)
        res_nm = self.svc.tokenize("220nm 聚醚砜 滤器")
        self.assertAlmostEqual(res_nm.primary_pore_um() or 0.0, 0.22, places=6)

    def test_mesh_to_micron_conversion(self) -> None:
        """Mesh notation 400目 converts to 38.0um and verifies byte offsets."""
        raw = "400目 聚丙烯 25mm 粗滤"
        res = self.svc.tokenize(raw)
        self.assertEqual(res.primary_pore_um(), 38.0)
        self.assertEqual(res.polymers, ("PP",))
        self.assertFalse(res.sterile_requested)
        self.assertTrue(self.svc.verify_byte_alignment(raw, res.spans))

    def test_empty_and_whitespace_guard(self) -> None:
        """Blank or control-only inputs return guarded empty result."""
        res = self.svc.tokenize("  \t\n ")
        self.assertTrue(res.is_empty_or_whitespace)
        self.assertEqual(res.spans, ())
        self.assertEqual(res.membrane_signal_score, 0.0)

    def test_non_membrane_consumable_low_signal(self) -> None:
        """Centrifuge tubes and pipette tips receive near-zero membrane signal score."""
        res = self.svc.tokenize("50ml 聚丙烯离心管 带刻度")
        self.assertFalse(res.is_empty_or_whitespace)
        self.assertLess(res.membrane_signal_score, 0.25)


if __name__ == "__main__":
    unittest.main()
