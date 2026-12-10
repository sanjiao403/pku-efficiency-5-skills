"""文本、标识符与题录归一化工具（纯标准库）。"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# ---------------------------------------------------------------- 基础清洗

_WS = re.compile(r"\s+")
_NONWORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>()\[\],;]+", re.IGNORECASE)
_YEAR_RE = re.compile(r"(1[5-9]\d{2}|20\d{2}|21\d{2})")
_ARXIV_RE = re.compile(r"arxiv[:\s/]*([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", re.IGNORECASE)
_PMID_RE = re.compile(r"(?:pmid|pubmed)[:\s/]*(\d{6,9})", re.IGNORECASE)


def as_text(value) -> str:
    """把任意 JSON 值安全压成短文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, dict):
        for key in ("title", "name", "value", "text", "id"):
            if key in value:
                return as_text(value[key])
        return ""
    if isinstance(value, (list, tuple)):
        parts = [as_text(v) for v in value]
        return ", ".join(p for p in parts if p)
    return str(value)


def clean_space(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return _WS.sub(" ", text).strip()


def norm_doi(raw) -> str:
    """DOI 归一化：去 URL 前缀、小写、去尾标点。"""
    doi = as_text(raw).strip()
    if not doi:
        return ""
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.IGNORECASE)
    m = _DOI_RE.search(doi)
    if not m:
        return ""
    doi = m.group(0)
    doi = doi.strip().strip(".,;:)]}\"'")
    return doi.lower()


def extract_dois(text: str) -> list[str]:
    seen: list[str] = []
    for m in _DOI_RE.finditer(text or ""):
        d = norm_doi(m.group(0))
        if d and d not in seen:
            seen.append(d)
    return seen


def norm_title(raw) -> str:
    """标题归一化键：大小写、标点、空白、副标题符号统一。"""
    title = as_text(raw)
    title = unicodedata.normalize("NFKC", title).lower()
    title = title.replace("&amp;", "&")
    title = re.sub(r"<[^>]+>", " ", title)          # 去 HTML/JATS 标签
    title = re.sub(r"[\u2010-\u2015\u2212]", "-", title)
    title = re.sub(r"[^0-9a-z\u4e00-\u9fff\s]+", " ", title)
    return _WS.sub(" ", title).strip()


def title_variants(raw) -> list[str]:
    """同一标题的常见变体，用于宽松匹配（副标题、连字符）。"""
    base = norm_title(raw)
    if not base:
        return []
    out = [base]
    out.append(re.sub(r"\s+", "", base))
    head = re.split(r"[:\-]\s*", base, maxsplit=1)[0].strip()
    if head and len(head) >= 12 and head not in out:
        out.append(head)
    return [v for v in dict.fromkeys(out) if v]


def title_similarity(a, b) -> float:
    ta, tb = norm_title(a), norm_title(b)
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    return SequenceMatcher(None, ta, tb).ratio()


def norm_year(raw) -> str:
    """从任意值里取四位年份；'2020-05-01'、2020、'2020' 都可。"""
    s = as_text(raw)
    m = _YEAR_RE.search(s)
    return m.group(1) if m else ""


def norm_author(raw) -> str:
    """作者归一化为 '姓 名首字母' 或中文姓名；兼容 Crossref/OpenAlex 形状。"""
    if isinstance(raw, dict):
        given = as_text(raw.get("given") or raw.get("first") or raw.get("firstName"))
        family = as_text(raw.get("family") or raw.get("last") or raw.get("lastName"))
        literal = as_text(raw.get("name") or raw.get("literal"))
        if literal and not (given or family):
            raw = literal
        elif family:
            return clean_space((family + " " + given[:1]).lower())
        else:
            raw = given
    name = clean_space(as_text(raw)).lower()
    if not name:
        return ""
    name = re.sub(r"^(dr|prof|professor)\.?\s+", "", name)
    if re.search(r"[\u4e00-\u9fff]", name):
        return name.replace(" ", "")
    parts = [p for p in re.split(r"[\s,]+", name) if p]
    if len(parts) == 1:
        return parts[0]
    return parts[-1] + " " + parts[0][:1]


def norm_authors(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        raw = [p for p in re.split(r";| and |,", raw) if p.strip()]
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    out = []
    for item in raw:
        n = norm_author(item)
        if n and n not in out:
            out.append(n)
    return out


def norm_venue(raw) -> str:
    if isinstance(raw, dict):
        raw = raw.get("display_name") or raw.get("name") or raw.get("title")
    return clean_space(as_text(raw)).lower()


def arxiv_id(raw) -> str:
    m = _ARXIV_RE.search(as_text(raw))
    return m.group(1).lower() if m else ""


def pmid(raw) -> str:
    m = _PMID_RE.search(as_text(raw))
    return m.group(1) if m else ""


def first_author_key(authors: list[str]) -> str:
    return authors[0].split(" ")[0] if authors else ""


# ---------------------------------------------------------------- 分词与相关度

_STOP = {
    "the", "a", "an", "of", "and", "or", "for", "in", "on", "to", "with", "by",
    "from", "at", "as", "is", "are", "be", "we", "our", "this", "that", "these",
    "using", "use", "used", "based", "via", "study", "studies", "analysis",
    "approach", "method", "methods", "results", "new", "novel", "review",
    "toward", "towards", "into", "between", "among", "can", "may", "not",
}


def tokenize(text, min_len: int = 3) -> list[str]:
    """英文词 + 中文双字/三字组；去停用词。"""
    s = norm_title(text)
    out: list[str] = []
    for tok in re.findall(r"[a-z0-9]+", s):
        if len(tok) >= min_len and tok not in _STOP:
            out.append(tok)
    cjk = re.findall(r"[\u4e00-\u9fff]{2,}", s)
    for run in cjk:
        if len(run) <= 3:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def token_set(text) -> set[str]:
    return set(tokenize(text))


def overlap_score(a_terms: set[str], b_terms: set[str]) -> float:
    """覆盖度：交集 / min(|A|,|B|)，对小集合更友好，避免长摘要稀释。"""
    if not a_terms or not b_terms:
        return 0.0
    inter = len(a_terms & b_terms)
    return inter / float(min(len(a_terms), len(b_terms)))


def jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / float(len(a | b) or 1)


# ---------------------------------------------------------------- 类型标记

PREPRINT_HINTS = (
    "arxiv", "biorxiv", "medrxiv", "preprint", "research square", "ssrn",
    "chemrxiv", "osf preprint", "预印本",
)
CONFERENCE_HINTS = (
    "proceedings", "conference", "symposium", "workshop", "meeting",
    "neurips", "nips", "icml", "iclr", "cvpr", "acl", "emnlp", "kdd",
)
CORRECTION_HINTS = (
    "retraction", "retracted", "erratum", "corrigendum", "correction",
    "withdrawn", "撤稿", "更正", "勘误",
)


def venue_kind(venue: str, raw_type: str = "") -> str:
    v = (venue or "").lower()
    t = (raw_type or "").lower()
    if any(h in v for h in PREPRINT_HINTS) or t in ("posted-content", "preprint"):
        return "preprint"
    if any(h in v for h in CONFERENCE_HINTS) or t in ("proceedings-article", "conference"):
        return "conference"
    if t in ("journal-article", "article") or v:
        return "journal"
    return "unknown"


def is_correction_like(title: str, raw_type: str = "") -> str:
    """返回 'retraction' / 'correction' / ''。"""
    t = (title or "").lower()
    ty = (raw_type or "").lower()
    if "retract" in t or "withdraw" in t or "撤稿" in t or ty == "retraction":
        return "retraction"
    if "erratum" in t or "corrigendum" in t or "correction" in t or "勘误" in t or "更正" in t:
        return "correction"
    return ""


def truncate(text: str, limit: int = 300) -> str:
    text = clean_space(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
