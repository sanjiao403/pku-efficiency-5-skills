"""论文身份、去重与版本合并（只标记，不删除）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import text as T


@dataclass
class Paper:
    pid: str
    title: str = ""
    doi: str = ""
    year: str = ""
    authors: list[str] = field(default_factory=list)
    venue: str = ""
    venue_kind: str = "unknown"
    abstract: str = ""
    refs: list[str] = field(default_factory=list)      # 外部记录里的引用计数等
    cited_by_count: int | None = None
    keywords: list[str] = field(default_factory=list)
    arxiv: str = ""
    pmid: str = ""
    url: str = ""
    raw_type: str = ""
    external_ids: dict[str, str] = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)     # 输入里出现过的原始 id
    sources: list[dict] = field(default_factory=list)   # [{source,locator,field}]
    flags: list[dict] = field(default_factory=list)
    unresolved: bool = False
    raw_reference: str = ""                              # 非结构化参考文献原文（可核验片段）
    parse_rule: str = ""                                 # 字段抽取命中的规则
    depth: int | None = None
    relevance: float = 0.0
    score: float = 0.0

    # ---- 派生的匹配键
    @property
    def doi_key(self) -> str:
        return self.doi

    @property
    def title_key(self) -> str:
        return T.norm_title(self.title)

    @property
    def author_key(self) -> str:
        return T.first_author_key(self.authors)

    @property
    def display(self) -> str:
        return self.title or self.doi or self.pid

    def terms(self) -> set[str]:
        blob = " ".join([self.title, self.abstract, " ".join(self.keywords)])
        return T.token_set(blob)

    def to_row(self) -> dict[str, Any]:
        return {
            "id": self.pid,
            "title": self.title,
            "doi": self.doi,
            "year": self.year,
            "first_author": self.author_key,
            "authors": "; ".join(self.authors),
            "venue": self.venue,
            "venue_kind": self.venue_kind,
            "arxiv": self.arxiv,
            "pmid": self.pmid,
            "depth_from_seed": "" if self.depth is None else self.depth,
            "relevance": round(self.relevance, 3),
            "rank_score": round(self.score, 3),
            "cited_by_count": "" if self.cited_by_count is None else self.cited_by_count,
            "unresolved": int(self.unresolved),
            "flags": ";".join(f.get("kind", "") for f in self.flags),
            "labels": "|".join(self.labels),
            "source_count": len(self.sources),
            "sources": "|".join(sorted({s.get("source", "") for s in self.sources})),
            "raw_reference": T.truncate(self.raw_reference, 300),
            "parse_rule": self.parse_rule,
        }


class PaperStore:
    """按 DOI → 标题 → 标题+首作者+年份 的优先级合并到同一 identity。"""

    def __init__(self) -> None:
        self.papers: dict[str, Paper] = {}
        self._by_doi: dict[str, str] = {}
        self._by_title: dict[str, str] = {}
        self._by_idlabel: dict[str, str] = {}
        self._by_arxiv: dict[str, str] = {}
        self._seq = 0
        self.merge_log: list[dict] = []
        self.conflicts_detected: list[dict] = []
        self.merge_records: list[dict] = []
        self.conflicts: list[dict] = []

    # ---------------------------------------------------------- 内部
    def _new_pid(self) -> str:
        self._seq += 1
        return f"P{self._seq:04d}"

    def _register_keys(self, paper: Paper) -> None:
        if paper.doi:
            self._by_doi.setdefault(paper.doi, paper.pid)
        tk = paper.title_key
        if tk:
            self._by_title.setdefault(tk, paper.pid)
        if paper.arxiv:
            self._by_arxiv.setdefault(paper.arxiv, paper.pid)
        for label in paper.labels:
            if label:
                self._by_idlabel.setdefault(str(label).strip().lower(), paper.pid)

    def find(self, doi: str = "", title: str = "", year: str = "",
             authors: list[str] | None = None, arxiv: str = "",
             labels: list[str] | None = None) -> Paper | None:
        """按优先级查找已有 identity（不处理冲突决策，见 match()）。"""
        return self.match(doi, title, year, authors, arxiv, labels)[0]

    def match(self, doi: str = "", title: str = "", year: str = "",
              authors: list[str] | None = None, arxiv: str = "",
              labels: list[str] | None = None) -> tuple[Paper | None, str, dict | None]:
        """返回 (命中论文, 命中依据, 冲突信息或 None)。

        DOI 是权威标识：DOI 不同但标题相同/极相似时，只有在“同首作者或年份相差 ≤1”
        的证据下才合并（预印本↔期刊版），否则判为同名不同文并登记冲突。
        """
        for label in labels or []:
            pid = self._by_idlabel.get(str(label).strip().lower())
            if pid:
                return self.papers[pid], f"id:{label}", None
        if doi and doi in self._by_doi:
            return self.papers[self._by_doi[doi]], f"doi:{doi}", None
        if arxiv and arxiv in self._by_arxiv:
            return self.papers[self._by_arxiv[arxiv]], f"arxiv:{arxiv}", None
        tk = T.norm_title(title)
        candidate = None
        if tk and tk in self._by_title:
            candidate = self.papers[self._by_title[tk]]
        if candidate is None:
            for variant in T.title_variants(title)[1:]:
                pid = self._by_title.get(variant)
                if pid:
                    candidate = self.papers[pid]
                    break
        if candidate is None and title and (authors or year):
            fa = T.first_author_key(authors or [])
            for paper in self.papers.values():
                if paper.unresolved:
                    continue
                if fa and paper.author_key and fa != paper.author_key:
                    continue
                if year and paper.year and abs(int(year) - int(paper.year)) > 2:
                    continue
                if T.title_similarity(title, paper.title) >= 0.90:
                    candidate = paper
                    break
        if candidate is None:
            return None, "", None
        # DOI 冲突判定
        if doi and candidate.doi and doi != candidate.doi:
            fa = T.first_author_key(authors or [])
            same_author = bool(fa and candidate.author_key and fa == candidate.author_key)
            year_close = bool(year and candidate.year and
                              abs(int(year) - int(candidate.year)) <= 1)
            if same_author or year_close or (not authors and not candidate.author_key
                                             and year_close):
                return candidate, f"title+({'author' if same_author else 'year'})+diff_doi", None
            return None, "", {
                "kind": "same_title_different_work",
                "existing_id": candidate.pid,
                "existing_doi": candidate.doi,
                "new_doi": doi,
                "existing_year": candidate.year,
                "new_year": year,
                "existing_first_author": candidate.author_key,
                "new_first_author": fa,
                "title": title,
                "reason": ("标题归一化后相同但 DOI 不同，且首作者/年份不相容，"
                           "判为同名不同文；两条均保留"),
            }
        return candidate, f"title:{tk[:60]}", None

    # ---------------------------------------------------------- 对外
    def add(self, record: dict, source: str, locator: str = "") -> Paper:
        """把一条原始记录并进 store，返回归并后的 Paper。"""
        doi = T.norm_doi(record.get("doi") or record.get("DOI") or "")
        title = T.clean_space(T.as_text(record.get("title") or record.get("name") or ""))
        year = T.norm_year(record.get("year") or record.get("published") or record.get("date") or "")
        authors = T.norm_authors(record.get("authors") or record.get("author") or record.get("creators"))
        arxiv = T.arxiv_id(record.get("arxiv") or record.get("arxiv_id") or record.get("url") or title)
        labels = [str(x) for x in (record.get("labels") or []) if x]
        for key in ("id", "paper_id", "paperId", "ref_id", "node_id", "seed_id",
                    "work_id", "article_id", "openalex_id", "openalex", "corpus_id",
                    "corpusid", "cord_uid", "key", "pmid", "arxiv"):
            val = record.get(key)
            if val and not isinstance(val, (dict, list)):
                labels.append(str(val))
        labels = [l for l in labels if l and l.lower() not in ("", "none", "null")]

        existing, match_reason, conflict = self.match(
            doi=doi, title=title, year=year, authors=authors, arxiv=arxiv, labels=labels)
        if conflict:
            conflict = dict(conflict)
            conflict["new_title"] = title
            conflict["source"] = f"{source}:{locator}"
            self.conflicts_detected.append(conflict)
        if existing is None:
            # 没有任何题名/DOI 的记录是「只有标识符」的占位，必须标 unresolved
            existing = Paper(pid=self._new_pid(), unresolved=not (title or doi))
            self.papers[existing.pid] = existing
            self._register_keys(existing)
            self.merge_log.append({
                "pid": existing.pid, "action": "created",
                "reason": match_reason or "new-identity",
                "conflict": conflict,
                "source": source, "locator": locator, "title": title, "doi": doi,
            })
        else:
            self.merge_log.append({
                "pid": existing.pid, "action": "merged",
                "reason": match_reason or "matched-existing",
                "source": source, "locator": locator, "title": title, "doi": doi,
            })

        p = existing
        if title or doi:
            p.unresolved = False
        if record.get("raw_reference") and not p.raw_reference:
            p.raw_reference = T.truncate(T.as_text(record["raw_reference"]), 600)
        if record.get("parse_rule") and not p.parse_rule:
            p.parse_rule = T.as_text(record["parse_rule"])
        # 字段补齐：已有值不被更差的值覆盖
        if doi and not p.doi:
            p.doi = doi
            self._by_doi.setdefault(doi, p.pid)
        if title and (not p.title or len(title) > len(p.title)):
            p.title = title
        if year and not p.year:
            p.year = year
        if authors and len(authors) > len(p.authors):
            p.authors = authors
        if arxiv and not p.arxiv:
            p.arxiv = arxiv
        pm = T.pmid(record.get("pmid") or record.get("pmcid") or "")
        if pm and not p.pmid:
            p.pmid = pm
        venue_raw = record.get("venue") or record.get("journal") or record.get("container_title") \
            or record.get("container-title") or record.get("host_venue") or ""
        venue = T.norm_venue(venue_raw)
        if venue and (not p.venue or len(venue) > len(p.venue)):
            p.venue = venue
        p.venue_kind = T.venue_kind(p.venue, p.raw_type)
        raw_type = T.as_text(record.get("type") or record.get("raw_type") or "")
        if raw_type and not p.raw_type:
            p.raw_type = raw_type
        abstract = T.clean_space(T.as_text(record.get("abstract") or record.get("summary") or ""))
        if abstract and len(abstract) > len(p.abstract):
            p.abstract = abstract
        kws = record.get("keywords") or record.get("concepts") or record.get("subjects") or []
        if isinstance(kws, list):
            for kw in kws:
                name = T.clean_space(T.as_text(kw.get("display_name") if isinstance(kw, dict) else kw))
                if name and name.lower() not in [k.lower() for k in p.keywords]:
                    p.keywords.append(name)
        url = T.as_text(record.get("url") or record.get("link") or "")
        if url and not p.url:
            p.url = url
        for key in ("cited_by_count", "is-referenced-by-count", "cited_by", "citation_count"):
            val = record.get(key)
            if isinstance(val, (int, float)):
                p.cited_by_count = max(p.cited_by_count or 0, int(val))
        for key in ("pmid", "pmcid", "openalex", "corpusid", "mag"):
            val = record.get(key)
            if val and not isinstance(val, (dict, list)):
                p.external_ids.setdefault(key, str(val))
        for label in labels:
            if label not in p.labels:
                p.labels.append(label)
        loc = {"source": source, "locator": locator, "field": "record"}
        if loc not in p.sources:
            p.sources.append(loc)
        # 字段补齐后再登记匹配键（首次创建时 title/doi 尚未写入）
        self._register_keys(p)
        kind = T.is_correction_like(p.title, p.raw_type)
        if kind and not any(f.get("kind") == kind for f in p.flags):
            p.flags.append({"kind": kind, "evidence": f"{source}:{locator}"})
        return p

    def get_or_stub(self, key: str, source: str, locator: str = "") -> Paper:
        """为一个只有 id 没有题录的引用目标建立 stub（明确标记 unresolved）。"""
        key = str(key).strip()
        pid = self._by_idlabel.get(key.lower())
        if pid:
            return self.papers[pid]
        doi = T.norm_doi(key)
        if doi and doi in self._by_doi:
            return self.papers[self._by_doi[doi]]
        p = Paper(pid=self._new_pid(), unresolved=True)
        if doi:
            p.doi = doi
        else:
            p.labels.append(key)
        p.sources.append({"source": source, "locator": locator, "field": "reference-target"})
        self.papers[p.pid] = p
        self._register_keys(p)
        return p

    def resolve_label(self, label: str) -> Paper | None:
        pid = self._by_idlabel.get(str(label).strip().lower())
        if pid:
            return self.papers[pid]
        doi = T.norm_doi(label)
        if doi and doi in self._by_doi:
            return self.papers[self._by_doi[doi]]
        return None

    # ---------------------------------------------------------- 去重 / 版本
    def duplicate_groups(self) -> list[dict]:
        """产出重复/版本/同名不同文组，只标记不删除。"""
        groups: list[dict] = []
        seen: set[frozenset] = set()

        def add_group(members, key, reason, confidence, version=False,
                      kind=None, action="marked_only", evidence=None, conflict=False):
            fs = frozenset(members)
            if len(members) < 2 or fs in seen:
                return None
            seen.add(fs)
            g = {
                "group_id": f"D{len(groups) + 1:03d}",
                "members": sorted(members),
                "member_titles": [self.papers[m].display for m in members if m in self.papers],
                "match_key": key,
                "reason": reason,
                "confidence": round(confidence, 3),
                "kind": kind or ("version_merge" if version else "duplicate"),
                "action": action,
                "merged_fields": self._merged_fields(members),
                "evidence_records": evidence or [],
                "conflict": conflict,
            }
            groups.append(g)
            return g

        papers = list(self.papers.values())
        # 0) 已判定的同名不同文（add() 阶段识别）
        conflict_pairs: set[frozenset] = set()
        for c in self.conflicts_detected:
            ex = c.get("existing_id")
            new_pid = None
            for p in papers:
                if p.doi and p.doi == c.get("new_doi"):
                    new_pid = p.pid
                    break
            if ex and new_pid:
                conflict_pairs.add(frozenset({ex, new_pid}))
                add_group([ex, new_pid], f"doi-mismatch:{c.get('existing_doi')}|{c.get('new_doi')}",
                          c.get("reason", "同名不同文"), 0.9, kind="same_title_different_work",
                          action="kept_separate", conflict=True,
                          evidence=[c.get("source", "")])
        # 1) 同 DOI
        by_doi: dict[str, list[str]] = {}
        for p in papers:
            if p.doi:
                by_doi.setdefault(p.doi, []).append(p.pid)
        for doi, members in by_doi.items():
            add_group(members, f"doi:{doi}", "DOI 完全一致（大小写/前缀已归一）", 1.0,
                      version=self._is_version_group(members))
        # 2) 同标题（排除已判同名不同文的对）
        by_title: dict[str, list[str]] = {}
        for p in papers:
            if p.title_key:
                by_title.setdefault(p.title_key, []).append(p.pid)
        for tk, members in by_title.items():
            if len(members) > 1 and all(frozenset({a, b}) in conflict_pairs
                                        for i, a in enumerate(members) for b in members[i + 1:]):
                continue
            add_group(members, f"title:{tk[:80]}", "标题归一化后一致", 0.95,
                      version=self._is_version_group(members))
        # 3) 版本对：标题前缀包含 + 版本后缀词，或高相似度 + 年份/作者相容
        for i, a in enumerate(papers):
            if not a.title or a.unresolved:
                continue
            for b in papers[i + 1:]:
                if not b.title or b.unresolved:
                    continue
                if frozenset({a.pid, b.pid}) in conflict_pairs:
                    continue
                if a.doi and b.doi and a.doi == b.doi:
                    continue
                sim = T.title_similarity(a.title, b.title)
                suffix = _version_suffix(a.title, b.title)
                same_author = bool(a.author_key and a.author_key == b.author_key)
                author_missing = not a.author_key or not b.author_key
                year_span = 0
                if a.year and b.year:
                    year_span = abs(int(a.year) - int(b.year))
                year_ok = year_span <= 2 or suffix
                if suffix or (sim >= 0.90 and year_ok and (same_author or author_missing)):
                    basis = ("标题互为版本变体（含 extended/preprint/erratum 等后缀）"
                             if suffix else f"标题相似度 {sim:.2f}")
                    add_group([a.pid, b.pid], "title-version",
                              f"{basis}；首作者 {'相同' if same_author else '缺失/不同'}，"
                              f"年份差 {year_span} 年"
                              + ("" if same_author else "（合并依据较弱，已记录 evidence）"),
                              max(sim, 0.8), version=True,
                              evidence=[f"{s.get('source')}:{s.get('locator','')}"
                                        for s in (a.sources[:1] + b.sources[:1])])
        # 4) add() 阶段的合并记录：同一 identity 吸收了多条不同来源/版本的记录
        merged_by_pid: dict[str, list[dict]] = {}
        for entry in self.merge_log:
            if entry.get("action") == "merged":
                merged_by_pid.setdefault(entry["pid"], []).append(entry)
        for pid, entries in merged_by_pid.items():
            locs = [f"{e.get('source')}:{e.get('locator')}" for e in entries
                    if e.get("locator")]
            if len({e.get("source", "") for e in entries}) < 1:
                continue
            reasons = {e.get("reason", "") for e in entries}
            self.merge_records.append({
                "identity_id": pid,
                "title": self.papers[pid].display,
                "absorbed_records": locs,
                "match_reasons": sorted(reasons),
                "note": "多条记录按标识符/标题归一合并为同一 identity（只合并记录，不删除来源）",
            })
        # 5) conflicts 汇总
        self.conflicts = [{
            "group_id": g["group_id"],
            "warning": g["reason"],
            "dois": sorted({self.papers[m].doi for m in g["members"] if self.papers[m].doi}),
            "years": sorted({self.papers[m].year for m in g["members"] if self.papers[m].year}),
            "first_authors": sorted({self.papers[m].author_key for m in g["members"]
                                     if self.papers[m].author_key}),
        } for g in groups if g.get("conflict")]
        return groups

    def _is_version_group(self, members: list[str]) -> bool:
        kinds = {self.papers[m].venue_kind for m in members}
        return len(kinds - {"unknown"}) > 1 or any(
            self.papers[m].arxiv for m in members
        )

    def _merged_fields(self, members: list[str]) -> dict:
        out: dict[str, list[str]] = {}
        for fieldname in ("doi", "title", "year", "venue", "arxiv"):
            vals = []
            for m in members:
                v = getattr(self.papers[m], fieldname, "")
                if v and v not in vals:
                    vals.append(v)
            if len(vals) > 1:
                out[fieldname] = vals
        return out


VERSION_WORDS = ("preprint", "extended", "accepted", "supplementary", "supplement",
                 "release", "update", "revision", "journal", "conference", "proceedings",
                 "erratum", "corrigendum", "retraction", "v1", "v2", "v3", "预印本",
                 "扩展版", "会议版", "期刊版")


def _version_suffix(title_a: str, title_b: str) -> bool:
    """判断两标题是否为“同一工作的版本变体”：一方是另一方的前缀/主体，另一方带版本词。"""
    a, b = T.norm_title(title_a), T.norm_title(title_b)
    if not a or not b:
        return False
    if a == b:
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if not long.startswith(short):
        return False
    rest = long[len(short):]
    if len(rest.strip()) > 60:
        return False
    return any(w in rest for w in VERSION_WORDS)
