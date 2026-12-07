"""End-to-end integration tests for pipeline, CLI commands, and live ThreadingHTTPServer."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from membrane_filter_query.server import FilterPipelineRuntime, create_http_server


REPO_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEnd(unittest.TestCase):
    """End-to-end tests covering full pipeline, , CLI, and live HTTP server."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.runtime = FilterPipelineRuntime(
            db_path=self.tmp_dir / "e2e.db",
            config_dir=REPO_ROOT / "configs",
            sample_dir=REPO_ROOT / "sample_data",
            manifest_dir=self.tmp_dir,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_full_pipeline_mce_acetone_rewrite_and_swell_block(self) -> None:
        """Fullwidth/Greek MCE + acetone alias rewrites safely to PTFE with inhibition sheet."""
        res = self.runtime.process_query("０．２２μｍ 混纤 MCE 针头滤器 25mm 过滤阿西酮")
        self.assertEqual(res["compatibility"]["overall_verdict"], "FORBIDDEN")
        self.assertTrue(res["swell_inhibition"]["inhibition_sheet"]["has_hazard"])
        self.assertIn("PTFE", res["swell_inhibition"]["inhibition_sheet"]["safe_replacements"])
        self.assertFalse(res["ranking"]["is_ood"])
        top_sku = res["ranking"]["ranked_skus"][0]
        self.assertEqual(top_sku["polymer"], "PTFE")
        self.assertEqual(top_sku["pore_um"], 0.22)

    def test_hot_release_config_hash_propagation(self) -> None:
        """Hot release propagates config_hash across 3 modules and alters query result."""
        v1_state = self.runtime.release_service.get_active_state()
        before = self.runtime.process_query("0.45μm 尼龙66 25mm 醋酐")
        self.assertFalse(before["swell_inhibition"]["inhibition_sheet"]["has_hazard"])

        v2_payload = copy.deepcopy(self.runtime.defaults_cfg)
        v2_payload["solvent_aliases"]["ACETIC_ANHYDRIDE"] = ["乙酸酐", "醋酐"]
        v2_payload["solvent_alias_edges"].extend([["乙酸酐", "醋酐"], ["醋酐", "乙酸酐"]])
        v2_payload["swell_block_rules"].append(
            {
                "rule_id": "SWL-NYLON-AC2O",
                "polymer": "NYLON66",
                "solvents": ["ACETIC_ANHYDRIDE"],
                "severity": "DEGRADE",
                "swell_ratio": 3.4,
                "extractable_ppm": 430.0,
                "replacement": "PTFE",
                "reason": "尼龙在醋酐中发生酰化降解",
            }
        )
        receipt = self.runtime.release_service.release(
            version="dict-e2e-v2",
            payload=v2_payload,
            expected_revision=v1_state.active_revision,
        )
        hashes = self.runtime.release_service.inspect_module_hashes()
        self.assertEqual(hashes["solvent_alias_net"]["config_hash"], receipt.config_hash)
        self.assertEqual(hashes["acid_swell_blocker"]["config_hash"], receipt.config_hash)
        self.assertEqual(hashes["filter_query_trail"]["config_hash"], receipt.config_hash)

        # Re-querying after hot release picks up newly published swell rule immediately
        after = self.runtime.process_query(
            "0.45μm 尼龙66 25mm 醋酐",
            explicit_solvents=("ACETIC_ANHYDRIDE",),
        )
        self.assertEqual(after["config_hash"], receipt.config_hash)
        self.assertTrue(after["swell_inhibition"]["inhibition_sheet"]["has_hazard"])

    def test_cli_demo_outputs_valid_json(self) -> None:
        """CLI demo subcommand exits 0 and emits valid structured JSON."""
        proc = subprocess.run(
            [sys.executable, "-m", "membrane_filter_query.cli", "demo"],
            cwd=str(REPO_ROOT),
            env={"PYTHONPATH": str(REPO_ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["mode"], "demo")
        self.assertGreaterEqual(data["queries_processed"], 6)
        self.assertEqual(data["hot_release"]["action"], "PUBLISH")
        self.assertEqual(data["rollback"]["action"], "ROLLBACK")

    def test_cli_degraded_outputs_valid_json(self) -> None:
        """CLI degraded subcommand exits 0 and verifies OOD and boundary guards."""
        proc = subprocess.run(
            [sys.executable, "-m", "membrane_filter_query.cli", "degraded"],
            cwd=str(REPO_ROOT),
            env={"PYTHONPATH": str(REPO_ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["mode"], "degraded")
        by_id = {item["case_id"]: item for item in data["outcomes"]}
        self.assertTrue(by_id["DIRTY-OOD-01"]["is_ood"])
        self.assertTrue(by_id["DIRTY-OOD-02"]["is_ood"])
        self.assertTrue(by_id["DIRTY-EMPTY-03"]["is_ood"])
        self.assertGreaterEqual(len(by_id["DIRTY-PORE-BOUNDARY-04"]["blocked_transitions"]), 1)

    def test_live_http_server_rewrite_release_and_trail(self) -> None:
        """Live ThreadingHTTPServer on port 0 handles health, rewrite, release, and trail."""
        server = create_http_server(host="127.0.0.1", port=0, runtime=self.runtime)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            req = urllib.request.Request(
                f"{base}/api/v1/filter/rewrite",
                data=json.dumps({"query": "0.22μm PES 33mm 缓冲液"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                rw = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rw["ranking"]["ranked_skus"][0]["sku_id"], "FLT-PES-022-33")

            with urllib.request.urlopen(f"{base}/api/v1/filter/trail/recent?limit=5", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                trail = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(trail["entries"]), 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_live_http_server_optimistic_lock_409_and_rollback(self) -> None:
        """HTTP /dict/release returns 409 on stale revision and /dict/rollback restores v1."""
        server = create_http_server(host="127.0.0.1", port=0, runtime=self.runtime)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            v1_state = self.runtime.release_service.get_active_state()
            payload = copy.deepcopy(self.runtime.defaults_cfg)

            # Stale revision -> HTTP 409 Conflict
            bad_req = urllib.request.Request(
                f"{base}/api/v1/filter/dict/release",
                data=json.dumps(
                    {
                        "version": "dict-http-bad",
                        "payload": payload,
                        "expected_revision": v1_state.active_revision + 99,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(ctx.exception.code, 409)

            # Valid release -> HTTP 200
            good_req = urllib.request.Request(
                f"{base}/api/v1/filter/dict/release",
                data=json.dumps(
                    {
                        "version": "dict-http-v2",
                        "payload": payload,
                        "expected_revision": v1_state.active_revision,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(good_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                pub_body = json.loads(resp.read().decode("utf-8"))
                new_rev = pub_body["receipt"]["active_revision"]

            # Rollback -> HTTP 200
            rb_req = urllib.request.Request(
                f"{base}/api/v1/filter/dict/rollback",
                data=json.dumps(
                    {
                        "target_version": v1_state.active_version,
                        "expected_revision": new_rev,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rb_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                rb_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rb_body["receipt"]["config_hash"], v1_state.config_hash)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
