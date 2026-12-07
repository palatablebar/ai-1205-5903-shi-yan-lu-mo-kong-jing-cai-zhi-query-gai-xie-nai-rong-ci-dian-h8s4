"""Regression tests for version-consistent hot release retrieval.

Covers the four change requirements from the work order:

1. One request always ranks under a single pinned rule version, even when a hot
   release lands while concurrent retrievals are in flight (no mixed versions).
2. Newly published solvent colloquial names are recognized from the raw query
   text without passing ``explicit_solvents``.
3. Updated solvent family rules recompute compatibility under the new families,
   and the ranking uses the released sterile boundary consistently.
4. When new incompatibility rules block every original candidate (including the
   first replacement), verified safe materials enter recall/ranking and banned
   polymers never reappear on the leaderboard.
"""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from membrane_filter_query.server import FilterPipelineRuntime, create_http_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def _base_runtime(tmp_dir: Path) -> FilterPipelineRuntime:
    return FilterPipelineRuntime(
        db_path=tmp_dir / "versioned.db",
        config_dir=REPO_ROOT / "configs",
        sample_dir=REPO_ROOT / "sample_data",
        manifest_dir=tmp_dir,
    )


def _ac2o_payload(runtime: FilterPipelineRuntime, *, boundary: float | None = 0.22) -> dict:
    """v2-style payload adding the 醋酐 colloquial alias and a KETONE family."""
    payload = copy.deepcopy(runtime.defaults_cfg)
    payload["solvent_aliases"]["ACETIC_ANHYDRIDE"] = ["乙酸酐", "醋酐", "ac2o"]
    payload["solvent_alias_edges"].extend(
        [["乙酸酐", "醋酐"], ["醋酐", "乙酸酐"], ["醋酐", "ac2o"]]
    )
    payload["solvent_families"] = {"ACETIC_ANHYDRIDE": "KETONE"}
    payload["swell_block_rules"].append(
        {
            "rule_id": "SWL-NYLON-AC2O",
            "polymer": "NYLON66",
            "solvents": ["ACETIC_ANHYDRIDE"],
            "severity": "DEGRADE",
            "swell_ratio": 3.1,
            "extractable_ppm": 410.0,
            "replacement": "PTFE",
            "reason": "尼龙66在醋酐中发生酰化降解",
        }
    )
    if boundary is not None:
        payload["sterile_boundary_um"] = boundary
    return payload


class TestVersionedRuleRetrieval(unittest.TestCase):
    """Behavioral tests for pinned-bundle retrieval and safe-substitute recall."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.runtime = _base_runtime(self.tmp_dir)
        self.v1_state = self.runtime.release_service.get_active_state()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_uniform_hashes(self, res: dict) -> str:
        """Every pipeline section of one response must bind the same rule hash."""
        hashes = {
            res["config_hash"],
            res["compatibility"]["config_hash"],
            res["rewrites"]["config_hash"],
            res["swell_inhibition"]["config_hash"],
            res["ranking"]["config_hash"],
        }
        self.assertEqual(len(hashes), 1, f"mixed rule versions in response: {hashes}")
        self.assertEqual(res["compatibility"]["dict_version"], res["dict_version"])
        self.assertEqual(res["ranking"]["dict_version"], res["dict_version"])
        return res["config_hash"]

    def test_new_colloquial_alias_recognized_from_raw_text(self) -> None:
        """A released nickname (醋酐) is tokenized from the query with no explicit solvent."""
        receipt = self.runtime.release_service.release(
            version="dict-versioned-alias-v2",
            payload=_ac2o_payload(self.runtime),
            expected_revision=self.v1_state.active_revision,
        )

        res = self.runtime.process_query("0.45μm 尼龙66 25mm 过滤醋酐")
        self._assert_uniform_hashes(res)
        self.assertEqual(res["config_hash"], receipt.config_hash)

        solvent_spans = [s for s in res["tokens"]["spans"] if s["kind"] == "SOLVENT"]
        self.assertTrue(any(s["normalized_value"] == "ACETIC_ANHYDRIDE" for s in solvent_spans))
        self.assertIn("ACETIC_ANHYDRIDE", res["compatibility"]["solvents"])
        self.assertTrue(res["swell_inhibition"]["inhibition_sheet"]["has_hazard"])
        self.assertIn("NYLON66", res["swell_inhibition"]["inhibition_sheet"]["blocked_polymers"])
        self.assertIn("PTFE", res["swell_inhibition"]["inhibition_sheet"]["safe_replacements"])

        # Audit trail row is bound to the same released version.
        entries = self.runtime.trail_service.recent_entries(limit=5)
        self.assertTrue(
            any(e.config_hash == receipt.config_hash and e.dict_version == receipt.active_version for e in entries)
        )

    def test_family_reclassification_recomputes_compat_and_board(self) -> None:
        """Mapping a new solvent code into KETONE re-runs family rules and bans MCE."""
        receipt = self.runtime.release_service.release(
            version="dict-versioned-family-v2",
            payload=_ac2o_payload(self.runtime),
            expected_revision=self.v1_state.active_revision,
        )

        res = self.runtime.process_query("0.22μm MCE 25mm 醋酐")
        self._assert_uniform_hashes(res)
        self.assertEqual(res["config_hash"], receipt.config_hash)

        compat = res["compatibility"]
        self.assertEqual(compat["solvent_classes"], ["KETONE"])
        self.assertEqual(compat["overall_verdict"], "FORBIDDEN")
        mce_verdicts = [v for v in compat["verdicts"] if v["polymer"] == "MCE"]
        self.assertTrue(mce_verdicts)
        self.assertEqual(mce_verdicts[0]["solvent_class"], "KETONE")
        self.assertEqual(mce_verdicts[0]["matched_rule_id"], "CMP-01-MCE-KETONE-BLOCK")
        self.assertIn("MCE", compat["forbidden_polymers"])

        board = res["ranking"]["ranked_skus"]
        self.assertTrue(board)
        self.assertEqual(board[0]["polymer"], "PTFE")
        self.assertEqual(board[0]["pore_um"], 0.22)
        self.assertTrue(all(s["polymer"] != "MCE" for s in board))
        self.assertTrue(res["recall"]["expansion_triggered"])

    def test_family_rules_list_shape_and_alias_surface_resolution(self) -> None:
        """Family rules expressed as family->alias lists resolve colloquial surfaces too."""
        payload = copy.deepcopy(self.runtime.defaults_cfg)
        payload["solvent_aliases"]["WEIRD_KETONE"] = ["怪酮", "weird-ketone"]
        payload["solvent_family_rules"] = [
            {"solvent_class": "KETONE", "solvents": ["WEIRD_KETONE", "怪酮"]}
        ]
        self.runtime.release_service.release(
            version="dict-versioned-family-list-v2",
            payload=payload,
            expected_revision=self.v1_state.active_revision,
        )
        res = self.runtime.process_query("0.22μm PES 33mm 怪酮")
        self._assert_uniform_hashes(res)
        self.assertEqual(res["compatibility"]["solvent_classes"], ["KETONE"])
        self.assertEqual(res["compatibility"]["overall_verdict"], "FORBIDDEN")
        self.assertIn("PES", res["ranking"]["banned_polymers"])
        self.assertTrue(all(s["polymer"] != "PES" for s in res["ranking"]["ranked_skus"]))

    def test_released_sterile_boundary_drives_alias_guard_and_ranker(self) -> None:
        """A new sterile boundary (0.1um mycoplasma grade) is used by guard and ranking."""
        # v1 boundary 0.22: the 0.1um PES SKU is same-tier near the 0.22 query.
        before = self.runtime.process_query("0.22μm PES 25mm 缓冲液", top_k=12)
        self.assertEqual(before["ranking"]["sterile_boundary_um"], 0.22)
        before_pes010 = next(s for s in before["ranking"]["ranked_skus"] if s["sku_id"] == "FLT-PES-010-25")
        self.assertIn("SAME_TIER_PORE_NEAR", before_pes010["match_reasons"])
        self.assertNotIn("STERILE_REVERSE_PENALTY", before_pes010["match_reasons"])

        # Query mentioning both 0.22 and 0.1 under the old boundary is not a reverse block.
        old_boundary_query = self.runtime.process_query(
            "0.22μm PES 缓冲液 能否用0.1μm替代"
        )
        self.assertFalse(
            any(b["reason_code"] == "REVERSE_STERILE_RELAXATION_BLOCKED"
                for b in old_boundary_query["rewrites"]["blocked_transitions"])
        )

        receipt = self.runtime.release_service.release(
            version="dict-versioned-boundary-v3",
            payload=_ac2o_payload(self.runtime, boundary=0.1),
            expected_revision=self.v1_state.active_revision,
        )
        self.assertNotEqual(receipt.config_hash, self.v1_state.config_hash)

        after = self.runtime.process_query("0.22μm PES 25mm 缓冲液", top_k=12)
        self._assert_uniform_hashes(after)
        self.assertEqual(after["config_hash"], receipt.config_hash)
        self.assertEqual(after["sterile_boundary_um"], 0.1)
        self.assertEqual(after["ranking"]["sterile_boundary_um"], 0.1)
        self.assertEqual(after["rule_bundle"]["sterile_boundary_um"], 0.1)

        after_pes010 = next(s for s in after["ranking"]["ranked_skus"] if s["sku_id"] == "FLT-PES-010-25")
        self.assertIn("STERILE_REVERSE_PENALTY", after_pes010["match_reasons"])

        # The alias beam guard now treats 0.22 as coarse and 0.1 as the sterile side.
        boundary_query = self.runtime.process_query("0.22μm PES 缓冲液 能否用0.1μm替代")
        self._assert_uniform_hashes(boundary_query)
        self.assertTrue(
            any(b["reason_code"] == "REVERSE_STERILE_RELAXATION_BLOCKED"
                for b in boundary_query["rewrites"]["blocked_transitions"])
        )

    def test_all_originals_blocked_recalls_verified_substitutes_no_ban_leak(self) -> None:
        """New rules ban MCE and the declared first replacement PTFE; PES recall wins."""
        payload = copy.deepcopy(self.runtime.defaults_cfg)
        payload["solvent_aliases"]["NOVEL_AGENT_X"] = ["新溶媒Z", "novel-z"]
        payload["solvent_alias_edges"].extend(
            [["新溶媒Z", "novel-z"], ["novel-z", "新溶媒Z"]]
        )
        payload["solvent_families"] = {"NOVEL_AGENT_X": "NOVEL_AGENT"}
        payload["swell_block_rules"] = [
            {
                "rule_id": "SW-NEW-MCE",
                "polymer": "MCE",
                "solvents": ["NOVEL_AGENT_X"],
                "severity": "DISSOLVE",
                "swell_ratio": 9.9,
                "extractable_ppm": 1300.0,
                "replacement": "PTFE",
                "reason": "MCE在新溶媒中溶解",
            },
            {
                "rule_id": "SW-NEW-PTFE",
                "polymer": "PTFE",
                "solvents": ["NOVEL_AGENT_X"],
                "severity": "DISSOLVE",
                "swell_ratio": 8.8,
                "extractable_ppm": 1100.0,
                "replacement": "PES",
                "reason": "PTFE在新溶媒中同样失效",
            },
        ]
        receipt = self.runtime.release_service.release(
            version="dict-versioned-all-blocked-v4",
            payload=payload,
            expected_revision=self.v1_state.active_revision,
        )

        res = self.runtime.process_query("0.22μm MCE 25mm 新溶媒Z", top_k=5)
        self._assert_uniform_hashes(res)
        self.assertEqual(res["config_hash"], receipt.config_hash)
        self.assertIn("NOVEL_AGENT_X", res["compatibility"]["solvents"])

        ranking = res["ranking"]
        self.assertTrue(ranking["recall_expansion_triggered"])
        self.assertIn("MCE", ranking["banned_polymers"])
        self.assertIn("PTFE", ranking["banned_polymers"])
        # The verified safe substitute PES is the preferred recall polymer and tops board.
        self.assertEqual(ranking["replacement_polymers"][0], "PES")
        self.assertEqual(ranking["ranked_skus"][0]["polymer"], "PES")
        self.assertIn("FLT-PES-022-33", ranking["recalled_sku_ids"])

        board_polymers = [s["polymer"] for s in ranking["ranked_skus"]]
        self.assertNotIn("MCE", board_polymers)
        self.assertNotIn("PTFE", board_polymers)
        self.assertTrue(
            all(s["sku_id"] not in {"FLT-MCE-045-47"} for s in ranking["ranked_skus"])
        )

    def test_stale_expected_hash_is_rejected(self) -> None:
        """A caller pinning an outdated config hash receives StaleDictionaryHashError."""
        with self.assertRaises(Exception) as ctx:
            self.runtime.process_query(
                "0.22μm PES 33mm 缓冲液",
                expected_config_hash="0" * 24,
            )
        self.assertEqual(type(ctx.exception).__name__, "StaleDictionaryHashError")

    def test_rollback_restores_the_previous_rule_bundle(self) -> None:
        """Rollback re-serves the old immutable bundle: the new nickname stops matching."""
        query = "0.45μm 尼龙66 25mm 醋酐"
        before_v1 = self.runtime.process_query(query)
        self.assertEqual(before_v1["config_hash"], self.v1_state.config_hash)
        self.assertNotIn(
            "ACETIC_ANHYDRIDE",
            [s["normalized_value"] for s in before_v1["tokens"]["spans"] if s["kind"] == "SOLVENT"],
        )

        receipt = self.runtime.release_service.release(
            version="dict-versioned-rollback-v2",
            payload=_ac2o_payload(self.runtime),
            expected_revision=self.v1_state.active_revision,
        )
        after_release = self.runtime.process_query(query)
        self.assertEqual(after_release["config_hash"], receipt.config_hash)
        self.assertIn("ACETIC_ANHYDRIDE", after_release["compatibility"]["solvents"])

        rollback = self.runtime.release_service.rollback(
            target_version=self.v1_state.active_version,
            expected_revision=receipt.active_revision,
        )
        self.assertEqual(rollback.config_hash, self.v1_state.config_hash)

        after_rollback = self.runtime.process_query(query)
        self._assert_uniform_hashes(after_rollback)
        self.assertEqual(after_rollback["config_hash"], self.v1_state.config_hash)
        self.assertNotIn(
            "ACETIC_ANHYDRIDE",
            [s["normalized_value"] for s in after_rollback["tokens"]["spans"] if s["kind"] == "SOLVENT"],
        )
        self.assertFalse(
            after_rollback["swell_inhibition"]["inhibition_sheet"]["has_hazard"]
        )

    def test_concurrent_queries_during_releases_never_mix_versions(self) -> None:
        """Parallel retrievals overlapping repeated releases stay internally version-consistent."""
        base_payload = _ac2o_payload(self.runtime, boundary=0.22)
        base_receipt = self.runtime.release_service.release(
            version="dict-conc-base",
            payload=base_payload,
            expected_revision=self.v1_state.active_revision,
        )
        boundary_by_hash: dict[str, float] = {self.v1_state.config_hash: 0.22}
        boundary_by_hash[base_receipt.config_hash] = 0.22
        map_lock = threading.Lock()

        queries = (
            "０．２２μｍ 混纤 MCE 针头滤器 25mm 过滤阿西酮",
            "0.45μm 尼龙66 25mm 醋酐",
            "0.22μm PES 33mm 缓冲液",
            "0.45微米 PVDF 47mm 过滤二甲亚砜 DMSO",
            "400目 聚丙烯 PP 粗滤水相悬浊液 25mm",
            "1.0×10⁻⁷m PTFE 13mm 乙酸乙酯 EtOAc",
        )
        responses: list[dict] = []
        errors: list[BaseException] = []
        responses_lock = threading.Lock()
        barrier = threading.Barrier(9)

        def worker(worker_id: int, iterations: int = 18) -> None:
            barrier.wait(timeout=10)
            for i in range(iterations):
                query = queries[(worker_id + i) % len(queries)]
                try:
                    res = self.runtime.process_query(query, top_k=5)
                    hashes = {
                        res["config_hash"],
                        res["compatibility"]["config_hash"],
                        res["rewrites"]["config_hash"],
                        res["swell_inhibition"]["config_hash"],
                        res["ranking"]["config_hash"],
                    }
                    if len(hashes) != 1:
                        raise AssertionError(f"mixed hashes: {hashes}")
                    with map_lock:
                        expected_boundary = boundary_by_hash.get(res["config_hash"])
                    if expected_boundary is not None:
                        if res["ranking"]["sterile_boundary_um"] != expected_boundary:
                            raise AssertionError(
                                "boundary/hash mismatch: "
                                f"{res['ranking']['sterile_boundary_um']} != {expected_boundary}"
                            )
                    banned = set(res["ranking"]["banned_polymers"])
                    for sku in res["ranking"]["ranked_skus"]:
                        if sku["polymer"] in banned:
                            raise AssertionError(f"banned polymer {sku['polymer']} on board")
                    with responses_lock:
                        responses.append(res)
                except BaseException as exc:  # noqa: BLE001 - collected for assertion below
                    errors.append(exc)
                    return

        threads = [threading.Thread(target=worker, args=(wid,), daemon=True) for wid in range(8)]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)

        revision = base_receipt.active_revision
        for k in range(6):
            payload = copy.deepcopy(base_payload)
            boundary = 0.22 if k % 2 == 0 else 0.3
            payload["sterile_boundary_um"] = boundary
            receipt = self.runtime.release_service.release(
                version=f"dict-conc-rel-{k}",
                payload=payload,
                expected_revision=revision,
            )
            revision = receipt.active_revision
            with map_lock:
                boundary_by_hash[receipt.config_hash] = boundary
            time.sleep(0.01)

        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "concurrent worker did not finish")

        self.assertEqual(errors, [], msg=[repr(e) for e in errors])
        self.assertGreaterEqual(len(responses), 8 * 18 - 40)
        observed_hashes = {res["config_hash"] for res in responses}
        self.assertTrue(observed_hashes & set(boundary_by_hash))
        # Every observed response hash corresponds to a compiled immutable bundle.
        self.assertTrue(
            all(self.runtime.rule_bundles.has_hash(h) for h in observed_hashes)
        )


class TestVersionedHttpRelease(unittest.TestCase):
    """Live HTTP coverage for release -> raw-text recognition -> consistent board."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.runtime = _base_runtime(self.tmp_dir)
        self.server = create_http_server(host="127.0.0.1", port=0, runtime=self.runtime)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_http_release_then_raw_nickname_query_is_consistent(self) -> None:
        state = self.runtime.release_service.get_active_state()
        payload = _ac2o_payload(self.runtime)
        pub = self._post(
            "/api/v1/filter/dict/release",
            {"version": "dict-http-versioned-v2", "payload": payload,
             "expected_revision": state.active_revision},
        )
        receipt_hash = pub["receipt"]["config_hash"]

        rw = self._post(
            "/api/v1/filter/rewrite",
            {"query": "0.22μm MCE 25mm 醋酐", "top_k": 5},
        )
        self.assertEqual(rw["config_hash"], receipt_hash)
        self.assertEqual(rw["compatibility"]["config_hash"], receipt_hash)
        self.assertEqual(rw["ranking"]["config_hash"], receipt_hash)
        self.assertEqual(rw["compatibility"]["solvent_classes"], ["KETONE"])
        self.assertEqual(rw["compatibility"]["overall_verdict"], "FORBIDDEN")
        board_polymers = [s["polymer"] for s in rw["ranking"]["ranked_skus"]]
        self.assertNotIn("MCE", board_polymers)
        self.assertEqual(rw["ranking"]["ranked_skus"][0]["polymer"], "PTFE")

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=5) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(health["config_hash"], receipt_hash)
        self.assertEqual(health["rule_index"]["catalog_size"], 12)


if __name__ == "__main__":
    unittest.main()
