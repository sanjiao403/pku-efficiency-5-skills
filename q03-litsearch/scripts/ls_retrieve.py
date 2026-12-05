#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ls_retrieve —— 候选召回。

三条来源，全部保留来源定位，绝不编造：
  A. case.json 内嵌的候选记录（离线材料）；
  B. /input 下随案例提供的 json/jsonl/csv/tsv/bib/ris/xml/md/txt/pdf 材料；
  C. 真实开放学术 API：Crossref / OpenAlex / EuropePMC（网络失败如实降级记录）。

所有网络调用有超时、有限重试、本地缓存；返回结构里保留原始 URL 与时间戳，
供评审独立复核。
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from ls_core import (
    extract_case_materials,
    extract_dois,
    extract_records_from_obj,
    looks_like_reference,
    norm_space,
    normalize_authors,
    normalize_doi,
    normalize_title,
    normalize_year,
    now_iso,
    parse_bibtex,
    parse_reference_line,
    parse_ris,
    pdf_text,
    read_text_file,
    sha1,
)

USER_AGENT = "lit-search-skill/1.0 (academic literature retrieval; mailto:research@example.org)"

# --------------------------------------------------------------------------
# 记录规范化
# --------------------------------------------------------------------------

_FIELD_ALIASES = {
    "title": ("title", "Title", "TI", "article_title", "document_title", "display_name", "name", "题名", "标题"),
    "abstract": ("abstract", "Abstract", "AB", "summary", "description", "摘要"),
    "year": ("year", "Year", "PY", "publication_year", "publicationYear", "published_year", "pub_year", "issued", "date", "年份", "发表年份"),
    "doi": ("doi", "DOI", "DO", "identifier.doi", "digital_object_identifier"),
    "venue": ("venue", "journal", "Journal", "JO", "container_title", "container-title", "source", "publication", "journal_title", "booktitle", "期刊", "来源"),
    "authors": ("authors", "author", "AU", "creator", "creators", "author_list", "作者"),
    "url": ("url", "URL", "link", "links", "landing_page_url", "html_url", "pdf_url"),
    "citation_count": ("citation_count", "cited_by_count", "citations", "is_referenced_by_count", "times_cited", "引用数"),
    "type": ("type", "Type", "publication_type", "work_type", "document_type", "类型"),
    "keywords": ("keywords", "keyword", "subject", "subjects", "concepts", "tags", "关键词"),
    "pmid": ("pmid", "PMID", "pubmed_id"),
    "language": ("language", "lang", "Language", "语言"),
}


def _get_field(d, field):
    for alias in _FIELD_ALIASES.get(field, (field,)):
        if alias in d and d[alias] not in (None, "", [], {}):
            return d[alias]
        # 允许 "a.b" 形式的浅层路径
        if "." in alias:
            cur = d
            ok = True
            for part in alias.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    ok = False
                    break
            if ok and cur not in (None, "", [], {}):
                return cur
    # 大小写不敏感兜底
    low = {str(k).lower(): v for k, v in d.items()}
    for alias in _FIELD_ALIASES.get(field, ()):
        v = low.get(alias.lower())
        if v not in (None, "", [], {}):
            return v
    return None


def _first_url(v):
    if isinstance(v, str):
        return norm_space(v)
    if isinstance(v, dict):
        for k in ("url", "URL", "value", "href"):
            if k in v:
                return _first_url(v[k])
    if isinstance(v, list):
        for x in v:
            u = _first_url(x)
            if u:
                return u
    return ""


def _clean_abstract(v):
    if v is None:
        return ""
    if isinstance(v, list):
        v = " ".join(str(x) for x in v)
    s = norm_space(re.sub(r"<[^>]+>", " ", str(v)))
    return s


def canonicalize_record(raw: dict, source: dict, index: int):
    """把任意形状的记录转成内部统一结构；只填真实读到的值。"""
    if not isinstance(raw, dict):
        return None
    title = normalize_title(_get_field(raw, "title") or raw.get("_title") or "")
    if not title or len(title) < 4:
        return None
    year_raw = _get_field(raw, "year")
    year = None
    if isinstance(year_raw, dict):  # Crossref: {"date-parts": [[2020, 1, 1]]}
        dp = year_raw.get("date-parts") or year_raw.get("date_parts")
        if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
            year_raw = dp[0][0]
        else:
            year_raw = year_raw.get("year") or year_raw.get("value")
    if isinstance(year_raw, list) and year_raw:
        year_raw = year_raw[0]
    year, year_note = normalize_year(year_raw)
    src = dict(source or {})
    src.setdefault("source_type", "unknown")
    src.setdefault("locator", "")
    rec = {
        "id": "",
        "title": title,
        "authors": normalize_authors(_get_field(raw, "authors")),
        "year": year,
        "year_note": year_note,
        "venue": norm_space(str(_get_field(raw, "venue") or "")),
        "doi": normalize_doi(_get_field(raw, "doi")),
        "abstract": _clean_abstract(_get_field(raw, "abstract")),
        "url": _first_url(_get_field(raw, "url")),
        "citation_count": _as_int(_get_field(raw, "citation_count")),
        "type": norm_space(str(_get_field(raw, "type") or "")),
        "keywords": _as_str_list(_get_field(raw, "keywords")),
        "pmid": norm_space(str(_get_field(raw, "pmid") or "")),
        "language": norm_space(str(_get_field(raw, "language") or "")),
        "quote": norm_space(str(raw.get("quote") or raw.get("snippet") or raw.get("_quote") or "")),
        "source": src,
        "raw_keys": sorted(str(k) for k in raw.keys())[:40],
    }
    # 若 DOI 只出现在 URL / 其他字段里，尽力回收（仍然来自真实输入）
    if not rec["doi"]:
        for cand in (rec["url"], json.dumps({k: v for k, v in raw.items() if isinstance(v, (str, int))}, ensure_ascii=False)):
            ds = extract_dois(cand)
            if ds:
                rec["doi"] = ds[0]
                break
    # 摘要里若含 DOI 而字段缺失，同样回收
    if not rec["doi"] and rec["abstract"]:
        ds = extract_dois(rec["abstract"])
        if ds:
            rec["doi"] = ds[0]
    rec["id"] = f"{src.get('source_type','?')[:3]}-{sha1((rec['doi'] or rec['title']).lower() + src.get('locator',''))}-{index}"
    return rec


def _as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        m = re.search(r"\d+", v)
        if m:
            return int(m.group(0))
    return None


def _as_str_list(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [norm_space(x) for x in re.split(r"[;,，；|]", v) if norm_space(x)]
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, str):
                out.append(norm_space(x))
            elif isinstance(x, dict):
                nm = x.get("name") or x.get("display_name") or x.get("term")
                if nm:
                    out.append(norm_space(str(nm)))
        return out
    return []


# --------------------------------------------------------------------------
# A. case.json 内嵌候选
# --------------------------------------------------------------------------

def collect_from_case(case):
    records = []
    for i, raw in enumerate(case.get("records") or []):
        rec = canonicalize_record(raw, {"source_type": "case_candidates", "locator": raw.get("_source_path", f"case.json#records[{i}]")}, i)
        if rec:
            rec["source"]["query"] = case.get("query", "")
            rec["quote"] = _quote_from_record(rec)
            records.append(rec)
    # 第二种形状：materials[] 响应片段
    for i, m in enumerate(case.get("materials") or []):
        snippet = m.get("snippet") or ""
        locator = f"case.json#{m.get('locator') or ('materials[%d]' % i)}"
        if not snippet:
            continue
        parsed = parse_reference_line(snippet, locator, "case_material")
        if not parsed:
            # 片段可能只是标题/一句话；仍作为候选登记，但不编造年份与 DOI
            if 8 <= len(snippet) <= 400:
                parsed = {"title": normalize_title(snippet), "authors": [], "year": None, "venue": "", "doi": "", "source": {}}
            else:
                continue
        src = {
            "source_type": "case_material",
            "locator": locator,
            "material_id": m.get("material_id"),
            "source_db": m.get("source_db") or "",
            "kind": m.get("kind") or "",
            "query": case.get("query", ""),
        }
        rec = canonicalize_record(parsed, src, i)
        if rec:
            rec["source"]["source_db"] = m.get("source_db") or rec["source"].get("source_db") or ""
            rec["quote"] = norm_space(snippet)[:400]
            records.append(rec)
    return records


def _quote_from_record(rec, limit=400):
    if rec.get("quote"):
        return norm_space(rec["quote"])[:limit]
    if rec.get("abstract"):
        return norm_space(rec["abstract"])[:limit]
    parts = [rec.get("title") or ""]
    if rec.get("venue"):
        parts.append(rec["venue"])
    if rec.get("year"):
        parts.append(str(rec["year"]))
    if rec.get("doi"):
        parts.append("doi:" + rec["doi"])
    return norm_space(". ".join(p for p in parts if p))[:limit]


# --------------------------------------------------------------------------
# B. /input 材料
# --------------------------------------------------------------------------

MAX_MATERIAL_FILES = 60
MAX_RECORDS_PER_FILE = 400


def _records_from_json_obj(obj, rel, source_type="material_file"):
    # 先识别三家真实 API 响应形状，保留 provider 归属（否则 databases_used 只能记成 material_file）
    if isinstance(obj, dict):
        if isinstance((obj.get("resultList") or {}).get("result"), list):
            return _europepmc_to_records(obj, "", rel)
        if isinstance((obj.get("message") or {}).get("items"), list):
            return _crossref_to_records(obj, "", rel)
        results = obj.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict) and (
            "publication_year" in results[0] or "cited_by_count" in results[0] or "authorships" in results[0]
        ):
            return _openalex_to_records(obj, "", rel)
    raws, _ = extract_records_from_obj(obj)
    out = []
    for i, raw in enumerate(raws[:MAX_RECORDS_PER_FILE]):
        loc = raw.get("_source_path", f"#{i}")
        rec = canonicalize_record(raw, {"source_type": source_type, "locator": f"{rel}{loc if str(loc).startswith('#') else '#' + str(loc)}"}, i)
        if rec:
            out.append(rec)
    return out


def _csv_records(text, rel):
    out = []
    try:
        sample = text[:4096]
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except Exception:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return out
    for i, row in enumerate(reader):
        if i >= MAX_RECORDS_PER_FILE:
            break
        rec = canonicalize_record(row, {"source_type": "material_file", "locator": f"{rel}#row={i+2}"}, i)
        if rec:
            out.append(rec)
    return out


def _text_records(text, rel):
    out = []
    lines = text.splitlines()
    # Markdown 中显式的参考文献列表优先
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.{25,})$", line)
        candidate = m.group(1) if m else line
        if looks_like_reference(candidate):
            rec = parse_reference_line(candidate, f"{rel}#L{i+1}", "material_file")
            if rec:
                r = canonicalize_record(rec, {"source_type": "material_file", "locator": f"{rel}#L{i+1}"}, len(out))
                if r:
                    out.append(r)
            i += 1
            continue
        # 含 DOI 的行即使不像标准引文也收（DOI 是强证据）
        if "10." in line and extract_dois(line):
            rec = parse_reference_line(line, f"{rel}#L{i+1}", "material_file")
            if rec:
                r = canonicalize_record(rec, {"source_type": "material_file", "locator": f"{rel}#L{i+1}"}, len(out))
                if r:
                    out.append(r)
        i += 1
        if len(out) >= MAX_RECORDS_PER_FILE:
            break
    return out


def _xml_records(text, rel):
    out = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return out

    def local(tag):
        return tag.rsplit("}", 1)[-1].lower()

    for i, node in enumerate(root.iter()):
        if local(node.tag) not in ("record", "work", "article", "entry", "result", "document"):
            continue
        d = {}
        for ch in node.iter():
            name = local(ch.tag)
            if name in ("title", "articletitle") and ch.text and "title" not in d:
                d["title"] = norm_space(ch.text)
            elif name == "doi" and ch.text:
                d.setdefault("doi", norm_space(ch.text))
            elif name in ("journaltitle", "journal", "publicationtitle") and ch.text:
                d.setdefault("venue", norm_space(ch.text))
            elif name in ("pubyear", "year") and ch.text:
                d.setdefault("year", norm_space(ch.text))
            elif name in ("authorstring",) and ch.text:
                d.setdefault("authors", norm_space(ch.text))
            elif name in ("abstracttext", "abstract") and ch.text:
                d.setdefault("abstract", norm_space(ch.text))
        if "title" not in d:
            t = node.find(".//{*}title")
            if t is not None and t.text:
                d["title"] = norm_space(t.text)
        if d.get("title"):
            rec = canonicalize_record(d, {"source_type": "material_file", "locator": f"{rel}#xml={i}"}, len(out))
            if rec:
                out.append(rec)
        if len(out) >= MAX_RECORDS_PER_FILE:
            break
    return out


OUTPUT_ARTIFACT_NAMES = {
    "result.json", "screening.csv", "duplicates.csv", "search_strategy.json",
    "search_report.md", "sources.json", "metrics.json", "run.log",
    "papers.csv", "citation_report.md", "associations.csv", "evidence_log.json",
    "edges.csv", "paths.json", "SELFTEST-NOT-OFFICIAL-RESULT.txt",
}


def scan_input_dir(input_dir, exclude=("case.json", "task.md")):
    """扫描材料目录，返回 (records, files_scanned, notes)。

    会跳过产出目录名（out/output/work/expected/…）与已知的产物文件名，
    避免把上一次运行的 result.json 当成案例材料重复吞入。
    """
    records = []
    scanned = []
    notes = []
    if not input_dir or not os.path.isdir(input_dir):
        notes.append(f"材料目录不存在：{input_dir}")
        return records, scanned, notes

    skip_dirs = {"__pycache__", "node_modules", "out", "output", "outputs", "work", "expected", ".git"}
    paths = []
    for dirpath, dirnames, filenames in os.walk(input_dir):
        dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".") and d not in skip_dirs]
        for fn in sorted(filenames):
            if fn in exclude or fn in OUTPUT_ARTIFACT_NAMES:
                continue
            paths.append(os.path.join(dirpath, fn))
        if len(paths) > MAX_MATERIAL_FILES:
            break
    paths = paths[:MAX_MATERIAL_FILES]

    for path in paths:
        rel = os.path.relpath(path, input_dir)
        ext = os.path.splitext(path)[1].lower()
        before = len(records)
        try:
            if ext == ".pdf":
                text, method, note = pdf_text(path)
                if text:
                    records.extend(_text_records(text, rel))
                    scanned.append({"file": rel, "kind": "pdf", "method": method, "chars": len(text)})
                else:
                    notes.append(f"{rel}: PDF 无可提取文本（{note}）；已如实记录，不猜测内容")
                    scanned.append({"file": rel, "kind": "pdf", "method": method, "chars": 0, "note": note})
            elif ext in (".json",):
                obj = json.loads(read_text_file(path))
                records.extend(_records_from_json_obj(obj, rel))
                scanned.append({"file": rel, "kind": "json"})
            elif ext == ".jsonl":
                for i, line in enumerate(read_text_file(path).splitlines()):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    records.extend(_records_from_json_obj(obj, f"{rel}#L{i+1}", "material_file"))
                scanned.append({"file": rel, "kind": "jsonl"})
            elif ext in (".csv", ".tsv"):
                records.extend(_csv_records(read_text_file(path), rel))
                scanned.append({"file": rel, "kind": "csv"})
            elif ext == ".bib":
                for r in parse_bibtex(read_text_file(path), rel, "material_file"):
                    rec = canonicalize_record(r, r["source"], len(records))
                    if rec:
                        records.append(rec)
                scanned.append({"file": rel, "kind": "bib"})
            elif ext == ".ris":
                for r in parse_ris(read_text_file(path), rel, "material_file"):
                    rec = canonicalize_record(r, r["source"], len(records))
                    if rec:
                        records.append(rec)
                scanned.append({"file": rel, "kind": "ris"})
            elif ext == ".xml":
                records.extend(_xml_records(read_text_file(path), rel))
                scanned.append({"file": rel, "kind": "xml"})
            elif ext in (".md", ".markdown", ".txt", ".rst", ".tex", ".yaml", ".yml", ".log", ".text"):
                records.extend(_text_records(read_text_file(path), rel))
                scanned.append({"file": rel, "kind": "text"})
            else:
                # 未知扩展名：若是 UTF-8 文本则按文本试一次
                text = read_text_file(path, max_bytes=1024 * 1024)
                if text and looks_like_reference(text[:2000]):
                    records.extend(_text_records(text, rel))
                    scanned.append({"file": rel, "kind": "text(unknown-ext)"})
                else:
                    scanned.append({"file": rel, "kind": "skipped"})
        except Exception as e:  # 单个文件失败不影响整体
            notes.append(f"{rel}: 解析失败（{type(e).__name__}: {e}）")
            scanned.append({"file": rel, "kind": "error", "error": f"{type(e).__name__}: {e}"})
        n_new = len(records) - before
        if n_new:
            notes.append(f"{rel}: 抽出 {n_new} 条候选")
    return records, scanned, notes


# --------------------------------------------------------------------------
# C. 真实 API 检索
# --------------------------------------------------------------------------

API_SPECS = {
    "crossref": {
        "url": "https://api.crossref.org/works",
        "source": "Crossref REST API (api.crossref.org)",
    },
    "openalex": {
        "url": "https://api.openalex.org/works",
        "source": "OpenAlex API (api.openalex.org)",
    },
    "europepmc": {
        "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        "source": "Europe PMC REST API (ebi.ac.uk)",
    },
}


def _http_get_json(url, timeout=10, retries=1, cache_dir=None, cache_key=None):
    """带超时/重试/缓存的 GET。返回 (data, meta)。"""
    meta = {"url": url, "cached": False, "attempts": 0, "error": None, "status": None, "elapsed_s": None}
    if cache_dir and cache_key:
        cpath = os.path.join(cache_dir, cache_key + ".json")
        if os.path.exists(cpath):
            try:
                with open(cpath, "r", encoding="utf-8") as f:
                    meta["cached"] = True
                    return json.load(f), meta
            except (OSError, json.JSONDecodeError):
                pass
    last_err = None
    for attempt in range(retries + 1):
        meta["attempts"] = attempt + 1
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                meta["status"] = getattr(resp, "status", 200)
            meta["elapsed_s"] = round(time.time() - t0, 3)
            data = json.loads(raw.decode("utf-8", "replace"))
            if cache_dir and cache_key:
                try:
                    os.makedirs(cache_dir, exist_ok=True)
                    with open(os.path.join(cache_dir, cache_key + ".json"), "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False)
                except OSError:
                    pass
            return data, meta
        except urllib.error.HTTPError as e:
            meta["status"] = e.code
            last_err = f"HTTP {e.code} {e.reason}"
            if e.code in (400, 401, 403, 404):
                break
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            last_err = f"{type(e).__name__}: {e}"
        meta["elapsed_s"] = round(time.time() - t0, 3)
        if attempt < retries:
            time.sleep(1.0 + attempt)
    meta["error"] = last_err
    return None, meta


def _crossref_to_records(data, query_label, locator):
    out = []
    items = ((data or {}).get("message") or {}).get("items") or []
    for i, it in enumerate(items):
        t = it.get("title") or []
        title = t[0] if isinstance(t, list) and t else (t if isinstance(t, str) else "")
        if not title:
            continue
        year = None
        for k in ("issued", "published-print", "published-online", "created"):
            v = it.get(k)
            if isinstance(v, dict) and v.get("date-parts"):
                year = v["date-parts"][0][0]
                break
        authors = []
        for a in it.get("author") or []:
            nm = " ".join(x for x in [a.get("given"), a.get("family")] if x) or a.get("name") or ""
            if nm:
                authors.append(nm)
        rec = canonicalize_record(
            {
                "title": title,
                "authors": authors,
                "year": year,
                "venue": (it.get("container-title") or [""])[0] if isinstance(it.get("container-title"), list) else it.get("container-title"),
                "doi": it.get("DOI"),
                "abstract": it.get("abstract"),
                "url": it.get("URL"),
                "citation_count": it.get("is-referenced-by-count"),
                "type": it.get("type"),
                "language": it.get("language"),
            },
            {"source_type": "crossref_api", "locator": f"{locator}#item={i}", "query": query_label},
            i,
        )
        if rec:
            out.append(rec)
    return out


def _openalex_to_records(data, query_label, locator):
    out = []
    for i, it in enumerate((data or {}).get("results") or []):
        title = it.get("title") or it.get("display_name") or ""
        if not title:
            continue
        authors = []
        for a in it.get("authorships") or []:
            nm = ((a.get("author") or {}).get("display_name")) or ""
            if nm:
                authors.append(nm)
        inv = it.get("abstract_inverted_index")
        abstract = ""
        if isinstance(inv, dict) and inv:
            pos = {}
            for w, idxs in inv.items():
                for p in idxs or []:
                    pos[p] = w
            abstract = " ".join(pos[k] for k in sorted(pos))
        rec = canonicalize_record(
            {
                "title": title,
                "authors": authors,
                "year": it.get("publication_year"),
                "venue": ((it.get("primary_location") or {}).get("source") or {}).get("display_name"),
                "doi": it.get("doi"),
                "abstract": abstract,
                "url": it.get("id") or (it.get("primary_location") or {}).get("landing_page_url"),
                "citation_count": it.get("cited_by_count"),
                "type": it.get("type"),
                "language": it.get("language"),
            },
            {"source_type": "openalex_api", "locator": f"{locator}#result={i}", "query": query_label},
            i,
        )
        if rec:
            out.append(rec)
    return out


def _europepmc_to_records(data, query_label, locator):
    out = []
    for i, it in enumerate(((data or {}).get("resultList") or {}).get("result") or []):
        title = it.get("title") or ""
        if not title:
            continue
        rec = canonicalize_record(
            {
                "title": title,
                "authors": it.get("authorString"),
                "year": it.get("pubYear"),
                "venue": it.get("journalTitle"),
                "doi": it.get("doi"),
                "abstract": it.get("abstractText"),
                "url": (f"https://europepmc.org/article/{it.get('source','MED')}/{it.get('id')}" if it.get("id") else ""),
                "citation_count": it.get("citedByCount"),
                "type": it.get("pubType"),
                "pmid": it.get("pmid"),
                "language": it.get("language"),
            },
            {"source_type": "europepmc_api", "locator": f"{locator}#result={i}", "query": query_label},
            i,
        )
        if rec:
            out.append(rec)
    return out


def _build_api_urls(spec_name, plan, rows, per_source):
    """为某个 API 构造 1-2 个真实请求 URL。"""
    urls = []
    dialects = plan.get("dialects") or {}
    expr = plan.get("expression") or plan.get("research_question") or ""
    plain = " ".join(g.get("concept", "") for g in plan.get("groups", []) if g.get("concept")) or plan.get("research_question", "")
    if spec_name == "crossref":
        q = dialects.get("crossref", {}).get("value") or plain
        urls.append(
            "https://api.crossref.org/works?"
            + urllib.parse.urlencode(
                {"query.bibliographic": q, "rows": per_source, "select": "DOI,title,author,issued,container-title,abstract,URL,is-referenced-by-count,type,language"}
            )
            + "&mailto=research@example.org"
        )
    elif spec_name == "openalex":
        q = dialects.get("openalex", {}).get("value") or plain
        urls.append(
            "https://api.openalex.org/works?"
            + urllib.parse.urlencode({"search": q, "per-page": per_source, "mailto": "research@example.org"})
        )
    elif spec_name == "europepmc":
        q = dialects.get("europepmc", {}).get("value") or plan.get("research_question", "")
        urls.append(
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
            + urllib.parse.urlencode({"query": q, "format": "json", "resultType": "core", "pageSize": per_source})
        )
    return [u for u in urls if u]


def retrieve_online(plan, sources=("crossref", "openalex", "europepmc"), per_source=20, timeout=10, retries=1, cache_dir=None, max_calls=6):
    """真实联网检索。返回 (records, log)。失败如实记录、绝不编造。"""
    records = []
    log = []
    calls = 0
    for name in sources:
        if calls >= max_calls:
            log.append({"provider": name, "url": None, "ok": False, "error": "skipped: max_calls reached", "n_results": 0})
            continue
        for url in _build_api_urls(name, plan, None, per_source):
            if calls >= max_calls:
                break
            calls += 1
            key = sha1(url)
            data, meta = _http_get_json(url, timeout=timeout, retries=retries, cache_dir=cache_dir, cache_key=key)
            entry = {
                "provider": name,
                "api": API_SPECS[name]["source"],
                "url": url,
                "retrieved_at": now_iso(),
                "cached": meta.get("cached"),
                "attempts": meta.get("attempts"),
                "http_status": meta.get("status"),
                "elapsed_s": meta.get("elapsed_s"),
                "ok": data is not None,
                "error": meta.get("error"),
                "n_results": 0,
            }
            if data is None:
                log.append(entry)
                continue
            if name == "crossref":
                recs = _crossref_to_records(data, plan.get("research_question", ""), url)
            elif name == "openalex":
                recs = _openalex_to_records(data, plan.get("research_question", ""), url)
            else:
                recs = _europepmc_to_records(data, plan.get("research_question", ""), url)
            entry["n_results"] = len(recs)
            log.append(entry)
            records.extend(recs)
    return records, log


# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------

def dedup_exact(records):
    """轻量完全重复剔除（同 source 同 DOI/标题），保留第一条但记录重复数。

    注意：这只是抽取阶段的机械去重（同一来源内），
    真正的“重复文献识别（只标记不删除）”在 ls_analyze.detect_duplicates 完成。
    """
    seen = {}
    out = []
    for r in records:
        k = (r.get("doi") or "").lower() or "t:" + r["title"].lower()
        if k in seen:
            seen[k]["duplicate_count"] = seen[k].get("duplicate_count", 1) + 1
            continue
        seen[k] = r
        out.append(r)
    return out


def collect_all(case, input_dir, plan, network="auto", cache_dir=None, per_source=20, max_calls=6, timeout=10):
    """返回 (records, retrieval_report)。"""
    report = {"offline": {}, "online": {}, "notes": []}
    from_case = collect_from_case(case)
    report["offline"]["case_candidates"] = len(from_case)
    material_records, scanned, notes = scan_input_dir(input_dir) if input_dir else ([], [], [])
    report["offline"]["material_files"] = scanned
    report["offline"]["material_records"] = len(material_records)
    report["notes"].extend(notes)

    offline = from_case + material_records
    online_records, api_log = [], []
    want_network = network == "always" or (network == "auto" and len(offline) < 5)
    if network == "off" or case.get("network_policy") == "off":
        report["online"] = {"attempted": False, "reason": "网络检索被关闭（--network off 或 case 声明离线）", "log": []}
    elif want_network:
        online_records, api_log = retrieve_online(
            plan, per_source=per_source, cache_dir=cache_dir, max_calls=max_calls, timeout=timeout
        )
        report["online"] = {
            "attempted": True,
            "n_results": len(online_records),
            "log": api_log,
            "ok_providers": sorted({e["provider"] for e in api_log if e.get("ok")}),
            "failed_providers": sorted({e["provider"] for e in api_log if not e.get("ok")}),
        }
    else:
        report["online"] = {
            "attempted": False,
            "reason": f"离线已获得 {len(offline)} 条候选（≥5），按 auto 策略不联网以节省预算",
            "log": [],
        }

    all_records = dedup_exact(offline + online_records)
    report["totals"] = {
        "case_candidates": len(from_case),
        "material_records": len(material_records),
        "online_records": len(online_records),
        "after_exact_dedup": len(all_records),
    }
    return all_records, report
