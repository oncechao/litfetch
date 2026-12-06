"""多源结果合并、去重、打分排序。

去重键：DOI 优先，其次归一化标题。同一篇的期刊版和 SSRN 预印本（DOI 不同、标题相同）
会合并成一条：保留期刊版作为主 DOI，预印本 DOI 放进 alt_dois，下载时也会尝试。

打分 = 0.40·查询词覆盖 + 0.25·数据源相关度位置 + 0.20·被引(对数) + 0.15·期刊等级
各项都在 0~1 之间，公式刻意保持简单透明。
"""

from __future__ import annotations

import math
import re
from datetime import date

from .journals import TIER_WEIGHT, tiers_for
from .models import Paper, norm_title

_PREPRINT_VENUES = ("ssrn", "arxiv", "nber", "working paper", "research papers in economics", "repec")
_STOP = {
    "the", "a", "an", "of", "and", "or", "in", "on", "for", "to", "with", "by", "from", "at", "as",
    "is", "are", "be", "its", "their", "how", "does", "do", "what", "evidence", "effect", "effects",
    "impact", "study", "analysis", "role",
}


def _is_preprint(p: Paper) -> bool:
    v = (p.venue or "").lower()
    return any(k in v for k in _PREPRINT_VENUES) or p.doi.startswith(("10.2139/ssrn", "10.48550/", "10.3386/"))


def _merge_into(base: Paper, other: Paper) -> None:
    # 期刊版优先作为主记录
    if _is_preprint(base) and not _is_preprint(other) and other.doi:
        if base.doi and base.doi not in base.alt_dois:
            base.alt_dois.append(base.doi)
        base.doi, base.venue, base.publisher = other.doi, other.venue, other.publisher
        base.url = other.url or base.url
        base.year = other.year or base.year
    elif other.doi and other.doi != base.doi and other.doi not in base.alt_dois:
        base.alt_dois.append(other.doi)
    for attr in ("venue", "publisher", "url", "abstract", "arxiv_id", "openalex_id", "cnki_url"):
        if not getattr(base, attr) and getattr(other, attr):
            setattr(base, attr, getattr(other, attr))
    if not base.year and other.year:
        base.year = other.year
    if len(other.authors) > len(base.authors):
        base.authors = other.authors
    if other.citations is not None:
        base.citations = max(base.citations or 0, other.citations)
    for u in other.pdf_urls:
        if u not in base.pdf_urls:
            base.pdf_urls.append(u)
    for u in other.oa_landings:
        if u not in base.oa_landings:
            base.oa_landings.append(u)
    for s in other.sources:
        if s not in base.sources:
            base.sources.append(s)
    for i in other.ps_ids:
        if i not in base.ps_ids:
            base.ps_ids.append(i)
    base.rank_hint = max(base.rank_hint, other.rank_hint)


def merge(papers: list[Paper]) -> list[Paper]:
    by_doi: dict[str, Paper] = {}
    by_title: dict[str, Paper] = {}
    out: list[Paper] = []
    for p in papers:
        if not p.title:
            continue
        key_t = norm_title(p.title)
        hit = None
        for d in [p.doi, *p.alt_dois]:
            if d and d in by_doi:
                hit = by_doi[d]
                break
        if hit is None and key_t and len(key_t) >= 12:
            hit = by_title.get(key_t)
        if hit is None:
            out.append(p)
            hit = p
        else:
            _merge_into(hit, p)
        for d in [hit.doi, *hit.alt_dois, p.doi]:
            if d:
                by_doi[d] = hit
        if key_t:
            by_title[key_t] = hit
    return out


def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+|[一-鿿]", text.lower())
    return {w for w in words if w not in _STOP and (len(w) > 2 or "一" <= w <= "鿿")}


def score(papers: list[Paper], query: str) -> list[Paper]:
    q = _terms(query)
    this_year = date.today().year
    for p in papers:
        p.tier = sorted(set(p.tier) | set(tiers_for(p.venue)))
        doc = _terms(f"{p.title} {p.title} {p.abstract[:600]}")
        title_terms = _terms(p.title)
        if q:
            cover = 0.7 * len(q & title_terms) / len(q) + 0.3 * len(q & doc) / len(q)
        else:
            cover = 0.0
        cites = p.citations or 0
        # 新论文被引少是正常的：按发表年数折算
        age = max(this_year - (p.year or this_year), 0) + 1
        cite_s = min(math.log1p(cites) / math.log1p(2000), 1.0)
        cite_s = max(cite_s, min(math.log1p(cites / age * 3) / math.log1p(300), 1.0))
        tier_s = max((TIER_WEIGHT.get(t, 0) for t in p.tier), default=0.0)
        p.score = round(0.40 * cover + 0.25 * p.rank_hint + 0.20 * cite_s + 0.15 * tier_s, 4)
    return papers


def sort_papers(papers: list[Paper], by: str = "score") -> list[Paper]:
    if by == "cites":
        return sorted(papers, key=lambda p: p.citations or 0, reverse=True)
    if by == "year":
        return sorted(papers, key=lambda p: (p.year or 0, p.score), reverse=True)
    return sorted(papers, key=lambda p: p.score, reverse=True)
