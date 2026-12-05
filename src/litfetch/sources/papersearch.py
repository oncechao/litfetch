"""接入 openags/paper-search-mcp（https://github.com/openags/paper-search-mcp）。

它覆盖 20 多个数据源（SSRN、Crossref、Semantic Scholar、CORE 等），
我们通过它的命令行 `paper-search` 调用，拿到 JSON 后转成统一的 Paper。
没装它时自动跳过，不影响 OpenAlex 和知网。
"""

from __future__ import annotations

import ast
import asyncio
import json
import shutil

from ..models import Paper, extract_arxiv_id, normalize_doi


def available() -> bool:
    return shutil.which("paper-search") is not None


def _to_paper(p: dict, rank_hint: float) -> Paper:
    extra: dict = {}
    raw_extra = p.get("extra")
    if isinstance(raw_extra, str) and raw_extra.startswith("{"):
        try:
            extra = ast.literal_eval(raw_extra)
        except (ValueError, SyntaxError):
            extra = {}
    elif isinstance(raw_extra, dict):
        extra = raw_extra
    year = None
    date = p.get("published_date") or ""
    if date[:4].isdigit() and not date.startswith("1970"):
        year = int(date[:4])
    authors = p.get("authors") or ""
    if isinstance(authors, str):
        authors = [a.strip() for a in authors.split(";") if a.strip()]
    source = p.get("source") or "paper-search"
    doi = normalize_doi(p.get("doi"))
    venue = extra.get("container_title") or extra.get("venue") or ""
    if source == "ssrn":
        venue = venue or "SSRN Working Paper"
    pdf = p.get("pdf_url") or ""
    return Paper(
        title=(p.get("title") or "").strip(),
        authors=authors,
        year=year,
        venue=venue,
        publisher=extra.get("publisher") or "",
        doi=doi,
        url=p.get("url") or "",
        pdf_urls=[pdf] if pdf else [],
        citations=p.get("citations") if isinstance(p.get("citations"), int) else None,
        abstract=p.get("abstract") or "",
        sources=[source],
        arxiv_id=extract_arxiv_id(doi) or extract_arxiv_id(p.get("url") or ""),
        rank_hint=rank_hint,
    )


async def search(query: str, sources: list[str], limit: int = 10, timeout: float = 60) -> tuple[list[Paper], dict]:
    """返回 (论文列表, 各数据源错误)。"""
    if not available() or not sources:
        return [], {}
    proc = await asyncio.create_subprocess_exec(
        "paper-search", "search", query, "-n", str(limit), "-s", ",".join(sources),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return [], {",".join(sources): f"paper-search 超时（{timeout:.0f}s）"}
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return [], {",".join(sources): "paper-search 输出无法解析"}
    if "error" in data and "papers" not in data:
        return [], {",".join(sources): str(data["error"])}
    papers_raw = data.get("papers") or []
    # 每个数据源内部按出现顺序给相关度位置分
    by_src: dict[str, int] = {}
    counts = data.get("source_results") or {}
    papers = []
    for p in papers_raw:
        src = p.get("source") or ""
        i = by_src.get(src, 0)
        by_src[src] = i + 1
        n = max(int(counts.get(src) or limit), 1)
        papers.append(_to_paper(p, rank_hint=1 - i / n))
    return papers, data.get("errors") or {}
