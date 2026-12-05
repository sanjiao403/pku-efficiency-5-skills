"""可选的联网引文查询（Crossref / OpenAlex / EuropePMC / Semantic Scholar）。

原则：
  * 默认关闭，只有 case.json 允许（allow_network / sources 指定 API）或调用方显式
    `--online` 时才发起请求；
  * 每次请求都有超时与调用上限；失败、限流、无权限一律降级并写入 sources.log，
    绝不用模型记忆补造文献或引用边；
  * 返回的原始响应交给 Ingestor.collect 走同一套解析，来源标注为 api:<名字>。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import text as T

USER_AGENT = ("q04-citation-track/1.0 (skill; mailto:{mailto})")


@dataclass
class OnlineLog:
    calls: int = 0
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    entries: list[dict] = field(default_factory=list)
    payloads: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def record(self, api: str, url: str, status: str, detail: str, count: int = 0) -> None:
        self.entries.append({"api": api, "url": url, "status": status,
                             "detail": T.truncate(detail, 300), "records": count})
        if status == "ok":
            self.ok += 1
        elif status == "skipped":
            self.skipped += 1
        else:
            self.failed += 1


class OnlineClient:
    def __init__(self, mailto: str = "", timeout: int = 15, max_calls: int = 12,
                 sleep_s: float = 0.6, log=None) -> None:
        self.mailto = mailto or "anonymous@example.org"
        self.timeout = timeout
        self.max_calls = max_calls
        self.sleep_s = sleep_s
        self.log = log or (lambda *a, **k: None)
        self.state = OnlineLog()

    # ------------------------------------------------------------ HTTP
    def _get_json(self, api: str, url: str, headers: dict | None = None):
        if self.state.calls >= self.max_calls:
            self.state.record(api, url, "skipped", f"达到调用上限 {self.max_calls}")
            return None
        self.state.calls += 1
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT.format(mailto=self.mailto),
            "Accept": "application/json",
            **(headers or {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(4 * 1024 * 1024)
            data = json.loads(raw.decode("utf-8", "replace"))
            self.state.record(api, url, "ok", f"HTTP {resp.status}", count=_count_records(data))
            time.sleep(self.sleep_s)
            return data
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read(300).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            status = "rate_limited" if exc.code in (429, 503) else "http_error"
            if exc.code in (401, 403):
                status = "no_permission"
            if exc.code == 404:
                status = "not_found"
            self.state.record(api, url, status, f"HTTP {exc.code} {body}")
            return None
        except Exception as exc:  # noqa: BLE001  (URLError/timeout/JSON)
            self.state.record(api, url, "network_error", f"{type(exc).__name__}: {exc}")
            return None

    # ------------------------------------------------------------ APIs
    def crossref(self, doi: str):
        """Crossref：/works/{doi} 含 reference 列表（种子引用了谁）。"""
        if not doi:
            self.state.record("crossref", "-", "skipped", "无 DOI，无法查询")
            return None
        url = f"https://api.crossref.org/works/{urllib.parse.quote(doi)}"
        data = self._get_json("crossref", url)
        if not data or "message" not in data:
            return None
        msg = data["message"]
        refs = msg.get("reference") or []
        if not refs:
            self.state.notes.append("Crossref 未返回该 DOI 的参考文献列表（数据库缺失，非零结果）")
        return {"reference": refs}

    def openalex(self, doi: str = "", title: str = "", directions=("backward", "forward")):
        out: dict = {}
        ident = f"doi:{doi}" if doi else ("title.search:" + urllib.parse.quote(title or ""))
        if not doi and not title:
            return out
        url = (f"https://api.openalex.org/works/{urllib.parse.quote(ident)}"
               f"?mailto={urllib.parse.quote(self.mailto)}")
        data = self._get_json("openalex", url)
        if data:
            if "referenced_works" in data and "backward" in directions:
                out["referenced_works"] = data.get("referenced_works") or []
            if "cited_by_api_url" in data and "forward" in directions:
                out["_cited_by_api_url"] = data.get("cited_by_api_url")
            out["_openalex_work"] = {
                "id": data.get("id"), "doi": data.get("doi"), "title": data.get("title"),
                "publication_year": data.get("publication_year"),
                "authorships": data.get("authorships"),
                "primary_location": data.get("primary_location"),
                "cited_by_count": data.get("cited_by_count"),
            }
        # 前向：单独请求 cited_by_api_url（OpenAlex 的施引列表）
        api_url = out.pop("_cited_by_api_url", None)
        if api_url and "forward" in directions:
            sep = "&" if "?" in api_url else "?"
            citer_url = api_url + f"{sep}per-page=100&mailto={urllib.parse.quote(self.mailto)}"
            cdata = self._get_json("openalex", citer_url)
            if cdata and cdata.get("results"):
                out["citations"] = cdata["results"]
            else:
                self.state.notes.append("OpenAlex cited_by 无结果：该文献可能尚无施引记录")
        return out

    def europepmc(self, doi: str = "", pmid: str = "", directions=("backward", "forward")):
        out: dict = {}
        if not pmid:
            query = f'DOI:"{doi}"' if doi else ""
            if not query:
                return out
            url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
                   + urllib.parse.urlencode({"query": query, "format": "json",
                                             "resultType": "lite", "pageSize": 5}))
            data = self._get_json("europepmc", url)
            results = ((data or {}).get("resultList") or {}).get("result") or []
            if not results:
                self.state.notes.append("EuropePMC 未收录该 DOI（无权限以外的真实空结果）")
                return out
            pmid = str(results[0].get("pmid") or results[0].get("id") or "")
            out["_europepmc_hit"] = results[0]
        if not pmid:
            return out
        if "backward" in directions:
            url = (f"https://www.ebi.ac.uk/europepmc/webservices/rest/MED/{pmid}/references"
                   "?format=json&pageSize=100")
            data = self._get_json("europepmc", url)
            refs = (((data or {}).get("referenceList") or {}).get("reference")) or []
            if refs:
                out["reference"] = refs
        if "forward" in directions:
            url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
                   + urllib.parse.urlencode({"query": f"CITES:{pmid}_MED", "format": "json",
                                             "resultType": "lite", "pageSize": 100}))
            data = self._get_json("europepmc", url)
            res = ((data or {}).get("resultList") or {}).get("result") or []
            if res:
                out["citations"] = res
        return out

    def semanticscholar(self, doi: str = "", directions=("backward", "forward")):
        out: dict = {}
        if not doi:
            return out
        base = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{urllib.parse.quote(doi)}"
        fields = "title,year,authors,venue,externalIds,abstract"
        if "backward" in directions:
            data = self._get_json("semanticscholar",
                                  f"{base}/references?fields={fields}&limit=100")
            items = [d.get("citedPaper") for d in ((data or {}).get("data") or []) if d.get("citedPaper")]
            if items:
                out["reference"] = items
        if "forward" in directions:
            data = self._get_json("semanticscholar",
                                  f"{base}/citations?fields={fields}&limit=100")
            items = [d.get("citingPaper") for d in ((data or {}).get("data") or []) if d.get("citingPaper")]
            if items:
                out["citations"] = items
        return out

    # ------------------------------------------------------------ 汇总
    def enrich(self, doi: str, title: str = "", pmid: str = "",
               apis=("crossref", "openalex", "semanticscholar", "europepmc"),
               directions=("backward", "forward")) -> list[tuple[str, dict]]:
        """返回 [(source_label, wrapper_dict)]，wrapper 交给 Ingestor.collect。"""
        payloads: list[tuple[str, dict]] = []
        merged: dict = {}
        for api in apis:
            try:
                if api == "crossref":
                    part = self.crossref(doi)
                elif api == "openalex":
                    part = self.openalex(doi, title, directions)
                elif api == "europepmc":
                    part = self.europepmc(doi, pmid, directions)
                elif api == "semanticscholar":
                    part = self.semanticscholar(doi, directions)
                else:
                    continue
            except Exception as exc:  # noqa: BLE001
                self.state.record(api, "-", "error", f"{type(exc).__name__}: {exc}")
                continue
            if not part:
                continue
            self.state.payloads.append({"api": api, "keys": sorted(part.keys())})
            for key, val in part.items():
                if key.startswith("_"):
                    merged.setdefault(key, val)
                    continue
                merged.setdefault(key, []).extend(val if isinstance(val, list) else [val])
        if merged:
            wrapper = {
                "doi": doi,
                "title": title,
                "_source": "online",
            }
            for key, val in merged.items():
                if key.startswith("_"):
                    continue
                wrapper[key] = val
            payloads.append(("api:multi", wrapper))
        return payloads


def _count_records(data) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("results", "data", "message"):
            val = data.get(key)
            if isinstance(val, list):
                return len(val)
            if isinstance(val, dict):
                for k2 in ("reference", "referenceList", "resultList"):
                    if k2 in val:
                        v2 = val[k2]
                        if isinstance(v2, list):
                            return len(v2)
                        if isinstance(v2, dict):
                            for k3 in ("reference", "result"):
                                if isinstance(v2.get(k3), list):
                                    return len(v2[k3])
        for key in ("resultList", "referenceList"):
            if isinstance(data.get(key), dict):
                for k3 in ("result", "reference"):
                    if isinstance(data[key].get(k3), list):
                        return len(data[key][k3])
    return 0
