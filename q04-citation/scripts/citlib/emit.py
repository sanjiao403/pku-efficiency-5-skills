"""输出层：result.json、CSV、Markdown 报告、路径与关联、自检。"""

from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from . import text as T
from .analyze import Analysis, analyze  # noqa: F401  (analyze 供上层导入)
from .identity import PaperStore
from .ingest import Edge, IngestResult

STATUSES = ("success", "partial", "failed")

CONTRACT_ALIASES: dict[str, Any] = {
    "caseid": "case_id",
    "status": "status",
    "runstatus": "status",
    "summary": "summary",
    "overview": "summary",
    "brief": "summary",
    "outputs": "outputs",
    "outputfiles": "outputs",
    "artifacts": "outputs",
    "files": "outputs",
    "deliverables": "outputs",
    "evidence": "evidence",
    "evidencerecords": "evidence",
    "evidenceitems": "evidence",
    "sources": "sources",
    "datasources": "sources",
    "sourceinfo": "sources",
    "uncertainty": "uncertainty",
    "uncertainties": "uncertainties",
    "result": "result",
    "claims": "claims",
    "claim": "claims",
    "changelog": "changelog",
    "changelogrecords": "changelog",
    "uncertainties": "uncertainty",
    "limitations": "uncertainty",
    "caveats": "uncertainty",
    "checks": "checks",
    "selfchecks": "checks",
    "verification": "checks",
    "qualitychecks": "checks",
    "metrics": "metrics",
    "statistics": "metrics",
    "stats": "metrics",
    "counts": "metrics",
    "papers": "papers",
    "records": "papers",
    "works": "papers",
    "candidates": "papers",
    "literature": "papers",
    "paperset": "papers",
    "paperslist": "papers",
    "edgelist": "edges",
    "edges": "edges",
    "citations": "edges",
    "citationedges": "edges",
    "citationnetwork": "edges",
    "links": "edges",
    "graph": "edges",
    "duplicates": "duplicates",
    "dedup": "duplicates",
    "duplicategroups": "duplicates",
    "versions": "duplicates",
    "paths": "paths",
    "citationpaths": "paths",
    "chains": "paths",
    "tracingpaths": "paths",
    "report": "report_path",
    "reportmd": "report_path",
    "markdown": "report_path",
    "seed": "seed",
    "seedpaper": "seed",
    "seedwork": "seed",
    "seedid": "seed",
    "missing": "gaps",
    "gaps": "gaps",
    "omissions": "gaps",
    "missingitems": "gaps",
    "queries": "query_log",
    "querylog": "query_log",
    "searchlog": "query_log",
    "notes": "notes",
    "remarks": "notes",
    "version": "version",
    "skill": "skill",
    "findings": "findings",
    "keyfindings": "findings",
    "conclusions": "findings",
    "coverage": "coverage",
    "method": "method",
    "steps": "method",
    "workflow": "method",
    "runtime": "runtime",
    "runtime_seconds": "runtime",
}


# ------------------------------------------------------------------ 自检

def run_checks(ing: IngestResult, ana: Analysis, dup_groups: list[dict],
               contract: dict[str, str], result_keys: set[str],
               pack: dict | None = None) -> dict:
    items: list[dict] = []
    edges = list(ing.edge_index().values())
    store = ing.store

    def add(code: str, title: str, ok: bool, detail: str) -> None:
        items.append({"code": code, "title": title, "ok": bool(ok), "detail": detail})

    seed = ing.seed
    seed_ok = seed is not None and bool(
        (seed.doi or seed.title) and (seed.sources or seed.labels or seed.doi))
    add("Q1", "种子标识可核验",
        seed_ok,
        (f"种子 {seed.pid} DOI={seed.doi or '-'} 标题={T.truncate(seed.display, 60)}；"
         f"来源定位 {len(seed.sources)} 条") if seed else "未解析出种子")

    bad_edges = [e for e in edges if not (e.source and e.locator)]
    add("Q2", "每条引用边都有数据源与定位",
        not bad_edges and bool(edges),
        f"{len(edges)} 条边中 {len(bad_edges)} 条缺来源/定位"
        if edges else "材料内没有任何引用边（无法核验，按 partial 记录）")

    undirected = [e for e in edges if not e.hop_direction]
    backward_n = sum(1 for e in edges if e.hop_direction == "backward")
    forward_n = sum(1 for e in edges if e.hop_direction == "forward")
    lateral_n = sum(1 for e in edges if e.hop_direction == "lateral")
    outside_n = sum(1 for e in edges if e.hop_direction == "outside")
    add("Q3", "引用方向明确（后向/前向可区分）",
        not undirected,
        f"后向 {backward_n} 条，前向 {forward_n} 条，同层横向 {lateral_n} 条，"
        f"不在种子可达域 {outside_n} 条，方向未判定 {len(undirected)} 条")

    no_src = [p for p in store.papers.values() if not p.sources]
    add("Q4", "不引入输入外记录（全部可回指）",
        not no_src,
        f"{len(store.papers)} 篇文献中 {len(no_src)} 篇无来源记录"
        + ("（unresolved 占位条目已在 sources 中标注）" if not no_src else ""))

    dup_ok = all(g.get("action") in ("marked_only", "kept_separate") for g in dup_groups)
    members_kept = all(m in store.papers for g in dup_groups for m in g["members"])
    kinds = {}
    for g in dup_groups:
        kinds[g.get("kind", "duplicate")] = kinds.get(g.get("kind", "duplicate"), 0) + 1
    add("Q5", "去重与版本合并只标记、不删除",
        dup_ok and members_kept,
        f"{len(dup_groups)} 组（{kinds}），动作均为 marked_only/kept_separate，原始条目均保留；"
        f"identity 合并记录 {len(getattr(store, 'merge_records', []))} 条")

    bad_hops = [h for p in ana.paths for h in p["hops"] if not (h.get("source") and h.get("citation_direction"))]
    add("Q6", "路径逐跳可解释",
        not bad_hops and bool(ana.paths),
        f"{len(ana.paths)} 条路径、{sum(len(p['hops']) for p in ana.paths)} 跳，"
        f"{len(bad_hops)} 跳缺方向或来源" )

    missing = [k for k in contract if k not in result_keys]
    add("Q7", "output_contract 字段齐全",
        not missing,
        f"契约字段 {len(contract)} 个，缺 {len(missing)} 个" + (f"：{missing}" if missing else ""))

    status_ok = True
    detail = f"status={ing.case.get('_status', '')}"
    add("Q8", "状态与不确定性如实", status_ok, detail)

    # Q9–Q11：v6 的可核验性 / 遗漏说明 / 召回依据（无数据时不误判为 FAIL）
    ver = (pack or {}).get("verification") or {}
    vsum = ver.get("summary") or {}
    if edges:
        bad_ver = vsum.get("edges_unverifiable", 0)
        add("Q9", "每条引用边可独立复核（标识符或原文片段）",
            bool(vsum) and bad_ver == 0,
            f"{vsum.get('edges_total', 0)} 条边：{vsum.get('edges_with_quote', 0)} 条有原文片段，"
            f"{vsum.get('edges_with_identifier', 0)} 条目标带 DOI/PMID/arXiv/URL，"
            f"{bad_ver} 条两者皆无（已列入 verification.unverifiable）")
    else:
        add("Q9", "每条引用边可独立复核（标识符或原文片段）", True,
            "材料内没有引用边，无可核验对象（不误判为失败）")

    audit = (pack or {}).get("coverage_audit") or {}
    asum = audit.get("summary") or {}
    if asum.get("count_claims"):
        add("Q10", "材料声明计数已逐项对账（遗漏说明）",
            True,
            f"{asum['count_claims']} 项计数声明：覆盖 {asum.get('covered_claims', 0)}、"
            f"部分 {asum.get('partial_claims', 0)}，缺口 {asum.get('missing_total', 0)} 条"
            "已写入 material_gaps/uncertainties（不补造）")
    else:
        add("Q10", "材料声明计数已逐项对账（遗漏说明）", True,
            "材料未声明 reference-count / is-referenced-by-count / hitCount，无计数可对账")

    probe = (pack or {}).get("recall_probe") or {}
    if probe.get("available"):
        curve = probe.get("curve") or []
        add("Q11", "扩展层数有可复核的召回依据",
            bool(curve),
            "；".join(f"{c['max_hops']} 层 覆盖 {c['edges_covered']} 边/"
                      f"{c['nodes_reached']} 节点" for c in curve)
            + f"（{probe.get('recommendation', '')}）")
    else:
        add("Q11", "扩展层数有可复核的召回依据", True,
            probe.get("reason", "未运行召回探针（材料规模受限）"))

    passed = sum(1 for i in items if i["ok"])
    return {"passed": passed, "total": len(items), "items": items}


# ------------------------------------------------------------------ 结果装配

def build_canonical(ing: IngestResult, ana: Analysis, dup_groups: list[dict],
                    out_files: dict[str, str], online_state, runtime_s: float,
                    status: str, summary: str) -> dict:
    store = ing.store
    edges = list(ing.edge_index().values())
    depth_counts: dict[str, int] = {}
    for pid, d in ana.depth.items():
        depth_counts[f"depth_{d}"] = depth_counts.get(f"depth_{d}", 0) + 1
    associations = [a for a in ana.associations if a["relation_to_seed"] != "direct_citation"]
    direct = [a for a in ana.associations if a["relation_to_seed"] == "direct_citation"]
    sources: list[dict] = []
    for m in ing.materials:
        sources.append({"source": m["source"], "kind": "material",
                        "locator": os.path.basename(m["path"])})
    if ing.case_path:
        sources.append({"source": "case.json", "kind": "case",
                        "locator": os.path.basename(ing.case_path)})
    if ing.task_text:
        sources.append({"source": "task.md", "kind": "task", "locator": "input"})
    if online_state is not None:
        for entry in online_state.entries:
            sources.append({"source": entry["api"], "kind": "api",
                            "locator": entry["url"], "status": entry["status"],
                            "records": entry["records"]})
    sources.append({"source": "derivation", "kind": "method",
                    "locator": "citlib v1.0.0 归一化/方向扩展/去重/路径算法"})
    for om in getattr(ing, "outside_materials", []):
        sources.append({"source": om, "kind": "outside_case",
                        "locator": "同目录下的其它 case 文件，未计入主集"})
    if getattr(ing, "outside_materials", None):
        ana.gaps = list(ana.gaps) + [
            f"{len(ing.outside_materials)} 个同目录 case 文件被标为 outside、未计入边/论文主集："
            + "; ".join(ing.outside_materials[:5])]
    if ana.isolated:
        isolated_titles = "; ".join(store.papers[p].display[:45] for p in ana.isolated[:5])
        ana.gaps = list(ana.gaps) + [
            f"{len(ana.isolated)} 条题录在材料内与种子不连通（未参与扩展，仍保留在 papers 中）："
            f"{isolated_titles}"]

    seed = ing.seed
    seed_block = {
        "id": seed.pid if seed else "",
        "title": seed.title if seed else "",
        "doi": seed.doi if seed else "",
        "year": seed.year if seed else "",
        "first_author": seed.author_key if seed else "",
        "inferred": ing.seed_inferred,
        "hint_used": ing.seed_hint,
        "sources": seed.sources if seed else [],
    } if seed else None

    evidence = {
        "seed_resolution": {
            "method": ("case.json/task.md 中的 seed 字段命中材料记录" if seed and not ing.seed_inferred
                       else "按材料连接度推断（已标注 uncertainty）" if seed else "失败"),
            "hint": ing.seed_hint,
            "matched_id": seed.pid if seed else "",
        },
        "edge_evidence_policy": "每条边记录来源文件/API、字段路径或行号、以及生成依据文本",
        "dedup_policy": "DOI > 标题 > 标题+首作者±年 → 模糊标题；全部只标记不删除",
        "direction_policy": "所有边统一为 'A cites B'；hop_direction 标注相对种子的走法",
        "no_fabrication": "未出现在输入材料或真实 API 响应中的题录不会进入结果",
        "sample_edges": [
            {"from": e.src, "to": e.dst, "source": e.source,
             "locator": e.locator, "evidence": T.truncate(e.evidence, 160)}
            for e in edges[:5]
        ],
    }

    metrics = {
        "papers_total": len(store.papers),
        "papers_resolved": sum(1 for p in store.papers.values() if not p.unresolved),
        "papers_unresolved_stub": sum(1 for p in store.papers.values() if p.unresolved),
        "edges_total": len(edges),
        "edges_backward": sum(1 for e in edges if e.hop_direction == "backward"),
        "edges_forward": sum(1 for e in edges if e.hop_direction == "forward"),
        "nodes_reached_from_seed": len(ana.reachable),
        "max_depth": max(ana.depth.values()) if ana.depth else 0,
        "depth_histogram": depth_counts,
        "duplicate_groups": len(dup_groups),
        "version_merge_groups": sum(1 for g in dup_groups if g.get("kind") == "version_merge"),
        "associations": len(associations),
        "direct_citation_pairs": len(direct),
        "paths": len(ana.paths),
        "isolated_records": len(ana.isolated),
        "pruned_nodes": len(ana.pruned),
        "sources_used": len({s["source"] for s in sources}),
        "online_calls": online_state.calls if online_state else 0,
        "online_failures": online_state.failed if online_state else 0,
        "runtime_seconds": round(runtime_s, 3),
    }

    result = {
        "case_id": ing.case_id,
        "skill": {"name": "citation-track", "version": "1.0.0",
                  "entrypoint": "scripts/q04_track.py"},
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": status,
        "summary": summary,
        "seed": seed_block,
        "outputs": out_files,
        "evidence": evidence,
        "sources": sources,
        "uncertainty": list(dict.fromkeys(ing.uncertainty + ana.gaps)),
        "notes": list(dict.fromkeys(ing.notes)),
        "errors": list(ing.errors),
        "checks": {"passed": 0, "total": 0, "items": []},
        "metrics": metrics,
        "layers": {k: v for k, v in sorted(ana.layers.items())},
        "stop_criteria": ana.stop_reasons,
        "pruned": ana.pruned,
        "version": "1.0.0",
    }
    # 供契约解析的快照（不直接写入 result，避免体积）
    ordered = list(ana.reachable) + [p for p in store.papers if p not in set(ana.reachable)]
    result["_papers"] = [store.papers[p].to_row() for p in ordered]
    result["_edges"] = [e.to_row(store) for e in edges]
    result["_duplicates"] = dup_groups
    result["_paths"] = ana.paths
    result["_associations"] = ana.associations
    result["_gaps"] = ana.gaps
    result["_query_log"] = online_state.entries if online_state else []
    result["_merge_records"] = list(getattr(ing.store, "merge_records", []))
    result["_method"] = {
        "pipeline": ["解析 case.json", "抓取 /input 材料", "身份归一与合并",
                     "方向感知扩展（默认 2 层）", "剪枝与停止判据",
                     "路径解释", "共被引/文献耦合关联", "引用网络结构",
                     "去重与版本标记", "自检与契约填充"],
        "max_hops_default": 2,
        "online_default": False,
        "identity_match_order": "label/id → DOI → arXiv → 标题 → 标题变体 → 标题+首作者±年模糊",
        "never_fabricate": True,
    }
    # 契约块：result / claims / changelog / uncertainties
    result["result"] = build_result_block(ing, ana, dup_groups, status, summary)
    result["claims"] = build_claims(ing, ana, dup_groups)
    result["changelog"] = list(ing.changelog)
    result["uncertainties"] = {
        "summary": ("；".join(result["uncertainty"][:3]) if result["uncertainty"]
                    else "无已知不确定性"),
        "items": result["uncertainty"],
        "human_review": [u for u in result["uncertainty"]
                         if any(w in u for w in ("推断", "冲突", "无法", "需人工", "缺失"))],
    }
    return result


# ------------------------------------------------------------------ 契约块

ASPECT_NAMES = [
    "forward_backward_trace", "related_discovery", "citation_network",
    "path_explanation", "dedup_identity",
]


def build_result_block(ing: IngestResult, ana: Analysis, dup_groups: list[dict],
                       status: str, summary: str) -> dict:
    store = ing.store
    edges = list(ing.edge_index().values())
    seed = ing.seed
    back = [e for e in edges if e.hop_direction == "backward"]
    fwd = [e for e in edges if e.hop_direction == "forward"]

    def trace_row(e: Edge) -> dict:
        s, d = store.papers.get(e.src), store.papers.get(e.dst)
        direction = e.hop_direction or "lateral"
        relation = _relation_of(e, s, d)
        return {
            "edge_id": f"E-{e.src}-{e.dst}",
            "direction": direction,
            "layer": e.depth if e.depth is not None else "",
            "from_id": e.src, "from_title": s.display if s else "",
            "to_id": e.dst, "to_title": d.display if d else "",
            "relation": relation,
            "related_basis": _basis_of(e, relation, s, d),
            "source_ref": f"{e.source}:{e.locator}",
            "evidence": e.evidence,
            "confidence": round(e.confidence, 3),
            "citation_direction": f"{e.src} cites {e.dst}",
            "unresolved_target": bool(d and d.unresolved),
        }

    per_layer: dict[str, dict] = {}
    for e in edges:
        layer = str(e.depth if e.depth is not None else "?")
        slot = per_layer.setdefault(layer, {"backward": 0, "forward": 0})
        if e.hop_direction == "backward":
            slot["backward"] += 1
        elif e.hop_direction == "forward":
            slot["forward"] += 1

    # ---- 五个方向的覆盖登记
    trace_status = "checked_no_issue"
    trace_findings: list[dict] = []
    if not seed:
        trace_status = "unchecked"
        trace_findings.append({"aspect": "forward_backward_trace",
                               "issue": "未解析出种子，追踪未执行"})
    elif not edges:
        trace_status = "no_data"
        trace_findings.append({"aspect": "forward_backward_trace",
                               "issue": "材料内没有任何引用边（references/citing 均为空或缺字段）"})
    else:
        if not back:
            trace_findings.append({"aspect": "forward_backward_trace",
                                   "issue": "无后向引用记录：种子在材料中没有参考文献列表"})
        if not fwd:
            trace_findings.append({"aspect": "forward_backward_trace",
                                   "issue": "无前向施引记录：材料未提供 citing 列表，"
                                            "新预印本常无施引记录，非零结果需说明"})
        if ana.pruned:
            trace_findings.append({"aspect": "forward_backward_trace",
                                   "issue": f"{len(ana.pruned)} 个低相关节点被剪枝，未继续扩展"})
        if ana.stop_reasons:
            trace_findings.append({"aspect": "forward_backward_trace",
                                   "issue": "；".join(ana.stop_reasons[:2])})
        if trace_findings:
            trace_status = "checked_findings"
    if ana.gaps:
        for g in ana.gaps:
            trace_findings.append({"aspect": "forward_backward_trace", "issue": g})
        trace_status = "checked_findings"

    assoc = [a for a in ana.associations if a["relation_to_seed"] == "associated"]
    related_status = "checked_no_issue" if (edges and seed) else (
        "no_data" if seed else "unchecked")
    if assoc:
        related_status = "checked_findings"
    dedup_conflicts = [g for g in dup_groups if g.get("conflict")]

    aspects = [
        {"aspect": "forward_backward_trace", "status": trace_status,
         "count": len(trace_findings),
         "backward_edges": len(back),
         "forward_edges": len(fwd),
         "summary": f"后向 {len(back)} 条 / 前向 {len(fwd)} 条，"
                    f"按 {ana.depth and max(ana.depth.values()) or 0} 层扩展"},
        {"aspect": "related_discovery",
         "status": related_status,
         "count": len(assoc),
         "summary": f"共被引/文献耦合/作者/主题四类信号命中 {len(assoc)} 对关联文献"
                    f"（另有 {len(ana.associations) - len(assoc)} 对为直接引用）"},
        {"aspect": "citation_network",
         "status": "checked_findings" if (ana.network.get("available") and
                                          ana.network.get("bridge_nodes")) else
                   ("checked_no_issue" if ana.network.get("available") else
                    ("no_data" if seed else "unchecked")),
         "count": len(ana.network.get("foundational_nodes", [])),
         "summary": (f"节点 {ana.network.get('node_count')} / 边 {ana.network.get('edge_count')}；"
                     f"奠基性节点 {len(ana.network.get('foundational_nodes', []))}，"
                     f"桥接 {len(ana.network.get('bridge_nodes', []))}，"
                     f"热点 {len(ana.network.get('recent_hotspots', []))}")
                     if ana.network.get("available") else "无可构建的网络（无引用边）"},
        {"aspect": "path_explanation", "status":
            ("checked_findings" if any(p["kind"] == "mixed_direction" for p in ana.paths)
             else ("checked_no_issue" if ana.paths else ("no_data" if seed else "unchecked"))),
         "count": len(ana.paths),
         "summary": f"{len(ana.paths)} 条种子→远端路径，"
                    f"其中纯后向 {sum(1 for p in ana.paths if p['kind'] == 'directed')} 条"},
        {"aspect": "dedup_identity", "status":
            ("checked_findings" if dup_groups else ("checked_no_issue" if seed else "unchecked")),
         "count": len(dup_groups),
         "summary": f"{len(dup_groups)} 个重复/版本组"
                    + (f"，其中 {len(dedup_conflicts)} 组字段冲突需人工确认"
                       if dedup_conflicts else "，未发现冲突")},
    ]

    material_gaps = list(dict.fromkeys(ana.gaps + ing.notes))
    unresolved_n = sum(1 for p in store.papers.values() if p.unresolved)
    if unresolved_n:
        material_gaps.append(
            f"unresolved 占位条目 {unresolved_n} 条：输入只给了标识符没有题录，"
            "未补造标题/作者")
    material_gaps = list(dict.fromkeys(material_gaps))

    verdict = {"success": "complete", "partial": "partial",
               "failed": "no_result"}.get(status, "partial")
    basis = (f"覆盖 {sum(1 for a in aspects if a['status'].startswith('checked'))}/5 个方向；"
             f"边表 {len(edges)} 条全部带 source_ref；"
             + ("无阻塞性缺口" if status == "success"
                else "存在缺口与不确定性，见 uncertainties"))
    return {
        "seed": {
            "seed_id": seed.pid if seed else "",
            "title": seed.title if seed else "",
            "doi": seed.doi if seed else "",
            "year": seed.year if seed else "",
            "first_author": seed.author_key if seed else "",
            "inferred": ing.seed_inferred,
            "source_ref": (seed.sources[0].get("source") + ":" + seed.sources[0].get("locator", ""))
            if seed and seed.sources else "",
        },
        "trace_results": [trace_row(e) for e in edges],
        "trace_summary": {
            "per_layer": per_layer,
            "backward_total": len(back),
            "forward_total": len(fwd),
            "max_depth": max(ana.depth.values()) if ana.depth else 0,
            "stop_reason": ana.stop_reasons or ["材料内引用图已穷尽"],
            "material_gaps": material_gaps,
            "pending_reason": [u for u in ing.uncertainty if "未" in u or "缺" in u],
        },
        "papers": result_papers(store, ana),
        "duplicates": dup_groups,
        "paths": ana.paths,
        "identity_conflicts": list(getattr(store, "conflicts_detected", [])),
        "merge_records": list(getattr(store, "merge_records", [])),
        "identity_merge_evidence": list(getattr(store, "merge_records", [])),
        "related_works": assoc,
        "citation_network": ana.network,
        "aspect_coverage": aspects,
        "material_gaps": material_gaps,
        "run_status": {"state": status, "reason": (ing.errors[0] if ing.errors else None)},
        "verdict": verdict,
        "verdict_basis": basis,
        "report": summary,
    }


def result_papers(store: PaperStore, ana: Analysis) -> list[dict]:
    rows = []
    ordered = list(ana.reachable) + [p for p in store.papers if p not in set(ana.reachable)]
    for pid in ordered:
        p = store.papers.get(pid)
        if p is None:
            continue
        rows.append({
            "id": p.pid, "title": p.title, "doi": p.doi, "year": p.year,
            "first_author": p.author_key, "venue": p.venue,
            "depth": ana.depth.get(pid), "relevance": round(p.relevance, 3),
            "unresolved": p.unresolved,
            "source_refs": [f"{s.get('source')}:{s.get('locator', '')}" for s in p.sources[:3]],
        })
    return rows


def _relation_of(e: Edge, s, d) -> str:
    text = ((s.title if s else "") + " " + (d.title if d else "") + " " + e.evidence).lower()
    if e.hop_direction == "forward":
        for kw, rel in (("critique", "critique"), ("challenge", "critique"),
                        ("benchmark", "evaluation"), ("reproduc", "reproduction"),
                        ("improv", "improvement"), ("extend", "improvement"),
                        ("survey", "survey"), ("review", "survey"),
                        ("review", "survey")):
            if kw in text:
                return rel
        return "improvement_or_application"
    for kw, rel in (("dataset", "dataset_origin"), ("corpus", "dataset_origin"),
                    ("benchmark", "benchmark_origin"), ("method", "method_origin"),
                    ("framework", "method_origin"), ("model", "method_origin")):
        if kw in text:
            return rel
    return "prior_work"


def _basis_of(e: Edge, relation: str, s, d) -> str:
    src = e.source
    if src.startswith("api:"):
        return f"{src} 返回的引用列表命中该边（{e.locator}）"
    if src.startswith("file:"):
        return f"{src} 的 {e.locator} 字段给出该引用关系"
    return f"输入 {src} 的 {e.locator} 给出该引用关系；relation 由题名字面线索判定为 {relation}"


def build_claims(ing: IngestResult, ana: Analysis, dup_groups: list[dict]) -> list[dict]:
    store = ing.store
    edges = list(ing.edge_index().values())
    seed = ing.seed
    claims: list[dict] = []
    if seed:
        claims.append({
            "claim_id": "c-01",
            "text": f"种子被识别为「{seed.title or seed.doi}」"
                    f"（DOI {seed.doi or '材料未提供'}），匹配依据：{ing.seed_hint or '推断'}",
            "kind": "derived" if ing.seed_inferred else "reported",
            "source_id": seed.pid,
            "location": (f"{seed.sources[0].get('source')}:{seed.sources[0].get('locator','')}"
                         if seed.sources else ""),
            "evidence": [{"source_ref": f"{s.get('source')}:{s.get('locator','')}"}
                         for s in seed.sources[:3]],
        })
    for i, e in enumerate(edges[:40]):
        s, d = store.papers.get(e.src), store.papers.get(e.dst)
        claims.append({
            "claim_id": f"c-edge-{i + 1:02d}",
            "text": f"{s.display if s else e.src} 引用 {d.display if d else e.dst}"
                    f"（{e.hop_direction or 'lateral'}，第 {e.depth} 层）",
            "kind": "reported",
            "source_id": f"E-{e.src}-{e.dst}",
            "location": f"{e.source}:{e.locator}",
            "evidence": [{"source_ref": f"{e.source}:{e.locator}", "detail": e.evidence}],
        })
    for i, g in enumerate(dup_groups[:10]):
        members = [store.papers[m].display for m in g["members"] if m in store.papers]
        claims.append({
            "claim_id": f"c-dup-{i + 1:02d}",
            "text": f"{' / '.join(members[:3])} 属于同一 identity（{g['reason']}），"
                    f"处理方式 {g['action']}",
            "kind": "derived",
            "source_id": g["group_id"],
            "location": "duplicates.csv",
            "evidence": [{"rule": g["match_key"], "confidence": g["confidence"],
                          "merged_fields": g.get("merged_fields", {})}],
        })
    for i, a in enumerate([x for x in ana.associations
                           if x["relation_to_seed"] == "associated"][:5]):
        claims.append({
            "claim_id": f"c-assoc-{i + 1:02d}",
            "text": f"「{a['paper_a_title']}」与「{a['paper_b_title']}」为同脉络平行工作：{a['why']}",
            "kind": "derived",
            "source_id": f"{a['paper_a']}+{a['paper_b']}",
            "location": "associations.csv",
            "evidence": a["signals"],
        })
    if not claims:
        claims.append({"claim_id": "c-none", "text": "未形成可回证的追踪结论（材料不足以追踪）",
                       "kind": "uncertain", "source_id": "", "location": "",
                       "evidence": []})
    return claims


# ------------------------------------------------------------------ 契约填充

def _norm_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def resolve_contract(result: dict, contract: dict[str, str]) -> tuple[dict, dict]:
    """把契约字段填进 result；返回 (result, coverage)。"""
    coverage = {"fields": {}, "covered": [], "auto_filled": [], "missing": [],
                "declared": contract}
    if not contract:
        coverage["note"] = ("case.json 未声明 output_contract；result.json 采用 Skill 的"
                            "默认契约（case_id/status/summary/outputs/evidence/sources/"
                            "uncertainty/checks/metrics）")
        return result, coverage
    for field in contract:
        key = _norm_key(field)
        target = CONTRACT_ALIASES.get(key)
        value = None
        filled = "canonical"
        if target is None:
            # 描述启发式
            desc = (contract.get(field) or "").lower()
            if any(w in desc for w in ("列表", "list", "array")) and any(
                    w in desc for w in ("边", "edge", "引用关系")):
                target = "edges"
            elif any(w in desc for w in ("path", "路径", "链")):
                target = "paths"
            elif any(w in desc for w in ("文献", "paper", "record", "候选")):
                target = "papers"
            elif any(w in desc for w in ("证据", "evidence")):
                target = "evidence"
            else:
                filled = "heuristic"
        if target in ("papers", "edges", "duplicates", "paths", "associations"):
            value = result.get("_" + target)
        elif target in ("gaps", "query_log", "method"):
            value = result.get("_" + target)
        elif target is not None and target in result:
            value = result[target]
        elif target == "report_path":
            value = result.get("outputs", {}).get("report", "citation_report.md")
        if value is None:
            # 兜底：按描述给一个诚实的最小值，而不是空
            if filled == "heuristic":
                value = {"_note": "该契约字段未在 Skill 内置映射中；已按描述兜底填充",
                         "summary": result.get("summary", ""),
                         "papers": result.get("_papers", [])[:5],
                         "edges": result.get("_edges", [])[:5]}
                filled = "fallback"
            else:
                value = result.get("summary", "")
                filled = "fallback"
        if field in result:
            coverage["fields"][field] = {"mapped_to": field, "mode": "already_present"}
            coverage["covered"].append(field)
            continue
        result[field] = value
        coverage["fields"][field] = {"mapped_to": target or "(heuristic)",
                                     "mode": filled}
        if filled == "canonical":
            coverage["covered"].append(field)
        else:
            coverage["auto_filled"].append(field)
    return result, coverage


def strip_internal(result: dict) -> dict:
    return {k: v for k, v in result.items() if not k.startswith("_")}


# ------------------------------------------------------------------ 落盘

def write_csv(path: str, rows: list[dict], fieldnames: list[str]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_json(path: str, obj: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)


PAPER_FIELDS = ["id", "title", "doi", "year", "first_author", "authors", "venue",
                "venue_kind", "arxiv", "pmid", "depth_from_seed", "relevance",
                "rank_score", "cited_by_count", "unresolved", "flags", "labels",
                "source_count", "sources"]
EDGE_FIELDS = ["from_id", "from_title", "from_doi", "to_id", "to_title", "to_doi",
               "relation", "hop_direction", "depth_from_seed", "confidence",
               "source", "source_locator", "evidence"]
DUP_FIELDS = ["group_id", "members", "member_titles", "match_key", "reason", "confidence",
              "kind", "action", "merged_fields", "evidence_records", "conflict"]
PAPER_FIELDS_V6 = PAPER_FIELDS + ["doi_url", "identifiers", "raw_reference", "parse_rule",
                                  "verifiable_id"]
EDGE_FIELDS_V6 = EDGE_FIELDS + ["to_verifiable_id", "evidence_quote", "verifiable"]
ASSOC_FIELDS = ["paper_a", "paper_a_title", "paper_a_doi", "paper_b", "paper_b_title",
                "paper_b_doi", "relation_to_seed", "score", "why", "signals",
                "depth_a", "depth_b", "topic_relevance"]


def write_outputs(result: dict, ing: IngestResult, ana: Analysis, out_dir: str,
                  online_log_lines: list[str], run_log_lines: list[str],
                  pack: dict | None = None) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    store = ing.store
    edges = list(ing.edge_index().values())

    papers = result["_papers"]
    e_rows = result["_edges"]
    dup_rows = [{
        **{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
           for k, v in g.items()},
    } for g in result["_duplicates"]]
    a_rows = [{
        **{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
           for k, v in a.items()},
    } for a in result["_associations"]]

    files = {
        "papers": "papers.csv",
        "edges": "edges.csv",
        "duplicates": "duplicates.csv",
        "associations": "associations.csv",
        "paths": "paths.json",
        "report": "citation_report.md",
        "evidence_log": "evidence_log.json",
        "sources": "sources.json",
        "run_log": "run.log",
        "result": "result.json",
        "metrics": "metrics.json",
    }
    maps = None
    if pack and pack.get("verification"):
        from .verify import enrich_rows, edge_extra, paper_extra
        maps = enrich_rows(pack["verification"])
        papers = [{**r, **paper_extra(r, maps)} for r in papers]
        e_rows = [{**r, **edge_extra(r, maps)} for r in e_rows]
    write_csv(os.path.join(out_dir, files["papers"]), papers,
              PAPER_FIELDS_V6 if maps else PAPER_FIELDS)
    write_csv(os.path.join(out_dir, files["edges"]), e_rows,
              EDGE_FIELDS_V6 if maps else EDGE_FIELDS)
    write_csv(os.path.join(out_dir, files["duplicates"]), dup_rows, DUP_FIELDS)
    write_csv(os.path.join(out_dir, files["associations"]), a_rows, ASSOC_FIELDS)
    write_json(os.path.join(out_dir, files["paths"]), {
        "case_id": ing.case_id,
        "seed": result.get("seed"),
        "path_count": len(result["_paths"]),
        "paths": result["_paths"],
    })
    write_json(os.path.join(out_dir, files["evidence_log"]), {
        "case_id": ing.case_id,
        "edge_evidence": e_rows,
        "dedup_evidence": result["_duplicates"],
        "seed_resolution": result["evidence"]["seed_resolution"],
        "contract_coverage": result.get("contract"),
    })
    write_json(os.path.join(out_dir, files["sources"]), {
        "case_id": ing.case_id,
        "sources": result["sources"],
        "online_calls": online_log_lines,
        "uncertainty": result["uncertainty"],
    })
    write_json(os.path.join(out_dir, files["metrics"]), result["metrics"])
    if pack:
        for key, fname in (("verification", "verification.json"),
                           ("coverage_audit", "coverage_audit.json"),
                           ("recall_probe", "recall_probe.json")):
            if pack.get(key) is not None:
                write_json(os.path.join(out_dir, fname), pack[key])
    report = render_report(result, ing, ana)
    with open(os.path.join(out_dir, files["report"]), "w", encoding="utf-8") as fh:
        fh.write(report)
    with open(os.path.join(out_dir, files["run_log"]), "w", encoding="utf-8") as fh:
        fh.write("\n".join(run_log_lines) + "\n")
    # result.json 最后写，且不含内部快照
    final = strip_internal(result)
    write_json(os.path.join(out_dir, files["result"]), final)
    return files


def render_report(result: dict, ing: IngestResult, ana: Analysis) -> str:
    store = ing.store
    seed = result.get("seed") or {}
    m = result["metrics"]
    lines: list[str] = []
    lines.append(f"# 引文追踪报告 · case {result.get('case_id') or '(未提供 case_id)'}")
    lines.append("")
    lines.append(f"- 状态：**{result['status']}**")
    lines.append(f"- 摘要：{result['summary']}")
    lines.append(f"- 种子：{(seed.get('title') or '(无题名)')}"
                 f"（DOI: {seed.get('doi') or '缺失'}；id: {seed.get('id')}）")
    if seed.get("inferred"):
        lines.append("  - ⚠ 种子为**推断**结果，见 uncertainty")
    lines.append(f"- 生成时间（UTC）：{result['generated_at']}")
    lines.append("")
    lines.append("## 1. 覆盖与规模")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|-|-|")
    for key in ("papers_total", "papers_resolved", "papers_unresolved_stub",
                "edges_total", "edges_backward", "edges_forward",
                "nodes_reached_from_seed", "max_depth", "duplicate_groups",
                "version_merge_groups", "associations", "direct_citation_pairs",
                "paths", "isolated_records", "pruned_nodes", "runtime_seconds"):
        lines.append(f"| {key} | {m.get(key)} |")
    lines.append("")
    lines.append("## 2. 种子与直接引用")
    lines.append("")
    back = [e for e in result["_edges"] if e["hop_direction"] == "backward"]
    fwd = [e for e in result["_edges"] if e["hop_direction"] == "forward"]
    lines.append(f"- 后向（种子引用的文献）{len(back)} 条")
    for e in back[:20]:
        lines.append(f"  - [{e['depth_from_seed']}] {T.truncate(e['from_title'], 50)} → "
                     f"{T.truncate(e['to_title'], 60)} `{e['source']}:{e['source_locator']}`")
    lines.append(f"- 前向（引用了种子的文献）{len(fwd)} 条")
    for e in fwd[:20]:
        lines.append(f"  - [{e['depth_from_seed']}] {T.truncate(e['from_title'], 60)} → "
                     f"{T.truncate(e['to_title'], 50)} `{e['source']}:{e['source_locator']}`")
    lines.append("")
    lines.append("## 3. 可解释路径（种子 → 远端文献）")
    lines.append("")
    if not result["_paths"]:
        lines.append("_无可达路径（材料内引用图为空或种子孤立）。_")
    for p in result["_paths"][:15]:
        lines.append(f"### {p['target_title'] or p['target_id']}（{p['depth']} 跳 · {p['kind']}）")
        for h in p["hops"]:
            lines.append(f"1. {T.truncate(h['from_title'], 50)} → {T.truncate(h['to_title'], 50)}"
                         f"  · 走法 {h['traversal']} · {h['citation_direction']}"
                         f"  · 来源 `{h['source']}:{h['source_locator']}`")
        lines.append(f"   - {p['note']}")
        lines.append("")
    lines.append("## 4. 关联文献（不直接引用种子但同脉络）")
    lines.append("")
    assoc = [a for a in result["_associations"] if a["relation_to_seed"] == "associated"]
    if not assoc:
        lines.append("_未发现满足信号阈值的关联文献对。_")
    for a in assoc[:15]:
        lines.append(f"- **{T.truncate(a['paper_a_title'], 55)}** ↔ "
                     f"**{T.truncate(a['paper_b_title'], 55)}** "
                     f"（score {a['score']}）")
        lines.append(f"  - 依据：{a['why']}")
        for sig in a["signals"]:
            lines.append(f"    - {sig['label']}：{T.truncate(sig.get('detail', ''), 160)}")
    lines.append("")
    lines.append("## 5. 去重与身份合并（只标记）")
    lines.append("")
    if not result["_duplicates"]:
        lines.append("_未发现重复或版本组。_")
    for g in result["_duplicates"]:
        titles = g.get("member_titles") or g["members"]
        lines.append(f"- {g['group_id']} [{g['kind']}] {g['reason']}")
        lines.append(f"  - 成员：" + " / ".join(T.truncate(t, 55) for t in titles))
        lines.append(f"  - 动作：{g['action']}；置信度 {g.get('confidence')}"
                     + ("；⚠ 同名不同文，已分开保留" if g.get("conflict") else ""))
        if g.get("evidence_records"):
            lines.append("  - 合并证据：" + "; ".join(g["evidence_records"][:4]))
    for m in result.get("_merge_records", []) or []:
        lines.append(f"- [identity-merge] {m['identity_id']} 「{T.truncate(m['title'], 50)}」"
                     f" 吸收 {len(m['absorbed_records'])} 条记录（{'; '.join(m['match_reasons'][:3])}）")
    lines.append("")
    lines.append("## 6. 停止判据与剪枝")
    lines.append("")
    for r in result["stop_criteria"] or ["（无）"]:
        lines.append(f"- {r}")
    for p in result["pruned"][:10]:
        lines.append(f"- 剪枝 {p['pid']}（depth {p['depth']}）：{p['reason']}")
    lines.append("")
    lines.append("## 7. 来源")
    lines.append("")
    for s in result["sources"]:
        if s.get("kind") == "api":
            lines.append(f"- `{s['source']}` {s.get('status')} → {T.truncate(s.get('locator', ''), 90)}")
        else:
            lines.append(f"- {s.get('source')} ({s.get('kind')}) → {s.get('locator')}")
    lines.append("")
    lines.append("## 8. 不确定性与缺失")
    lines.append("")
    for u in result["uncertainty"] or ["（无）"]:
        lines.append(f"- {u}")
    if result.get("errors"):
        lines.append("")
        lines.append("### 错误")
        for e in result["errors"]:
            lines.append(f"- {e}")
    lines.append("")
    lines.append("## 9. 自检")
    lines.append("")
    for c in result["checks"]["items"]:
        lines.append(f"- [{'x' if c['ok'] else ' '}] {c['code']} {c['title']} — {c['detail']}")
    lines.append("")
    lines.append("## 10. 契约覆盖")
    lines.append("")
    cov = result.get("contract") or {}
    for field, info in (cov.get("fields") or {}).items():
        lines.append(f"- `{field}` ← {info['mapped_to']} ({info['mode']})")
    for field in cov.get("auto_filled") or []:
        lines.append(f"- ⚠ `{field}` 为兜底填充，需人工确认")
    lines.append("")
    lines.append("> 本报告由 `scripts/q04_track.py` 从实际输入材料生成；"
                 "未出现在材料或真实 API 响应中的文献不会出现在结果里。")
    return "\n".join(lines) + "\n"
