#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_core —— 学术文献检索 Skill 的公共基础库（纯标准库）。

职责：
  * 文本归一化（Unicode NFKC、空白折叠、CJK 感知分词）
  * 标识符/年份/标题/作者/期刊 的规范化与校验
  * DOI / 引文 / 参考文献行 的抽取
  * PDF 文本尽力抽取（pdftotext 优先，否则纯 zlib+内容流解析）
  * CSV / JSON / JSONL / Markdown / BibTeX / RIS / XML 的材料读取
  * case.json 的“形状自适应”归一化（多种可能的字段命名）
  * output_contract 的解析与字段对齐

设计原则：只处理真实读到的东西；无法判断时返回 None 并在 notes 中留痕，
绝不凭空生成文献、年份、DOI 或作者。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
import zlib
from datetime import datetime, timezone

VERSION = "1.1.0"

# --------------------------------------------------------------------------
# 文本工具
# --------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_ALNUM_RE = re.compile(r"[0-9a-z\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def norm_space(s) -> str:
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    return _WS_RE.sub(" ", s.replace("\u00a0", " ")).strip()


def norm_text(s) -> str:
    """NFKC + 空白折叠 + 小写，用于匹配。"""
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    return _WS_RE.sub(" ", unicodedata.normalize("NFKC", s)).strip().lower()


def key_text(s) -> str:
    """仅保留字母数字（含 CJK），用于标题指纹与模糊比较。"""
    return "".join(_ALNUM_RE.findall(norm_text(s)))


def has_cjk(s: str) -> bool:
    return bool(_CJK_RE.search(s or ""))


def tokenize(s: str):
    """CJK 感知分词：拉丁按词，CJK 按单字 + 二元组。"""
    t = norm_text(s)
    toks = []
    for run in _ALNUM_RE.findall(t):
        if _CJK_RE.search(run):
            chars = list(run)
            toks.extend(chars)
            toks.extend(run[i : i + 2] for i in range(len(run) - 1))
            toks.append(run)
        else:
            toks.append(run)
    return [x for x in toks if x]


def jaccard(a: str, b: str) -> float:
    sa, sb = set(tokenize(a)), set(tokenize(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


# --------------------------------------------------------------------------
# 标识符 / 年份 / 作者
# --------------------------------------------------------------------------

_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>()\[\]{},;]+", re.I)
_DOI_PREFIX_RE = re.compile(r"^\s*(?:doi\s*:\s*)?(?:https?://)?(?:dx\.)?(?:doi\.org/)?", re.I)
_YEAR_RE = re.compile(r"(?<!\d)(1[5-9]\d{2}|20\d{2}|21\d{2})(?!\d)")
_PMID_RE = re.compile(r"(?:pmid\s*[:=]?\s*)(\d{4,9})", re.I)


def normalize_doi(raw) -> str:
    """规范化 DOI；无效返回空串。"""
    if raw is None:
        return ""
    s = norm_space(str(raw))
    if not s:
        return ""
    s = _DOI_PREFIX_RE.sub("", s)
    s = s.strip().strip(".,;:)")
    m = _DOI_RE.search(s)
    if not m:
        return ""
    doi = m.group(0).rstrip(".,;:)")
    return doi.lower()


def is_valid_doi(doi: str) -> bool:
    return bool(doi) and bool(re.fullmatch(r"10\.\d{4,9}/\S+", doi))


def extract_dois(text: str):
    out = []
    for m in _DOI_RE.finditer(text or ""):
        d = normalize_doi(m.group(0))
        if d and d not in out:
            out.append(d)
    return out


def normalize_year(raw):
    """返回 (year:int|None, note:str)。"""
    if raw is None or raw == "":
        return None, "missing"
    s = norm_space(str(raw))
    m = _YEAR_RE.search(s)
    if not m:
        return None, "unparsable"
    y = int(m.group(1))
    if y < 1500 or y > 2200:
        return None, "out_of_range"
    return y, "ok"


def normalize_title(raw) -> str:
    s = norm_space(unicodedata.normalize("NFKC", str(raw or "")))
    s = s.strip().strip("\"“”'‘’")
    s = re.sub(r"\s*\.\s*$", "", s)
    return s


def _split_authors(raw):
    if raw is None:
        return []
    if isinstance(raw, list):
        out = []
        for a in raw:
            if isinstance(a, dict):
                nm = a.get("name") or a.get("family") or a.get("literal") or ""
                if a.get("given") and a.get("family"):
                    nm = f"{a.get('given')} {a.get('family')}"
                if nm:
                    out.append(norm_space(nm))
            elif a:
                out.append(norm_space(str(a)))
        return [x for x in out if x]
    s = norm_space(str(raw))
    if not s:
        return []
    if has_cjk(s):
        return [x.strip() for x in re.split(r"[、,，;；]", s) if x.strip()]
    parts = re.split(r"\s*(?:;|\band\b|&)\s*", s)
    return [p.strip() for p in parts if p.strip()]


def normalize_authors(raw):
    authors = _split_authors(raw)
    cleaned = []
    for a in authors:
        a = re.sub(r"^\d+[\.\)]\s*", "", a).strip()
        if a and a.lower() not in {"et al", "et al.", "others", "anonymous"}:
            cleaned.append(a)
    return cleaned


# --------------------------------------------------------------------------
# 参考文献行抽取（Markdown / 纯文本 / PDF 文本）
# --------------------------------------------------------------------------

_REF_LINE_HINT = re.compile(
    r"(?:\b(19|20)\d{2}[a-z]?\b|doi|https?://|\bjournal\b|\bproceedings\b|\bvol\.?\b|\bpp\.?\b)",
    re.I,
)


def looks_like_reference(line: str) -> bool:
    s = norm_space(line)
    if len(s) < 30 or len(s) > 600:
        return False
    if s.startswith((">", "|", "#")):
        return False
    if _REF_LINE_HINT.search(s) and (s.count(",") >= 1 or has_cjk(s) or "," in s):
        return True
    return bool(extract_dois(s)) and len(s) >= 25


_VENUE_TAIL_RE = re.compile(
    r",?\s*(?:arXiv(?:\s+preprint)?|bioRxiv|medRxiv|preprint|Journal of\b|Nature\b|Science\b|Cell\b|"
    r"The Lancet\b|PLOS\b|PLoS\b|Proceedings of\b|Transactions on\b|Reviews? of\b|International Journal\b|"
    r"Frontiers in\b|BMC\b|IEEE\b|ACM\b)\b.*$",
    re.I,
)


def strip_venue_from_title(title: str) -> str:
    """从引文行误并入标题的期刊/预印本尾巴上剥离期刊名（保守：只匹配期刊特征词）。"""
    t = norm_space(title)
    if not t:
        return t
    m = _VENUE_TAIL_RE.search(t)
    if m and m.start() >= 12:
        t = t[: m.start()].rstrip(" ,;.")
    # 结尾的 "2019-2024" / 单独年份也是引文残留
    t = re.sub(r"[,\s]+(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?\s*$", "", t).rstrip(" ,;.")
    return norm_space(t)


def parse_reference_line(line: str, source_locator: str, source_type: str):
    """从一行参考文献文本里尽力抽取标题/作者/年份/期刊/DOI。"""
    s = norm_space(line)
    if not s:
        return None
    doi = (extract_dois(s) or [""])[0]
    year, _ = normalize_year(s)
    # 去掉 DOI / URL 后按 "作者. (年). 标题. 期刊." 切段
    body = re.sub(r"(?:https?://\S+|doi:\s*\S+|10\.\d{4,9}/\S+)", " ", s, flags=re.I)
    body = norm_space(body)
    segments = [seg.strip(" .;") for seg in re.split(r"\.\s+", body) if seg.strip(" .;")]
    title = ""
    venue = ""
    authors_raw = ""
    for seg in segments:
        if not title and len(seg) >= 15 and not re.fullmatch(r"[A-Za-z .,&'-]{1,60}", seg):
            title = seg
            continue
        if not title and len(seg) >= 25:
            title = seg
    if not title:
        return None
    # 标题目录前的一段通常是作者
    idx = body.find(title)
    if idx > 0:
        authors_raw = body[:idx]
    if len(segments) >= 2:
        for seg in segments:
            if title in seg:
                continue
            if re.search(r"(journal|review|proceedings|transactions|letters|nature|science|cell|lancet|plos|arxiv|biorxiv)", seg, re.I):
                venue = seg
                break
        if not venue:
            for seg in reversed(segments):
                if title not in seg and len(seg) >= 4 and not _YEAR_RE.search(seg):
                    venue = seg
                    break
    return {
        "title": strip_venue_from_title(normalize_title(title)),
        "authors": normalize_authors(authors_raw),
        "year": year,
        "venue": norm_space(venue),
        "doi": doi,
        "source": {"source_type": source_type, "locator": source_locator},
    }


def parse_bibtex(text: str, source_locator: str, source_type: str):
    out = []
    for i, m in enumerate(re.finditer(r"@(\w+)\s*\{\s*([^,]*),", text or "")):
        entry = m.group(0)
        start = m.end()
        depth = 1
        j = start
        while j < len(text) and depth > 0:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
            j += 1
        body = text[start:j]
        fields = {}
        for fm in re.finditer(r"(\w+)\s*=\s*\{([^{}]*)\}", body, re.S):
            fields[fm.group(1).lower()] = norm_space(fm.group(2))
        for fm in re.finditer(r"(\w+)\s*=\s*\"([^\"]*)\"", body, re.S):
            fields.setdefault(fm.group(1).lower(), norm_space(fm.group(2)))
        title = fields.get("title") or fields.get("booktitle") or ""
        if not title:
            continue
        year, _ = normalize_year(fields.get("year"))
        out.append(
            {
                "title": normalize_title(title),
                "authors": normalize_authors(fields.get("author")),
                "year": year,
                "venue": norm_space(fields.get("journal") or fields.get("booktitle") or fields.get("publisher") or ""),
                "doi": normalize_doi(fields.get("doi")),
                "abstract": norm_space(fields.get("abstract")),
                "source": {"source_type": source_type, "locator": f"{source_locator}#entry={i}"},
            }
        )
    return out


def parse_ris(text: str, source_locator: str, source_type: str):
    out = []
    cur = {}
    idx = 0
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r")
        m = re.match(r"^([A-Z][A-Z0-9])\s{0,2}-\s?(.*)$", line)
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {}
        elif tag == "ER":
            if cur.get("title"):
                out.append(cur)
                cur = {}
        elif tag == "TI" or tag == "T1":
            cur.setdefault("title", val)
        elif tag in ("AU", "A1"):
            cur.setdefault("authors", []).append(val)
        elif tag in ("PY", "Y1", "DA"):
            cur.setdefault("year_raw", val)
        elif tag in ("JO", "JF", "T2", "JA"):
            cur.setdefault("venue", val)
        elif tag == "DO":
            cur.setdefault("doi", val)
        elif tag in ("AB", "N2"):
            cur.setdefault("abstract", val)
    if cur.get("title"):
        out.append(cur)
    res = []
    for r in out:
        year, _ = normalize_year(r.get("year_raw"))
        res.append(
            {
                "title": normalize_title(r.get("title")),
                "authors": normalize_authors(r.get("authors")),
                "year": year,
                "venue": norm_space(r.get("venue")),
                "doi": normalize_doi(r.get("doi")),
                "abstract": norm_space(r.get("abstract")),
                "source": {"source_type": source_type, "locator": f"{source_locator}#ris={idx}"},
            }
        )
        idx += 1
    return res


# --------------------------------------------------------------------------
# PDF 文本尽力抽取
# --------------------------------------------------------------------------

_PDF_STR = r"\((?:\\.|[^\\()])*\)"
_PDF_HEX = r"<[0-9A-Fa-f\s]*>"


def _pdf_unescape(s: str) -> str:
    s = s[1:-1]
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            mapping = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "(": "(", ")": ")", "\\": "\\"}
            if n in mapping:
                out.append(mapping[n])
                i += 2
                continue
            if n.isdigit():
                oct_digits = ""
                k = i + 1
                while k < len(s) and len(oct_digits) < 3 and s[k].isdigit():
                    oct_digits += s[k]
                    k += 1
                try:
                    out.append(chr(int(oct_digits, 8)))
                except ValueError:
                    pass
                i = k
                continue
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _decode_pdf_string(tok: str) -> str:
    if tok.startswith("<"):
        hexs = re.sub(r"[^0-9A-Fa-f]", "", tok)
        if len(hexs) % 2:
            hexs += "0"
        try:
            b = bytes.fromhex(hexs)
        except ValueError:
            return ""
        for enc in ("utf-16-be", "utf-8", "latin-1"):
            try:
                t = b.decode(enc)
                if t:
                    return t
            except UnicodeDecodeError:
                continue
        return ""
    return _pdf_unescape(tok)


def _extract_text_ops(content: bytes) -> str:
    try:
        text = content.decode("latin-1")
    except Exception:
        return ""
    out = []
    line = []
    for m in re.finditer(
        r"(" + _PDF_STR + r"|" + _PDF_HEX + r")\s*(Tj|TJ|')|(\[(?:[^\[\]\\]|\\.)*\])\s*TJ|(T\*|Td|TD|ET)",
        text,
    ):
        if m.group(1) is not None:
            line.append(_decode_pdf_string(m.group(1)))
            if m.group(2) == "'":
                out.append("".join(line))
                line = []
        elif m.group(3) is not None:
            arr = m.group(3)
            for sm in re.finditer(_PDF_STR + r"|" + _PDF_HEX, arr):
                line.append(_decode_pdf_string(sm.group(0)))
        else:
            if line:
                out.append("".join(line))
                line = []
    if line:
        out.append("".join(line))
    return "\n".join(out)


def pdf_text(path: str, max_bytes: int = 25 * 1024 * 1024):
    """返回 (text, method, note)。尽力而为，失败不抛异常。"""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return "", "none", f"stat failed: {e}"
    if size > max_bytes:
        return "", "none", f"pdf too large ({size} bytes > {max_bytes})"
    # 1) 系统 pdftotext
    for exe in ("pdftotext",):
        try:
            p = subprocess.run(
                [exe, "-layout", "-enc", "UTF-8", path, "-"],
                capture_output=True,
                timeout=30,
            )
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.decode("utf-8", "replace"), "pdftotext", ""
        except (OSError, subprocess.SubprocessError):
            pass
    # 2) 纯标准库解析内容流
    try:
        data = open(path, "rb").read()
    except OSError as e:
        return "", "none", f"read failed: {e}"
    chunks = []
    n_streams = 0
    for m in re.finditer(rb"stream\r?\n", data):
        start = m.end()
        end = data.find(b"endstream", start)
        if end < 0:
            continue
        raw = data[start:end]
        n_streams += 1
        candidates = [raw]
        try:
            candidates.insert(0, zlib.decompress(raw))
        except zlib.error:
            try:
                candidates.insert(0, zlib.decompressobj().decompress(raw))
            except zlib.error:
                pass
        for blob in candidates:
            if b"Tj" in blob or b"TJ" in blob:
                t = _extract_text_ops(blob)
                if t.strip():
                    chunks.append(t)
                break
    text = "\n".join(chunks)
    if text.strip():
        return text, "stdlib-zlib", ""
    return "", "none", f"no extractable text ({n_streams} streams scanned)"


# --------------------------------------------------------------------------
# 材料读取
# --------------------------------------------------------------------------

TEXT_EXTS = {".md", ".markdown", ".txt", ".text", ".rst", ".tex", ".log"}
STRUCT_EXTS = {".json", ".jsonl", ".csv", ".tsv", ".bib", ".ris", ".xml", ".yaml", ".yml"}


def read_text_file(path: str, max_bytes: int = 8 * 1024 * 1024):
    try:
        if os.path.getsize(path) > max_bytes:
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def sniff_kind(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXTS:
        return "text"
    if ext in STRUCT_EXTS:
        return "struct"
    if ext == ".pdf":
        return "pdf"
    return "text"


def sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:16]


# --------------------------------------------------------------------------
# case.json 形状自适应
# --------------------------------------------------------------------------

CASE_ID_KEYS = ("case_id", "caseid", "case-id", "id", "task_id", "taskid", "slug", "name")
QUERY_KEYS = (
    "query", "search_query", "searchquery", "research_question", "researchquestion",
    "question", "topic", "title", "subject", "prompt", "objective", "aim", "goal",
    "description", "task", "instruction", "keywords", "terms",
)
RECORD_LIST_KEYS = (
    "records", "candidates", "candidate_records", "candidaterecords", "papers", "articles",
    "works", "results", "documents", "references", "refs", "corpus", "seed", "seed_records",
    "items", "hits", "literature", "library", "entries", "publications", "search_results",
    "pool", "candidate_pool", "inputs",
)
RECORD_FIELD_HINTS = (
    "title", "doi", "authors", "author", "year", "venue", "journal", "abstract",
    "publication_year", "container_title", "cited_by_count", "references",
)
CONTRACT_KEYS = ("output_contract", "outputcontract", "outputs_contract", "required_fields", "required_outputs", "contract")
CRITERIA_KEYS = ("criteria", "filters", "eligibility", "screening", "inclusion", "exclusion",
                 "include", "exclude", "inclusion_criteria", "exclusion_criteria")
SYNONYM_KEYS = ("synonyms", "synonym", "term_expansion", "expansions", "aliases", "query_expansion")
CONCEPT_KEYS = ("concepts", "key_concepts", "keyconcepts", "facets", "dimensions", "search_concepts")


def _iter_dicts(obj, depth=0):
    if depth > 8:
        return
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _iter_dicts(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                yield from _iter_dicts(v, depth + 1)


def _looks_like_record(d) -> bool:
    if not isinstance(d, dict):
        return False
    keys = {str(k).lower() for k in d.keys()}
    hits = len(keys & set(RECORD_FIELD_HINTS))
    if "title" in keys and hits >= 2:
        return True
    if "doi" in keys and hits >= 1:
        return True
    if "title" in keys and len(keys) >= 3:
        return True
    return False


def _looks_like_record_list(lst) -> bool:
    if not isinstance(lst, list) or not lst:
        return False
    dicts = [x for x in lst if isinstance(x, dict)]
    if not dicts:
        return False
    hit = sum(1 for d in dicts if _looks_like_record(d))
    return hit >= max(1, int(0.5 * len(dicts))) and hit >= 1


def _first_str(obj, keys, min_len=1):
    for k in keys:
        if isinstance(obj, dict) and k in obj:
            v = obj[k]
            if isinstance(v, str) and len(v.strip()) >= min_len:
                return norm_space(v), k
            if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
                joined = "; ".join(x.strip() for x in v if x.strip())
                if len(joined) >= min_len:
                    return joined, k
    return "", ""


def extract_records_from_obj(obj, max_depth=8):
    """从任意 JSON 结构里找出像“文献记录列表”的部分。返回 (records, notes)。"""
    found = []
    notes = []

    def walk(node, path, depth):
        if depth > max_depth:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).lower()
                if _looks_like_record_list(v) and (kl in RECORD_LIST_KEYS or _looks_like_record_list(v)):
                    if kl in RECORD_LIST_KEYS or len(v) >= 2:
                        found.append((f"{path}.{k}" if path else k, v))
                elif isinstance(v, (dict, list)):
                    walk(v, f"{path}.{k}" if path else k, depth + 1)
        elif isinstance(node, list):
            if _looks_like_record_list(node):
                found.append((path or "$", node))
            else:
                for i, v in enumerate(node[:200]):
                    if isinstance(v, (dict, list)):
                        walk(v, f"{path}[{i}]", depth + 1)

    walk(obj, "", 0)
    # 去重（同一路径只留一个）
    seen = set()
    uniq = []
    for p, lst in found:
        if p in seen:
            continue
        seen.add(p)
        uniq.append((p, lst))
    records = []
    for p, lst in uniq:
        for i, d in enumerate(lst):
            if not isinstance(d, dict) or not _looks_like_record(d):
                continue
            rec = dict(d)
            rec["_source_path"] = f"{p}[{i}]"
            records.append(rec)
    if len(uniq) > 1:
        notes.append("case.json 中存在多组候选记录：" + ", ".join(p for p, _ in uniq))
    return records, notes


def _collect_explicit_synonyms(obj):
    out = {}
    for d in _iter_dicts(obj):
        for k in SYNONYM_KEYS:
            if k in d:
                v = d[k]
                if isinstance(v, dict):
                    for kk, vv in v.items():
                        if isinstance(vv, list):
                            out.setdefault(norm_space(str(kk)), []).extend(
                                norm_space(str(x)) for x in vv if isinstance(x, (str, int, float))
                            )
                        elif isinstance(vv, str):
                            out.setdefault(norm_space(str(kk)), []).append(norm_space(vv))
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            for kk, vv in item.items():
                                if isinstance(vv, list):
                                    out.setdefault(norm_space(str(kk)), []).extend(
                                        norm_space(str(x)) for x in vv if isinstance(x, (str, int, float))
                                    )
    return {k: sorted({x for x in v if x}) for k, v in out.items() if k}


def _collect_explicit_concepts(obj):
    out = []
    for d in _iter_dicts(obj):
        for k in CONCEPT_KEYS:
            if k in d:
                v = d[k]
                if isinstance(v, list):
                    for x in v:
                        if isinstance(x, str):
                            out.append(norm_space(x))
                        elif isinstance(x, dict):
                            nm = x.get("name") or x.get("concept") or x.get("term") or x.get("label")
                            if nm:
                                out.append(norm_space(str(nm)))
                elif isinstance(v, dict):
                    out.extend(norm_space(str(x)) for x in v.keys())
    seen, uniq = set(), []
    for c in out:
        if c and c.lower() not in seen:
            seen.add(c.lower())
            uniq.append(c)
    return uniq


def _collect_criteria(obj):
    res = {"include": [], "exclude": [], "raw": None, "require_all": False}
    for d in _iter_dicts(obj):
        for k in CRITERIA_KEYS:
            if k not in d:
                continue
            v = d[k]
            if isinstance(v, dict):
                res["raw"] = v
                for kk, vv in v.items():
                    kkl = str(kk).lower()
                    if kkl in ("require_all", "match_all", "all"):
                        continue
                    vals = vv if isinstance(vv, list) else [vv]
                    vals = [
                        norm_space(str(x))
                        for x in vals
                        if not isinstance(x, bool) and isinstance(x, (str, int, float)) and norm_space(str(x))
                    ]
                    if ("exclu" in kkl) or kkl in ("not", "without", "drop", "negative"):
                        res["exclude"].extend(vals)
                    elif ("inclu" in kkl) or "require" in kkl or kkl in ("must", "with", "positive"):
                        res["include"].extend(vals)
                if any(str(kk).lower() in ("require_all", "all", "match_all") and bool(vv) for kk, vv in v.items()):
                    res["require_all"] = True
            elif isinstance(v, list):
                vals = [
                    norm_space(str(x))
                    for x in v
                    if not isinstance(x, bool) and isinstance(x, (str, int, float)) and norm_space(str(x))
                ]
                kl = str(k).lower()
                if ("exclu" in kl) or kl in ("not", "without", "drop", "negative"):
                    res["exclude"].extend(vals)
                else:
                    res["include"].extend(vals)
    res["include"] = sorted({x for x in res["include"] if x})
    res["exclude"] = sorted({x for x in res["exclude"] if x})
    return res


def _year_range(v):
    """解析 [2019, 2024] / "2019-2024" / {"from":..,"to":..} / {"years":"..."}。"""
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        a, b = normalize_year(v[0])[0], normalize_year(v[1])[0]
        if a and b:
            return (min(a, b), max(a, b))
    if isinstance(v, str):
        ys = [int(m.group(1)) for m in _YEAR_RE.finditer(v)]
        if len(ys) >= 2:
            return (min(ys), max(ys))
        if len(ys) == 1:
            return (ys[0], ys[0])
    if isinstance(v, dict):
        for kk in ("years", "range", "year_range", "interval"):
            if kk in v:
                r = _year_range(v[kk])
                if r:
                    return r
        a = b = None
        for kk, vv in v.items():
            kkl = str(kk).lower()
            y, _ = normalize_year(vv)
            if not y:
                continue
            if kkl in ("from", "start", "min", "min_year", "begin"):
                a = y
            elif kkl in ("to", "end", "max", "max_year", "until"):
                b = y
        if a and b:
            return (min(a, b), max(a, b))
        if a or b:
            return (a or b, b or a)
    return None


def extract_case_materials(obj, max_depth=8):
    """抽取 case.json 里的 materials[] 响应片段（第二种输入形状）。

    兼容：
      {materials:[{material_id, kind:"crossref_response", snippet:"..."}]}
      {materials:[{id, source:"europepmc", text:"..."}]}
      {material_responses:[{...}]}
    返回 [{material_id, kind, source_db, snippet, locator}]；只读原文，不改写。
    """
    out = []
    material_keys = ("materials", "material_responses", "responses", "source_materials", "attachments")

    def walk(node, path, depth):
        if depth > max_depth:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).lower()
                if kl in material_keys and isinstance(v, list):
                    for i, item in enumerate(v):
                        if not isinstance(item, dict):
                            if isinstance(item, str) and len(item) > 20:
                                out.append(
                                    {
                                        "material_id": f"{k}[{i}]",
                                        "kind": "",
                                        "source_db": "",
                                        "snippet": norm_space(item),
                                        "locator": f"{path}.{k}[{i}]" if path else f"{k}[{i}]",
                                    }
                                )
                            continue
                        snippet = ""
                        for sk in ("snippet", "text", "content", "raw", "response", "body", "value", "摘要"):
                            if isinstance(item.get(sk), str) and item[sk].strip():
                                snippet = item[sk]
                                break
                        mid = ""
                        for mk in ("material_id", "id", "name", "label", "key"):
                            if item.get(mk) not in (None, ""):
                                mid = norm_space(str(item[mk]))
                                break
                        kind = ""
                        for kk in ("kind", "source", "database", "type", "api", "provider"):
                            if item.get(kk) not in (None, ""):
                                kind = norm_space(str(item[kk]))
                                break
                        out.append(
                            {
                                "material_id": mid or f"{k}[{i}]",
                                "kind": kind,
                                "source_db": _db_display(kind),
                                "snippet": norm_space(snippet),
                                "locator": f"{path}.{k}[{i}]" if path else f"{k}[{i}]",
                            }
                        )
                elif isinstance(v, (dict, list)):
                    walk(v, f"{path}.{k}" if path else k, depth + 1)
        elif isinstance(node, list):
            for i, v in enumerate(node[:200]):
                if isinstance(v, (dict, list)):
                    walk(v, f"{path}[{i}]", depth + 1)

    walk(obj, "", 0)
    # 去重（同一 locator）
    seen, uniq = set(), []
    for m in out:
        if m["locator"] in seen:
            continue
        seen.add(m["locator"])
        uniq.append(m)
    return uniq


_DB_MAP = {
    "crossref": "Crossref",
    "crossref_response": "Crossref",
    "crossref-api": "Crossref",
    "openalex": "OpenAlex",
    "openalex_response": "OpenAlex",
    "europepmc": "EuropePMC",
    "europepmc_response": "EuropePMC",
    "europe_pmc": "EuropePMC",
    "pubmed": "PubMed",
    "pubmed_response": "PubMed",
    "arxiv": "arXiv",
    "arxiv_response": "arXiv",
    "semantic_scholar": "SemanticScholar",
    "semanticscholar": "SemanticScholar",
    "scopus": "Scopus",
    "wos": "WebOfScience",
    "web_of_science": "WebOfScience",
}


def _db_display(kind: str) -> str:
    if not kind:
        return ""
    k = norm_text(kind).replace(" ", "_")
    if k in _DB_MAP:
        return _DB_MAP[k]
    for key, val in _DB_MAP.items():
        if key in k:
            return val
    return norm_space(kind)


def _collect_constraints(obj):
    c = {}
    for d in _iter_dicts(obj):
        for k, v in d.items():
            kl = str(k).lower()
            if kl in ("max_results", "top_k", "limit", "k", "topk") and isinstance(v, (int, float)):
                c.setdefault("top_k", int(v))
            elif kl in ("min_year", "year_from", "from_year") and isinstance(v, (int, float)):
                c.setdefault("min_year", int(v))
            elif kl in ("max_year", "year_to", "to_year") and isinstance(v, (int, float)):
                c.setdefault("max_year", int(v))
            elif kl in ("year_range", "years", "year_span", "time_range") or (kl == "scope" and isinstance(v, dict) and "years" in v):
                r = _year_range(v.get("years") if kl == "scope" and isinstance(v, dict) else v)
                if r:
                    c.setdefault("min_year", r[0])
                    c.setdefault("max_year", r[1])
                    c.setdefault("year_range", [r[0], r[1]])
            elif kl in ("allow_network", "network_ok", "online") and isinstance(v, bool):
                c.setdefault("allow_network", v)
            elif kl in ("language", "lang") and isinstance(v, str):
                c.setdefault("language", norm_space(v))
            elif kl in ("databases", "sources", "dbs") and isinstance(v, list):
                c.setdefault("databases", [norm_space(str(x)) for x in v if isinstance(x, str)])
    return c


def _detect_network_policy(obj, notes):
    """返回 'auto' | 'off' | 'always'。"""
    for d in _iter_dicts(obj):
        for k, v in d.items():
            kl = str(k).lower()
            if kl in ("allow_network", "network_ok", "online", "use_network"):
                if v is False:
                    return "off", f"case 声明 {k}=false"
                if v is True:
                    return "auto", f"case 声明 {k}=true（仅当离线候选不足时才联网）"
            if kl in ("offline", "no_network") and v is True:
                return "off", f"case 声明 {k}=true"
    return "auto", "case 未声明网络策略，默认 auto（离线优先，候选不足才联网）"


def normalize_case(raw, source="case.json"):
    """把任意形状的 case.json 归一化为内部结构。"""
    notes = []
    case = {
        "case_id": "",
        "queries": [],
        "concepts": [],
        "synonyms": {},
        "criteria": {"include": [], "exclude": [], "raw": None, "require_all": False},
        "constraints": {},
        "records": [],
        "materials": [],
        "record_groups": [],
        "output_contract": None,
        "network_policy": "auto",
        "raw_keys": [],
    }
    if raw is None:
        notes.append("case.json 为空或无法解析")
        case["notes"] = notes
        return case

    root = raw
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        root = raw[0]
    if isinstance(root, dict):
        case["raw_keys"] = sorted(str(k) for k in root.keys())
        # case_id
        cid, cid_key = _first_str(root, CASE_ID_KEYS)
        if cid and len(cid) <= 128 and "\n" not in cid:
            case["case_id"] = cid
        # 查询
        queries = []
        for k in QUERY_KEYS:
            if k in root:
                v = root[k]
                if isinstance(v, str) and len(v.strip()) >= 3:
                    queries.append((norm_space(v), k))
                elif isinstance(v, list):
                    for x in v:
                        if isinstance(x, str) and len(x.strip()) >= 3:
                            queries.append((norm_space(x), k))
        # 嵌套 query 对象
        for d in _iter_dicts(root):
            for k in ("query", "research_question", "question", "topic"):
                if k in d and isinstance(d[k], dict):
                    for kk in ("text", "value", "string", "query", "question", "name"):
                        if isinstance(d[k].get(kk), str) and len(d[k][kk].strip()) >= 3:
                            queries.append((norm_space(d[k][kk]), f"{k}.{kk}"))
        seen = set()
        for q, k in queries:
            ql = q.lower()
            if ql in seen:
                continue
            seen.add(ql)
            case["queries"].append({"text": q, "field": k})
        if not case["queries"]:
            notes.append("case.json 未找到 query/topic/research_question 字段；仅按候选记录本身工作")
        case["query"] = case["queries"][0]["text"] if case["queries"] else ""
        # 显式概念 / 同义词 / 筛选条件 / 约束
        case["concepts"] = _collect_explicit_concepts(root)
        case["synonyms"] = _collect_explicit_synonyms(root)
        case["criteria"] = _collect_criteria(root)
        case["constraints"] = _collect_constraints(root)
        for k in CONTRACT_KEYS:
            if k in root and root[k] not in (None, "", [], {}):
                case["output_contract"] = root[k]
                case["output_contract_key"] = k
                break
        # 记录
        recs, rnotes = extract_records_from_obj(root)
        case["records"] = recs
        case["materials"] = extract_case_materials(root)
        case["record_groups"] = [p for p, _ in _dedup_groups_hint(root)]
        notes.extend(rnotes)
        if case["materials"]:
            notes.append(f"case.json 含 materials 响应片段 {len(case['materials'])} 条（作为案例材料提取，不联网）")
    else:
        notes.append(f"case.json 顶层类型为 {type(raw).__name__}，按通用方式处理")
        recs, rnotes = extract_records_from_obj(root)
        case["records"] = recs
        notes.extend(rnotes)
        case["query"] = ""

    policy, pnote = _detect_network_policy(raw, notes)
    case["network_policy"] = policy
    notes.append(pnote)
    notes.append(f"case 来源：{source}")
    case["notes"] = notes
    return case


def _dedup_groups_hint(root):
    out = []
    for d in _iter_dicts(root):
        for k, v in d.items():
            if str(k).lower() in RECORD_LIST_KEYS and _looks_like_record_list(v):
                out.append((str(k), v))
    return out[:5]


# --------------------------------------------------------------------------
# output_contract 解析
# --------------------------------------------------------------------------

def parse_output_contract(contract):
    """返回 {'fields': [names], 'descriptions': {name: desc}, 'kind': ...}。

    兼容：dict{field: desc}、list[str]、list[dict]、嵌套 {'required': [...], 'fields': {...}}，
    以及 JSON Schema 形状 {type, properties:{...}, required:[...]}。
    JSON Schema 下只把顶层 ``properties`` 的键当输出字段；``type/description/format/
    enum/const/items/additionalProperties/$defs`` 等 schema 关键字一律跳过。
    """
    res = {"fields": [], "descriptions": {}, "nested_required": [],
           "kind": "none", "raw_type": type(contract).__name__}
    if contract in (None, "", [], {}):
        return res

    schema_meta = {
        "$schema", "$id", "$defs", "$ref", "$comment", "$anchor",
        "title", "description", "desc", "type", "format", "enum", "const",
        "default", "examples", "deprecated", "readonly", "writeonly",
        "additionalproperties", "patternproperties", "unevaluatedproperties",
        "items", "prefixitems", "contains", "minitems", "maxitems", "uniqueitems",
        "minlength", "maxlength", "pattern", "minimum", "maximum",
        "exclusiveminimum", "exclusivemaximum", "multipleof",
        "oneof", "anyof", "allof", "not", "if", "then", "else",
        "dependentrequired", "dependentschemas", "propertynames",
        "minproperties", "maxproperties",
    }
    field_re = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,80}")

    def add(name, desc=""):
        name = norm_space(str(name))
        if not name:
            return
        if name not in res["fields"]:
            res["fields"].append(name)
        if desc:
            res["descriptions"][name] = norm_space(str(desc))[:400]

    def is_field_name(s):
        return isinstance(s, str) and bool(field_re.fullmatch(s.strip()))

    def collect_required(schema, prefix="", depth=0):
        """递归收集 schema 各层 required（点路径），仅作审计，不当作顶层字段。"""
        if depth > 6 or not isinstance(schema, dict):
            return
        low = {str(k).lower(): v for k, v in schema.items()}
        req = low.get("required")
        if isinstance(req, list):
            for x in req:
                if is_field_name(x):
                    full = (prefix + "." + str(x).strip()) if prefix else str(x).strip()
                    if full not in res["nested_required"]:
                        res["nested_required"].append(full)
        props = low.get("properties")
        if isinstance(props, dict):
            for pk, pv in props.items():
                if isinstance(pv, dict):
                    collect_required(pv, (prefix + "." + str(pk)) if prefix else str(pk), depth + 1)
        for comb in ("allOf", "anyOf", "oneOf"):
            arr = low.get(comb)
            if isinstance(arr, list):
                for x in arr:
                    collect_required(x, prefix, depth + 1)

    def walk(node, depth=0):
        if depth > 4 or node is None:
            return
        if isinstance(node, str):
            if is_field_name(node):
                add(node)
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
            return
        if not isinstance(node, dict):
            return
        low = {str(k).lower(): v for k, v in node.items()}
        # JSON Schema：顶层 properties 的键就是输出字段；required 只补充 props 外的名字
        props = low.get("properties")
        if isinstance(props, dict):
            for pk, pv in props.items():
                desc = ""
                if isinstance(pv, dict) and isinstance(pv.get("description"), str):
                    desc = pv["description"]
                add(pk, desc)
            req = low.get("required")
            if isinstance(req, list):
                for x in req:
                    if is_field_name(x):
                        add(x)
            return
        # 对象数组形式 [{"name":"coverage"},{"field":"gaps"}]
        keys = set(str(k).lower() for k in node.keys())
        if keys and keys <= {
            "name", "field", "key", "id", "description", "desc", "type",
            "required", "format",
        }:
            for nk in ("name", "field", "key", "id"):
                v = node.get(nk)
                if isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.\-]*", v.strip()):
                    desc = node.get("description") or node.get("desc") or node.get("type") or ""
                    add(v.strip(), desc if isinstance(desc, str) else "")
                    return
        # 容器键
        for ck in ("fields", "required_fields", "required_outputs"):
            if isinstance(low.get(ck), (dict, list)):
                walk(low[ck], depth + 1)
        if isinstance(low.get("required"), list):
            for x in low["required"]:
                walk(x, depth + 1)
        # 通用映射 {field: description}
        wrappers = {"schema", "output_schema", "outputschema", "result_schema",
                    "results_schema", "output_contract", "outputcontract",
                    "additional_outputs", "additionaloutputs"}
        for k, v in node.items():
            kl = str(k).lower()
            if kl in schema_meta or kl in (
                "fields", "required_fields", "required_outputs", "required", "properties",
            ):
                continue
            if isinstance(v, (dict, list)):
                if kl in wrappers:
                    walk(v, depth + 1)  # 包在 schema/… 下的契约：继续解析，但不把包装键当字段
                    continue
                add(k)  # 键本身是要求的字段（其内部结构不提升为顶层）
                if isinstance(v, dict):
                    vk = set(str(j).lower() for j in v)
                    if vk & {"properties", "allof", "oneof", "anyof"}:
                        continue  # 子 schema 的字段由 collect_required 审计
                walk(v, depth + 1)
            elif isinstance(v, str):
                add(k, v)
            elif v is True or v is None:
                add(k)

    collect_required(contract)
    walk(contract)
    # 顶层 required 已在 fields 里，不重复审计
    res["nested_required"] = [p for p in res["nested_required"] if "." in p]
    if isinstance(contract, dict):
        res["kind"] = "mapping"
    elif isinstance(contract, list):
        res["kind"] = "list"
    else:
        res["kind"] = "other"
    return res


# 契约字段名 -> 我们 canonical 结果里的取值器
CONTRACT_ALIASES = {
    "case_id": lambda r: r.get("case_id"),
    "status": lambda r: r.get("status"),
    "summary": lambda r: r.get("summary"),
    "outputs": lambda r: r.get("outputs"),
    "evidence": lambda r: r.get("evidence"),
    "sources": lambda r: r.get("sources"),
    "uncertainty": lambda r: r.get("uncertainty"),
    "checks": lambda r: r.get("checks"),
    "metrics": lambda r: r.get("metrics"),
    "query": lambda r: r.get("query"),
    "candidates": lambda r: r.get("candidates"),
    "records": lambda r: r.get("records"),
    "papers": lambda r: r.get("candidates"),
    "articles": lambda r: r.get("candidates"),
    "works": lambda r: r.get("candidates"),
    "literature": lambda r: r.get("candidates"),
    "results": lambda r: r.get("screening") or r.get("candidates"),
    "screening": lambda r: r.get("screening"),
    "screening_results": lambda r: r.get("screening"),
    "included": lambda r: r.get("included"),
    "selected": lambda r: r.get("included"),
    "excluded": lambda r: r.get("excluded"),
    "duplicates": lambda r: r.get("duplicates"),
    "search_strategy": lambda r: r.get("search_strategy"),
    "strategy": lambda r: r.get("search_strategy"),
    "query_plan": lambda r: r.get("search_strategy"),
    "queries": lambda r: r.get("query_plan"),
    "search_queries": lambda r: r.get("query_plan"),
    "report": lambda r: r.get("outputs", {}).get("report"),
    "missing": lambda r: r.get("uncertainty"),
    "limitations": lambda r: r.get("uncertainty"),
    "notes": lambda r: r.get("notes"),
    "run": lambda r: r.get("run"),
    "contract": lambda r: r.get("contract"),
    "source_map": lambda r: r.get("sources"),
    "reference_list": lambda r: r.get("sources"),
    "references": lambda r: r.get("sources"),
    "screening_results": lambda r: r.get("screening") or r.get("screening_csv"),
    "verification": lambda r: r.get("checks"),
    "self_check": lambda r: r.get("checks"),
    "validator_verdict": lambda r: (r.get("checks") or {}).get("passed") == (r.get("checks") or {}).get("total"),
}


def project_to_contract(result, contract):
    """确保 result 顶层包含 output_contract 要求的所有字段。

    返回 (result, binding) —— binding 记录每个字段如何被满足。
    """
    parsed = parse_output_contract(contract)
    binding = {"declared_fields": parsed["fields"], "kind": parsed["kind"], "bound": {}, "unbound": []}
    if not parsed["fields"]:
        binding["note"] = "未在 case.json 中识别到 output_contract；已输出完整超集字段"
        return result, binding
    for f in parsed["fields"]:
        if f in result:
            binding["bound"][f] = "native"
            continue
        getter = CONTRACT_ALIASES.get(f.lower())
        val = None
        how = ""
        if getter is not None:
            try:
                val = getter(result)
            except Exception:
                val = None
            how = "alias"
        if val is None and getter is None:
            # 归一化匹配：忽略大小写/下划线/连字符，把契约字段映射到已有顶层键
            nf = re.sub(r"[^a-z0-9]", "", str(f).lower())
            for rk in result:
                if re.sub(r"[^a-z0-9]", "", str(rk).lower()) == nf:
                    val = result[rk]
                    how = "normalized:" + str(rk)
                    break
        if val is None:
            binding["unbound"].append(f)
            result[f] = None
            binding["bound"][f] = "null(no-source)"
        else:
            result[f] = val
            binding["bound"][f] = how
    # 反向补充：把原生字段也登记一遍，方便复核
    for k in ("case_id", "status", "summary", "outputs", "evidence", "sources", "uncertainty", "checks", "metrics"):
        binding["bound"].setdefault(k, "native" if k in result else "absent")
    # JSON Schema 子层 required：只在对应对象内核对，不提升为顶层字段
    nested = parsed.get("nested_required") or []
    if nested:
        def _has_leaf(obj, leaf):
            if isinstance(obj, dict):
                if leaf in obj:
                    return True
                return any(_has_leaf(v, leaf) for v in obj.values())
            if isinstance(obj, list):
                return any(_has_leaf(v, leaf) for v in obj)
            return False
        present, missing = [], []
        for path in nested:
            leaf = path.rsplit(".", 1)[-1]
            (present if _has_leaf(result, leaf) else missing).append(path)
        binding["nested_required"] = {"present": present, "missing": missing}
    return result, binding


def safe_write(path: str, text: str, encoding="utf-8"):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding=encoding, newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def dump_json(obj, path: str, indent=2):
    safe_write(path, json.dumps(obj, ensure_ascii=False, indent=indent, default=str) + "\n")


def load_json(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return json.load(f)


def write_csv(path: str, rows, columns):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})


def eprint(*a):
    print(*a, file=sys.stderr)
