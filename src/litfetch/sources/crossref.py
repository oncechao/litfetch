"""Crossref：免费、无每日额度。用于
- 把标题或整条参考文献匹配成 DOI（query.bibliographic 擅长解析引文格式）；
- OpenAlex 不可用时的单篇元数据备用。
"""

from __future__ import annotations

import difflib
import re
import unicodedata

import httpx

from ..models import Paper, normalize_doi

API = "https://api.crossref.org"
UA = {"User-Agent": "litfetch/0.1 (academic literature tool)"}


def _flat(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"[^\w一-鿿]+", "", t.lower())


def _title_matches(candidate: str, text: str) -> bool:
    c, t = _flat(candidate), _flat(text)
    if not c or len(c) < 10:
        return False
    if c in t:                       # 整条参考文献里包含这个标题
        return True
    return difflib.SequenceMatcher(None, c, t).ratio() > 0.85   # 只给了标题（可能有小差异）


async def _matching_dois(client: httpx.AsyncClient, text: str, rows: int = 5) -> list[str]:
    try:
        r = await client.get(
            f"{API}/works",
            params={"query.bibliographic": text[:500], "rows": str(rows), "select": "DOI,title"},
            headers=UA, timeout=20,
        )
        if r.status_code != 200:
            return []
        return [
            normalize_doi(item.get("DOI")) for item in r.json()["message"]["items"]
            if _title_matches((item.get("title") or [""])[0], text)
        ]
    except (httpx.HTTPError, ValueError, KeyError):
        return []


_WP_PREFIX = ("10.3386/", "10.2139/", "10.48550/")


async def match_bibliographic(client: httpx.AsyncClient, text: str) -> str:
    hits = await _matching_dois(client, text)
    # 同一标题有工作论文版（NBER、SSRN）和期刊版时，优先期刊版
    published = [d for d in hits if not d.startswith(_WP_PREFIX)]
    return (published or hits or [""])[0]


async def find_versions(client: httpx.AsyncClient, title: str) -> list[str]:
    """同标题的其他版本（NBER、SSRN、arXiv 工作论文等），供下载时多一条免费来源。"""
    return [d for d in await _matching_dois(client, title, rows=8) if d.startswith(_WP_PREFIX)]


def _to_paper(m: dict, rank_hint: float = 0.0) -> Paper:
    year = None
    for key in ("issued", "published-online", "published-print"):   # issued 是最早的发表日期
        parts = ((m.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break
    authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in m.get("author") or []]
    doi = normalize_doi(m.get("DOI"))
    return Paper(
        title=re.sub(r"<[^>]+>", "", (m.get("title") or [""])[0]),
        authors=[a for a in authors if a],
        year=year,
        venue=(m.get("container-title") or [""])[0],
        publisher=m.get("publisher") or "",
        doi=doi,
        url=m.get("URL") or f"https://doi.org/{doi}",
        citations=m.get("is-referenced-by-count"),
        abstract=re.sub(r"<[^>]+>", "", m.get("abstract") or ""),
        sources=["crossref"],
        rank_hint=rank_hint,
    )


async def get_by_doi(client: httpx.AsyncClient, doi: str) -> Paper | None:
    try:
        r = await client.get(f"{API}/works/{doi}", headers=UA, timeout=20)
        if r.status_code != 200:
            return None
        return _to_paper(r.json()["message"])
    except (httpx.HTTPError, ValueError, KeyError):
        return None


_ISSN = re.compile(r"^\d{4}-?\d{3}[\dxX]$")


def _norm_venue(name: str) -> str:
    t = (name or "").lower().replace("&", " and ")
    t = re.sub(r"^the\s+", "", t.strip())
    return re.sub(r"[^a-z0-9一-鿿]+", "", t)


async def find_journal(client: httpx.AsyncClient, text: str) -> tuple[str, list[str]] | None:
    """刊名或 ISSN → (刊名, ISSN 列表)。Crossref 没有每日额度，作 OpenAlex 的备用。"""
    text = text.strip()
    try:
        if _ISSN.match(text):
            issn = text if "-" in text else f"{text[:4]}-{text[4:]}"
            r = await client.get(f"{API}/journals/{issn}", headers=UA, timeout=20)
            items = [r.json()["message"]] if r.status_code == 200 else []
        else:
            q = text.replace("&", " and ")
            r = await client.get(f"{API}/journals", params={"query": q, "rows": "10"}, headers=UA, timeout=20)
            items = r.json()["message"]["items"] if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError, KeyError):
        return None
    items = [i for i in items if i.get("ISSN")]
    if not items:
        return None
    want = _norm_venue(text)
    exact = [i for i in items if _norm_venue(i.get("title", "")) == want or text.upper() in i["ISSN"]]
    if not exact:
        return None                    # 刊名对不上就不猜，免得搜到别的期刊
    best = max(exact, key=lambda i: (i.get("counts") or {}).get("total-dois") or 0)
    return best["title"], list(dict.fromkeys(best["ISSN"]))


async def search_journal(client: httpx.AsyncClient, issns: list[str], query: str, limit: int = 50,
                         years: str | None = None) -> list[Paper]:
    """在一本期刊内按关键词检索（Crossref /journals/{issn}/works）。"""
    filters = ["type:journal-article"]
    if years:
        a, _, b = years.partition("-") if "-" in years else (years, "", years)
        if a:
            filters.append(f"from-pub-date:{a}-01-01")
        if b:
            filters.append(f"until-pub-date:{b}-12-31")
    seen: dict[str, Paper] = {}
    for issn in issns[:2]:
        try:
            r = await client.get(f"{API}/journals/{issn}/works", headers=UA, timeout=30, params={
                "query.bibliographic": query, "filter": ",".join(filters), "rows": str(min(limit, 200)),
            })
            if r.status_code != 200:
                continue
            items = r.json()["message"]["items"]
        except (httpx.HTTPError, ValueError, KeyError):
            continue
        n = max(len(items), 1)
        for i, m in enumerate(items):
            p = _to_paper(m, rank_hint=1 - i / n)
            if p.doi and p.doi not in seen:
                seen[p.doi] = p
        if seen:
            break
    return list(seen.values())
