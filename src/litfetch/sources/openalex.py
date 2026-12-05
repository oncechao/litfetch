"""OpenAlex：主力元数据源。

经管覆盖好、免费、带被引数和全部开放获取地址（数据与 Unpaywall 同源），
还能按学科领域过滤、查参考文献和施引文献。
"""

from __future__ import annotations

import os

import httpx

from ..models import Paper, extract_arxiv_id, normalize_doi

API = "https://api.openalex.org"
UA = {"User-Agent": "litfetch/0.1 (academic literature tool)"}
_API_KEY = os.environ.get("OPENALEX_API_KEY", "")


class QuotaExceeded(Exception):
    """OpenAlex 当日免费额度用完（HTTP 429）。"""


def set_api_key(key: str) -> None:
    global _API_KEY
    if key:
        _API_KEY = key


async def _get(client: httpx.AsyncClient, path: str, params: dict) -> httpx.Response:
    if _API_KEY:
        params = {**params, "api_key": _API_KEY}
    r = await client.get(API + path, params=params, headers=UA, timeout=30)
    if r.status_code == 429:
        raise QuotaExceeded(r.headers.get("retry-after", ""))
    return r

# OpenAlex 领域：14 = Business, Management and Accounting；20 = Economics, Econometrics and Finance；
# 18 = Decision Sciences
FIELDS = {
    "econ": "20",
    "mgmt": "14|18",
    "econmgmt": "20|14|18",
}

_SELECT = (
    "id,doi,title,publication_year,cited_by_count,primary_location,best_oa_location,"
    "locations,authorships,type,abstract_inverted_index,ids"
)


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos: list[tuple[int, str]] = []
    for word, idxs in inv.items():
        pos.extend((i, word) for i in idxs)
    return " ".join(w for _, w in sorted(pos))


def work_to_paper(w: dict, rank_hint: float = 0.0) -> Paper:
    pl = w.get("primary_location") or {}
    src = pl.get("source") or {}
    pdfs: list[str] = []
    best = w.get("best_oa_location") or {}
    for loc in [best, *(w.get("locations") or [])]:
        u = (loc or {}).get("pdf_url")
        if u and u not in pdfs:
            pdfs.append(u)
    landings: list[str] = []
    for loc in w.get("locations") or []:
        loc = loc or {}
        if loc.get("is_oa") and not loc.get("pdf_url") and loc.get("landing_page_url"):
            if loc["landing_page_url"] not in landings:
                landings.append(loc["landing_page_url"])
    arxiv = ""
    for loc in w.get("locations") or []:
        arxiv = arxiv or extract_arxiv_id((loc or {}).get("landing_page_url") or "")
    doi = normalize_doi(w.get("doi"))
    arxiv = arxiv or extract_arxiv_id(doi)
    return Paper(
        title=(w.get("title") or "").strip(),
        authors=[(a.get("author") or {}).get("display_name", "") for a in w.get("authorships") or []],
        year=w.get("publication_year"),
        venue=src.get("display_name") or "",
        publisher=src.get("host_organization_name") or "",
        doi=doi,
        url=pl.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else ""),
        pdf_urls=pdfs,
        oa_landings=landings,
        citations=w.get("cited_by_count"),
        abstract=_abstract(w.get("abstract_inverted_index")),
        sources=["openalex"],
        arxiv_id=arxiv,
        openalex_id=(w.get("id") or "").rsplit("/", 1)[-1],
        rank_hint=rank_hint,
    )


def _year_filter(years: str | None) -> str | None:
    """'2015-' / '2015-2020' / '2020' → OpenAlex 过滤语法。"""
    if not years:
        return None
    years = years.strip()
    if "-" in years:
        a, b = (years.split("-", 1) + [""])[:2]
        if a and b:
            return f"publication_year:{a}-{b}"
        if a:
            return f"publication_year:>{int(a) - 1}"
        if b:
            return f"publication_year:<{int(b) + 1}"
    return f"publication_year:{years}"


async def search(
    client: httpx.AsyncClient,
    query: str,
    limit: int = 25,
    field: str | None = "econmgmt",
    years: str | None = None,
    issns: list[str] | None = None,
) -> list[Paper]:
    filters = ["type:!paratext|erratum|retraction"]
    if issns:
        filters.append("primary_location.source.issn:" + "|".join(issns[:100]))
    elif field and field in FIELDS:
        filters.append(f"primary_topic.field.id:{FIELDS[field]}")
    yf = _year_filter(years)
    if yf:
        filters.append(yf)
    params = {
        "search": query,
        "filter": ",".join(filters),
        "per_page": str(min(max(limit, 1), 200)),
        "select": _SELECT,
    }
    r = await _get(client, "/works", params)
    r.raise_for_status()
    results = r.json().get("results", [])
    n = max(len(results), 1)
    return [work_to_paper(w, rank_hint=1 - i / n) for i, w in enumerate(results)]


async def get_by_doi(client: httpx.AsyncClient, doi: str) -> Paper | None:
    r = await _get(client, f"/works/doi:{doi}", {"select": _SELECT})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return work_to_paper(r.json())


async def get_by_id(client: httpx.AsyncClient, oa_id: str) -> Paper | None:
    r = await _get(client, f"/works/{oa_id}", {"select": _SELECT})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return work_to_paper(r.json())


async def match_title(client: httpx.AsyncClient, text: str) -> Paper | None:
    """按标题或一整条参考文献找最可能的那篇。

    先用 Crossref 的参考文献匹配（免费，且擅长解析整条引文），拿到 DOI 后查 OpenAlex 单篇（不耗检索额度）。
    """
    from . import crossref

    doi = await crossref.match_bibliographic(client, text)
    if doi:
        try:
            p = await get_by_doi(client, doi)
        except QuotaExceeded:
            p = None
        return p or await crossref.get_by_doi(client, doi)
    params = {"search": text[:300], "per_page": "1", "select": _SELECT}
    r = await _get(client, "/works", params)
    r.raise_for_status()
    res = r.json().get("results", [])
    return work_to_paper(res[0]) if res else None


async def _works_by_filter(client: httpx.AsyncClient, flt: str, limit: int, sort: str) -> list[Paper]:
    params = {"filter": flt, "per_page": str(min(limit, 200)), "sort": sort, "select": _SELECT}
    r = await _get(client, "/works", params)
    r.raise_for_status()
    return [work_to_paper(w) for w in r.json().get("results", [])]


async def references(client: httpx.AsyncClient, oa_id: str, limit: int = 200) -> list[Paper]:
    """这篇论文引用了哪些文献。"""
    return await _works_by_filter(client, f"cited_by:{oa_id}", limit, "cited_by_count:desc")


async def cited_by(client: httpx.AsyncClient, oa_id: str, limit: int = 50) -> list[Paper]:
    """哪些文献引用了这篇论文（按被引数排序）。"""
    return await _works_by_filter(client, f"cites:{oa_id}", limit, "cited_by_count:desc")
