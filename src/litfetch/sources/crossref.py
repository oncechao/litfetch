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


async def get_by_doi(client: httpx.AsyncClient, doi: str) -> Paper | None:
    try:
        r = await client.get(f"{API}/works/{doi}", headers=UA, timeout=20)
        if r.status_code != 200:
            return None
        m = r.json()["message"]
    except (httpx.HTTPError, ValueError, KeyError):
        return None
    year = None
    for key in ("published-print", "published-online", "issued"):
        parts = ((m.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break
    authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in m.get("author") or []]
    return Paper(
        title=re.sub(r"<[^>]+>", "", (m.get("title") or [""])[0]),
        authors=[a for a in authors if a],
        year=year,
        venue=(m.get("container-title") or [""])[0],
        publisher=m.get("publisher") or "",
        doi=normalize_doi(m.get("DOI")),
        url=m.get("URL") or f"https://doi.org/{doi}",
        citations=m.get("is-referenced-by-count"),
        sources=["crossref"],
    )
