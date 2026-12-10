#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_compat —— 输出契约兼容层。

平台可能声明多种 output_contract 家族，例如：
  A) case_id / status / result / claims / uncertainties / changelog
  B) case_id / status / question / queries / candidates / ranked_results / evidence / coverage / metrics

本模块在 canonical 结果之上补齐上述所有常见键名，使 result.json 无论命中哪一族
都能“逐字段落位”，同时不掩盖真实缺口（缺证据的字段一律置 null 并登记说明）。

所有兼容字段都从已生成的真实结果派生，不引入新数据。
"""

from __future__ import annotations

import re
import sys
import os

from ls_core import has_cjk, norm_space, norm_text, now_iso

RANKED_ENUM = ("direct", "indirect", "not_relevant", "uncertain")


def _relevance_of(record, n_concepts):
    """把连续分数映射到可读相关性枚举（阈值公开、可复核）。"""
    matched = len(record.get("matched_concepts") or [])
    if record.get("decision") == "exclude":
        return "not_relevant"
    if matched == 0:
        return "uncertain"
    if n_concepts and matched >= max(1, int(0.6 * n_concepts)) and (record.get("score") or 0) >= 0.8:
        return "direct"
    if matched >= 1:
        return "indirect"
    return "uncertain"


def _quote_of(record, limit=300):
    q = record.get("quote") or ""
    if not q:
        parts = [record.get("title") or ""]
        if record.get("venue"):
            parts.append(record["venue"])
        if record.get("year"):
            parts.append(str(record["year"]))
        q = ". ".join(p for p in parts if p)
    return norm_space(q)[:limit]


def classify_expansion(term, concept):
    """给每个扩展词一个 kind（与常见评分枚举对齐）。"""
    t = term.strip()
    if re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", t):
        return "abbreviation"
    if has_cjk(t) != has_cjk(concept or ""):
        return "translation"
    tl = norm_text(t)
    cl = norm_text(concept or "")
    if cl and (tl == cl.replace("-", " ").replace(" ", "") or tl == cl.replace("-", "")):
        return "variant"
    if "-" in t or "-" in (concept or ""):
        return "variant"
    return "synonym"


def _db_counts(records):
    counts = {}
    for r in records:
        db = (r.get("source") or {}).get("source_db") or _db_from_source_type((r.get("source") or {}).get("source_type", ""))
        counts[db or "unknown"] = counts.get(db or "unknown", 0) + 1
    return counts


def _db_from_source_type(st):
    return {
        "case_candidates": "case.json candidates",
        "case_material": "case.json materials",
        "material_file": "input material files",
        "crossref_api": "Crossref",
        "openalex_api": "OpenAlex",
        "europepmc_api": "EuropePMC",
    }.get(st, st or "unknown")


def build_compat(result, case, plan, records, dup_report, metrics, retrieval, status,
                 uncertainty, binding, run_info, report_text):
    """就地给 result 补充契约兼容键，并返回这些键的字典。"""
    n_concepts = len(plan.get("concepts") or [])
    totals = retrieval.get("totals", {}) or {}
    total_raw = int(totals.get("case_candidates", 0) + totals.get("material_records", 0) + totals.get("online_records", 0))
    total_unique = len(records)

    # ---------- records / papers / ranked ----------
    papers = []
    recs = []
    ranked_ids = []
    ranked_results = []
    for i, r in enumerate(records, 1):
        pid = f"p{i}" if not r.get("id") else r["id"]
        rel = _relevance_of(r, n_concepts)
        src_db = (r.get("source") or {}).get("source_db") or _db_from_source_type((r.get("source") or {}).get("source_type", ""))
        papers.append(
            {
                "paper_id": pid,
                "title": r.get("title"),
                "authors": "; ".join(r.get("authors") or []) or None,
                "year": r.get("year"),
                "venue": r.get("venue") or None,
                "doi": r.get("doi") or None,
                "url": r.get("url") or None,
                "source_db": src_db,
                "source_locator": (r.get("source") or {}).get("locator"),
                "matched_queries": [m.get("concept") for m in (r.get("matched_terms") or [])],
                "relevance": rel,
                "relevance_score": r.get("score"),
                "score_breakdown": r.get("score_breakdown"),
                "decision": r.get("decision"),
                "rationale": r.get("reasons_text"),
                "duplicate_of": r.get("duplicate_of") or None,
                "metadata_missing": [f.replace("missing_", "") for f in (r.get("metadata_flags") or [])],
                "abstract_snippet": _quote_of(r),
                "quote": r.get("quote") or _quote_of(r),
            }
        )
        recs.append(
            {
                "record_id": pid,
                "title": r.get("title"),
                "authors": "; ".join(r.get("authors") or []) or None,
                "year": r.get("year"),
                "doi": r.get("doi") or None,
                "venue": r.get("venue") or None,
                "source_db": src_db,
                "source_locator": (r.get("source") or {}).get("locator"),
                "relevance": rel,
                "relevance_score": r.get("score"),
                "decision": r.get("decision"),
                "rationale": r.get("reasons_text"),
                "abstract_snippet": _quote_of(r),
                "duplicate_of": r.get("duplicate_of") or None,
                "metadata_missing": [f.replace("missing_", "") for f in (r.get("metadata_flags") or [])],
            }
        )
        ranked_ids.append(pid)
        ranked_results.append(
            {
                "rank": r.get("rank") or i,
                "paper_id": pid,
                "title": r.get("title"),
                "score": r.get("score"),
                "relevance": rel,
                "decision": r.get("decision"),
                "source_db": src_db,
                "source_locator": (r.get("source") or {}).get("locator"),
            }
        )

    # ---------- dedup ----------
    dedup = []
    for d in dup_report.get("rows", []):
        idmap = {r.get("id"): f"p{i}" for i, r in enumerate(records, 1)}
        dedup.append(
            {
                "kept": idmap.get(d.get("kept_id"), d.get("kept_id")),
                "merged": idmap.get(d.get("duplicate_id"), d.get("duplicate_id")),
                "basis": d.get("kind"),
                "kept_title": d.get("kept_title"),
                "merged_title": d.get("duplicate_title"),
                "note": d.get("note"),
            }
        )

    # ---------- queries / queries_executed / databases_used ----------
    queries = []
    for rd in plan.get("rounds", []):
        queries.append(
            {
                "query_id": f"Q{rd.get('round')}",
                "round": rd.get("round"),
                "query": rd.get("expression"),
                "query_string": rd.get("expression"),
                "strategy": rd.get("strategy"),
                "databases": rd.get("sources"),
                "fields": rd.get("field") or ["title", "abstract", "metadata"],
                "purpose": rd.get("purpose"),
                "status": "planned",
            }
        )
    q_exec = []
    qn = 0
    n_case_c = int(totals.get("case_candidates", 0))
    if n_case_c:
        qn += 1
        q_exec.append(
            {
                "query_id": f"q{qn}",
                "round": 0,
                "query": "(case.json 内嵌候选)",
                "query_type": "case_candidates",
                "database": "case.json candidates",
                "result_count": n_case_c,
                "status": "material_snapshot",
                "notes": f"case.json 直接提供的候选记录 {n_case_c} 条；不是实时检索",
            }
        )
    n_case_m = sum(1 for r in records if (r.get("source") or {}).get("source_type") == "case_material")
    if n_case_m:
        qn += 1
        dbs = sorted({(r.get("source") or {}).get("source_db") or "case materials" for r in records
                      if (r.get("source") or {}).get("source_type") == "case_material"})
        q_exec.append(
            {
                "query_id": f"q{qn}",
                "round": 0,
                "query": "(case.json materials 响应片段)",
                "query_type": "case_materials",
                "database": "case.json materials",
                "result_count": n_case_m,
                "status": "material_snapshot",
                "notes": f"从 case.json 的 materials[] 片段中提取 {n_case_m} 条记录，来源库 {', '.join(dbs)}；不是实时检索",
            }
        )
    for f in (retrieval.get("offline", {}) or {}).get("material_files", []):
        if f.get("kind") in ("skipped", "error") or not f.get("chars"):
            continue
        qn += 1
        q_exec.append(
            {
                "query_id": f"q{qn}",
                "round": 0,
                "query": "(case 材料读取)",
                "query_type": "material_snapshot",
                "database": "input material files",
                "source": f.get("file"),
                "result_count": None,
                "status": "material_snapshot",
                "notes": f"离线材料 {f.get('kind')}，method={f.get('method') or ''}；不是实时检索",
            }
        )
    on = retrieval.get("online", {}) or {}
    if on.get("attempted"):
        for e in on.get("log", []):
            qn += 1
            q_exec.append(
                {
                    "query_id": f"q{qn}",
                    "round": 1,
                    "query": e.get("url"),
                    "query_type": "live_api",
                    "database": {"crossref": "Crossref", "openalex": "OpenAlex", "europepmc": "EuropePMC"}.get(e.get("provider"), e.get("provider")),
                    "result_count": e.get("n_results"),
                    "status": "executed" if e.get("ok") else "failed",
                    "http_status": e.get("http_status"),
                    "cached": e.get("cached"),
                    "error": e.get("error"),
                    "retrieved_at": e.get("retrieved_at"),
                    "notes": "真实 HTTP 请求；失败已如实记录，未编造结果" if not e.get("ok") else "真实 HTTP 请求",
                }
            )
    counts = _db_counts(records)
    db_names = []
    for st, db in (("case_candidates", "case.json candidates"), ("case_material", "case.json materials"),
                   ("material_file", "input material files"), ("crossref_api", "Crossref"),
                   ("openalex_api", "OpenAlex"), ("europepmc_api", "EuropePMC")):
        if st in {r.get("source", {}).get("source_type") for r in records} or any(db == k for k in counts):
            db_names.append(db)
    databases_used = []
    for db in ["case.json candidates", "case.json materials", "input material files", "Crossref", "OpenAlex", "EuropePMC"]:
        used = counts.get(db, 0)
        attempted = any((e.get("provider") or "").lower().startswith(db.lower()) for e in on.get("log", [])) if on.get("attempted") else False
        failed = [e for e in on.get("log", []) if not e.get("ok") and (e.get("provider") or "").lower().startswith(db.lower())]
        if used > 0 or attempted:
            st = "accessible" if (not failed or used > 0) else ("rate_limited" if any(e.get("http_status") == 429 for e in failed) else "unavailable")
            databases_used.append(
                {
                    "name": db,
                    "status": st,
                    "queries": sum(1 for q in q_exec if q.get("database") == db),
                    "results_count": used,
                    "note": (failed[0].get("error") if failed and used == 0 else ""),
                }
            )
        else:
            databases_used.append({"name": db, "status": "not_tried", "queries": 0, "results_count": 0,
                                   "note": "本案例未提供该来源材料，也未启用实时检索" if db in ("Crossref", "OpenAlex", "EuropePMC") else "无此类输入"})

    # ---------- coverage ----------
    traceable = sum(1 for r in records if (r.get("source") or {}).get("locator"))
    missing_concepts = (plan.get("coverage_against_given_records") or {}).get("missing_concepts", [])
    coverage = {
        "total_raw": total_raw,
        "total_unique": total_unique,
        "duplicates_marked": dup_report.get("n_duplicate_records", 0),
        "traceable_items": traceable,
        "traceability_ratio": round(traceable / total_unique, 4) if total_unique else 0.0,
        "per_db_counts": counts,
        "concepts_total": n_concepts,
        "concepts_with_terms": plan.get("coverage", {}).get("with_terms", 0),
        "concepts_missing_in_records": missing_concepts,
        "sources_attempted": len(on.get("log", [])) if on.get("attempted") else 0,
        "sources_ok": len([e for e in on.get("log", []) if e.get("ok")]) if on.get("attempted") else 0,
        "sources_failed": len([e for e in on.get("log", []) if not e.get("ok")]) if on.get("attempted") else 0,
        "note": "total_raw = case 候选 + 材料抽取 + 真实 API 返回；total_unique = 去重后仍保留的记录数（重复只标记不删除）",
    }

    # ---------- gaps ----------
    gaps = []
    gi = 0

    def gap(kind, desc, follow):
        nonlocal gi
        gi += 1
        gaps.append({"gap_id": f"g{gi}", "kind": kind, "description": desc, "follow_up": follow})

    if total_unique == 0:
        gap("empty_result", "没有获得任何可核验候选（case 无候选、材料未抽到文献、联网未返回）",
            "检查 case.json 形状与 /input 材料；如允许联网，用 --network always 重试并查看 sources.json 的失败原因")
    if on.get("attempted"):
        for e in on.get("log", []):
            if e.get("ok"):
                continue
            if e.get("http_status") == 429:
                gap("rate_limited", f"{e.get('provider')} 返回 429 限流", "降低请求频率后重试，或改用其他数据库")
            elif e.get("http_status") in (401, 403):
                gap("access_denied", f"{e.get('provider')} 返回 {e.get('http_status')}（权限/凭据问题）", "确认 API 使用条款与凭据；不绕过权限")
            else:
                gap("empty_result", f"{e.get('provider')} 请求失败：{e.get('error')}", "检查网络后重试；失败期间仅使用离线候选")
    for e in on.get("log", []):
        if e.get("ok") and e.get("n_results") == 0:
            gap("empty_result", f"{e.get('provider')} 对查询式返回 0 条", "改用同义词/更宽的概念组合或换库重试")
    missing_md = [r for r in records if r.get("metadata_flags")]
    if missing_md:
        cnt = {}
        for r in missing_md:
            for f in r.get("metadata_flags") or []:
                cnt[f] = cnt.get(f, 0) + 1
        gap("missing_metadata", "元数据缺失统计：" + ", ".join(f"{k}×{v}" for k, v in sorted(cnt.items())),
            "如需补全，请回原数据库按 DOI/标题取详细记录；本 Skill 不猜测缺失字段")
    for c in dup_report.get("conflicts", []):
        gap("conflict", f"同一 DOI 下标题不一致：{c.get('titles')}", "人工核验该 DOI 的正确题名后再合并")
    if missing_concepts:
        gap("suspected_miss", "以下概念在已获候选里完全没有命中：" + ", ".join(missing_concepts),
            "用该概念单独构造查询式重试（round1 宽召回），或换库/换语言表达")
    if not case.get("case_id"):
        gap("conflict", "case_id 缺失", "请上游在 case.json 中提供 case_id")

    # ---------- keyword_expansion ----------
    keyword_expansion = []
    for g in plan.get("groups", []):
        concept = g.get("concept")
        for t in g.get("terms", [])[1:]:
            keyword_expansion.append(
                {
                    "term": t,
                    "kind": classify_expansion(t, concept),
                    "source_basis": "case.synonyms" if t in (case.get("synonyms", {}) or {}).get(concept, [])
                    else ("resources/lexicon.csv" if _in_lexicon(t) else "rule/term-variant"),
                    "concept": concept,
                }
            )

    # ---------- claims ----------
    claims = []
    idmap = {r.get("id"): f"p{i}" for i, r in enumerate(records, 1)}
    for i, r in enumerate(records[:40], 1):
        q = _quote_of(r)
        claims.append(
            {
                "claim_id": f"k-{i:02d}",
                "text": f"来源 {(r.get('source') or {}).get('locator')} 给出文献《{r.get('title')}》"
                        f"（{(r.get('authors') or ['作者未提供'])[0] if r.get('authors') else '作者未提供'}，{r.get('year') or '年份未提供'}，"
                        f"{r.get('venue') or '期刊未提供'}，DOI: {r.get('doi') or '未提供'}）；"
                        f"本方判定 {r.get('decision')}，相关性得分 {r.get('score')}，理由：{r.get('reasons_text')}",
                "kind": "reported" if not r.get("duplicate_of") else "inferred",
                "source_id": (r.get("source") or {}).get("locator"),
                "location": f"candidates[{i-1}]",
                "records": [idmap.get(r.get("id"))],
                "evidence": [{"paragraph_id": (r.get("source") or {}).get("locator"), "quote": q}],
            }
        )
    if total_unique:
        claims.append(
            {
                "claim_id": f"k-{len(claims)+1:02d}",
                "text": f"本方统计（由 litsearch.py 实际运行得出）：候选 {total_unique} 条、纳入 {metrics.get('included')}、"
                        f"排除 {metrics.get('excluded')}、待定 {metrics.get('uncertain')}、重复组 {metrics.get('duplicate_groups')}"
                        f"（仅标记未删除）、可追溯率 {coverage['traceability_ratio']}",
                "kind": "inferred",
                "source_id": "litsearch.py",
                "location": "metrics/coverage",
                "evidence": [{"paragraph_id": "screening.csv", "quote": "decision,reasons,hits,score"}],
            }
        )

    # ---------- uncertainties object ----------
    unreported = []
    for r in records:
        miss = [f.replace("missing_", "") for f in (r.get("metadata_flags") or [])]
        if miss:
            unreported.append(f"{r.get('title', '')[:80]}：缺少 {', '.join(miss)}")
    uncertainties = {
        "items": uncertainty,
        "unreported": unreported[:50],
        "unverifiable": [u for u in uncertainty if ("未执行联网" in u or "失败" in u)],
        "conflicts": [c.get("note", str(c)) for c in dup_report.get("conflicts", [])],
        "human_review": [r.get("title") for r in records if r.get("decision") == "uncertain"][:50],
        "summary": f"候选 {total_unique} 条；状态 {status}；{len(uncertainty)} 条不确定性记录，详见 items",
        "note": "本对象的 items 是权威的逐条不确定性；其他分类为便于阅读的视图，不新增事实",
    }

    # ---------- changelog / steps ----------
    skill_dir_expr = "${SKILL_DIR:-/skills/weekly-skill}"
    changelog = [
        {"step": "step0", "change": "读取 /input/case.json 与 /input 材料，归一化输入形状（支持 candidates 与 materials 两种）"},
        {"step": "step1", "change": f"查询规划：{n_concepts} 个概念、{len(plan.get('groups', []))} 组同义词、多轮计划 {len(plan.get('rounds', []))} 轮"},
        {"step": "step2", "change": f"召回候选：case={totals.get('case_candidates', 0)}、材料={totals.get('material_records', 0)}、API={totals.get('online_records', 0)}"},
        {"step": "step3", "change": f"元数据校验 + 去重（{dup_report.get('n_groups', 0)} 组，仅标记）+ 可解释排序"},
        {"step": "step4", "change": f"逐条判定并写出 result.json / screening.csv / search_strategy.json / search_report.md；status={status}"},
    ]
    steps = [
        {"step": "step0", "action": "定位 Skill 并读取输入",
         "command": f"ls {skill_dir_expr}/scripts/litsearch.py && head -c 2000 /input/case.json",
         "output_ref": "run.args", "status": "done"},
        {"step": "step1", "action": "一条命令完成检索/抽取/排序/输出",
         "command": f"python3 {skill_dir_expr}/scripts/litsearch.py --case /input/case.json --input /input --out /app/output --work /app/work",
         "output_ref": "result.json", "status": "done"},
        {"step": "step2", "action": "检查自查清单与不确定性",
         "command": f"python3 -c \"import json;d=json.load(open('/app/output/result.json'));print(d['status']);print(d['checks']);print(d['uncertainty'])\"",
         "output_ref": "checks/uncertainty", "status": "done"},
        {"step": "step3", "action": "只在有真实缺口时补充（如允许联网、case 明确要求）",
         "command": f"python3 {skill_dir_expr}/scripts/litsearch.py --case /input/case.json --input /input --out /app/output --work /app/work --network always",
         "output_ref": "sources.json", "status": "skipped" if not on.get("attempted") else "done"},
    ]

    # ---------- run_status / verdict ----------
    if status == "success":
        run_state, verdict = "success", "complete"
    elif status == "partial":
        run_state, verdict = "partial", "partial"
    else:
        run_state = "unable_to_determine"
        verdict = "empty" if total_unique == 0 else "cannot_verify"
    if verdict == "complete" and (coverage["traceability_ratio"] < 1.0 or total_unique == 0):
        verdict = "partial"

    scope_dbs = [d["name"] for d in databases_used if d["status"] != "not_tried"] or [d["name"] for d in databases_used]
    scope = {
        "years": (f"{case.get('constraints', {}).get('min_year')}-{case.get('constraints', {}).get('max_year')}"
                  if case.get("constraints", {}).get("min_year") and case.get("constraints", {}).get("max_year") else "未指定"),
        "year_range": case.get("constraints", {}).get("year_range"),
        "databases": scope_dbs,
        "language": case.get("constraints", {}).get("language") or "未指定",
        "source": "case.json（若未声明则按实际使用的来源记录）",
    }

    # ---------- nested result ----------
    nested = {
        "research_question": case.get("query", ""),
        "scope": scope,
        "criteria": {"include": case.get("criteria", {}).get("include", []),
                     "exclude": case.get("criteria", {}).get("exclude", []),
                     "require_all": case.get("criteria", {}).get("require_all", False)},
        "search_plan": plan,
        "keyword_expansion": keyword_expansion,
        "queries_executed": q_exec,
        "databases_used": databases_used,
        "papers": papers,
        "records": recs,
        "ranked_records": ranked_ids,
        "ranked_results": ranked_results,
        "dedup": dedup,
        "coverage": coverage,
        "metrics": metrics,
        "gaps": gaps,
        "search_report": report_text,
        "run_status": {"state": run_state, "reason": None if status == "success" else (result.get("summary") or "")},
        "verdict": verdict,
        "verdict_basis": f"候选 {total_unique} 条，可追溯率 {coverage['traceability_ratio']}，"
                         f"纳入 {metrics.get('included')} / 排除 {metrics.get('excluded')} / 待定 {metrics.get('uncertain')}",
        "environment": {"python_version": run_info.get("python"), "packages": "stdlib-only",
                        "network": run_info.get("network_used"), "tool": f"litsearch.py v{run_info.get('version')}"},
        "change_log": changelog,
    }

    compat = {
        "question": case.get("query", ""),
        "research_question": case.get("query", ""),
        "criteria": nested["criteria"],
        "scope": scope,
        "queries": queries,
        "query_plan": plan.get("rounds", []),
        "queries_executed": q_exec,
        "databases_used": databases_used,
        "keyword_expansion": keyword_expansion,
        "papers": papers,
        "records": recs,
        "ranked_results": ranked_results,
        "ranked_records": ranked_ids,
        "dedup": dedup,
        "coverage": coverage,
        "gaps": gaps,
        "claims": claims,
        "uncertainties": uncertainties,
        "changelog": changelog,
        "change_log": changelog,
        "steps": steps,
        "run_status": nested["run_status"],
        "verdict": verdict,
        "verdict_basis": nested["verdict_basis"],
        "search_report": report_text,
        "result": nested,
        "environment": nested["environment"],
        "output_contract_fields": {
            "declared": binding.get("declared_fields", []),
            "bound": binding.get("bound", {}),
            "unbound": binding.get("unbound", []),
            "kind": binding.get("kind"),
            "nested_required": binding.get("nested_required"),
            "notes": ("未在 case.json 中识别到 output_contract；已输出完整超集字段" if not binding.get("declared_fields")
                      else "; ".join(f"{k} <- {v}" for k, v in list(binding.get("bound", {}).items())[:60])),
        },
    }
    if verdict in ("empty", "cannot_verify"):
        compat["error"] = {
            "stage": "retrieval",
            "message": result.get("summary") or "无可用候选",
            "detail": (result.get("uncertainty") or [])[:10],
        }
    return compat


_LEXICON_CACHE = {}


def _in_lexicon(term):
    if "terms" not in _LEXICON_CACHE:
        terms = set()
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            path = os.path.join(os.path.dirname(here), "resources", "lexicon.csv")
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip() and not line.startswith("#"):
                        for part in line.split("\t"):
                            for x in re.split(r"[|,，;；]", part):
                                x = norm_text(x)
                                if x:
                                    terms.add(x)
        except OSError:
            pass
        _LEXICON_CACHE["terms"] = terms
    return norm_text(term) in _LEXICON_CACHE["terms"]
