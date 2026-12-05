#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_plan —— 多轮查询规划：研究问题 -> 概念 -> 同义词/缩写/跨语言 -> 布尔式。

纯标准库。所有术语来自三处，绝不凭空捏造：
  1) case.json 显式给出的 concepts / synonyms / keywords；
  2) 研究问题文本本身切分出的候选术语；
  3) resources/lexicon.csv 中的**通用**同义词/缩写/中英对照表（可扩展，非答案）。
"""

from __future__ import annotations

import os
import re

from ls_core import has_cjk, norm_space, norm_text, tokenize

# 研究问题里常见但对检索无区分的泛词（不进概念）
GENERIC_EN = {
    "a", "an", "the", "of", "in", "on", "for", "with", "and", "or", "to", "from", "by",
    "study", "studies", "research", "researches", "review", "reviews", "analysis", "analyses",
    "paper", "papers", "article", "articles", "approach", "approaches", "method", "methods",
    "methodology", "effect", "effects", "role", "roles", "impact", "impacts", "using", "use",
    "used", "based", "between", "among", "within", "during", "into", "about", "over", "under",
    "recent", "advances", "progress", "evidence", "findings", "results", "data", "case",
    "cases", "novel", "new", "current", "future", "clinical", "experimental", "comparison",
    "comparative", "assessment", "evaluation", "development", "application", "applications",
    "what", "which", "how", "why", "when", "where", "does", "do", "is", "are", "can", "could",
    "should", "would", "identify", "identifying", "explore", "exploring", "investigate",
    "investigating", "determine", "determining", "understanding", "understand",
    "predict", "predicts", "predicting", "improve", "improves", "improving", "improved",
    "increase", "increases", "increasing", "reduce", "reduces", "reducing", "compare",
    "compares", "comparing", "compared", "evaluate", "evaluates", "evaluating", "evaluated",
    "assess", "assesses", "assessing", "assessed", "associate", "associated", "associates",
    "correlate", "correlated", "correlates", "influence", "influences", "influenced",
    "cause", "causes", "caused", "lead", "leads", "leading", "show", "shows", "showing",
    "suggest", "suggests", "suggesting", "propose", "proposes", "proposed", "affect", "affects", "有关", "研究", "分析", "综述",
    "进展", "影响", "作用", "机制", "方法", "应用", "现状", "问题", "基于", "以及", "及其",
    "中的", "中的", "如何", "什么", "哪些", "是否", "对于", "关于", "通过", "影响", "评价",
}
STOP_ZH = {
    "的", "了", "和", "与", "及", "或", "在", "是", "有", "对", "为", "以", "从", "到", "中",
    "上", "下", "个", "这", "那", "哪些", "什么", "如何", "是否", "以及", "并且", "但是",
    "及其", "有关", "关于", "通过", "进行", "情况", "问题", "研究", "分析", "综述", "进展",
    "影响", "作用", "机制", "方法", "应用", "现状",
}
# 通用研究方法/类型词，作为概念时价值低，但保留可能有用（放低优先级）
WEAK_CONCEPT_HINTS = {
    "meta-analysis", "systematic review", "randomized", "trial", "cohort", "prediction",
    "classification", "segmentation", "benchmark", "dataset", "simulation", "model", "models",
    "network", "networks", "learning", "detection", "recognition", "generation", "optimization",
}


def load_lexicon(path: str):
    """lexicon.csv: term<TAB>syn1|syn2|...（双向展开）。返回 {term_lower: [terms]}。"""
    lex = {}
    if not path or not os.path.exists(path):
        return lex
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                head = norm_space(parts[0])
                syns = [norm_space(x) for x in re.split(r"[|,，;；]", parts[1]) if norm_space(x)]
                if not head or not syns:
                    continue
                key = norm_text(head)
                lex.setdefault(key, [])
                for s in syns:
                    if s.lower() != head.lower():
                        lex[key].append(s)
                for s in syns:
                    lex.setdefault(norm_text(s), [])
                    if s.lower() != head.lower():
                        lex[norm_text(s)].append(head)
                lex[key] = sorted(set(lex[key]))
    except OSError:
        return lex
    return lex


def _morph_variants(term: str):
    """英语形态变体（保守）：复数、连字符、缩写点。"""
    out = set()
    t = term.strip()
    if not t:
        return out
    if t.endswith("ies") and len(t) > 4:
        out.add(t[:-3] + "y")
    if t.endswith("s") and len(t) > 3:
        out.add(t[:-1])
    if not t.endswith("s") and re.fullmatch(r"[a-z][a-z\- ]+", t):
        out.add(t + "s")
    if "-" in t:
        out.add(t.replace("-", " "))
    if " " in t:
        out.add(t.replace(" ", "-"))
    return {x for x in out if x and x.lower() != t.lower()}


def plan_queries(case, lexicon_path=None, max_concepts=6, max_terms_per_concept=8):
    """返回 query plan 字典。"""
    query = case.get("query") or ""
    explicit_concepts = [c for c in (case.get("concepts") or []) if c]
    # case 的纳入条件本身就是最可靠的概念来源（例如 inclusion_criteria）
    for c in (case.get("criteria", {}) or {}).get("include", []) or []:
        if c and c not in explicit_concepts:
            explicit_concepts.append(c)
    explicit_syn = case.get("synonyms") or {}
    lexicon = load_lexicon(lexicon_path) if lexicon_path else {}

    def _lex_hit(s, n):
        """词汇表命中加分：精确多词条目加分最高；单词条目只对单词概念加分。"""
        sl = norm_text(s)
        if not sl:
            return 0
        if sl in lexicon:
            return 20 if (" " in sl or len(sl) >= 5) else 8
        if n >= 2:
            for k in lexicon:
                if " " in k and len(k) >= 5 and k in sl:
                    return 6
        return 0

    # ---- 1. 收集概念候选 ----
    scored = []  # (priority, concept)
    for i, c in enumerate(explicit_concepts):
        scored.append((100 - min(i, 30), c))

    # 引号短语
    for m in re.finditer(r"[\"“”'‘’《》]([^\"“”'‘’《》]{3,60})[\"“”'‘’《》]", query):
        scored.append((88, norm_space(m.group(1))))

    # 词汇表里能在问题中原样找到的多词条目（高置信专业短语）
    qn_text = norm_text(query)
    if qn_text:
        for k in lexicon:
            if " " in k and len(k) >= 6 and k in qn_text:
                scored.append((92, k))

    # 文本切分：1-4 元短语（不再把整句当成一个概念）
    def emit_chunk(ch):
        ch = norm_space(ch)
        if len(ch) < 3:
            return
        if has_cjk(ch):
            seg = re.sub("[" + "".join(re.escape(x) for x in STOP_ZH) + "]", " ", ch)
            for part in norm_space(seg).split():
                if 2 <= len(part) <= 12:
                    scored.append((55, part))
            if 2 <= len(ch) <= 30:
                scored.append((52, ch))
            return
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-\+\./]*", ch)
        # 以泛词为分隔，得到连续的“专业片段”，避免跨子句拼出噪声短语
        runs, cur = [], []
        for w in words:
            if w.lower() in GENERIC_EN:
                if cur:
                    runs.append(cur)
                    cur = []
            else:
                cur.append(w)
        if cur:
            runs.append(cur)
        for run in runs:
            if not run:
                continue
            for n in (3, 2, 1):
                if n > len(run):
                    continue
                for i in range(len(run) - n + 1):
                    gram = run[i : i + n]
                    if n == 1 and not _is_usable_unigram(gram[0]):
                        continue
                    text = " ".join(gram)
                    pr = {3: 58, 2: 50, 1: 44}[n] + _lex_hit(text, n)
                    if any(re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", w) for w in gram):
                        pr += 6
                    scored.append((pr, text))
            if len(run) >= 4:
                for i in range(len(run) - 3):
                    gram = run[i : i + 4]
                    text = " ".join(gram)
                    pr = 52 + _lex_hit(text, 4) - 6
                    if any(re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", w) for w in gram):
                        pr += 6
                    scored.append((pr, text))

    if query:
        chunks = re.split(r"[,，;；、。/\\|()（）\[\]?？!！]|\band\b|\bor\b|\bvs\.?\b", query, flags=re.I)
        for ch in chunks:
            ch = re.sub(r"^(?:what|which|how|why|does|do|is|are|can|could|should|did)\b\s*", "", norm_space(ch), flags=re.I)
            ch = re.sub(r"^(?:研究|关于|有关|探讨|分析|综述)\s*", "", ch)
            emit_chunk(ch)

    # 缩写（大写 2-6 字母）
    for m in re.finditer(r"\b([A-Z][A-Z0-9]{1,5})\b", query):
        scored.append((76, m.group(1)))

    # 词汇表单字命中
    for tok in tokenize(query):
        if tok in lexicon:
            scored.append((65, tok))

    # ---- 2. 归并、去重、排序 ----
    merged = []
    seen = {}
    for pr, c in scored:
        key = norm_text(c)
        if not key or len(key) < 2:
            continue
        if key in GENERIC_EN or key in STOP_ZH:
            continue
        if key in seen:
            idx = seen[key]
            merged[idx][0] = max(merged[idx][0], pr)
        else:
            seen[key] = len(merged)
            merged.append([pr, norm_space(c)])
    merged.sort(key=lambda x: (-x[0], -len(x[1]), x[1]))

    # 选择：显式/高置信优先；一般 n-gram 需达到阈值；避免与已选概念重叠过多
    concepts = []
    for pr, c in merged:
        if len(c) > 70 and not has_cjk(c):
            continue
        if pr < 55:
            continue
        if _redundant_concept(c, concepts):
            continue
        concepts.append(c)
        if len(concepts) >= max_concepts:
            break
    # 兜底：多词概念不足 2 个时，补入可用单词概念（如 exercise / memory），
    # 否则短问题会退化成“整句当一个概念”，无法逐词匹配。
    if len(concepts) < 2:
        for pr, c in merged:
            if len(concepts) >= 3:
                break
            if " " in c or has_cjk(c):
                continue
            if not _is_usable_unigram(c):
                continue
            if _redundant_concept(c, concepts):
                continue
            if c not in concepts:
                concepts.append(c)
    if not concepts and query:
        concepts = [norm_space(query)[:80]]
    # 避免包含关系造成冗余（保留更长、更高分者）
    concepts = _prune_subsumed(concepts)

    # ---- 3. 术语扩展 ----
    groups = []
    for c in concepts:
        terms = [c]
        terms.extend(explicit_syn.get(c, []))
        ck = norm_text(c)
        if ck in lexicon:
            terms.extend(lexicon[ck])
        # 概念是短语时，逐词也做一次词表与形态扩展
        for w in re.findall(r"[A-Za-z][A-Za-z\-\+\./]{2,}", c):
            terms.extend(lexicon.get(norm_text(w), []))
        terms = terms + sorted(_morph_variants(c))
        uniq, sset = [], set()
        for t in terms:
            t = norm_space(t)
            tl = norm_text(t)
            if not t or tl in sset or len(t) < 2:
                continue
            sset.add(tl)
            uniq.append(t)
        groups.append({"concept": c, "terms": uniq[:max_terms_per_concept], "sources": _term_sources(c, explicit_syn, lexicon)})

    # ---- 4. 布尔式 ----
    # 合并“概念被另一个概念包含”的情况（例如 NLRP3 ⊂ NLRP3 inflammasome activation），
    # 避免把同一片段拆成多个 AND 分面而伤害召回。
    groups, merged_facets = merge_overlapping_groups(groups)
    max_facets = 4
    optional = groups[max_facets:]
    main_groups = groups[:max_facets]
    expr = build_boolean(main_groups)
    covered = [g["concept"] for g in groups if len(g["terms"]) >= 1 and g["terms"]]
    uncovered = []
    if not concepts:
        uncovered.append({"concept": None, "reason": "研究问题为空，未能提取概念"})
    if not expr:
        uncovered.append({"concept": "-", "reason": "无可用术语，无法构造布尔式"})
    if optional:
        notes_extra = (
            "概念数超过 %d 个分面，以下概念仅进入广召回（round1），未进入主检索式：%s"
            % (max_facets, ", ".join(g["concept"] for g in optional))
        )
    else:
        notes_extra = ""

    # ---- 5. 多轮计划 ----
    rounds = build_rounds(groups, query, case)
    plan = {
        "research_question": query,
        "concepts": concepts,
        "facets": [g["concept"] for g in main_groups],
        "optional_concepts": [g["concept"] for g in optional],
        "groups": groups,
        "expression": expr,
        "covered_concepts": covered,
        "uncovered": uncovered,
        "coverage": {
            "concepts": len(concepts),
            "with_terms": len([g for g in groups if g["terms"]]),
            "facets": len(main_groups),
            "coverage_ratio": round(len(covered) / len(concepts), 4) if concepts else 0.0,
        },
        "rounds": rounds,
        "dialects": build_dialects(main_groups, query),
        "notes": [],
    }
    if merged_facets:
        plan["notes"].append("已合并重叠概念分面：" + "; ".join(merged_facets))
    if notes_extra:
        plan["notes"].append(notes_extra)
    if explicit_concepts and len(concepts) < len(explicit_concepts):
        plan["notes"].append(
            "case 给出的概念多于 max_concepts=%d，已按优先级截断：%s"
            % (max_concepts, ", ".join(explicit_concepts[max_concepts:]))
        )
    return plan


def merge_overlapping_groups(groups):
    """把概念 A 是概念 B 子集的组并成一组（term 合并，概念取更具体的 B）。"""
    out = []
    merged_notes = []
    for g in groups:
        gt = set(tokenize(g["concept"]))
        placed = False
        for i, o in enumerate(out):
            ot = set(tokenize(o["concept"]))
            if not gt or not ot:
                continue
            if gt <= ot:
                o["terms"] = _uniq_terms(o["terms"] + g["terms"])
                o["sources"] = sorted(set(o.get("sources", [])) | set(g.get("sources", [])))
                merged_notes.append(f"{g['concept']} -> {o['concept']}")
                placed = True
                break
            if ot <= gt:
                g2 = dict(g)
                g2["terms"] = _uniq_terms(g["terms"] + o["terms"])
                g2["sources"] = sorted(set(o.get("sources", [])) | set(g.get("sources", [])))
                out[i] = g2
                merged_notes.append(f"{o['concept']} -> {g['concept']}")
                placed = True
                break
        if not placed:
            out.append(g)
    return out, merged_notes


def _uniq_terms(terms):
    seen, out = set(), []
    for t in terms:
        k = norm_text(t)
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    return out


def _term_sources(concept, explicit_syn, lexicon):
    src = ["research_question"]
    if concept in explicit_syn:
        src.append("case.synonyms")
    for k in explicit_syn:
        if concept and concept.lower() in str(k).lower():
            src.append("case.synonyms")
            break
    if norm_text(concept) in lexicon:
        src.append("resources/lexicon.csv")
    return sorted(set(src))


def _is_usable_unigram(word: str) -> bool:
    """兜底用：单词语义可检索（≥4 字母、非泛词、非弱词）。"""
    w = norm_space(word)
    if not w:
        return False
    if re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", w):
        return True
    if has_cjk(w):
        return len(w) >= 2
    wl = w.lower()
    if not re.fullmatch(r"[a-z][a-z\-]{3,}", wl):
        # 允许含数字/大写的技术词（p53、BRCA1、TNF-α 等）
        if not (re.fullmatch(r"[A-Za-z][A-Za-z0-9\-]*", w) and len(w) >= 3 and any(ch.isdigit() or ch.isupper() for ch in w)):
            return False
    return wl not in GENERIC_EN and wl not in WEAK_CONCEPT_HINTS


def _is_strong_unigram(word: str) -> bool:
    """单词概念是否有检索价值（避免把 prediction/study 之类当概念）。"""
    w = word.strip()
    if re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", w):
        return True
    if has_cjk(w):
        return len(w) >= 2
    wl = w.lower()
    if wl in GENERIC_EN or wl in WEAK_CONCEPT_HINTS:
        return False
    return len(wl) >= 9 and wl not in {"different", "important", "including", "regarding", "available"}


def _concept_tokens(c):
    return set(tokenize(c))


def _redundant_concept(cand, added):
    """cand 是否与已选概念冗余。

    规则：cand 的词集合被某已选概念完全覆盖（cand 更窄）-> 冗余；
          某已选多词概念被 cand 完全覆盖（cand 更宽）-> 冗余（保留已选的具体短语）；
          与某已选概念的 token Jaccard >= 0.5 -> 冗余（避免同一片段反复入选）。
    单 token 已选 + 多词 cand 视为不冗余（短语更利于召回）。
    """
    ct = _concept_tokens(cand)
    if not ct:
        return True
    for a in added:
        at = _concept_tokens(a)
        if not at:
            continue
        if ct <= at:
            return True
        if at <= ct and len(at) >= 2:
            return True
        if len(ct & at) / len(ct | at) >= 0.5:
            return True
    return False


def _prune_subsumed(concepts):
    out = []
    for c in concepts:
        cl = norm_text(c)
        if not cl:
            continue
        redundant = False
        for i, o in enumerate(out):
            ol = norm_text(o)
            if cl in ol:  # o 更长且包含 c：丢弃 c（除非 c 分高且长度接近）
                redundant = True
                break
            if ol in cl:
                out[i] = c
                redundant = True
                break
        if not redundant:
            out.append(c)
    # 保序去重
    seen, res = set(), []
    for c in out:
        k = norm_text(c)
        if k and k not in seen:
            seen.add(k)
            res.append(c)
    return res


def _quote(term: str) -> str:
    t = term.replace('"', "")
    if " " in t or "-" in t:
        return f'"{t}"'
    return t


def build_boolean(groups):
    parts = []
    for g in groups:
        terms = [t for t in g["terms"] if t]
        if not terms:
            continue
        if len(terms) == 1:
            parts.append(_quote(terms[0]))
        else:
            parts.append("(" + " OR ".join(_quote(t) for t in terms) + ")")
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return " AND ".join(parts)


def build_dialects(groups, query):
    """为不同数据库/字段给出可执行查询串（真实 API 参数）。"""
    d = {}
    plain = " ".join(g["concept"] for g in groups if g.get("concept"))
    d["crossref"] = {"param": "query.bibliographic", "value": (plain or query)[:500]}
    d["openalex"] = {"param": "search", "value": (plain or query)[:500]}
    # EuropePMC 支持字段限定与布尔
    if groups:
        clauses = []
        for g in groups:
            terms = g["terms"][:6]
            if not terms:
                continue
            clauses.append("(" + " OR ".join(f'TITLE:"{t}"' for t in terms) + ")")
        epmc = " AND ".join(clauses)
        d["europepmc"] = {"param": "query", "value": epmc[:900] or query}
    else:
        d["europepmc"] = {"param": "query", "value": query}
    return d


def build_rounds(groups, query, case):
    """多轮查询规划：广撒 -> 平衡 -> 收敛。"""
    rounds = []
    if not groups:
        return rounds
    broad_terms = []
    for g in groups:
        broad_terms.extend(g["terms"][:4] or [g["concept"]])
    rounds.append(
        {
            "round": 1,
            "strategy": "broad",
            "purpose": "最大召回：概念内取同义词 OR，概念之间宽松组合，避免漏掉关键文献",
            "expression": " OR ".join(_quote(t) for t in broad_terms[:20]) if broad_terms else query,
            "sources": ["case/material 候选（离线）", "Crossref", "OpenAlex", "EuropePMC"],
        }
    )
    balanced = []
    for g in groups[: max(2, len(groups))]:
        terms = g["terms"][:3] or [g["concept"]]
        balanced.append("(" + " OR ".join(_quote(t) for t in terms) + ")")
    rounds.append(
        {
            "round": 2,
            "strategy": "balanced",
            "purpose": "精确率与覆盖率折中：每个概念都必须出现（AND）",
            "expression": " AND ".join(balanced) if balanced else query,
            "sources": ["Crossref", "OpenAlex", "EuropePMC"],
        }
    )
    narrow = []
    for g in groups[:3]:
        t = (g["terms"][:1] or [g["concept"]])[0]
        narrow.append(_quote(t))
    rounds.append(
        {
            "round": 3,
            "strategy": "narrow",
            "purpose": "收敛：标题/摘要字段限定主概念，用于剔除跨领域噪声",
            "expression": " AND ".join(narrow) if narrow else query,
            "field": "title/abstract",
            "sources": ["EuropePMC(TITLE/ABSTRACT)", "OpenAlex(filter=title_and_abstract.search)"],
        }
    )
    return rounds


def plan_coverage_against_records(plan, records):
    """检查检索式对给定候选集的覆盖：哪些概念在候选里完全没命中。"""
    groups = plan.get("groups", [])
    missing = []
    for g in groups:
        terms = [norm_text(t) for t in g["terms"] if t]
        hit = False
        for r in records:
            blob = norm_text(" ".join(str(r.get(k, "")) for k in ("title", "abstract", "keywords", "venue")))
            if any(t and t in blob for t in terms):
                hit = True
                break
        if not hit:
            missing.append(g["concept"])
    return missing
