"""Tarjan SCC alias cycle condensation and sterile-guarded constrained beam search."""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from .contracts import AliasComponent, BlockedTransition, RewriteCandidate


def tarjan_scc(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> list[list[str]]:
    """Compute strongly connected components using iterative-safe Tarjan DFS."""
    adj: dict[str, list[str]] = defaultdict(list)
    node_set: set[str] = set(nodes)
    for src, dst in edges:
        s = src.strip().lower()
        d = dst.strip().lower()
        node_set.add(s)
        node_set.add(d)
        if d not in adj[s]:
            adj[s].append(d)

    ordered_nodes = sorted(node_set)
    for key in ordered_nodes:
        adj[key].sort()

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in adj[node]:
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            scc: list[str] = []
            while True:
                popped = stack.pop()
                on_stack.remove(popped)
                scc.append(popped)
                if popped == node:
                    break
            components.append(sorted(scc))

    for n in ordered_nodes:
        if n not in indices:
            strongconnect(n)

    return components


class AliasLattice:
    """Cycle-free solvent alias condensation DAG with sterile-bounded beam rewrite."""

    def __init__(
        self,
        solvent_aliases: dict[str, list[str]],
        alias_edges: list[tuple[str, str]],
        sterile_boundary_um: float = 0.22,
        beam_width: int = 3,
    ) -> None:
        self.sterile_boundary_um = float(sterile_boundary_um)
        self.beam_width = max(1, int(beam_width))
        self.term_to_code: dict[str, str] = {}
        self.code_to_terms: dict[str, list[str]] = {}

        all_nodes: set[str] = set()
        directed_edges: list[tuple[str, str]] = []
        for code, terms in solvent_aliases.items():
            upper_code = code.upper()
            cleaned = [t.strip().lower() for t in terms if t.strip()]
            self.code_to_terms[upper_code] = cleaned
            for term in cleaned:
                self.term_to_code[term] = upper_code
                all_nodes.add(term)

        self_loops: set[str] = set()
        for src, dst in alias_edges:
            s = src.strip().lower()
            d = dst.strip().lower()
            all_nodes.add(s)
            all_nodes.add(d)
            if s == d:
                self_loops.add(s)
            directed_edges.append((s, d))

        raw_sccs = tarjan_scc(all_nodes, directed_edges)
        self.components: dict[int, AliasComponent] = {}
        self.term_to_component_id: dict[str, int] = {}
        self.dag_edges: dict[int, set[int]] = defaultdict(set)
        self.cycle_count = 0

        for cid, members in enumerate(raw_sccs):
            had_cycle = len(members) > 1 or any(m in self_loops for m in members)
            if had_cycle:
                self.cycle_count += 1
            code = "UNKNOWN"
            for m in members:
                if m in self.term_to_code:
                    code = self.term_to_code[m]
                    break
            preferred = self._pick_canonical(members, code)
            comp = AliasComponent(
                component_id=cid,
                canonical_term=preferred,
                solvent_code=code,
                members=tuple(members),
                had_cycle=had_cycle,
            )
            self.components[cid] = comp
            for m in members:
                self.term_to_component_id[m] = cid

        for src, dst in directed_edges:
            c_src = self.term_to_component_id[src.strip().lower()]
            c_dst = self.term_to_component_id[dst.strip().lower()]
            if c_src != c_dst:
                self.dag_edges[c_src].add(c_dst)

    def _pick_canonical(self, members: list[str], solvent_code: str) -> str:
        code_terms = self.code_to_terms.get(solvent_code, [])
        if code_terms:
            for preferred in code_terms:
                if preferred in members:
                    return preferred
        return sorted(members, key=lambda s: (len(s), s))[0]

    def resolve_solvent_components(self, solvent_codes: tuple[str, ...]) -> list[AliasComponent]:
        """Resolve canonical Tarjan SCC components for queried solvents without cycling."""
        visited_cids: set[int] = set()
        resolved: list[AliasComponent] = []
        for code in solvent_codes:
            terms = self.code_to_terms.get(code.upper(), [code.lower()])
            for term in terms:
                cid = self.term_to_component_id.get(term.lower())
                if cid is not None and cid not in visited_cids:
                    visited_cids.add(cid)
                    resolved.append(self.components[cid])
                    # Traverse condensation DAG safely (guaranteed acyclic after Tarjan)
                    for nxt_cid in sorted(self.dag_edges.get(cid, set())):
                        if nxt_cid not in visited_cids:
                            visited_cids.add(nxt_cid)
                            resolved.append(self.components[nxt_cid])
                    break
        return resolved

    def _check_pore_transition(
        self, source_pore: float | None, target_pore: float | None
    ) -> BlockedTransition | None:
        if source_pore is None or target_pore is None:
            return None
        boundary = self.sterile_boundary_um
        # Block coarse (>0.22um) relaxing downward to sterilizing-grade (<=0.22um)
        if source_pore > boundary + 1e-9 and target_pore <= boundary + 1e-9:
            return BlockedTransition(
                source_pore_um=source_pore,
                proposed_pore_um=target_pore,
                reason_code="REVERSE_STERILE_RELAXATION_BLOCKED",
                detail=f"禁止大孔径 {source_pore}μm 向除菌级 {target_pore}μm 反向放宽错代",
            )
        # Also block sterile-grade (<=0.22um) silently widening to non-sterile (>0.22um)
        if source_pore <= boundary + 1e-9 and target_pore > boundary + 1e-9:
            return BlockedTransition(
                source_pore_um=source_pore,
                proposed_pore_um=target_pore,
                reason_code="STERILE_GRADE_DOWNGRADE_BLOCKED",
                detail=f"禁止除菌级 {source_pore}μm 向非除菌孔径 {target_pore}μm 降级改写",
            )
        return None

    def constrained_beam_rewrite(
        self,
        primary_pore_um: float | None,
        all_pore_mentions: tuple[float, ...],
        diameter_mm: float | None,
        normalized_polymers: tuple[str, ...],
        forbidden_polymers: tuple[str, ...],
        solvents: tuple[str, ...],
        components: list[AliasComponent],
    ) -> tuple[tuple[RewriteCandidate, ...], tuple[BlockedTransition, ...]]:
        """Generate bounded rewrite candidates via sterile-guarded beam search."""
        blocked: list[BlockedTransition] = []
        raw_pool: list[RewriteCandidate] = []

        safe_polymers = [p for p in normalized_polymers if p not in forbidden_polymers]
        if not safe_polymers:
            safe_polymers = ["PTFE"]
        elif "PTFE" not in safe_polymers and forbidden_polymers:
            safe_polymers.append("PTFE")

        pore_options: list[tuple[float | None, float, str]] = []
        if primary_pore_um is not None:
            pore_options.append((primary_pore_um, 1.0, "EXACT_PORE"))
            for alt in all_pore_mentions[1:]:
                guard = self._check_pore_transition(primary_pore_um, alt)
                if guard is not None:
                    blocked.append(guard)
                elif abs(alt - primary_pore_um) > 1e-9:
                    pore_options.append((alt, 0.85, "ALT_MENTION_PORE"))
            # Propose clarification peer only strictly within the same sterile/non-sterile side
            if primary_pore_um > self.sterile_boundary_um + 1e-9:
                # Never propose <= 0.22um here; check hypothetical 0.22um only as explicit guard test if asked
                if abs(primary_pore_um - 0.45) < 1e-6:
                    pore_options.append((0.8, 0.72, "COARSE_CLARIFY_PEER"))
            else:
                if abs(primary_pore_um - 0.22) < 1e-6:
                    pore_options.append((0.1, 0.74, "STRICT_STERILE_PEER"))
        else:
            pore_options.append((None, 0.9, "UNSPECIFIED_PORE"))

        expanded_terms = tuple(
            dict.fromkeys(
                [c.canonical_term for c in components]
                + [m for c in components for m in c.members[:2]]
            )
        )

        # Beam expansion over (polymer, pore_option) with strict beam_width pruning
        idx = 0
        for p_rank, poly in enumerate(safe_polymers):
            poly_score = 1.0 - 0.08 * p_rank
            for pore_val, pore_weight, tag in pore_options:
                idx += 1
                if primary_pore_um is not None and pore_val is not None:
                    guard = self._check_pore_transition(primary_pore_um, pore_val)
                    if guard is not None:
                        blocked.append(guard)
                        continue
                parts = [poly]
                if pore_val is not None:
                    parts.append(f"{pore_val}μm")
                if diameter_mm is not None:
                    parts.append(f"{int(diameter_mm) if diameter_mm.is_integer() else diameter_mm}mm")
                if expanded_terms:
                    parts.append(expanded_terms[0])
                score = round(poly_score * pore_weight, 4)
                raw_pool.append(
                    RewriteCandidate(
                        candidate_id=f"RW-{idx:02d}",
                        polymer=poly,
                        pore_um=pore_val,
                        diameter_mm=diameter_mm,
                        solvents=solvents,
                        expanded_terms=expanded_terms,
                        rewritten_query=" ".join(parts),
                        score=score,
                        tag=tag,
                    )
                )

        raw_pool.sort(key=lambda c: (-c.score, c.candidate_id))
        pruned_beam = tuple(raw_pool[: self.beam_width])
        return pruned_beam, tuple(blocked)
