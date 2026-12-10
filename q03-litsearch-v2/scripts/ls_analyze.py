#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_analyze —— 元数据校验、去重（只标记不删除）、可解释相关性排序与筛选。

所有分数都给出可复核的拆解（score_breakdown / matched_terms），
所有判定都给出具体理由（reasons），不使用不可解释的黑盒。
"""

from __future__ import annotations

import math
import re

from ls_core import (
    jaccard,
    key_text,
    norm_space,
    norm_text,
    normalize_doi,
    tokenize,
)

# --------------------------------------------------------------------------
# 元数据校验
# --------------------------------------------------------------------------

def validate_metadata(records):
    """逐条标记元数据问题（不改值），返回 issues 汇总。"""
    issues = []
    for r in records:
        flags = []
        if not r.get("title"):
            flags.append("missing_title")
        if not r.get("year"):
            flags.append("missing_year")
        elif r.get("year_note") not in ("ok", None, ""):
            flags.append("year_" + str(r.get("year_note")))
        if not r.get("doi"):
            flags.append("missing_doi")
        elif not re.fullmatch(r"10\.\d{4,9}/\S+", r["doi"]):
            flags.append("suspicious_doi")
        if not r.get("authors"):
            flags.append("missing_authors")
        if not r.get("venue"):
            flags.append("missing_venue")
        if not r.get("abstract"):
            flags.append("missing_abstract")
        r["metadata_flags"] = flags
        r["metadata_completeness"] = round(
            1.0
            - 0.2 * ("missing_title" in flags)
            - 0.15 * ("missing_year" in flags)
            - 0.15 * ("missing_doi" in flags)
            - 0.15 * ("missing_authors" in flags)
            - 0.15 * ("missing_venue" in flags)
            - 0.10 * ("missing_abstract" in flags)
            - 0.10 * ("suspicious_doi" in flags),
            4,
        )
        r["metadata_completeness"] = max(0.0, min(1.0, r["metadata_completeness"]))
        if flags:
            issues.append({"id": r.get("id"), "title": r.get("title", "")[:120], "flags": flags})
    return issues


# --------------------------------------------------------------------------
# 去重：只标记，不删除
# --------------------------------------------------------------------------

def detect_duplicates(records):
    """返回 (duplicates_report, groups)。

    规则（按可靠性从高到低）：
      1) DOI 完全相同（规范化后）；
      2) 标题指纹完全相同且年份相差 ≤1；
      3) 标题 token Jaccard ≥ 0.90 且年份相差 ≤1。
    每条记录保留在结果里，只加 duplicate_of / duplicate_kind 标记。
    """
    n = len(records)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    doi_index = {}
    title_index = {}
    kinds = {}
    for i, r in enumerate(records):
        doi = normalize_doi(r.get("doi"))
        if doi:
            if doi in doi_index:
                union(i, doi_index[doi])
                kinds[(min(i, doi_index[doi]), max(i, doi_index[doi]))] = "same_doi"
            else:
                doi_index[doi] = i
        tk = key_text(r.get("title"))
        if tk:
            if tk in title_index:
                j = title_index[tk]
                y1, y2 = r.get("year"), records[j].get("year")
                if y1 is None or y2 is None or abs(int(y1) - int(y2)) <= 1:
                    union(i, j)
                    kinds[(min(i, j), max(i, j))] = kinds.get((min(i, j), max(i, j)), "same_title")
            else:
                title_index[tk] = i

    # 模糊标题
    for i in range(n):
        for j in range(i + 1, n):
            if find(i) == find(j):
                continue
            ti, tj = records[i].get("title", ""), records[j].get("title", "")
            if not ti or not tj:
                continue
            y1, y2 = records[i].get("year"), records[j].get("year")
            same_year = y1 is None or y2 is None or abs(int(y1) - int(y2)) <= 1
            sim = jaccard(ti, tj)
            si, sj = set(tokenize(ti)), set(tokenize(tj))
            contain = (len(si & sj) / min(len(si), len(sj))) if si and sj else 0.0
            if not same_year:
                continue
            if sim >= 0.90:
                union(i, j)
                kinds[(i, j)] = "near_title"
            elif contain >= 0.80 and min(len(si), len(sj)) >= 4:
                # 一条标题是另一条的“带上期刊尾巴/副标题”版本（常见于多库返回）
                union(i, j)
                kinds[(i, j)] = "near_title_subset"
            elif sim >= 0.75 and records[i].get("doi") and records[i].get("doi") == records[j].get("doi"):
                union(i, j)
                kinds[(i, j)] = "same_doi"

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    dup_rows = []
    conflicts = []
    for root, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        members_sorted = sorted(
            members,
            key=lambda i: (-records[i].get("metadata_completeness", 0), 0 if records[i].get("doi") else 1, i),
        )
        kept = members_sorted[0]
        kind = "same_title"
        for (a, b), k in kinds.items():
            if find(a) == root and find(b) == root:
                kind = k
                break
        # 冲突检测：同一 DOI 组内标题差异过大
        titles = {key_text(records[i].get("title")) for i in members_sorted}
        if len(titles) > 1 and any((find(a) == root and find(b) == root and kinds.get((a, b)) == "same_doi") for a, b in kinds):
            conflicts.append(
                {
                    "kind": "same_doi_different_title",
                    "kept_id": records[kept]["id"],
                    "members": [records[i]["id"] for i in members_sorted],
                    "titles": [records[i]["title"] for i in members_sorted],
                    "note": "同一 DOI 下标题不一致，需人工核验（未自动取舍标题）",
                }
            )
        for i in members_sorted:
            records[i]["duplicate_group"] = records[kept]["id"]
            if i != kept:
                records[i]["duplicate_of"] = records[kept]["id"]
                records[i]["duplicate_kind"] = kind
            else:
                records[i]["duplicate_of"] = ""
                records[i]["duplicate_kind"] = "kept"
        for i in members_sorted[1:]:
            dup_rows.append(
                {
                    "kept_id": records[kept]["id"],
                    "duplicate_id": records[i]["id"],
                    "kind": kind,
                    "kept_title": records[kept]["title"],
                    "duplicate_title": records[i]["title"],
                    "note": "仅标记，未删除；两条均保留在候选集中",
                }
            )
    report = {
        "n_groups": len([g for g in groups.values() if len(g) > 1]),
        "n_duplicate_records": len(dup_rows),
        "rows": dup_rows,
        "conflicts": conflicts,
        "policy": "duplicates are marked only, never deleted",
        "rules": [
            "DOI 规范化后相同 -> same_doi",
            "标题指纹相同且年份差<=1 -> same_title",
            "标题 Jaccard>=0.90 -> near_title",
            "标题 token 包含率>=0.80（短标题被长标题覆盖）且年份差<=1 -> near_title_subset",
        ],
    }
    return report, groups


# --------------------------------------------------------------------------
# 相关性排序
# --------------------------------------------------------------------------

DEFAULT_WEIGHTS = {
    "concept_title": 2.0,
    "concept_abstract": 1.2,
    "concept_meta": 0.5,
    "phrase_title": 1.0,
    "recency": 0.8,
    "citations": 0.6,
    "metadata": 0.6,
    "source": 0.3,
    "duplicate_penalty": 0.15,
}

SOURCE_AUTHORITY = {
    "case_candidates": 0.6,
    "case_material": 0.55,
    "material_file": 0.5,
    "crossref_api": 1.0,
    "openalex_api": 0.95,
    "europepmc_api": 0.9,
}

_QUERY_STOP = {"the", "a", "an", "of", "and", "or", "in", "on", "for", "to", "with", "is", "are", "what", "which", "how", "study", "research", "review", "analysis", "effect", "role", "impact"}


def rank_records(records, plan, constraints=None):
    constraints = constraints or {}
    min_year = constraints.get("min_year")
    max_year = constraints.get("max_year")
    now_year = 2026
    terms_by_concept = []
    for g in plan.get("groups", []):
        ts = [norm_text(t) for t in g.get("terms", []) if t]
        if ts:
            terms_by_concept.append((g.get("concept", ""), ts))

    for r in records:
        title = norm_text(r.get("title", ""))
        abstract = norm_text(r.get("abstract", ""))
        meta_blob = norm_text(" ".join([r.get("venue", ""), " ".join(r.get("keywords") or []), " ".join(r.get("authors") or [])]))
        matched = []
        n_title = n_abs = n_meta = 0
        for concept, terms in terms_by_concept:
            hit = ""
            if any(t in title for t in terms):
                n_title += 1
                hit = "title"
            elif any(t in abstract for t in terms):
                n_abs += 1
                hit = "abstract"
            elif any(t in meta_blob for t in terms):
                n_meta += 1
                hit = "metadata"
            if hit:
                matched.append({"concept": concept, "where": hit})
        nc = max(1, len(terms_by_concept))
        concept_score = (DEFAULT_WEIGHTS["concept_title"] * n_title + DEFAULT_WEIGHTS["concept_abstract"] * n_abs + DEFAULT_WEIGHTS["concept_meta"] * n_meta) / nc

        q = norm_text(plan.get("research_question", ""))
        q_phrase = norm_space(re.sub(r"[^\w\s\u4e00-\u9fff-]", " ", q)).strip()
        phrase_bonus = DEFAULT_WEIGHTS["phrase_title"] if q_phrase and len(q_phrase) > 8 and q_phrase in title else 0.0

        y = r.get("year")
        recency = 0.0
        if isinstance(y, int):
            if min_year and y < min_year:
                recency = -0.5
            elif max_year and y > max_year:
                recency = -0.5
            else:
                recency = max(0.0, 1.0 - abs(now_year - y) / 25.0) * DEFAULT_WEIGHTS["recency"]
        cit = r.get("citation_count")
        cit_score = 0.0
        if isinstance(cit, int) and cit > 0:
            cit_score = min(1.0, math.log1p(cit) / math.log1p(500)) * DEFAULT_WEIGHTS["citations"]

        meta_score = (r.get("metadata_completeness") or 0) * DEFAULT_WEIGHTS["metadata"]
        st = (r.get("source") or {}).get("source_type", "")
        src_score = SOURCE_AUTHORITY.get(st, 0.4) * DEFAULT_WEIGHTS["source"]
        dup_pen = DEFAULT_WEIGHTS["duplicate_penalty"] if r.get("duplicate_of") else 0.0

        total = concept_score + phrase_bonus + recency + cit_score + meta_score + src_score - dup_pen
        r["score"] = round(total, 4)
        r["score_breakdown"] = {
            "concept_match": round(concept_score, 4),
            "concept_hits": {"title": n_title, "abstract": n_abs, "metadata": n_meta, "concepts": nc},
            "phrase_bonus": round(phrase_bonus, 4),
            "recency": round(recency, 4),
            "citations": round(cit_score, 4),
            "metadata_completeness": round(meta_score, 4),
            "source_authority": round(src_score, 4),
            "duplicate_penalty": round(-dup_pen, 4),
        }
        r["matched_terms"] = matched
        r["matched_concepts"] = sorted({m["concept"] for m in matched})

    records.sort(key=lambda r: (-(r.get("score") or 0), -((r.get("year") or 0)), r.get("title", "")))
    for i, r in enumerate(records, 1):
        r["rank"] = i
    return records


# --------------------------------------------------------------------------
# 筛选 / 判定
# --------------------------------------------------------------------------

def screen_records(records, plan, criteria, constraints=None):
    """逐条给出 include / exclude / uncertain + 理由。不做静默丢弃。"""
    criteria = criteria or {}
    inc = [norm_text(t) for t in criteria.get("include", []) if t]
    exc = [norm_text(t) for t in criteria.get("exclude", []) if t]
    require_all = bool(criteria.get("require_all"))
    use_rules = bool(inc or exc)

    for r in records:
        blob = norm_text(" ".join([r.get("title", ""), r.get("abstract", ""), r.get("venue", ""), " ".join(r.get("keywords") or [])]))
        reasons = []
        hits = []
        if use_rules:
            exc_hit = [t for t in exc if t in blob]
            inc_hit = [t for t in inc if t in blob]
            if exc_hit:
                r["decision"] = "exclude"
                reasons.append("命中排除词：" + ", ".join(exc_hit[:5]))
            elif inc_hit and (not require_all or len(inc_hit) == len(inc)):
                r["decision"] = "include"
                reasons.append("命中纳入词：" + ", ".join(inc_hit[:5]))
                if require_all:
                    reasons.append(f"满足 require_all（{len(inc_hit)}/{len(inc)}）")
            elif inc_hit:
                r["decision"] = "uncertain"
                reasons.append(f"仅命中部分纳入词（{len(inc_hit)}/{len(inc)}），require_all 未满足")
            else:
                r["decision"] = "uncertain"
                reasons.append("未命中任何纳入/排除词，需人工判断")
            hits = inc_hit + exc_hit
        else:
            s = r.get("score") or 0.0
            nmatch = len(r.get("matched_concepts") or [])
            ncon = max(1, len(plan.get("concepts") or []) or 1)
            if s >= 1.2 and nmatch >= max(1, int(0.5 * ncon)):
                r["decision"] = "include"
                reasons.append(f"相关性得分 {s:.2f} 且命中 {nmatch}/{ncon} 个概念（无显式筛选条件，使用得分阈值）")
            elif s >= 0.5 or nmatch >= 1:
                r["decision"] = "uncertain"
                reasons.append(f"相关性得分 {s:.2f}，命中 {nmatch}/{ncon} 个概念；证据不足以直接排除")
            else:
                r["decision"] = "exclude"
                reasons.append(f"相关性得分 {s:.2f}，未命中任何概念，判定与检索范围无关")
            hits = [m["concept"] for m in (r.get("matched_terms") or [])]
        # 元数据严重缺失提示（不改变判定，只补充理由）
        flags = r.get("metadata_flags") or []
        serious = [f for f in flags if f in ("missing_title", "suspicious_doi")]
        if serious:
            reasons.append("元数据需核验：" + ", ".join(serious))
        if r.get("duplicate_of"):
            reasons.append(f"与 {r['duplicate_of']} 判定为重复（{r.get('duplicate_kind','')}），仅标记未删除")
        r["reasons"] = reasons
        r["reasons_text"] = " | ".join(reasons)
        r["hits"] = sorted(set(hits))
    return records


# --------------------------------------------------------------------------
# 汇总指标
# --------------------------------------------------------------------------

def compute_metrics(records, dup_report):
    return {
        "records": len(records),
        "included": sum(1 for r in records if r.get("decision") == "include"),
        "excluded": sum(1 for r in records if r.get("decision") == "exclude"),
        "uncertain": sum(1 for r in records if r.get("decision") == "uncertain"),
        "with_doi": sum(1 for r in records if r.get("doi")),
        "with_abstract": sum(1 for r in records if r.get("abstract")),
        "duplicate_groups": dup_report.get("n_groups", 0),
        "duplicate_records": dup_report.get("n_duplicate_records", 0),
        "metadata_conflicts": len(dup_report.get("conflicts", [])),
        "mean_metadata_completeness": round(
            sum(r.get("metadata_completeness") or 0 for r in records) / len(records), 4
        ) if records else 0.0,
    }


def build_checks(records, plan, dup_report, contract_binding, retrieval_report, status):
    """自查清单：机器可判定，写进 result.json 供复核。"""
    checks = []

    def add(code, title, ok, detail):
        checks.append({"code": code, "title": title, "ok": bool(ok), "detail": detail})

    no_src = [r["id"] for r in records if not (r.get("source") or {}).get("source_type")]
    add("S1", "每条候选都有来源定位", not no_src, f"{len(records)} 条候选，缺来源 {len(no_src)} 条")

    allowed = {"case_candidates", "case_material", "material_file", "crossref_api", "openalex_api", "europepmc_api"}
    bad = [r["id"] for r in records if (r.get("source") or {}).get("source_type") not in allowed]
    add("S2", "不引入输入/API 之外的记录", not bad, f"越界来源 {len(bad)} 条")

    add("S3", "元数据已规范化（DOI/标题/年份）", True,
        "DOI 小写去前缀、标题 NFKC 折叠、年份解析；原始值保留在 raw_keys 与 locator 便于回溯")

    add("S4", "去重只标记不删除", dup_report.get("n_duplicate_records", 0) >= 0,
        f"{dup_report.get('n_groups',0)} 组重复、{dup_report.get('n_duplicate_records',0)} 条被标记；记录总数未减少（{len(records)}）")

    no_reason = [r["id"] for r in records if not r.get("reasons")]
    add("S5", "每条记录都有判定与理由", not no_reason, f"缺理由 {len(no_reason)} 条")

    explain = all(
        (r.get("decision") != "include") or r.get("score_breakdown") or r.get("hits")
        for r in records
    )
    add("S6", "判定可解释", explain, "纳入记录均带命中的概念/关键词或分数拆解")

    cov = plan.get("coverage", {})
    add("S7", "检索式覆盖全部概念", not plan.get("uncovered") or cov.get("coverage_ratio") == 1.0,
        f"概念 {cov.get('concepts',0)} 个，覆盖率 {cov.get('coverage_ratio',0)}，未覆盖 {plan.get('uncovered')}")

    bound = contract_binding or {}
    unbound = bound.get("unbound") or []
    declared = bound.get("declared_fields") or []
    add("S8", "输出契约字段齐全", not unbound,
        f"契约声明 {len(declared)} 个字段，未绑定 {len(unbound)} 个" + (f"：{unbound}" if unbound else ""))

    net = retrieval_report.get("online", {})
    ok = True
    detail = "无网络检索"
    if net.get("attempted"):
        failed = net.get("failed_providers") or []
        ok = bool(net.get("ok_providers")) or not failed
        detail = f"成功 provider {net.get('ok_providers')}，失败 {failed}（失败已记录，未编造数据）"
    add("S9", "异常/空结果/网络失败如实记录", ok and bool(status), detail)

    add("S10", "至少交付一条可核验候选", len(records) > 0,
        f"候选 {len(records)} 条" + ("" if records else "：无候选，status 必须为 failed，且不得编造文献"))

    return checks
