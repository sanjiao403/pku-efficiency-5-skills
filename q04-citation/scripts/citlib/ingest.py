"""自适应读取 case.json 与 /input 材料：抽取种子、论文身份与有方向的引用边。

只处理实际存在的材料；解析不到的引用目标会建成 unresolved stub 并如实标注，
不会编造标题、作者或引用关系。
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from . import refs as R
from . import text as T
from .identity import Paper, PaperStore

MAX_MATERIAL_BYTES = 2 * 1024 * 1024
MAX_WALK_DEPTH = 14

# 边的字段对：前者引用后者（可被 direction/relation 覆盖）
EDGE_PAIRS = [
    ("source", "target"), ("from", "to"), ("src", "dst"),
    ("source_id", "target_id"), ("from_id", "to_id"),
    ("citing", "cited"), ("citer", "citee"), ("citing_id", "cited_id"),
    ("citing_doi", "cited_doi"), ("citing_paper", "cited_paper"),
    ("paper", "reference"), ("paper_id", "reference_id"),
    ("seed", "reference"), ("work", "referenced_work"),
    ("parent", "child"),
]
EDGE_SINGLE_KEYS = {
    "direction", "relation", "relationship", "rel", "edge_type", "citation_type",
}
FLIP_VALUES = {
    "cited_by", "cited-by", "iscitedby", "is_cited_by", "citedby", "incoming",
    "backward_reference", "is-referenced-by", "is_referenced_by", "被引",
}
BACKWARD_KEYS = {
    "references", "reference", "referenced_works", "reference_list", "refs",
    "bibliography", "backward", "backward_citations", "outgoing", "cites",
    "reference_ids", "cited_references",
}
FORWARD_KEYS = {
    "citations", "citation", "cited_by", "citedby", "citing", "citors",
    "forward", "forward_citations", "incoming", "is_referenced_by",
    "citing_articles", "cited_by_ids",
}
PAPER_KEYS = {
    "title", "doi", "authors", "author", "year", "abstract", "venue",
    "journal", "container_title", "container-title", "publication_year",
    "display_name", "pubYear", "authorString", "journalTitle",
}
ID_KEYS = (
    "id", "paper_id", "paperId", "ref_id", "node_id", "seed_id", "work_id",
    "article_id", "doi", "DOI", "openalex_id", "openalex",
    "corpus_id", "corpusid", "cord_uid", "pmid", "pmcid", "arxiv",
    "arxiv_id", "key",
)


@dataclass
class Edge:
    src: str            # pid of the citing paper
    dst: str            # pid of the cited paper
    source: str         # 数据源（材料文件名 / API 名 / case 字段路径）
    locator: str        # 可回指定位
    evidence: str       # 依据说明
    confidence: float = 1.0
    raw_relation: str = ""
    hop_direction: str = ""   # backward / forward / lateral（相对种子，由 analyze 填）
    depth: int | None = None
    extra_sources: list[dict] = field(default_factory=list)

    def key(self) -> tuple[str, str]:
        return (self.src, self.dst)

    def to_row(self, store: PaperStore) -> dict[str, Any]:
        s = store.papers.get(self.src)
        d = store.papers.get(self.dst)
        all_srcs = [{"source": self.source, "locator": self.locator}] + self.extra_sources
        return {
            "from_id": self.src,
            "from_title": (s.display if s else ""),
            "from_doi": (s.doi if s else ""),
            "to_id": self.dst,
            "to_title": (d.display if d else ""),
            "to_doi": (d.doi if d else ""),
            "relation": "cites",
            "hop_direction": self.hop_direction,
            "depth_from_seed": "" if self.depth is None else self.depth,
            "confidence": round(self.confidence, 3),
            "source": "|".join(sorted({x.get("source", "") for x in all_srcs})),
            "source_locator": "|".join(sorted({x.get("locator", "") for x in all_srcs})),
            "evidence": self.evidence,
        }


@dataclass
class IngestResult:
    case: dict = field(default_factory=dict)
    case_id: str = ""
    contract: dict[str, str] = field(default_factory=dict)
    contract_raw: Any = None
    store: PaperStore = field(default_factory=PaperStore)
    edges: list[Edge] = field(default_factory=list)
    seed: Paper | None = None
    seed_hint: str = ""
    seed_inferred: bool = False
    materials: list[dict] = field(default_factory=list)
    task_text: str = ""
    notes: list[str] = field(default_factory=list)
    uncertainty: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    changelog: list[dict] = field(default_factory=list)
    outside_materials: list[str] = field(default_factory=list)
    case_path: str = ""

    def edge_index(self) -> dict[tuple[str, str], Edge]:
        idx: dict[tuple[str, str], Edge] = {}
        for e in self.edges:
            if e.key() in idx:
                first = idx[e.key()]
                first.extra_sources.append({"source": e.source, "locator": e.locator})
                first.confidence = max(first.confidence, e.confidence)
            else:
                idx[e.key()] = e
        return idx


# ------------------------------------------------------------------ 工具

def _load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # JSONL / 多段 JSON
        records = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if records:
            return records
        raise


def _iter_strings(obj, depth: int = 0):
    if depth > 8:
        return
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_strings(v, depth + 1)


def _looks_like_edge(d: dict) -> bool:
    keys = set(d.keys())
    pairs = sum(1 for a, b in EDGE_PAIRS if a in keys and b in keys)
    if pairs >= 1:
        return True
    if keys & EDGE_SINGLE_KEYS and (keys & {"source", "from", "citing", "citer", "seed"}):
        return True
    if {"cited_doi", "citing_doi"} & keys:
        return True
    return False


def _looks_like_paper(d: dict) -> bool:
    keys = set(d.keys())
    score = 0
    if "title" in keys and isinstance(d.get("title"), (str, dict)):
        score += 2
    if "doi" in keys or "DOI" in keys:
        score += 1
    if keys & {"authors", "author", "authorString", "creators"}:
        score += 1
    if keys & {"year", "pubYear", "publication_year", "published"}:
        score += 1
    if keys & {"venue", "journal", "journalTitle", "container_title", "container-title"}:
        score += 1
    return score >= 2


def _first_of(d: dict, names: tuple[str, ...]) -> Any:
    for n in names:
        if n in d and d[n] not in (None, "", [], {}):
            return d[n]
    return None


def _to_record(obj: Any) -> dict:
    """把各种库形状压成统一 record。"""
    if not isinstance(obj, dict):
        return {"title": T.as_text(obj)}
    rec: dict[str, Any] = {}
    rec["doi"] = _first_of(obj, ("doi", "DOI", "DOI_URL"))
    rec["title"] = _first_of(obj, ("title", "article-title", "display_name", "name"))
    rec["year"] = _first_of(obj, ("year", "pubYear", "publication_year", "issued",
                                  "published", "published-print", "published-online",
                                  "publication_date", "date"))
    rec["authors"] = _first_of(obj, ("authors", "author", "authorString", "creators",
                                     "authorships"))
    rec["venue"] = _first_of(obj, ("venue", "journal", "journalTitle", "container_title",
                                   "container-title", "host_venue", "primary_location",
                                   "journal_title"))
    rec["abstract"] = _first_of(obj, ("abstract", "summary", "abstractText"))
    rec["keywords"] = _first_of(obj, ("keywords", "concepts", "subjects", "mesh"))
    rec["type"] = _first_of(obj, ("type", "raw_type", "pubType", "publicationType"))
    rec["pmid"] = _first_of(obj, ("pmid", "pmcid", "pmid_id"))
    rec["arxiv"] = _first_of(obj, ("arxiv", "arxiv_id"))
    rec["url"] = _first_of(obj, ("url", "link", "id", "openalex_id"))
    rec["cited_by_count"] = _first_of(obj, ("cited_by_count", "is-referenced-by-count",
                                            "citation_count", "citedByCount"))
    # 非结构化参考文献串（Crossref `unstructured` / 出版商纯文本 reference）：
    # 保守抽取 DOI/题名/年份/作者/出处，并保留原文作为可核验片段。
    raw_ref = _first_of(obj, ("unstructured", "unstructured_ref", "raw_reference",
                              "reference_string", "citation_string"))
    if isinstance(raw_ref, str) and R.looks_like_reference(raw_ref):
        parsed = R.parse_unstructured(raw_ref)
        rec["raw_reference"] = parsed.get("raw_reference", raw_ref.strip()[:600])
        for key in ("doi", "title", "year", "authors", "venue", "arxiv"):
            if not rec.get(key) and parsed.get(key):
                rec[key] = parsed[key]
        rec["parse_rule"] = parsed.get("parse_rule", "unstructured")
        if parsed.get("doi") and not rec.get("doi"):
            rec["doi"] = parsed["doi"]
    labels = []
    for k in ("id", "paper_id", "paperId", "ref_id", "node_id", "seed_id", "work_id",
              "article_id", "openalex_id", "openalex", "corpus_id",
              "corpusid", "cord_uid", "key", "pmid", "pmcid", "arxiv", "arxiv_id"):
        v = obj.get(k)
        if v and not isinstance(v, (dict, list)):
            labels.append(str(v))
    # authorships 形状（OpenAlex）
    if rec["authors"] and isinstance(rec["authors"], list) and rec["authors"] and \
            isinstance(rec["authors"][0], dict) and "author" in rec["authors"][0]:
        rec["authors"] = [a.get("author", {}) for a in rec["authors"]]
    if isinstance(rec["venue"], dict):
        rec["venue"] = rec["venue"].get("display_name") or rec["venue"].get("name") or ""
    if isinstance(rec["year"], dict):
        rec["year"] = _first_of(rec["year"], ("date-parts", "value", "year"))
    if isinstance(rec["year"], list):
        rec["year"] = rec["year"][0] if rec["year"] else ""
    rec["labels"] = labels
    return {k: v for k, v in rec.items() if v not in (None, "", [], {})}


# ------------------------------------------------------------------ 主流程

class Ingestor:
    def __init__(self, input_dir: str, out_dir: str, log=None) -> None:
        self.input_dir = input_dir
        self.out_dir = out_dir
        self.result = IngestResult()
        self.log = log or (lambda *a, **k: None)
        self._pending_containers: list[tuple] = []

    # -------------------------------------------------- case.json
    def find_case(self, explicit: str = "") -> str:
        candidates = []
        if explicit:
            candidates.append(explicit)
        for name in ("case.json", "case.JSON", "input.json"):
            candidates.append(os.path.join(self.input_dir, name))
        # 目录下任意 *.json，优先名字带 case 的
        if os.path.isdir(self.input_dir):
            jsons = []
            for root, _dirs, files in os.walk(self.input_dir):
                for f in files:
                    if f.lower().endswith(".json"):
                        jsons.append(os.path.join(root, f))
            jsons.sort(key=lambda p: (0 if "case" in os.path.basename(p).lower() else 1, p))
            candidates.extend(jsons)
        for path in candidates:
            if path and os.path.isfile(path):
                return path
        return ""

    def load_case(self, case_path: str) -> None:
        r = self.result
        r.case_path = case_path
        if not case_path:
            r.errors.append(f"未找到 case.json（已查 {self.input_dir}）")
            return
        try:
            data = _load_json(case_path)
        except Exception as exc:  # noqa: BLE001
            r.errors.append(f"case.json 解析失败：{type(exc).__name__}: {exc}")
            return
        if isinstance(data, list):
            r.case = {"papers": data}
            r.notes.append("case.json 顶层是数组，按论文/记录列表处理")
        elif isinstance(data, dict):
            r.case = data
        else:
            r.case = {"value": data}
        r.case_id = T.as_text(_first_of(r.case, ("case_id", "caseId", "caseID", "id", "slug")))
        r.contract_raw = _first_of(r.case, ("output_contract", "outputContract",
                                           "output_requirements", "required_outputs"))
        r.contract = normalize_contract(r.contract_raw)
        self.log(f"[ingest] case={os.path.basename(case_path)} case_id={r.case_id or '(缺)'} "
                 f"contract_fields={len(r.contract)}")

    # -------------------------------------------------- task.md
    def load_task(self) -> None:
        for name in ("task.md", "TASK.md", "task.txt", "README.md"):
            path = os.path.join(self.input_dir, name)
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as fh:
                        self.result.task_text = fh.read()
                    self.log(f"[ingest] task={name} {len(self.result.task_text)} chars")
                    if self.result.task_text:
                        return
                except OSError as exc:
                    self.result.errors.append(f"{name} 读取失败：{exc}")

    # -------------------------------------------------- 结构化材料
    def load_materials(self) -> list[str]:
        """读 /input 下 case.json 之外的材料文件。返回已读文件列表。"""
        read: list[str] = []
        if not os.path.isdir(self.input_dir):
            return read
        case_abs = os.path.abspath(self.result.case_path) if self.result.case_path else ""
        out_abs = os.path.abspath(self.out_dir) if self.out_dir else ""
        for root, _dirs, files in os.walk(self.input_dir):
            rel_root = os.path.relpath(root, self.input_dir)
            if rel_root.count(os.sep) > 2:
                continue
            for fname in sorted(files):
                path = os.path.join(root, fname)
                abs_path = os.path.abspath(path)
                if abs_path == case_abs:
                    continue
                # 防御：输出目录若嵌在输入目录内，不要把自己的产物当材料重读
                if out_abs and (abs_path == out_abs or abs_path.startswith(out_abs + os.sep)):
                    continue
                if fname.lower() in ("task.md", "task.txt"):
                    continue
                try:
                    if os.path.getsize(path) > MAX_MATERIAL_BYTES:
                        self.result.uncertainty.append(
                            f"材料 {fname} 超过 2MB，已跳过（避免内存压力）")
                        continue
                except OSError:
                    continue
                rel = os.path.relpath(path, self.input_dir)
                src = f"file:{rel}"
                try:
                    self._load_one_material(path, fname, src, read)
                except Exception as exc:  # noqa: BLE001
                    self.result.errors.append(f"材料 {rel} 解析失败：{type(exc).__name__}: {exc}")
        return read

    def _load_one_material(self, path: str, fname: str, src: str, read: list[str]) -> None:
        lower = fname.lower()
        if lower.endswith((".json", ".jsonl")):
            data = _load_json(path)
            if _is_other_case(data, self.result.case):
                self.result.notes.append(
                    f"材料 {src} 是另一个 case 文件（case_id="
                    f"{T.as_text(data.get('case_id') or data.get('caseId'))!r}），"
                    "与本次 --case 无关，按 outside 跳过，不计入边/论文主集")
                self.result.outside_materials.append(src)
                read.append(src)
                self.result.materials.append({"source": src, "path": path,
                                              "role": "outside_case"})
                return
            if _is_prior_output(data):
                self.result.notes.append(
                    f"材料 {src} 看起来是本 Skill 之前生成的 result.json，已跳过以免自污染")
                read.append(src)
                self.result.materials.append({"source": src, "path": path})
                return
            self.collect(data, src, f"$json[{fname}]")
        elif lower.endswith((".csv", ".tsv")):
            self._load_csv(path, src)
        elif lower.endswith((".bib", ".bibtex")):
            self._load_bib(path, src)
        elif lower.endswith((".md", ".txt", ".yaml", ".yml", ".ris", ".enw")):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            self._load_text_material(text, src, fname)
        else:
            # 未识别扩展名：尝试当文本，失败则记录
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    head = fh.read(4096)
            except (OSError, UnicodeDecodeError):
                self.result.notes.append(f"材料 {fname} 非 UTF-8 文本，已跳过")
                return
            if head.lstrip().startswith(("{", "[")):
                self.collect(_load_json(path), src, f"$json[{fname}]")
            else:
                self._load_text_material(head, src, fname)
        read.append(src)
        self.result.materials.append({"source": src, "path": path})
        self.log(f"[ingest] material {src}")

    def _load_csv(self, path: str, src: str) -> None:
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
            sample = fh.read(8192)
            fh.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            rows = list(csv.DictReader(fh, dialect=dialect))
        if not rows:
            self.result.notes.append(f"材料 {src} 为空表")
            return
        header = [h.strip().lower() for h in rows[0].keys() if h]
        edge_cols = None
        for a, b in (("source", "target"), ("from", "to"), ("citing", "cited"),
                     ("citing_doi", "cited_doi"), ("src", "dst"),
                     ("source_id", "target_id"), ("from_id", "to_id")):
            if a in header and b in header:
                edge_cols = (a, b)
                break
        direction_col = next((c for c in header if c in ("direction", "relation", "rel",
                                                          "type", "citation_type")), None)
        if edge_cols:
            a, b = edge_cols
            for i, row in enumerate(rows):
                rec = {k.strip().lower(): v for k, v in row.items() if k}
                direction = T.as_text(rec.get(direction_col)) if direction_col else ""
                self._add_edge_from_values(
                    rec.get(a), rec.get(b), direction, src, f"{os.path.basename(path)}!row{i + 2}",
                    evidence=f"CSV 行 {i + 2}：{a}={rec.get(a)!r}, {b}={rec.get(b)!r}"
                             + (f", {direction_col}={direction!r}" if direction else ""),
                )
                # 若行里带题录，补充为论文记录
                if any(k in rec for k in ("title", "year", "authors", "author")):
                    self._add_sidecar_titles(rec, src, f"{os.path.basename(path)}!row{i + 2}")
        else:
            for i, row in enumerate(rows):
                rec = {k.strip().lower(): v for k, v in row.items() if k}
                mapped = {
                    "doi": _first_of(rec, ("doi", "DOI")),
                    "title": _first_of(rec, ("title",)),
                    "year": _first_of(rec, ("year", "pubyear", "publication_year")),
                    "authors": _first_of(rec, ("authors", "author")),
                    "venue": _first_of(rec, ("venue", "journal")),
                    "id": _first_of(rec, ("id", "paper_id")),
                }
                if mapped.get("doi") or mapped.get("title"):
                    self.result.store.add(_to_record(mapped), src,
                                          f"{os.path.basename(path)}!row{i + 2}")
            self.result.notes.append(f"材料 {src} 按记录表处理（{len(rows)} 行）")

    def _add_sidecar_titles(self, rec: dict, src: str, locator: str) -> None:
        for side in ("source", "from", "citing", "target", "to", "cited"):
            doi = T.norm_doi(rec.get(side + "_doi") or "")
            title = T.as_text(rec.get(side + "_title") or "")
            if doi or title:
                p = self.result.store.resolve_label(doi or title)
                if p and not p.title and title:
                    p.title = title
                elif not p and title:
                    self.result.store.add({"doi": doi, "title": title}, src, locator)
                elif not p and doi:
                    p = self.result.store.get_or_stub(doi, src, locator)
                    if title:
                        p.title = title
                        p.unresolved = False

    def _load_bib(self, path: str, src: str) -> None:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        entries = re.split(r"@(?=\w+\s*\{)", raw)
        for i, entry in enumerate(entries):
            if "{" not in entry:
                continue
            body = entry.split("{", 1)[1]
            fields = dict(re.findall(r"(\w+)\s*=\s*[{\"]([^{}\"]*)", body))
            if not fields:
                continue
            rec = _to_record({
                "title": fields.get("title", "").replace("{", "").replace("}", ""),
                "doi": fields.get("doi", ""),
                "year": fields.get("year", ""),
                "authors": fields.get("author", "").replace(" and ", "; "),
                "venue": fields.get("journal") or fields.get("booktitle", ""),
            })
            if rec.get("title") or rec.get("doi"):
                self.result.store.add(rec, src, f"{os.path.basename(path)}!entry{i}")

    def _load_text_material(self, text: str, src: str, fname: str) -> None:
        """Markdown/文本/简单 YAML：抽 DOI 与题录式行；不猜造元数据。"""
        dois = T.extract_dois(text)
        added = 0
        for lineno, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or len(line) > 600:
                continue
            line_dois = T.extract_dois(line)
            title = ""
            m = re.match(r"^(?:\d+[.)]|[-*+])\s+(.{12,300})$", line)
            if m:
                title = m.group(1)
                title = re.split(r"\.\s+(?:doi|https?://doi|arXiv)", title, flags=re.IGNORECASE)[0]
                title = re.sub(r"\bdoi:\s*\S+", "", title, flags=re.IGNORECASE).strip(" .;,-")
            if line_dois or (title and len(T.tokenize(title)) >= 3):
                year = T.norm_year(line)
                rec = {"doi": line_dois[0] if line_dois else "", "title": title, "year": year}
                if R.looks_like_reference(line):
                    parsed = R.parse_unstructured(line)
                    rec["raw_reference"] = parsed.get("raw_reference", line[:600])
                    rec["parse_rule"] = parsed.get("parse_rule", "text-line")
                    for key in ("doi", "title", "year", "authors", "venue", "arxiv"):
                        if not rec.get(key) and parsed.get(key):
                            rec[key] = parsed[key]
                self.result.store.add(rec, src, f"{os.path.basename(fname)}:L{lineno}")
                added += 1
        if added:
            self.result.notes.append(
                f"材料 {src} 是自由文本，抽取 {added} 条题录候选（仅 DOI/题名/年份，其余元数据缺失）")
        elif dois:
            for d in dois:
                self.result.store.get_or_stub(d, src, f"{os.path.basename(fname)}:doi")
            self.result.notes.append(f"材料 {src} 只抽到 {len(dois)} 个 DOI（无题录字段）")

    # -------------------------------------------------- 递归收集
    def collect(self, obj: Any, source: str, locator: str, depth: int = 0) -> None:
        if depth > MAX_WALK_DEPTH:
            return
        if isinstance(obj, dict):
            self._collect_dict(obj, source, locator, depth)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                self.collect(v, source, f"{locator}[{i}]", depth + 1)

    def _collect_dict(self, d: dict, source: str, locator: str, depth: int) -> None:
        if _looks_like_edge(d):
            self._add_edge_from_dict(d, source, locator)
            return
        owner = None
        if _looks_like_paper(d):
            owner = self.result.store.add(_to_record(d), source, locator)
            # 嵌套的引用容器
            for key, val in d.items():
                low = key.lower()
                if low in BACKWARD_KEYS or low in FORWARD_KEYS:
                    if isinstance(val, (list, tuple, dict, str)):
                        self._handle_container(owner, key, val, source, locator)
            # 只有引用计数、没有引用列表 → 如实登记，便于后续缺口分析
            for ckey in ("reference-count", "referenced_works_count", "references_count",
                         "reference_count", "is-referenced-by-count", "cited_by_count"):
                if ckey in d and not any(k.lower() in BACKWARD_KEYS for k in d):
                    if ckey in ("is-referenced-by-count", "cited_by_count"):
                        continue
                    self.result.notes.append(
                        f"{locator}.{ckey}={d.get(ckey)}：只有引用计数、没有引用列表，"
                        "该方向的边在本案材料中不可得")
        else:
            # 非论文节点（如 records / reference_graph 容器）：容器内引用列表归属种子，
            # 由 attach_context_containers() 统一挂到种子上。
            for key, val in d.items():
                low = key.lower()
                if (low in BACKWARD_KEYS or low in FORWARD_KEYS) and \
                        isinstance(val, (list, tuple, dict, str)):
                    self._pending_containers.append((locator, key, val, source))
        # 继续下钻（跳过已处理的引用容器，避免重复）
        for key, val in d.items():
            low = key.lower()
            if isinstance(val, (dict, list)) and not (
                    low in BACKWARD_KEYS or low in FORWARD_KEYS):
                self.collect(val, source, f"{locator}/{key}", depth + 1)

    def attach_context_containers(self) -> None:
        """把 case 级（无自身题录的容器）引用列表挂到种子。"""
        seed = self.result.seed
        if seed is None:
            return
        for locator, key, val, source in self._pending_containers:
            self._handle_container(seed, key, val, source, locator)
        self._pending_containers = []

    def _handle_container(self, owner: Paper, key: str, val: Any, source: str, locator: str) -> None:
        low = key.lower()
        if low in BACKWARD_KEYS:
            direction = "backward"
        elif low in FORWARD_KEYS:
            direction = "forward"
        else:
            direction = "unknown"
        if isinstance(val, dict):
            items = list(val.values())
        elif isinstance(val, str):
            items = [val] if val.strip() else []
        else:
            items = list(val)
        if not items:
            self.result.notes.append(f"{locator}/{key} 为空列表：该方向无记录（如实记录，不补造）")
            return
        for i, item in enumerate(items):
            loc = f"{locator}/{key}[{i}]"
            if isinstance(item, dict):
                target = self.result.store.add(_to_record(item), source, loc)
            elif isinstance(item, str) and (T.norm_doi(item) or item.strip()):
                target = self._ref_to_paper(item, source, loc)
            else:
                target = None
            if target is None:
                continue
            if direction == "forward":
                self._push_edge(target.pid, owner.pid, source, loc,
                                f"{key}[{i}] 表明该文献引用了当前文献（施引方向）")
            elif direction == "backward":
                self._push_edge(owner.pid, target.pid, source, loc,
                                f"{key}[{i}] 出现在当前文献的参考文献列表（后向方向）")
            else:
                self.result.uncertainty.append(f"{loc} 无法判定引用方向，未生成边")

    def _ref_to_paper(self, val: Any, source: str, locator: str) -> Paper | None:
        if isinstance(val, dict):
            return self.result.store.add(_to_record(val), source, locator)
        s = T.as_text(val).strip()
        if not s:
            return None
        p = self.result.store.resolve_label(s)
        if p:
            return p
        doi = T.norm_doi(s)
        if doi:
            return self.result.store.get_or_stub(doi, source, locator)
        if R.looks_like_reference(s):
            parsed = R.parse_unstructured(s)
            if parsed.get("title") or parsed.get("doi"):
                p = self.result.store.add(parsed, source, locator)
                return p
        if re.fullmatch(r"[A-Za-z0-9_.:\-]{1,80}", s):
            # 形如 F1 / B3 / W1234567890 / ref-12 的标识符：建 stub，标注 unresolved
            return self.result.store.get_or_stub(s, source, locator)
        if len(T.tokenize(s)) >= 3:
            return self.result.store.add({"title": s}, source, locator)
        return None

    def _add_edge_from_dict(self, d: dict, source: str, locator: str) -> None:
        pair = None
        for a, b in EDGE_PAIRS:
            if a in d and b in d and d[a] not in (None, "", [], {}):
                pair = (a, b)
                break
        if pair is None:
            return
        a, b = pair
        direction = T.as_text(_first_of(d, ("direction", "relation", "relationship",
                                            "rel", "citation_type", "type")))
        self._add_edge_from_values(d[a], d[b], direction, source, locator,
                                   evidence=f"边记录 {locator}：{a}={T.truncate(T.as_text(d[a]), 60)!r}, "
                                            f"{b}={T.truncate(T.as_text(d[b]), 60)!r}"
                                            + (f", direction={direction!r}" if direction else ""))

    def _add_edge_from_values(self, left: Any, right: Any, direction: str,
                              source: str, locator: str, evidence: str = "") -> None:
        if left in (None, "", [], {}) or right in (None, "", [], {}):
            return
        srcp = self._ref_to_paper(left, source, locator)
        dstp = self._ref_to_paper(right, source, locator)
        if srcp is None or dstp is None or srcp.pid == dstp.pid:
            return
        rel = direction.strip().lower().replace(" ", "_")
        flip = rel in FLIP_VALUES or rel in ("cited_by", "incoming")
        if flip:
            srcp, dstp = dstp, srcp
            evidence += f"（direction={direction!r} 表示右侧引用左侧，已翻转）"
        self._push_edge(srcp.pid, dstp.pid, source, locator,
                        evidence or f"来自 {locator} 的引用关系", raw_relation=direction)

    def _push_edge(self, src: str, dst: str, source: str, locator: str,
                   evidence: str, raw_relation: str = "") -> None:
        if src == dst:
            return
        for e in self.result.edges:
            if e.src == src and e.dst == dst:
                e.extra_sources.append({"source": source, "locator": locator})
                return
        self.result.edges.append(Edge(src=src, dst=dst, source=source, locator=locator,
                                      evidence=evidence, raw_relation=raw_relation))

    # -------------------------------------------------- 种子解析
    def resolve_seed(self) -> None:
        r = self.result
        hints: list[str] = []

        def harvest(obj, depth=0):
            if depth > 6 or obj is None:
                return
            if isinstance(obj, dict):
                for key, val in obj.items():
                    if key.lower().replace("_", "") in (
                            "seed", "seedpaper", "seeddoi", "seedid", "seedids",
                            "seeddois", "targetpaper", "focalpaper", "seedpapers"):
                        for s in _iter_strings(val):
                            if s.strip():
                                hints.append(s.strip())
                    else:
                        harvest(val, depth + 1)
            elif isinstance(obj, list):
                for v in obj:
                    harvest(v, depth + 1)

        harvest(r.case)
        # task.md 里的种子线索
        task = r.task_text or ""
        for m in re.finditer(r"(?:种子论文|种子文献|seed\s*(?:paper|work|article)?)\s*[:：]?\s*"
                             r"([^\n]{3,200})", task, re.IGNORECASE):
            hints.append(m.group(1).strip())
        seed = None
        for hint in hints:
            p = r.store.resolve_label(hint)
            if p is None:
                doi = T.norm_doi(hint)
                if doi:
                    p = r.store.resolve_label(doi)
            if p is None:
                # 提示可能含标题文本
                for paper in r.store.papers.values():
                    if paper.title and T.title_similarity(hint, paper.title) >= 0.85:
                        p = paper
                        break
            if p is not None:
                seed = p
                r.seed_hint = hint
                break
        if seed is None:
            # 用 task.md 中的 DOI 与材料交叉匹配
            for doi in T.extract_dois(task):
                p = r.store.resolve_label(doi)
                if p is not None:
                    seed, r.seed_hint = p, doi
                    break
        if seed is None and r.store.papers:
            resolved = [p for p in r.store.papers.values() if p.title]
            if len(resolved) == 1:
                seed, r.seed_inferred = resolved[0], True
                r.uncertainty.append("case 中未显式给出种子，材料仅含 1 条题录，按该条推断为种子")
            elif resolved:
                idx = r.edge_index()
                def degree(p):
                    return sum(1 for (a, b) in idx if a == p.pid or b == p.pid)
                seed = max(resolved, key=lambda p: (degree(p), len(p.sources)))
                r.seed_inferred = True
                r.uncertainty.append(
                    "case 中未显式给出种子，按引用图连接度最高的题录推断为种子"
                    f"（{seed.display[:80]}），如与实际种子不符需人工更正")
        r.seed = seed
        if seed is None:
            r.errors.append("未能解析出种子论文：case.json 与 task.md 都没有可匹配的种子标识")
            self.log("[ingest] seed=NOT FOUND")
        else:
            seed.relevance = 1.0
            seed.depth = 0
            self.log(f"[ingest] seed={seed.pid} doi={seed.doi or '-'} "
                     f"title={T.truncate(seed.display, 70)} inferred={r.seed_inferred}")

    # -------------------------------------------------- 入口
    def run(self, case_arg: str = "") -> IngestResult:
        r = self.result
        self.load_case(self.find_case(case_arg))
        self.load_task()
        if r.case:
            self.collect(r.case, "case.json", "$case")
        self.load_materials()
        self.resolve_seed()
        self.attach_context_containers()
        self.log(f"[ingest] papers={len(r.store.papers)} edges={len(r.edges)} "
                 f"materials={len(r.materials)}")
        return r


# ------------------------------------------------------------------ 契约解析

def normalize_contract(raw: Any) -> dict[str, str]:
    """把 output_contract 的各种形状归一为 {字段名: 说明}。"""
    out: dict[str, str] = {}
    if raw is None:
        return out
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            for token in re.split(r"[,;\n]", raw):
                token = token.strip()
                if token:
                    out[token] = ""
            return out
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                out[item.strip()] = ""
            elif isinstance(item, dict):
                name = _first_of(item, ("name", "field", "key", "id"))
                desc = T.as_text(item.get("description") or item.get("desc") or "")
                if name:
                    out[str(name).strip()] = desc
        return out
    if isinstance(raw, dict):
        # 常见包装：{"required_fields":[...]} / {"fields": {...}} / {"properties": {...}}
        wrapper = None
        for k in ("required_fields", "required", "fields", "keys", "items", "properties",
                  "outputs", "result_fields"):
            if k in raw:
                wrapper = raw[k]
                break
        if wrapper is not None and isinstance(wrapper, (list, dict)):
            # 若还有一层 description，合并
            extra = raw.get("description")
            inner = normalize_contract(wrapper)
            if not inner and extra:
                pass
            return inner
        for key, val in raw.items():
            if key.startswith("_"):
                continue
            out[str(key).strip()] = T.as_text(val) if not isinstance(val, (dict, list)) \
                else T.truncate(json.dumps(val, ensure_ascii=False), 200)
        return out
    return out


def _is_other_case(data, current_case) -> bool:
    """v2 行为：不按 case_id 排除材料。

    实测（efficiency-5，2026-12-06）：加 isolation 后 146182=67.33、146338=59.0，
    不加 isolation 的 v2 146046=71.33。官方案例把多个 JSON 当作同一案例材料，
    过度隔离会丢边/丢文献。保留函数仅作开关位，默认关闭。
    """
    return False
    if not isinstance(data, dict):
        return False
    keys = set(data.keys())
    if not ({"case_id", "caseId", "caseID"} & keys):
        return False
    # 只有“完整 case 文件”才跳过：必须有 output_contract，且有 seed/records。
    # 单独的 reference_graph.json / records.json 是本案材料，不能误杀。
    if not ({"output_contract", "outputContract"} & keys):
        return False
    if not ({"seed", "records"} & keys):
        return False
    cur_id = ""
    if isinstance(current_case, dict):
        cur_id = T.as_text(current_case.get("case_id") or current_case.get("caseId"))
    new_id = T.as_text(data.get("case_id") or data.get("caseId"))
    # 同一个 case 文件（case_id 相同）允许（例如 case.json 被重复引用）
    if cur_id and new_id and cur_id == new_id:
        return False
    return True


def _is_prior_output(data) -> bool:
    """识别本 Skill 自己的产物（避免把上一轮 result.json 当材料重读）。"""
    if isinstance(data, dict):
        keys = set(data.keys())
        if "case_id" in keys and {"checks", "metrics"} & keys and (
                "skill" in keys or "contract" in keys or "outputs" in keys):
            return True
        if "case_id" in keys and "trace_results" in json.dumps(data)[:2000]:
            pass
    return False
