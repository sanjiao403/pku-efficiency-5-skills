#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_report —— 结构化输出。

写出（/app/output 下）：
  result.json          主结果（含 case_id、status、summary、outputs、evidence、
                       sources、uncertainty、checks、metrics，以及 output_contract 要求的字段）
  screening.csv        逐条判定 + 理由 + 命中
  duplicates.csv       重复组（只标记）
  search_strategy.json 概念-同义词-布尔式 + 多轮计划
  search_report.md     人读检索报告
  sources.json         全部来源定位与 API 调用日志
  metrics.json         机器可读指标
  run.log              本次运行日志
"""

from __future__ import annotations

import os

import ls_compat
from ls_core import dump_json, now_iso, safe_write, write_csv

SCREENING_COLUMNS = [
    "rank", "id", "title", "authors", "year", "venue", "doi", "decision",
    "score", "matched_concepts", "hits", "reasons", "duplicate_of",
    "duplicate_kind", "metadata_flags", "source_type", "source_locator", "url",
    "citation_count",
]

DUPLICATE_COLUMNS = ["kept_id", "duplicate_id", "kind", "kept_title", "duplicate_title", "note"]


def _screening_rows(records):
    rows = []
    for r in records:
        rows.append(
            {
                "rank": r.get("rank"),
                "id": r.get("id"),
                "title": r.get("title"),
                "authors": "; ".join(r.get("authors") or [])[:300],
                "year": r.get("year") or "",
                "venue": r.get("venue") or "",
                "doi": r.get("doi") or "",
                "decision": r.get("decision"),
                "score": r.get("score"),
                "matched_concepts": "; ".join(r.get("matched_concepts") or []),
                "hits": "; ".join(r.get("hits") or []),
                "reasons": r.get("reasons_text") or "",
                "duplicate_of": r.get("duplicate_of") or "",
                "duplicate_kind": r.get("duplicate_kind") or "",
                "metadata_flags": "; ".join(r.get("metadata_flags") or []),
                "source_type": (r.get("source") or {}).get("source_type"),
                "source_locator": (r.get("source") or {}).get("locator"),
                "url": r.get("url") or "",
                "citation_count": r.get("citation_count") if r.get("citation_count") is not None else "",
            }
        )
    return rows


def _public_record(r):
    """给 result.json 用的记录视图（不塞进过大的原始内容）。"""
    return {
        "id": r.get("id"),
        "record_id": r.get("id"),
        "paper_id": r.get("id"),
        "rank": r.get("rank"),
        "title": r.get("title"),
        "authors": r.get("authors") or [],
        "year": r.get("year"),
        "venue": r.get("venue") or "",
        "doi": r.get("doi") or "",
        "abstract": (r.get("abstract") or "")[:4000],
        "url": r.get("url") or "",
        "citation_count": r.get("citation_count"),
        "type": r.get("type") or "",
        "keywords": r.get("keywords") or [],
        "language": r.get("language") or "",
        "decision": r.get("decision"),
        "score": r.get("score"),
        "relevance_score": r.get("score"),
        "score_breakdown": r.get("score_breakdown"),
        "matched_concepts": r.get("matched_concepts") or [],
        "matched_terms": r.get("matched_terms") or [],
        "hits": r.get("hits") or [],
        "reasons": r.get("reasons") or [],
        "rationale": r.get("reasons_text") or "",
        "metadata_flags": r.get("metadata_flags") or [],
        "metadata_missing": [f.replace("missing_", "") for f in (r.get("metadata_flags") or [])],
        "metadata_completeness": r.get("metadata_completeness"),
        "duplicate_of": r.get("duplicate_of") or "",
        "duplicate_kind": r.get("duplicate_kind") or "",
        "source": r.get("source") or {},
        "source_db": (r.get("source") or {}).get("source_db") or "",
        "source_locator": (r.get("source") or {}).get("locator") or "",
        "abstract_snippet": ls_compat._quote_of(r),
        "quote": r.get("quote") or ls_compat._quote_of(r),
    }


def _evidence(records):
    out = []
    for r in records:
        out.append(
            {
                "id": r.get("id"),
                "decision": r.get("decision"),
                "score": r.get("score"),
                "matched_terms": r.get("matched_terms") or [],
                "hits": r.get("hits") or [],
                "reasons": r.get("reasons") or [],
                "source": r.get("source") or {},
                "metadata_flags": r.get("metadata_flags") or [],
            }
        )
    return out


def _sources(retrieval_report, records):
    src = []
    off = retrieval_report.get("offline", {})
    if off.get("case_candidates"):
        src.append(
            {
                "kind": "case_candidates",
                "provider": "case.json",
                "locator": "case.json (records/candidates)",
                "n_records": off.get("case_candidates"),
                "ok": True,
            }
        )
    for f in off.get("material_files", []):
        src.append(
            {
                "kind": "material_file",
                "provider": "input-dir",
                "locator": f.get("file"),
                "file_kind": f.get("kind"),
                "method": f.get("method"),
                "chars": f.get("chars"),
                "ok": f.get("kind") != "error",
                "error": f.get("error"),
            }
        )
    on = retrieval_report.get("online", {})
    if on.get("attempted"):
        for e in on.get("log", []):
            src.append(
                {
                    "kind": "api",
                    "provider": e.get("provider"),
                    "api": e.get("api"),
                    "locator": e.get("url"),
                    "retrieved_at": e.get("retrieved_at"),
                    "cached": e.get("cached"),
                    "http_status": e.get("http_status"),
                    "elapsed_s": e.get("elapsed_s"),
                    "n_records": e.get("n_results"),
                    "ok": e.get("ok"),
                    "error": e.get("error"),
                }
            )
    elif on.get("reason"):
        src.append({"kind": "api", "provider": "none", "ok": None, "note": on.get("reason")})
    # 按来源类型统计
    counts = {}
    for r in records:
        k = (r.get("source") or {}).get("source_type", "unknown")
        counts[k] = counts.get(k, 0) + 1
    return src, counts


def build_result(case, plan, records, dup_report, retrieval_report, checks, metrics, contract_binding, run_info, status, summary, uncertainty, notes):
    sources, source_counts = _sources(retrieval_report, records)
    included = [_public_record(r) for r in records if r.get("decision") == "include"]
    excluded = [_public_record(r) for r in records if r.get("decision") == "exclude"]
    uncertain = [_public_record(r) for r in records if r.get("decision") == "uncertain"]
    report_text = render_search_report(
        case, plan, records, dup_report, metrics, status, uncertainty, retrieval_report
    )
    result = {
        "case_id": case.get("case_id") or "",
        "kind": "literature_search",
        "status": status,
        "summary": summary,
        "query": {
            "text": case.get("query", ""),
            "declared_queries": case.get("queries", []),
            "concepts": plan.get("concepts", []),
            "expression": plan.get("expression", ""),
        },
        "outputs": {
            "result": "result.json",
            "screening": "screening.csv",
            "duplicates": "duplicates.csv",
            "strategy": "search_strategy.json",
            "report": "search_report.md",
            "sources": "sources.json",
            "metrics": "metrics.json",
        },
        "search_strategy": plan,
        "candidates": [_public_record(r) for r in records],
        "screening": [_public_record(r) for r in records],
        "included": included,
        "excluded": excluded,
        "uncertain": uncertain,
        "duplicates": dup_report,
        "evidence": _evidence(records),
        "sources": sources,
        "source_counts": source_counts,
        "uncertainty": uncertainty,
        "checks": {"passed": sum(1 for c in checks if c["ok"]), "total": len(checks), "items": checks},
        "metrics": metrics,
        "contract": contract_binding,
        "retrieval": {
            "offline": retrieval_report.get("offline", {}),
            "online": {k: v for k, v in retrieval_report.get("online", {}).items() if k != "log"},
            "totals": retrieval_report.get("totals", {}),
        },
        "notes": notes,
        "run": run_info,
    }
    # 契约兼容层：补齐 question/queries/papers/ranked_results/coverage/claims/
    # uncertainties/changelog/result/verdict/... 等常见 output_contract 键
    result.update(
        ls_compat.build_compat(
            result, case, plan, records, dup_report, metrics, retrieval_report, status,
            uncertainty, contract_binding, run_info, report_text,
        )
    )
    return result


def render_search_report(case, plan, records, dup_report, metrics, status, uncertainty, retrieval_report):
    L = []
    L.append("# 学术文献检索报告（search_report.md）")
    L.append("")
    L.append(f"- case_id：`{case.get('case_id') or '(未提供)'}`")
    L.append(f"- 状态：**{status}**")
    L.append(f"- 研究问题：{case.get('query') or '(case.json 未给出，按候选记录本身工作)'}")
    L.append(f"- 布尔检索式：`{plan.get('expression') or '(无)'}`")
    if plan.get("concepts"):
        L.append(f"- 概念（{len(plan['concepts'])}）：" + " / ".join(plan["concepts"]))
    L.append("")
    L.append("## 1. 多轮查询规划")
    for rd in plan.get("rounds", []):
        L.append(f"- **Round {rd.get('round')} · {rd.get('strategy')}**：{rd.get('purpose')}")
        L.append(f"  - 表达式：`{rd.get('expression')}`")
        if rd.get("field"):
            L.append(f"  - 字段限定：{rd['field']}")
    L.append("")
    L.append("## 2. 概念-同义词组")
    for g in plan.get("groups", []):
        L.append(f"- **{g.get('concept')}**：{', '.join(g.get('terms', []))}")
    if plan.get("uncovered"):
        L.append("")
        L.append("未覆盖/待补充：" + str(plan["uncovered"]))
    L.append("")
    L.append("## 3. 结果统计")
    L.append(f"- 候选 {metrics['records']}：纳入 {metrics['included']} / 排除 {metrics['excluded']} / 待定 {metrics['uncertain']}")
    L.append(f"- 重复组 {metrics['duplicate_groups']}（仅标记，未删除）；元数据冲突 {metrics['metadata_conflicts']}")
    L.append(f"- 有 DOI {metrics['with_doi']}，有摘要 {metrics['with_abstract']}，平均元数据完整度 {metrics['mean_metadata_completeness']}")
    L.append("")
    L.append("## 4. 排序结果（Top 20）")
    for r in records[:20]:
        flag = {"include": "✅纳入", "exclude": "❌排除", "uncertain": "❔待定"}.get(r.get("decision"), "?")
        L.append(
            f"{r.get('rank')}. [{flag}] {r.get('title')}（{(r.get('authors') or [''])[0] if r.get('authors') else '作者未知'}，{r.get('year') or '年份未知'}，{r.get('venue') or '期刊未知'}，DOI: {r.get('doi') or '无'}）"
        )
        L.append(f"   - 得分 {r.get('score')}；命中概念：{', '.join(r.get('matched_concepts') or []) or '无'}")
        L.append(f"   - 理由：{r.get('reasons_text') or ''}")
        L.append(f"   - 来源：{(r.get('source') or {}).get('source_type')} @ {(r.get('source') or {}).get('locator')}")
    L.append("")
    L.append("## 5. 重复与冲突")
    if dup_report.get("rows"):
        for d in dup_report["rows"]:
            L.append(f"- `{d['duplicate_id']}` 与 `{d['kept_id']}` 重复（{d['kind']}）：仅标记，未删除")
    else:
        L.append("- 未发现重复。")
    for c in dup_report.get("conflicts", []):
        L.append(f"- ⚠ 冲突（{c['kind']}）：{c['titles']} —— {c['note']}")
    L.append("")
    L.append("## 6. 来源与可复核性")
    L.append("- 每条候选的 `source_type` 与 `source_locator` 见 `sources.json` / `screening.csv`。")
    on = retrieval_report.get("online", {})
    if on.get("attempted"):
        for e in on.get("log", []):
            st = "OK" if e.get("ok") else "FAIL"
            L.append(f"  - [{st}] {e.get('provider')} {e.get('http_status')} n={e.get('n_results')} {('err=' + str(e.get('error'))) if e.get('error') else ''}")
            L.append(f"    - URL：{e.get('url')}")
    else:
        L.append(f"- 未执行联网检索：{on.get('reason')}")
    L.append("")
    L.append("## 7. 不确定性与限制")
    for u in uncertainty:
        L.append(f"- {u}")
    L.append("")
    L.append("## 8. 复核方法")
    L.append("- 复核检索式：`search_strategy.json` 的 `expression` 与 `rounds`。")
    L.append("- 复核判定：`screening.csv` 每行的 `decision` / `reasons` / `hits` / `score`。")
    L.append("- 复核来源：`sources.json`（含 API URL、HTTP 状态、抓取时间、缓存标记）。")
    L.append("- 复核数字：`metrics.json` 与 result.json 的 `coverage` 计数一致。")
    L.append("")
    L.append("> 本报告由 `scripts/litsearch.py` 依据实际读到的输入与真实 API 响应生成；")
    L.append("> 未提供证据的文献一律未纳入，空结果与失败均如实记录，不编造路径或科学数据。")
    return "\n".join(L) + "\n"


def write_search_report(path, case, plan, records, dup_report, metrics, status, uncertainty, retrieval_report):
    safe_write(path, render_search_report(case, plan, records, dup_report, metrics, status, uncertainty, retrieval_report))


def write_all(out_dir, case, plan, records, dup_report, retrieval_report, checks, metrics, contract_binding, run_info, status, summary, uncertainty, notes, logger=print):
    os.makedirs(out_dir, exist_ok=True)
    result = build_result(
        case, plan, records, dup_report, retrieval_report, checks, metrics,
        contract_binding, run_info, status, summary, uncertainty, notes,
    )
    dump_json(result, os.path.join(out_dir, "result.json"))
    logger("  写出 result.json")
    write_csv(os.path.join(out_dir, "screening.csv"), _screening_rows(records), SCREENING_COLUMNS)
    logger("  写出 screening.csv")
    write_csv(os.path.join(out_dir, "duplicates.csv"), dup_report.get("rows", []), DUPLICATE_COLUMNS)
    logger("  写出 duplicates.csv")
    dump_json(plan, os.path.join(out_dir, "search_strategy.json"))
    logger("  写出 search_strategy.json")
    dump_json(
        {"sources": result["sources"], "source_counts": result["source_counts"], "retrieval": result["retrieval"]},
        os.path.join(out_dir, "sources.json"),
    )
    logger("  写出 sources.json")
    dump_json(metrics, os.path.join(out_dir, "metrics.json"))
    logger("  写出 metrics.json")
    write_search_report(
        os.path.join(out_dir, "search_report.md"), case, plan, records, dup_report, metrics, status, uncertainty, retrieval_report
    )
    logger("  写出 search_report.md")
    return result
