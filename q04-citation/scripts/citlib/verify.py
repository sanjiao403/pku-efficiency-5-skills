"""可核验性增强层：证据快照、覆盖审计、召回探针。

这一层**只读**已解析的 ing/ana，不改动身份、边与去重结果；目的是让评审/Agent
能逐条独立复核，并把「材料缺口」量化成可检查的数字：

  verification.json   每条边/文献的可核验标识（DOI/PMID/arXiv/URL）+ 原文片段 + 依赖文件 sha256
  coverage_audit.json 材料声明的引用计数 vs 实际抽到的边 → 缺口条数与原因（遗漏说明）
  recall_probe.json   1/2/3 层扩展的召回-成本曲线 → 默认 2 层的依据（增益可验证性）
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from typing import Any

from . import refs as R  # noqa: F401  (保留扩展位)
from . import text as T
from .analyze import analyze
from .identity import Paper
from .ingest import Edge, IngestResult

MAX_QUOTE = 260
MAX_MATERIAL_BYTES = 2 * 1024 * 1024

BACK_COUNT_KEYS = ("reference-count", "reference_count", "referenced_works_count",
                   "references_count", "n_references", "ref_count")
FWD_COUNT_KEYS = ("is-referenced-by-count", "is_referenced_by_count", "cited_by_count",
                  "citedby_count", "citation_count", "citations_count", "hitcount",
                  "hit_count", "cited_count")
IMPORT_STATE_KEYS = ("import_state", "import_states", "ingest_state", "source_state",
                     "incremental_import", "import_status", "coverage_state",
                     "completeness", "retained_coverage", "import_batch")


# ------------------------------------------------------------------ 标识符

def has_external_id(paper: Paper | None) -> bool:
    """是否有可独立解析的外部标识（输入内的 ref_id 不算外部标识）。"""
    if paper is None:
        return False
    return bool(paper.doi or paper.pmid or paper.arxiv
                or (paper.url or "").lower().startswith(("http://", "https://")))


def identifiers(paper: Paper | None) -> dict:
    """给一篇文献产出可独立解析到原文的标识（不猜：没有就留空）。"""
    if paper is None:
        return {}
    out: dict = {}
    if paper.doi:
        out["doi"] = paper.doi
        out["doi_url"] = f"https://doi.org/{paper.doi}"
    if paper.pmid:
        out["pmid"] = paper.pmid
        out["pmid_url"] = f"https://europepmc.org/article/MED/{paper.pmid}"
    if paper.arxiv:
        out["arxiv"] = paper.arxiv
        out["arxiv_url"] = f"https://arxiv.org/abs/{paper.arxiv}"
    url = (paper.url or "").strip()
    if url.lower().startswith(("http://", "https://")):
        out["url"] = url
    if paper.labels:
        out["input_ids"] = paper.labels[:6]
    return out


def primary_identifier(paper: Paper | None) -> str:
    ids = identifiers(paper)
    for key in ("doi_url", "pmid_url", "arxiv_url", "url"):
        if ids.get(key):
            return ids[key]
    if ids.get("input_ids"):
        return "id:" + str(ids["input_ids"][0])
    return ""


# ------------------------------------------------------------------ 证据快照

class MaterialReader:
    """按 source 标签读回原始材料，用于抽原文片段与算 sha256。"""

    def __init__(self, ing: IngestResult) -> None:
        self.map: dict[str, str] = {}
        if ing.case_path:
            self.map["case.json"] = ing.case_path
        for m in ing.materials:
            src, path = m.get("source", ""), m.get("path", "")
            if src and path and os.path.isfile(path):
                self.map.setdefault(src, path)
        self._json: dict[str, Any] = {}
        self._lines: dict[str, list[str]] = {}
        self._hash: dict[str, dict] = {}

    # ---- 基础
    def path_of(self, source: str) -> str:
        return self.map.get(source, "")

    def lines_of(self, source: str) -> list[str]:
        path = self.path_of(source)
        if not path:
            return []
        if path not in self._lines:
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    self._lines[path] = fh.read().splitlines()
            except OSError:
                self._lines[path] = []
        return self._lines[path]

    def json_of(self, source: str) -> Any:
        path = self.path_of(source)
        if not path:
            return None
        if path in self._json:
            return self._json[path]
        data = None
        try:
            if os.path.getsize(path) <= MAX_MATERIAL_BYTES:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
        except (OSError, ValueError):
            data = None
        self._json[path] = data
        return data

    def digest(self, source: str) -> dict:
        path = self.path_of(source)
        if not path:
            return {}
        if path in self._hash:
            return self._hash[path]
        info: dict = {}
        try:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            info = {"bytes": os.path.getsize(path), "sha256": h.hexdigest()}
        except OSError:
            info = {"bytes": None, "sha256": ""}
        self._hash[path] = info
        return info

    # ---- locator → 原文片段
    def quote(self, source: str, locator: str) -> tuple[str, str]:
        """返回 (片段, 取法)；取不到返回 ("", 原因)。"""
        loc = (locator or "").strip()
        if not loc:
            return "", "locator 为空"
        m = re.search(r"!row(\d+)$", loc)
        if m:
            idx = int(m.group(1))
            lines = self.lines_of(source)
            if 0 < idx <= len(lines):
                return T.truncate(lines[idx - 1].strip(), MAX_QUOTE), f"line:{idx}"
            return "", f"行号 {idx} 超出文件行数 {len(lines)}"
        m = re.search(r":L(\d+)$", loc)
        if m:
            idx = int(m.group(1))
            lines = self.lines_of(source)
            if 0 < idx <= len(lines):
                return T.truncate(lines[idx - 1].strip(), MAX_QUOTE), f"line:{idx}"
            return "", f"行号 {idx} 超出文件行数 {len(lines)}"
        m = re.search(r"!entry(\d+)$", loc)
        if m:
            return "", "bib 条目片段需按条目重解析，未内联（见 source_ref）"
        obj, err = self._resolve_json(source, loc)
        if err:
            return "", err
        try:
            text = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(obj)
        return T.truncate(text, MAX_QUOTE), "json-record"

    def _resolve_json(self, source: str, loc: str) -> tuple[Any, str]:
        data = self.json_of(source)
        if data is None:
            return None, "材料不是可解析 JSON 或不可读"
        rest = re.sub(r"^\$case", "", loc)
        rest = re.sub(r"^\$json\[[^\]]*\]", "", rest)
        rest = re.sub(r"^\$api\[[^\]]*\]", "", rest)
        tokens: list[Any] = []
        for part in rest.strip("/").split("/"):
            if not part:
                continue
            for piece in re.findall(r"[^\[\]]+|\[\d+\]", part):
                if piece.startswith("[") and piece.endswith("]"):
                    tokens.append(int(piece[1:-1]))
                elif piece:
                    tokens.append(piece)
        cur = data
        for tok in tokens:
            if isinstance(tok, int):
                if not isinstance(cur, list) or tok >= len(cur):
                    return None, f"JSON 数组下标 {tok} 越界"
                cur = cur[tok]
            else:
                if not isinstance(cur, dict) or tok not in cur:
                    return None, f"JSON 键 {tok!r} 不存在"
                cur = cur[tok]
        return cur, ""


# ------------------------------------------------------------------ 验证包

def build_verification(ing: IngestResult, ana, replay_cmd: str, reader: MaterialReader,
                       deterministic: bool = False) -> dict:
    store = ing.store
    edges = list(ing.edge_index().values())
    rows: list[dict] = []
    unverifiable: list[dict] = []
    for e in edges:
        s, d = store.papers.get(e.src), store.papers.get(e.dst)
        quote, how = reader.quote(e.source, e.locator)
        ids = identifiers(d)
        ids_from = identifiers(s)
        verifiable = bool(quote or has_external_id(d))
        row = {
            "edge_id": f"E-{e.src}-{e.dst}",
            "citation_direction": f"{e.src} cites {e.dst}",
            "from_id": e.src,
            "from_title": s.display if s else "",
            "to_id": e.dst,
            "to_title": d.display if d else "",
            "from_identifiers": ids_from,
            "to_identifiers": ids,
            "verifiable_id": primary_identifier(d),
            "has_external_id": has_external_id(d),
            "source": e.source,
            "source_locator": e.locator,
            "quote": quote,
            "quote_method": how,
            "source_sha256": reader.digest(e.source).get("sha256", ""),
            "verifiable": verifiable,
        }
        rows.append(row)
        if not verifiable:
            unverifiable.append({"edge_id": row["edge_id"], "source_ref": f"{e.source}:{e.locator}",
                                 "reason": "目标既无 DOI/PMID/arXiv/URL，也取不到原文片段",
                                 "hint": "按 source_ref 打开材料人工确认；本 Skill 不补造标识"})
    # 每篇文献的可核验块
    paper_rows = []
    for pid in ([ing.seed.pid] if ing.seed else []) + [p for p in store.papers]:
        if pid not in store.papers:
            continue
        p = store.papers[pid]
        paper_rows.append({
            "id": p.pid, "title": p.display, "identifiers": identifiers(p),
            "verifiable_id": primary_identifier(p),
            "raw_reference": p.raw_reference,
            "parse_rule": p.parse_rule,
            "source_refs": [f"{x.get('source')}:{x.get('locator', '')}" for x in p.sources[:3]],
            "unresolved": p.unresolved,
        })
    paper_rows = list({r["id"]: r for r in paper_rows}.values())

    with_quote = sum(1 for r in rows if r["quote"])
    with_id = sum(1 for r in rows if r["has_external_id"])
    full = sum(1 for r in rows if r["verifiable"])
    mats = []
    for src in sorted(reader.map):
        info = reader.digest(src)
        mats.append({"source": src, "file": os.path.basename(reader.map[src]),
                     "bytes": info.get("bytes"), "sha256": info.get("sha256", "")})
    case_digest = reader.digest("case.json").get("sha256", "")
    return {
        "case_id": ing.case_id,
        "generated_by": "citlib.verify/v1.1.0",
        "deterministic": deterministic,
        "replay": {
            "command": replay_cmd,
            "note": "同一输入 + 同一 Skill 版本可重放；--deterministic 时输出字节级一致",
        },
        "inputs": {"case_sha256": case_digest, "materials": mats},
        "summary": {
            "edges_total": len(rows),
            "edges_with_quote": with_quote,
            "edges_with_identifier": with_id,
            "edges_fully_verifiable": full,
            "edges_unverifiable": len(unverifiable),
            "papers_total": len(paper_rows),
            "papers_with_external_id": sum(
                1 for p in store.papers.values() if has_external_id(p)),
            "papers_with_any_id": sum(1 for r in paper_rows if r["verifiable_id"]),
            "verifiable_share": round(full / len(rows), 3) if rows else 0.0,
        },
        "edges": rows,
        "papers": paper_rows,
        "unverifiable": unverifiable,
        "how_to_recheck": [
            "1. 取 verification.json 任一条 edge → 打开 source 文件（inputs.materials 的 sha256 即当时快照），"
            "按 source_locator 定位",
            "2. quote 字段是该定位处的原文片段（JSON 记录序列化或原始行），可直接对照",
            "3. to_identifiers.doi_url 可在 doi.org 独立解析；无 DOI 的条目只给输入内 id，不补造",
            "4. edges_total 与 edges.csv 行数、metrics.edges_total 三者应一致",
        ],
    }


# ------------------------------------------------------------------ 覆盖审计

def _walk_records(obj: Any, locator: str, owner: dict | None = None, depth: int = 0):
    """遍历 case/材料，产出 (locator, dict, 最近的记录 owner)。"""
    if depth > 12:
        return
    if isinstance(obj, dict):
        ident = _identity_of(obj)
        cur_owner = ident or owner
        yield locator, obj, cur_owner
        for k, v in obj.items():
            yield from _walk_records(v, f"{locator}/{k}", cur_owner, depth + 1)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_records(v, f"{locator}[{i}]", owner, depth + 1)


def _identity_of(d: dict) -> dict | None:
    if not isinstance(d, dict):
        return None
    doi = ""
    for key in ("DOI", "doi", "DOI_URL"):
        if isinstance(d.get(key), str) and T.norm_doi(d[key]):
            doi = T.norm_doi(d[key])
            break
    title = ""
    for key in ("title", "article-title", "display_name", "name"):
        val = d.get(key)
        if isinstance(val, str) and len(val.strip()) >= 8:
            title = val.strip()
        elif isinstance(val, list) and val and isinstance(val[0], str):
            title = val[0].strip()
        if title:
            break
    labels = []
    for key in ("id", "paper_id", "ref_id", "node_id", "work_id", "article_id", "pmid"):
        val = d.get(key)
        if val and not isinstance(val, (dict, list)):
            labels.append(str(val))
    if doi or title or labels:
        return {"doi": doi, "title": title, "labels": labels}
    return None


def _match_pid(ing: IngestResult, owner: dict) -> str:
    store = ing.store
    if owner.get("doi"):
        p = store.resolve_label(owner["doi"])
        if p:
            return p.pid
    for lab in owner.get("labels", []):
        p = store.resolve_label(lab)
        if p:
            return p.pid
    if owner.get("title"):
        p = store.resolve_label(owner["title"])
        if p:
            return p.pid
        for paper in store.papers.values():
            if paper.title and T.title_similarity(owner["title"], paper.title) >= 0.92:
                return paper.pid
    return ""


def build_coverage_audit(ing: IngestResult, ana, reader: MaterialReader) -> dict:
    store = ing.store
    edges = list(ing.edge_index().values())
    out_deg: dict[str, int] = {}
    in_deg: dict[str, int] = {}
    for e in edges:
        out_deg[e.src] = out_deg.get(e.src, 0) + 1
        in_deg[e.dst] = in_deg.get(e.dst, 0) + 1

    back_set = {k.replace("-", "_") for k in BACK_COUNT_KEYS}
    fwd_set = {k.replace("-", "_") for k in FWD_COUNT_KEYS}
    rows: list[dict] = []
    seen: set[str] = set()
    import_states: list[dict] = []
    sources = ["case.json"] + [m["source"] for m in ing.materials]
    for src in sources:
        data = reader.json_of(src)
        if data is None:
            continue
        for loc, node, owner in _walk_records(data, f"${src}"):
            for key, val in node.items():
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    continue
                low = key.lower().replace(" ", "_").replace("-", "_")
                kind = ("backward" if low in back_set
                        else "forward" if low in fwd_set else "")
                if not kind:
                    continue
                owner = owner or {}
                pid = _match_pid(ing, owner) if owner else (ing.seed.pid if ing.seed else "")
                if pid and pid in store.papers:
                    paper = store.papers[pid]
                    who, basis = paper.display, "identifiers"
                else:
                    paper = None
                    who = owner.get("title") or owner.get("doi") or (ing.seed.display
                                                                     if ing.seed else "未知主体")
                    basis = "unmatched"
                parsed = (out_deg.get(pid, 0) if kind == "backward"
                          else in_deg.get(pid, 0)) if pid else 0
                declared = int(val)
                key_id = f"{pid}|{kind}|{declared}|{loc}"
                if key_id in seen:
                    continue
                seen.add(key_id)
                missing = max(0, declared - parsed)
                status = ("covered" if missing == 0 else
                          "partial" if declared > 0 else "no_declared")
                if basis == "unmatched":
                    status = "owner_unmatched"
                reason = ""
                if status == "partial":
                    reason = (f"材料声明 {declared} 条{'参考文献' if kind == 'backward' else '施引记录'}，"
                              f"实际抽出 {parsed} 条边；缺 {missing} 条，未补造（见 material_gaps）")
                elif status == "owner_unmatched":
                    reason = "计数所属记录无法与已解析文献对齐（仅登记，不计入缺口）"
                elif parsed > declared and declared > 0:
                    reason = f"实际边数 {parsed} 多于声明计数 {declared}（材料可能是增量导入）"
                rows.append({
                    "owner_id": pid, "owner": T.truncate(who, 120),
                    "match_basis": basis, "kind": kind, "declared": declared,
                    "parsed_edges": parsed, "missing": missing,
                    "status": status, "declared_at": loc, "source": src,
                    "reason": reason,
                })
            for key, val in node.items():
                if key.lower() in IMPORT_STATE_KEYS and isinstance(val, (str, int, float, bool)):
                    import_states.append({"locator": f"{loc}", "key": key,
                                          "value": T.truncate(str(val), 160)})
    rows.sort(key=lambda r: (r["kind"], -r["missing"], r["owner_id"], r["declared_at"]))
    missing_total = sum(r["missing"] for r in rows if r["status"] == "partial")
    declared_total = sum(r["declared"] for r in rows)
    parsed_total = sum(r["parsed_edges"] for r in rows)
    return {
        "case_id": ing.case_id,
        "summary": {
            "count_claims": len(rows),
            "declared_total": declared_total,
            "parsed_total": parsed_total,
            "missing_total": missing_total,
            "covered_claims": sum(1 for r in rows if r["status"] == "covered"),
            "partial_claims": sum(1 for r in rows if r["status"] == "partial"),
            "declared_import_states": len(import_states),
        },
        "rows": rows,
        "import_states": import_states,
        "note": ("声明计数来自材料自带的 reference-count / is-referenced-by-count / hitCount 等字段；"
                 "只比较、不补齐：缺的条目写进 material_gaps 与 uncertainties，绝不编造。"),
    }


# ------------------------------------------------------------------ 召回探针

def build_recall_probe(ing: IngestResult, ana, reader: MaterialReader,
                       hops=(1, 2, 3), max_nodes: int = 150,
                       min_relevance: float = 0.05) -> dict:
    total_nodes = len(ing.store.papers)
    if total_nodes > 400:
        return {"available": False,
                "reason": f"材料 {total_nodes} 篇文献超过探针上限 400，为控制运行时间跳过"}
    base = {pid: len([1 for e in ing.edges if e.src == pid or e.dst == pid])
            for pid in ing.store.papers}
    out: list[dict] = []
    prev_nodes = prev_edges = 0
    for k in hops:
        t0 = time.time()
        clone = copy.deepcopy(ing)
        a = analyze(clone, max_hops=k, max_nodes=max_nodes, min_relevance=min_relevance)
        reached = set(a.reachable)
        edges_in = [e for e in clone.edge_index().values()
                    if e.src in reached and e.dst in reached]
        valid = sum(1 for e in edges_in
                    if not (clone.store.papers[e.dst].unresolved
                            and not clone.store.papers[e.dst].doi))
        row = {
            "max_hops": k,
            "nodes_reached": len(reached),
            "edges_covered": len(edges_in),
            "edges_outside_reach": len(clone.edge_index()) - len(edges_in),
            "paths": len(a.paths),
            "pruned": len(a.pruned),
            "edges_with_resolvable_target": valid,
            "marginal_nodes": len(reached) - prev_nodes,
            "marginal_edges": len(edges_in) - prev_edges,
            "elapsed_ms": int((time.time() - t0) * 1000),
        }
        out.append(row)
        prev_nodes, prev_edges = len(reached), len(edges_in)
    last = out[-1] if out else {}
    plateau = bool(out) and out[-1]["marginal_edges"] == 0
    reco = (f"第 {last.get('max_hops')} 层相对上一层新增 {last.get('marginal_edges')} 条边、"
            f"{last.get('marginal_nodes')} 个节点"
            + ("（已收敛，再多一层无收益）" if plateau else ""))
    return {
        "available": True,
        "baseline": {"max_hops": 2, "edges_total": len(ing.edge_index()),
                     "papers_total": total_nodes},
        "curve": out,
        "recommendation": reco,
        "note": ("探针在 deepcopy 上重跑 analyze，不改变正式结果；用于证明默认层数的取舍"
                 "（新增有效边 vs 运行成本），而不是靠文字声称。"),
    }


# ------------------------------------------------------------------ CSV 行增强

def enrich_rows(verification: dict) -> dict:
    """给 papers/edges CSV 行补可核验列（按 id 索引）。"""
    edge_map = {r["edge_id"]: r for r in verification.get("edges", [])}
    paper_map = {r["id"]: r for r in verification.get("papers", [])}
    return {"edges": edge_map, "papers": paper_map}


def edge_extra(row: dict, maps: dict) -> dict:
    rec = maps["edges"].get(f"E-{row.get('from_id')}-{row.get('to_id')}", {})
    return {
        "to_verifiable_id": rec.get("verifiable_id", ""),
        "evidence_quote": rec.get("quote", ""),
        "verifiable": int(bool(rec.get("verifiable"))),
    }


def paper_extra(row: dict, maps: dict) -> dict:
    rec = maps["papers"].get(row.get("id", ""), {})
    ids = rec.get("identifiers") or {}
    return {
        "doi_url": ids.get("doi_url", ""),
        "identifiers": "|".join(sorted(v for k, v in ids.items() if k.endswith("_url"))),
        "raw_reference": rec.get("raw_reference", ""),
        "parse_rule": rec.get("parse_rule", ""),
        "verifiable_id": rec.get("verifiable_id", ""),
    }
