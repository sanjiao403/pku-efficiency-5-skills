"""方向感知的多层扩展、剪枝、停止判据、路径解释与关联文献发现。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import text as T
from .identity import Paper, PaperStore
from .ingest import Edge, IngestResult


@dataclass
class Analysis:
    depth: dict[str, int] = field(default_factory=dict)
    traversal: dict[tuple[str, str], str] = field(default_factory=dict)
    reachable: list[str] = field(default_factory=list)
    isolated: list[str] = field(default_factory=list)
    pruned: list[dict] = field(default_factory=list)
    paths: list[dict] = field(default_factory=list)
    associations: list[dict] = field(default_factory=list)
    layers: dict[str, list[str]] = field(default_factory=dict)
    stop_reasons: list[str] = field(default_factory=list)
    direct_pairs: set[tuple[str, str]] = field(default_factory=set)
    gaps: list[str] = field(default_factory=list)
    network: dict = field(default_factory=dict)


def analyze(ing: IngestResult, max_hops: int = 2, max_nodes: int = 150,
            min_relevance: float = 0.05, max_assoc: int = 40,
            max_paths: int = 40) -> Analysis:
    store = ing.store
    seed = ing.seed
    res = Analysis()
    if seed is None:
        res.stop_reasons.append("无种子：不做扩展")
        return res

    edges = ing.edge_index()
    edge_list = list(edges.values())
    out_adj: dict[str, list[tuple[str, Edge]]] = {}
    in_adj: dict[str, list[tuple[str, Edge]]] = {}
    for e in edge_list:
        out_adj.setdefault(e.src, []).append((e.dst, e))
        in_adj.setdefault(e.dst, []).append((e.src, e))
    # 确定性：相邻节点按 (pid, 证据定位) 排序，避免集合/输入顺序影响扩展与路径选择
    for adj in (out_adj, in_adj):
        for _k, _v in adj.items():
            _v.sort(key=lambda t: (t[0], t[1].source, t[1].locator))

    seed_terms = seed.terms()
    res.depth[seed.pid] = 0
    seed.depth = 0

    # ---------------- 方向感知 BFS ----------------
    frontier = [seed.pid]
    visited = {seed.pid}
    order: list[str] = [seed.pid]
    while frontier:
        nxt: list[str] = []
        for cur in frontier:
            d = res.depth[cur]
            if d >= max_hops:
                continue
            if len(visited) >= max_nodes:
                res.stop_reasons.append(
                    f"达到节点预算 {max_nodes}，停止扩展（第 {d + 1} 层被截断）")
                break
            paper = store.papers.get(cur)
            rel_cur = paper.relevance if paper else 0.0
            if d >= 1 and rel_cur < min_relevance and paper is not None and not paper.unresolved:
                res.pruned.append({
                    "pid": cur, "depth": d, "relevance": round(rel_cur, 3),
                    "reason": f"与种子主题覆盖度 {rel_cur:.3f} < {min_relevance}，"
                              "不再向下扩展（仍保留在结果集中并标注）",
                })
                continue
            # 后向：本节点引用的文献
            for dst, e in out_adj.get(cur, []):
                if res.depth.get(dst) is None:
                    res.depth[dst] = d + 1
                    res.traversal[(e.src, e.dst)] = "backward"
                    p = store.papers.get(dst)
                    if p is not None:
                        p.depth = d + 1
                        p.relevance = T.overlap_score(seed_terms, p.terms())
                    if dst not in visited:
                        visited.add(dst)
                        nxt.append(dst)
                elif res.traversal.get((e.src, e.dst)) is None and res.depth.get(dst, 99) > d:
                    res.traversal[(e.src, e.dst)] = "backward"
            # 前向：引用了本节点的文献
            for src, e in in_adj.get(cur, []):
                if res.depth.get(src) is None:
                    res.depth[src] = d + 1
                    res.traversal[(e.src, e.dst)] = "forward"
                    p = store.papers.get(src)
                    if p is not None:
                        p.depth = d + 1
                        p.relevance = T.overlap_score(seed_terms, p.terms())
                    if src not in visited:
                        visited.add(src)
                        nxt.append(src)
                elif res.traversal.get((e.src, e.dst)) is None and res.depth.get(src, 99) > d:
                    res.traversal[(e.src, e.dst)] = "forward"
        if len(visited) >= max_nodes:
            break
        frontier = [pid for pid in nxt if res.depth.get(pid, 99) <= max_hops]
        order.extend(frontier)

    res.reachable = sorted(visited, key=lambda p: (res.depth.get(p, 99), p))
    for pid in store.papers:
        if pid not in visited:
            res.isolated.append(pid)
            p = store.papers[pid]
            p.depth = None
    if not edge_list:
        res.stop_reasons.append("输入材料未提供任何引用边：无法扩展，按 partial 处理并如实说明")
    if not res.isolated and edge_list and res.depth:
        res.stop_reasons.append(
            f"第 {max(res.depth.values())} 层后无新增节点（材料内引用图已穷尽）")
    if res.pruned:
        res.stop_reasons.append(f"{len(res.pruned)} 个低相关节点被剪枝，未继续向下扩展")

    # ---------------- 边标注 ----------------
    for e in edge_list:
        e.hop_direction = res.traversal.get((e.src, e.dst), "")
        if not e.hop_direction:
            du, dv = res.depth.get(e.src), res.depth.get(e.dst)
            if du is not None and dv is not None:
                e.hop_direction = "backward" if dv > du else ("forward" if du > dv else "lateral")
            else:
                e.hop_direction = "outside"
        du, dv = res.depth.get(e.src), res.depth.get(e.dst)
        e.depth = max(du, dv) if du is not None and dv is not None else (
            du if du is not None else dv)
    # 直接引用对（用于把关联文献与直接引用分开）
    for e in edge_list:
        res.direct_pairs.add((e.src, e.dst))
        res.direct_pairs.add((e.dst, e.src))

    # ---------------- 路径解释 ----------------
    res.paths = _build_paths(store, seed, edge_list, res, max_paths=max_paths)

    # ---------------- 关联发现 ----------------
    res.associations = _associations(store, seed, edge_list, res, max_assoc)

    # ---------------- 覆盖缺口 ----------------
    seed_p = store.papers.get(seed.pid)
    out_n = len(out_adj.get(seed.pid, []))
    in_n = len(in_adj.get(seed.pid, []))
    declared_ref = None
    declared_cited = None
    if seed_p is not None:
        declared_cited = seed_p.cited_by_count
    for key in ("reference_count", "reference-count", "referenced_works_count"):
        val = ing.case.get(key) if isinstance(ing.case, dict) else None
        if isinstance(val, int):
            declared_ref = val
    if declared_ref is not None and out_n < declared_ref:
        res.gaps.append(
            f"种子声明有 {declared_ref} 条参考文献，材料内只提供 {out_n} 条后向边；"
            "缺失部分未补造，建议联网核对或人工补充")
    if declared_cited is not None and in_n < declared_cited:
        res.gaps.append(
            f"种子被引计数为 {declared_cited}，材料内只提供 {in_n} 条前向边；"
            "前向覆盖不完整属常见情况（新预印本常无施引记录）")

    # ---------------- 引用网络结构 ----------------
    res.network = _network(store, seed, edge_list, res)

    # ---------------- 分层汇总 ----------------
    for pid, d in res.depth.items():
        res.layers.setdefault(f"depth_{d}", []).append(pid)
    return res


def _build_paths(store: PaperStore, seed: Paper, edge_list: list[Edge],
                 res: Analysis, max_paths: int = 40) -> list[dict]:
    """从种子出发的最短有向路径；不可达但无向连通的标注为 indirect。"""
    out: dict[str, list[tuple[str, Edge]]] = {}
    und: dict[str, list[tuple[str, Edge, str]]] = {}
    for e in edge_list:
        out.setdefault(e.src, []).append((e.dst, e))
        und.setdefault(e.src, []).append((e.dst, e, "cites"))
        und.setdefault(e.dst, []).append((e.src, e, "cited_by"))
    # 确定性：邻接表按 (pid, 走法, 来源定位) 排序；集合迭代一律先 sorted()
    for adj in (out,):
        for _k, _v in adj.items():
            _v.sort(key=lambda t: (t[0], t[1].source, t[1].locator))
    for _k, _v in und.items():
        _v.sort(key=lambda t: (t[0], t[2], t[1].source, t[1].locator))

    paths: list[dict] = []
    # 有向 BFS
    parent: dict[str, tuple[str, Edge, str]] = {}
    seen = {seed.pid}
    queue = [seed.pid]
    while queue:
        cur = queue.pop(0)
        for dst, e in out.get(cur, []):
            if dst in seen:
                continue
            seen.add(dst)
            parent[dst] = (cur, e, "cites")   # cur 引用 dst（后向走法）
            queue.append(dst)
    # 无向补全（前向或混合走法）
    for start in sorted(seen):
        for nxt, e, kind in und.get(start, []):
            if nxt in seen:
                continue
            seen.add(nxt)
            parent[nxt] = (start, e, kind)
            queue.append(nxt)
            while queue:
                cur = queue.pop(0)
                for n2, e2, k2 in und.get(cur, []):
                    if n2 in seen:
                        continue
                    seen.add(n2)
                    parent[n2] = (cur, e2, k2)
                    queue.append(n2)

    for pid, depth in sorted(res.depth.items(), key=lambda kv: (kv[1], kv[0])):
        if pid == seed.pid or pid not in parent:
            continue
        hops = []
        cur = pid
        guard = 0
        while cur != seed.pid and cur in parent and guard < 40:
            prev, e, kind = parent[cur]
            p_from = store.papers.get(prev)
            p_to = store.papers.get(cur)
            if kind == "cites":
                # 从施引方走到被引方：prev cites cur
                arrow_from, arrow_to = prev, cur
                trave = "backward"
            else:
                # 从被引方走到施引方：cur cites prev
                arrow_from, arrow_to = cur, prev
                trave = "forward"
            hops.append({
                "from_id": prev, "from_title": p_from.display if p_from else "",
                "to_id": cur, "to_title": p_to.display if p_to else "",
                "step_kind": kind, "traversal": trave,
                "citation_direction": f"{arrow_from} cites {arrow_to}",
                "citation_direction_label": "cites",
                "source": e.source, "source_locator": e.locator,
                "evidence": e.evidence,
            })
            cur = prev
            guard += 1
        hops.reverse()
        reachable_directly = all(h["step_kind"] == "cites" for h in hops)
        paths.append({
            "target_id": pid,
            "target_title": store.papers[pid].display,
            "depth": len(hops),
            "kind": "directed" if reachable_directly else "mixed_direction",
            "note": ("全部沿后向参考文献向下可达" if reachable_directly
                     else "需要至少一次前向（施引）走法才能到达，属间接可达"),
            "hops": hops,
        })
    # 确定性排序：先直接可达（纯后向）→ 跳数少 → target_id 稳定；再截断到 max_paths
    paths.sort(key=lambda p: (0 if p["kind"] == "directed" else 1,
                              p["depth"], p["target_id"]))
    return paths[:max(1, max_paths)]


def _associations(store: PaperStore, seed: Paper, edge_list: list[Edge],
                  res: Analysis, cap: int) -> list[dict]:
    """共被引 / 文献耦合 / 作者重叠 / 主题重叠；与直接引用明确分开。"""
    out_refs: dict[str, set[str]] = {}
    in_citers: dict[str, set[str]] = {}
    for e in edge_list:
        out_refs.setdefault(e.src, set()).add(e.dst)
        in_citers.setdefault(e.dst, set()).add(e.src)

    candidates = [p for p in res.reachable if p != seed.pid]
    candidates.sort(key=lambda p: (res.depth.get(p, 99), -store.papers[p].relevance, p))
    candidates = candidates[:80]
    seed_terms = seed.terms()
    assoc: list[dict] = []
    for i, a in enumerate(candidates):
        pa = store.papers[a]
        for b in candidates[i + 1:]:
            pb = store.papers[b]
            reasons: list[dict] = []
            score = 0.0
            shared_citers = in_citers.get(a, set()) & in_citers.get(b, set())
            if shared_citers:
                score += 2.0 * len(shared_citers)
                reasons.append({
                    "signal": "co_citation",
                    "label": "共被引（同一批文献同时引用了这两篇）",
                    "evidence": sorted(shared_citers),
                    "detail": f"{len(shared_citers)} 篇共同施引文献：" +
                              "; ".join(store.papers[c].display[:60] for c in sorted(shared_citers)[:3]),
                })
            shared_refs = out_refs.get(a, set()) & out_refs.get(b, set())
            if shared_refs:
                score += 2.0 * len(shared_refs)
                reasons.append({
                    "signal": "bibliographic_coupling",
                    "label": "文献耦合（两篇共享同一批参考文献）",
                    "evidence": sorted(shared_refs),
                    "detail": f"{len(shared_refs)} 篇共同参考文献：" +
                              "; ".join(store.papers[c].display[:60] for c in sorted(shared_refs)[:3]),
                })
            if pa.author_key and pa.author_key == pb.author_key:
                score += 1.5
                reasons.append({"signal": "same_author", "label": "同一首作者",
                                "detail": f"首作者均为 {pa.author_key}"})
            authors_a, authors_b = set(pa.authors), set(pb.authors)
            shared_authors = authors_a & authors_b
            if shared_authors and pa.author_key != pb.author_key:
                score += 1.0
                reasons.append({"signal": "author_overlap", "label": "作者重叠",
                                "detail": "; ".join(sorted(shared_authors)[:4])})
            topic = T.overlap_score(seed_terms, pa.terms() & pb.terms()) if (pa.terms() & pb.terms()) else 0.0
            shared_terms = (pa.terms() & pb.terms()) - seed_terms
            if len(shared_terms) >= 3:
                score += min(1.5, len(shared_terms) / 6.0)
                reasons.append({"signal": "topic_overlap", "label": "主题/方法词重叠",
                                "detail": ", ".join(sorted(shared_terms)[:8])})
            if not reasons:
                continue
            direct = (a, b) in res.direct_pairs
            assoc.append({
                "paper_a": a, "paper_a_title": pa.display, "paper_a_doi": pa.doi,
                "paper_b": b, "paper_b_title": pb.display, "paper_b_doi": pb.doi,
                "relation_to_seed": "direct_citation" if direct else "associated",
                "score": round(score, 3),
                "signals": reasons,
                "why": "；".join(r["label"] for r in reasons),
                "depth_a": res.depth.get(a), "depth_b": res.depth.get(b),
                "topic_relevance": round(topic, 3),
            })
    assoc.sort(key=lambda x: (-x["score"], x["paper_a"], x["paper_b"]))
    # 关联文献去掉纯直接引用对（保留标注，但排在后面）
    assoc = sorted(assoc, key=lambda x: (x["relation_to_seed"] == "direct_citation", -x["score"]))
    return assoc[:cap]


def _network(store: PaperStore, seed: Paper, edge_list: list[Edge],
             res: Analysis) -> dict:
    """以种子为中心的引用网络结构：奠基性节点、桥接节点、近期热点。"""
    if not edge_list:
        return {"available": False,
                "note": "材料内没有引用边，无法构建网络结构"}
    nodes = sorted(set(res.reachable) - {seed.pid})
    out_deg: dict[str, int] = {}
    in_deg: dict[str, int] = {}
    for e in edge_list:
        out_deg[e.src] = out_deg.get(e.src, 0) + 1
        in_deg[e.dst] = in_deg.get(e.dst, 0) + 1

    def indeg(pid: str) -> int:
        return in_deg.get(pid, 0)

    # 奠基性节点：被图中最多节点引用的文献（不含种子自身）
    foundational = sorted(nodes, key=lambda p: (-indeg(p), res.depth.get(p, 99), p))[:5]

    # 宽度优先层内分支：种子直接引用且被其他节点复用的 = 桥
    bridges = []
    for pid in nodes:
        shared_citers = {e.src for e in edge_list if e.dst == pid} - {seed.pid}
        if len(shared_citers) >= 1 and pid not in foundational[:2]:
            bridges.append({
                "id": pid, "title": store.papers[pid].display,
                "cited_by_in_graph": sorted(shared_citers),
                "note": f"被 {len(shared_citers)} 个图内节点共同引用，起到方法脉络桥接作用",
            })
    bridges = sorted(bridges, key=lambda b: (-len(b["cited_by_in_graph"]), b["id"]))[:5]

    # 近期热点：可达节点中发表年份最新的
    years = []
    for pid in nodes:
        p = store.papers[pid]
        if p.year.isdigit():
            years.append((int(p.year), pid))
    years.sort(key=lambda t: (-t[0], t[1]))
    hotspots = [{"id": pid, "title": store.papers[pid].display,
                 "year": str(y)} for y, pid in years[:5]]

    # 连通分量（无向）
    adj: dict[str, set[str]] = {}
    for e in edge_list:
        adj.setdefault(e.src, set()).add(e.dst)
        adj.setdefault(e.dst, set()).add(e.src)
    seen: set[str] = set()
    comps: list[list[str]] = []
    for node in [seed.pid] + sorted(nodes):
        if node in seen:
            continue
        stack = [node]
        comp: list[str] = []
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            comp.append(cur)
            stack.extend(sorted(adj.get(cur, ())))
        comps.append(comp)
    comps.sort(key=lambda c: (-len(c), c[0] if c else ""))

    return {
        "available": True,
        "node_count": len(res.reachable),
        "edge_count": len(edge_list),
        "foundational_nodes": [
            {"id": p, "title": store.papers[p].display,
             "in_degree_in_graph": indeg(p), "depth": res.depth.get(p)}
            for p in foundational
        ],
        "bridge_nodes": bridges,
        "recent_hotspots": hotspots,
        "components": [
            {"size": len(c), "nodes": sorted(c)[:8],
             "contains_seed": seed.pid in c}
            for c in comps[:5]
        ],
        "isolated_component_warning": (
            f"{sum(1 for c in comps if seed.pid not in c)} 个连通分量与种子不相连，"
            "已保留在结果中但标注为材料内孤立" if any(seed.pid not in c for c in comps) else ""
        ),
        "reading": "奠基性节点=图内被引最多；桥接=被多个节点共用；热点=年份最新",
    }
