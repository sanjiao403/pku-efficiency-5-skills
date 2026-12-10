"""非结构化参考文献串解析（Crossref `unstructured` / 纯文本 reference）。

真实 Crossref / EuropePMC / 出版商响应里，参考文献经常只有一条自由文本
（`unstructured`），没有结构化的 title/DOI/year。这里做**保守抽取**：
只从这条原文里取 DOI / 年份 / 题名 / 作者 / 出处，抽不到就留空，
绝不用模型记忆补全缺失字段。
"""

from __future__ import annotations

import re

from . import text as T

# 参考文献里常见、但不应被当作题名的片段
_VENUE_HINTS = (
    "journal", "proceedings", "conference", "symposium", "workshop", "press",
    "advances in", "transactions", "letters", "reports",
    "springer", "elsevier", "wiley", "acm", "ieee", "nature", "science",
    "cell", "lancet", "bmj", "plos", "arxiv", "biorxiv", "medrxiv", "ssrn",
    "vol.", "vol ", "pp.", "pp ", "no.", "issue", "pages",
)
_AUTHOR_HINT = re.compile(
    r"(et\s+al\.?|\band\b|;|\b[A-Z][a-z]+,\s*[A-Z]\.|\b[A-Z]\.\s*[A-Z]\.|"
    r"[\u4e00-\u9fff]{2,4}[,，、])")
_YEAR = re.compile(r"(?<![\d:])(1[89]\d{2}|20\d{2}|21\d{2})(?![\d:])")
_YEAR_WITH_CTX = re.compile(r"(?:[;:,.(]\s*)(1[89]\d{2}|20\d{2})(?![\d])")
_NUMBERING = re.compile(r"^\s*(?:\[\d+\]|\(\d+\)|\d{1,3}[.)])\s*")
_DOI_TAIL = re.compile(r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)\S+", re.IGNORECASE)


def looks_like_reference(raw: str) -> bool:
    """粗判一段自由文本是否像参考文献（避免把普通句子当题录）。"""
    s = T.clean_space(raw)
    if len(s) < 25 or len(s) > 1200:
        return False
    words = s.split()
    if len(words) < 6:
        return False
    return bool(_YEAR.search(s) or T.extract_dois(s) or _AUTHOR_HINT.search(s))


def _split_segments(text: str) -> list[str]:
    """按句末标点切段，但保护缩写（et al. / J. / vol. / doi.）不被切断。"""
    protected = re.sub(r"\b(Jr|Sr|Prof|Dr|Inc|Ltd|vol|no|pp|Eds?|ed)\.", r"\1<DOT>", text)
    parts = re.split(r"(?<=[.!?])\s+", protected)
    return [p.replace("<DOT>", ".").strip() for p in parts if p.strip()]


def _len_units(text: str) -> int:
    """词数（中文按字计），用于判断一段文本像不像题名。"""
    t = T.clean_space(text)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    latin = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9\-']*", t))
    return latin + cjk


def _is_author_segment(seg: str) -> bool:
    """判断一段是否像作者列表：'Smith J, Lee K' / 'Vaswani A, et al.' / '王强, 李明'。"""
    if len(seg) > 300:
        return False
    low = seg.lower()
    if "et al" in low:
        return True
    if re.search(r"[\u4e00-\u9fff]{2,4}[、,，]", seg):
        return True
    chunks = [c.strip(" .") for c in re.split(r"[;、,]", seg) if c.strip(" .")]
    if not chunks:
        return False
    name_like = sum(1 for c in chunks
                    if re.match(r"^[A-Z][A-Za-z\-']+(?:\s+[A-Z]\.?)?$", c)
                    or re.match(r"^[A-Z]\.\s*[A-Z][A-Za-z\-']+$", c))
    return name_like >= 1 and name_like >= 0.5 * len(chunks) and len(chunks) <= 15


def _is_venue_segment(seg: str) -> bool:
    low = seg.lower().strip()
    if "doi" in low or "http" in low:
        return False
    if re.match(r"^(in\b|in:|proceedings|advances in|transactions|arxiv|biorxiv|"
                r"preprint|technical report)", low):
        return True
    words = seg.split()
    if not words or len(words) > 18:
        return False
    return any(h in low for h in _VENUE_HINTS) or bool(
        re.match(r"^[A-Z][A-Za-z&.\- ]{2,60}\s*,?\s*\d+", seg))


def _clean_title(seg: str) -> str:
    s = T.clean_space(seg).strip(" .;,")
    s = _DOI_TAIL.sub("", s).strip(" .;,")
    return s


def parse_unstructured(raw: str) -> dict:
    """从一条自由文本参考文献里抽取字段；返回只含**确实抽到**的字段。

    返回键：raw_reference / doi / title / year / authors / venue / arxiv /
            parse_rule（命中的规则，供复核）/ confidence
    """
    out: dict = {}
    s = T.clean_space(raw or "")
    if not s:
        return out
    out["raw_reference"] = s[:600]
    body = _NUMBERING.sub("", s)

    dois = T.extract_dois(body)
    if dois:
        out["doi"] = dois[0]
    arx = re.search(r"arxiv[:\s/]*([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", body, re.IGNORECASE)
    if arx:
        out["arxiv"] = arx.group(1)

    # 去掉 DOI 尾巴，避免它污染题名/年份
    body_no_doi = _DOI_TAIL.sub("", body)
    segs = _split_segments(body_no_doi)
    if not segs:
        return out

    author_idx = 0
    authors: list[str] = []
    if _is_author_segment(segs[0]):
        authors = _parse_authors(segs[0])
        author_idx = 1
        out["parse_rule"] = "author-first-segment"
    elif len(segs) > 1 and not _YEAR.search(segs[0]) and len(segs[0].split()) <= 3:
        author_idx = 1
        out["parse_rule"] = "short-lead-segment"
    if authors:
        out["authors"] = authors

    # 题名：作者段之后的第一个"不像出处"的段；优先取词数最多的一段
    title = ""
    title_idx = -1
    for i in range(author_idx, min(len(segs), author_idx + 3)):
        seg = segs[i]
        if _YEAR.search(seg) and len(seg.split()) <= 3:
            break
        cand = _clean_title(seg)
        if (cand.lower().startswith(("http://", "https://", "www."))
                or len(cand) < 10 or _len_units(cand) < 2):
            continue
        if not _is_venue_segment(cand):
            title, title_idx = cand, i
            break
    if not title:
        # 退化：取最长的一段，但必须真的像标题
        cands = [(_len_units(_clean_title(x)), i)
                 for i, x in enumerate(segs[author_idx:], start=author_idx)]
        cands.sort(key=lambda t: (-t[0], t[1]))
        while cands and _is_venue_segment(_clean_title(segs[cands[0][1]])):
            cands.pop(0)
        if cands and cands[0][0] >= 2:
            cand = _clean_title(segs[cands[0][1]])
            if len(cand) >= 10 and not cand.lower().startswith(("http://", "https://")):
                title, title_idx = cand, cands[0][1]
                out.setdefault("parse_rule", "longest-segment")
    if title:
        out["title"] = title

    # 年份：优先取题名之后、带卷期上下文的年份；否则取最后一个 4 位年份
    after = segs[(title_idx + 1):] if title_idx >= 0 else segs
    year = ""
    for seg in after:
        m = _YEAR_WITH_CTX.search(seg)
        if m:
            year = m.group(1)
            break
    if not year:
        for seg in reversed(after or segs):
            m = _YEAR.search(seg)
            if m:
                year = m.group(1)
                break
    if year:
        out["year"] = year

    # 出处：题名之后、含字母且不像 URL 的一段
    if title_idx >= 0:
        for seg in segs[title_idx + 1:]:
            if "http" in seg.lower() or "doi" in seg.lower():
                continue
            if re.match(r"^(pp|p|vol|no|pages?|doi|https?)\b", seg.strip(), re.IGNORECASE):
                continue
            if _is_venue_segment(seg) or (len(seg.split()) <= 12 and re.search(r"[A-Za-z]{4}", seg)
                                          and not _YEAR.search(seg)):
                out["venue"] = _clean_title(seg)[:120]
                break

    out["confidence"] = round(
        0.4 * bool(out.get("title")) + 0.3 * bool(out.get("doi"))
        + 0.2 * bool(out.get("year")) + 0.1 * bool(out.get("authors")), 2)
    return out


def _norm_name_part(part: str) -> str:
    """'Smith J' / 'J. Smith' → 'smith j'，与结构化响应的 family+initial 键对齐。"""
    part = T.clean_space(part).strip(" .,")
    if not part:
        return ""
    if re.search(r"[\u4e00-\u9fff]", part):
        return part.replace(" ", "")
    m = re.match(r"^([A-Z][A-Za-z\-']+)\s+((?:[A-Z]\.?\s*)+)$", part)
    if m:
        return (m.group(1).lower() + " " + m.group(2).strip(" .")[0].lower()).strip()
    m = re.match(r"^((?:[A-Z]\.?\s*)+)\s*([A-Z][A-Za-z\-']+)$", part)
    if m:
        return (m.group(2).lower() + " " + m.group(1).strip(" .")[0].lower()).strip()
    m = re.match(r"^([A-Z][A-Za-z\-']+),\s*((?:[A-Z]\.?\s*)+)$", part)
    if m:
        return (m.group(1).lower() + " " + m.group(2).strip(" .")[0].lower()).strip()
    return T.norm_author(part)


def _parse_authors(seg: str) -> list[str]:
    seg = re.sub(r"\bet\s+al\.?", "", seg, flags=re.IGNORECASE)
    seg = re.sub(r"\band\b", ",", seg, flags=re.IGNORECASE)
    authors: list[str] = []
    for part in re.split(r"[;、,]", seg):
        part = part.strip(" .;,")
        if not part or len(part) < 2:
            continue
        name = _norm_name_part(part)
        if not re.search(r"[a-z\u4e00-\u9fff]", name):
            continue
        if name not in authors:
            authors.append(name)
    return authors[:10]
