"""Stdlib ThreadingHTTPServer and end-to-end filter query pipeline runtime."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from membrane_filter_query.acid_swell_blocker import AcidSwellBlockerService
from membrane_filter_query.core import FilterWalStore, load_json_file
from membrane_filter_query.filter_dict_release import (
    DictionaryValidationError,
    FilterDictReleaseService,
    OptimisticLockConflictError,
)
from membrane_filter_query.filter_query_trail import FilterQueryTrailService
from membrane_filter_query.filtrate_rank_scorer import FiltrateRankScorerService
from membrane_filter_query.polymer_compat_norm import PolymerCompatNormService
from membrane_filter_query.pore_size_tokenizer import PoreSizeTokenizerService
from membrane_filter_query.rule_bundle import RuleBundleRegistry
from membrane_filter_query.solvent_alias_net import (
    SolventAliasNetService,
    StaleDictionaryHashError,
)


def resolve_project_dirs() -> tuple[Path, Path, Path]:
    """Resolve config dir, sample_data dir, and default DB path from env or repo layout."""
    repo_root = Path(__file__).resolve().parents[2]
    config_dir = Path(os.environ.get("FILTER_CONFIG_DIR", repo_root / "configs"))
    sample_dir = Path(os.environ.get("FILTER_SAMPLE_DIR", repo_root / "sample_data"))
    db_path = Path(os.environ.get("FILTER_DB_PATH", repo_root / "var" / "filter_query.db"))
    return config_dir, sample_dir, db_path


class FilterPipelineRuntime:
    """Wires all seven domain modules with SQLite WAL state and hot-release broadcast."""

    def __init__(
        self,
        db_path: str | Path,
        config_dir: str | Path | None = None,
        sample_dir: str | Path | None = None,
        manifest_dir: str | Path | None = None,
    ) -> None:
        default_cfg_dir, default_sample_dir, _ = resolve_project_dirs()
        self.config_dir = Path(config_dir) if config_dir else default_cfg_dir
        self.sample_dir = Path(sample_dir) if sample_dir else default_sample_dir

        self.defaults_cfg: dict[str, Any] = load_json_file(self.config_dir / "filter_defaults.json")
        self.policy_cfg: dict[str, Any] = load_json_file(self.config_dir / "filter_policies.json")
        self.skus_data: list[dict[str, Any]] = load_json_file(self.sample_dir / "membrane_skus.json")

        self.store = FilterWalStore(db_path)
        active = self.store.bootstrap_default_dictionary(
            version=str(self.defaults_cfg.get("dictionary_version", "dict-2026.12.01-v1")),
            payload=self.defaults_cfg,
        )

        self.tokenizer = PoreSizeTokenizerService.from_config(active.payload)
        self.compat_norm = PolymerCompatNormService.from_config(self.policy_cfg, active.payload)
        self.alias_net = SolventAliasNetService.from_config(
            active.payload,
            self.policy_cfg,
            config_hash=active.config_hash,
        )
        self.swell_blocker = AcidSwellBlockerService.from_config(
            active.payload,
            config_hash=active.config_hash,
        )
        self.rank_scorer = FiltrateRankScorerService.from_config(self.skus_data, self.policy_cfg)
        # Per-version immutable rule bundles: every retrieval request pins one bundle
        # for the whole tokenize -> compat -> alias -> swell -> rank pipeline, so a
        # release landing mid-request cannot mix rule versions. The SKU index is parsed
        # once and shared by every bundle (index rebuild stays a separate switch).
        self.rule_bundles = RuleBundleRegistry(self.policy_cfg, self.skus_data)
        self.trail_service = FilterQueryTrailService(
            store=self.store,
            dict_version=active.active_version,
            config_hash=active.config_hash,
        )
        self.release_service = FilterDictReleaseService(
            store=self.store,
            alias_service=self.alias_net,
            swell_service=self.swell_blocker,
            trail_service=self.trail_service,
            manifest_dir=manifest_dir,
            tokenizer_service=self.tokenizer,
        )
        self.release_service.sync_all_to_active()

    def process_query(
        self,
        raw_query: str,
        top_k: int = 5,
        explicit_solvents: tuple[str, ...] = (),
        expected_config_hash: str | None = None,
    ) -> dict[str, Any]:
        """Run the full pipeline against one pinned rule bundle.

        The active dictionary state is read exactly once at request entry and the
        immutable bundle compiled for its ``config_hash`` is used by every stage.
        A hot release concurrent with this request therefore cannot swap aliases,
        family rules, the sterile boundary, or block rules between stages; the
        returned leaderboard is always produced under a single rule version.
        """
        state = self.release_service.get_active_state()
        bundle = self.rule_bundles.get(state)

        if expected_config_hash is not None and expected_config_hash != bundle.config_hash:
            raise StaleDictionaryHashError(
                f"Stale config_hash={expected_config_hash}; active={bundle.config_hash}"
            )

        tokens = bundle.tokenizer.tokenize(raw_query)
        compat = bundle.compat.normalize(
            tokens,
            explicit_solvents=explicit_solvents,
            dict_version=bundle.version,
            config_hash=bundle.config_hash,
        )
        expansion = bundle.alias_net.expand_and_rewrite(tokens, compat)
        swell = bundle.swell_blocker.evaluate(tokens, compat, expansion)
        recall_plan = bundle.build_recall_plan(tokens, compat, swell)
        ranking = bundle.rank_scorer.score_and_rank(
            tokens,
            compat,
            expansion,
            swell,
            top_k=top_k,
            banned_polymers=recall_plan.banned_polymers,
            replacement_polymers=recall_plan.preferred_replacements,
            recall_polymers=recall_plan.recall_polymers,
            dict_version=bundle.version,
            config_hash=bundle.config_hash,
        )
        result_payload: dict[str, Any] = {
            "dict_version": bundle.version,
            "active_revision": state.active_revision,
            "config_hash": bundle.config_hash,
            "sterile_boundary_um": bundle.sterile_boundary_um,
            "rule_bundle": {
                "revision": bundle.revision,
                "version": bundle.version,
                "config_hash": bundle.config_hash,
                "sterile_boundary_um": bundle.sterile_boundary_um,
                "index_version": bundle.index_version,
                "index_catalog_size": len(bundle.catalog),
                "recall_expansion_triggered": recall_plan.expansion_triggered,
            },
            "tokens": tokens.to_dict(),
            "compatibility": compat.to_dict(),
            "rewrites": expansion.to_dict(),
            "swell_inhibition": swell.to_dict(),
            "recall": recall_plan.to_dict(),
            "ranking": ranking.to_dict(),
        }
        trail_entry = self.trail_service.record_pipeline_outcome(
            tokens=tokens,
            swell=swell,
            ranking=ranking,
            response_payload=result_payload,
            dict_version=bundle.version,
            config_hash=bundle.config_hash,
        )
        result_payload["trail_event_id"] = trail_entry.event_id
        return result_payload

    def health_payload(self) -> dict[str, Any]:
        """Build health check payload including synchronized module hashes."""
        active = self.release_service.get_active_state()
        return {
            "status": "ok",
            "service": "membrane-filter-query",
            "active_revision": active.active_revision,
            "active_version": active.active_version,
            "config_hash": active.config_hash,
            "module_hashes": self.release_service.inspect_module_hashes(),
            "rule_index": self.rule_bundles.index_info(),
            "compiled_rule_bundles": self.rule_bundles.compiled_hashes(),
        }


ROUTES_MANIFEST: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service health and synchronized module hashes"},
    {"method": "GET", "path": "/routes", "summary": "List available HTTP API routes"},
    {"method": "POST", "path": "/api/v1/filter/rewrite", "summary": "Rewrite pore/polymer query and generate swell sheet"},
    {"method": "POST", "path": "/api/v1/filter/dict/release", "summary": "Hot-release new compatibility dictionary with WAL CAS"},
    {"method": "POST", "path": "/api/v1/filter/dict/rollback", "summary": "Roll back active compatibility dictionary revision"},
    {"method": "GET", "path": "/api/v1/filter/trail/recent", "summary": "Inspect recent audited query events and trail stats"},
)


class FilterHttpHandler(BaseHTTPRequestHandler):
    """HTTP request handler bound to a shared FilterPipelineRuntime."""

    runtime: FilterPipelineRuntime

    def log_message(self, format: str, *args: object) -> None:
        """Silence default stderr access logs during structured API runs."""
        _ = (format, args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        """Serve GET health, routes, and recent audit trail endpoints."""
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self._send_json(HTTPStatus.OK, self.runtime.health_payload())
            return
        if parsed.path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTES_MANIFEST)})
            return
        if parsed.path == "/api/v1/filter/trail/recent":
            params = parse_qs(parsed.query)
            limit = int(params.get("limit", ["20"])[0])
            entries = [e.to_dict() for e in self.runtime.trail_service.recent_entries(limit=limit)]
            summary = self.runtime.trail_service.get_summary(limit=max(20, limit)).to_dict()
            self._send_json(
                HTTPStatus.OK,
                {
                    "summary": summary,
                    "entries": entries,
                    "module_hashes": self.runtime.release_service.inspect_module_hashes(),
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})

    def do_POST(self) -> None:
        """Serve POST rewrite, hot-release, and rollback endpoints."""
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON body: {exc}"})
            return

        if parsed.path == "/api/v1/filter/rewrite":
            query = body.get("query")
            if not isinstance(query, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Field 'query' must be a string"})
                return
            top_k = int(body.get("top_k", 5))
            explicit_solvents = tuple(str(s) for s in body.get("explicit_solvents", []))
            expected_hash = body.get("expected_config_hash")
            try:
                res = self.runtime.process_query(
                    raw_query=query,
                    top_k=top_k,
                    explicit_solvents=explicit_solvents,
                    expected_config_hash=expected_hash,
                )
            except StaleDictionaryHashError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if parsed.path == "/api/v1/filter/dict/release":
            version = str(body.get("version", ""))
            payload = body.get("payload")
            expected_rev = body.get("expected_revision")
            author = str(body.get("author", "api_operator"))
            changelog = str(body.get("changelog", "api hot release"))
            try:
                receipt = self.runtime.release_service.release(
                    version=version,
                    payload=payload,
                    expected_revision=int(expected_rev) if expected_rev is not None else None,
                    author=author,
                    changelog=changelog,
                )
            except OptimisticLockConflictError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except (DictionaryValidationError, ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"receipt": receipt.to_dict()})
            return

        if parsed.path == "/api/v1/filter/dict/rollback":
            target_version = str(body.get("target_version", ""))
            expected_rev = body.get("expected_revision")
            try:
                receipt = self.runtime.release_service.rollback(
                    target_version=target_version,
                    expected_revision=int(expected_rev) if expected_rev is not None else None,
                )
            except OptimisticLockConflictError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except (DictionaryValidationError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"receipt": receipt.to_dict()})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    runtime: FilterPipelineRuntime | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    _, _, default_db = resolve_project_dirs()
    rt = runtime if runtime is not None else FilterPipelineRuntime(db_path=default_db)

    class BoundHandler(FilterHttpHandler):
        runtime = rt

    return ThreadingHTTPServer((host, port), BoundHandler)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for launching the HTTP API server."""
    parser = argparse.ArgumentParser(description="Membrane filter query rewrite HTTP server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    _, _, default_db = resolve_project_dirs()
    db_path = Path(args.db_path) if args.db_path else default_db
    runtime = FilterPipelineRuntime(db_path=db_path)
    srv = create_http_server(host=args.host, port=args.port, runtime=runtime)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
