"""检索与下载的总流程。"""

from __future__ import annotations

import asyncio
import difflib
import json
import random
import re
import sys
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from pathlib import Path

import httpx

from . import rank
from .config import LAST_SEARCH, Config
from .fetch import append_bib, download_from, download_oa, safe_filename, unique_path
from .models import Paper, extract_arxiv_id, has_cjk, norm_title, normalize_doi
from .sources import crossref, openalex, papersearch

QUOTA_NOTE = ("OpenAlex 今日免费检索额度已用完（不带 API key 约每天 100 次）。"
              "到 openalex.org 注册免费 API key，填进 ~/.litfetch/config.toml 的 openalex_api_key，额度提高 10 倍")

# 英文检索先交给 paper-search 的多个数据源，再并上 litfetch 自己的 OpenAlex（带学科过滤和期刊等级）
PS_DEFAULT = ["openalex", "crossref", "semantic", "ssrn", "core", "openaire", "europepmc", "doaj", "base"]
EN_DEFAULT = ["papersearch", "openalex"]
ZH_DEFAULT = ["cnki"]                        # paper-search 不含知网，中文仍走知网
PAPERSEARCH_SOURCES = {
    "ssrn", "crossref", "semantic", "core", "openaire", "base", "doaj", "zenodo",
    "arxiv", "pubmed", "europepmc", "dblp", "hal", "openreview", "citeseerx",
    "google_scholar", "pmc", "acm", "biorxiv", "medrxiv", "iacr", "unpaywall",
}


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------- 检索 ----------------

async def search(
    cfg: Config,
    query: str,
    limit: int = 20,
    years: str | None = None,
    field: str = "econmgmt",
    sources: list[str] | None = None,
    top: bool = False,
    sort: str = "score",
    headless: bool | None = None,
    journal: str | None = None,
) -> tuple[list[Paper], list[str]]:
    if not sources:
        sources = ZH_DEFAULT if has_cjk(query) or has_cjk(journal or "") else EN_DEFAULT
    notes: list[str] = []
    fetch_n = max(limit * 5, 60) if top else limit
    collected: list[Paper] = []
    venue_names: list[str] = []          # 限定期刊时，用来筛其他数据源的结果

    async with httpx.AsyncClient() as client:
        jrnl = None
        oa_quota = False
        if journal:
            try:
                jrnl = await openalex.find_journal(client, journal)
            except openalex.QuotaExceeded:
                oa_quota = True
            except httpx.HTTPError:
                pass
            if not jrnl:                      # OpenAlex 没有或额度用完：改查 Crossref（无每日额度）
                cr = await crossref.find_journal(client, journal)
                if cr:
                    jrnl = openalex.Journal(name=cr[0], issns=cr[1], names=[cr[0]])
            if oa_quota:
                notes.append(QUOTA_NOTE)
            if jrnl:
                venue_names = jrnl.names
                notes.append(f"限定期刊：{jrnl.name}（ISSN {', '.join(jrnl.issns)}）")
            else:
                venue_names = [journal]
                notes.append(f"OpenAlex 和 Crossref 都没找到期刊“{journal}”，只按刊名筛选其他数据源的结果")
            fetch_n = max(fetch_n, limit * 3, 100)    # 期刊内检索：多取一些再筛
        jobs = []
        if jrnl:                              # 期刊内检索：Crossref 按 ISSN 查，不受 OpenAlex 额度影响
            jobs.append(("crossref", crossref.search_journal(client, jrnl.issns, query, fetch_n, years)))
        if "openalex" in sources and not (journal and not jrnl) and not oa_quota:
            issns = None
            if jrnl:
                issns = jrnl.issns
            elif top:
                from .journals import tier_issns
                issns = await tier_issns(client) or None
            jobs.append(("openalex", openalex.search(
                client, query, fetch_n, None if field == "all" else field, years, issns)))
        ps = [s for s in sources if s in PAPERSEARCH_SOURCES]
        if "papersearch" in sources:
            ps = list(dict.fromkeys(PS_DEFAULT + ps))
        if ps:
            if papersearch.available():
                # 限定期刊时把刊名带进查询，Crossref 等按引文匹配的数据源更容易命中该刊；结果之后再按刊名筛
                ps_query = f"{query} {jrnl.name if jrnl else journal}" if journal else query
                jobs.insert(0, ("paper-search", papersearch.search(
                    ps_query, ps, min(max(5, fetch_n // 2), 30), timeout=90, years=years)))
            else:
                notes.append("未安装 paper-search，已跳过：" + ",".join(ps))
        results = await asyncio.gather(*(j for _, j in jobs), return_exceptions=True)
        if any(isinstance(r, openalex.QuotaExceeded) for r in results):
            notes.append(QUOTA_NOTE)
            fallback = [s for s in ("crossref", "semantic") if s not in sources]
            if fallback and papersearch.available():
                res, errs = await papersearch.search(query, fallback, max(5, fetch_n // 2))
                collected.extend(res)
                notes.append("已改用 " + ",".join(fallback) + " 检索，结果质量会差一些")
        for (name, _), res in zip(jobs, results):
            if isinstance(res, openalex.QuotaExceeded):
                continue
            if isinstance(res, Exception):
                notes.append(f"{name} 出错：{type(res).__name__} {str(res)[:80]}")
            elif isinstance(res, tuple):
                papers, errs = res
                collected.extend(papers)
                notes.extend(f"{k} 出错：{v}" for k, v in errs.items())
            else:
                collected.extend(res)

    if "cnki" in sources:
        from .browser import Browser
        from .sources import cnki

        async with Browser(cfg, headless=headless) as br:
            papers, msg = await cnki.search(br, query, fetch_n, years)
            collected.extend(papers)
            if msg:
                notes.append("知网：" + msg)

    merged = rank.merge(collected)
    if venue_names:
        want = {openalex.norm_venue(n) for n in venue_names}
        merged = [p for p in merged if openalex.norm_venue(p.venue) in want]
    if years:
        merged = [p for p in merged if _in_years(p.year, years)]
    rank.score(merged, query)
    if top:
        merged = [p for p in merged if p.tier]
    merged = rank.sort_papers(merged, sort)[:limit]
    save_last(merged)
    return merged, notes


def _in_years(year: int | None, years: str) -> bool:
    if not year:
        return True
    if "-" in years:
        a, b = (years.split("-", 1) + [""])[:2]
        return (not a or year >= int(a)) and (not b or year <= int(b))
    return str(year) == years.strip()


def save_last(papers: list[Paper]) -> None:
    LAST_SEARCH.parent.mkdir(parents=True, exist_ok=True)
    LAST_SEARCH.write_text(json.dumps([p.to_dict() for p in papers], ensure_ascii=False), encoding="utf-8")


def load_last() -> list[Paper]:
    try:
        return [Paper.from_dict(d) for d in json.loads(LAST_SEARCH.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return []


# ---------------- 引用扩展 ----------------

async def snowball(cfg: Config, ident: str, direction: str, limit: int) -> tuple[Paper | None, list[Paper]]:
    async with httpx.AsyncClient() as client:
        seed = await resolve_one(client, ident, load_last())
        if not seed:
            return None, []
        if not seed.openalex_id and seed.doi:
            seed = await openalex.get_by_doi(client, seed.doi) or seed
        if not seed.openalex_id:
            return seed, []
        fn = openalex.references if direction == "refs" else openalex.cited_by
        try:
            papers = await fn(client, seed.openalex_id, limit)
        except openalex.QuotaExceeded:
            _log(QUOTA_NOTE)
            return seed, []
    rank.score(papers, seed.title)
    if direction == "refs":
        papers = rank.sort_papers(papers, "cites")
    save_last(papers)
    return seed, papers


# ---------------- 解析输入 ----------------

def expand_inputs(items: list[str], from_file: str | None) -> list[str]:
    out = list(items)
    if from_file:
        text = Path(from_file).expanduser().read_text(encoding="utf-8", errors="replace")
        if from_file.endswith(".bib"):
            for entry in re.split(r"\n(?=@)", text):
                m = re.search(r"\bdoi\s*=\s*[{\"]([^}\"]+)", entry, re.I)
                t = re.search(r"\btitle\s*=\s*[{\"]+([^}\"]+)", entry, re.I)
                if m:
                    out.append(m.group(1))
                elif t:
                    out.append(t.group(1))
        else:
            out.extend(line.strip() for line in text.splitlines() if line.strip())
    return out


def _expand_ranges(items: list[str]) -> list[str]:
    """支持 `1-5` 这样的序号区间。"""
    out = []
    for it in items:
        m = re.fullmatch(r"(\d{1,3})-(\d{1,3})", it.strip())
        if m:
            out.extend(str(i) for i in range(int(m.group(1)), int(m.group(2)) + 1))
        else:
            out.append(it)
    return out


async def resolve_one(client: httpx.AsyncClient, token: str, last: list[Paper]) -> Paper | None:
    token = token.strip()
    if re.fullmatch(r"\d{1,3}", token):
        i = int(token) - 1
        return last[i] if 0 <= i < len(last) else None
    if "cnki.net" in token:
        return Paper(title="", url=token, cnki_url=token, lang="zh", sources=["cnki"])
    doi = normalize_doi(token)
    arxiv = extract_arxiv_id(token)
    if arxiv and not doi:
        doi = f"10.48550/arxiv.{arxiv}"
    if doi:
        try:
            p = await openalex.get_by_doi(client, doi)
        except (httpx.HTTPError, openalex.QuotaExceeded):
            p = None
        p = p or await crossref.get_by_doi(client, doi) or Paper(title=doi, doi=doi)
        p.arxiv_id = p.arxiv_id or arxiv
        return p
    try:
        return await openalex.match_title(client, token)
    except (httpx.HTTPError, openalex.QuotaExceeded):
        return None


async def _enrich(client: httpx.AsyncClient, p: Paper) -> Paper:
    """下载前补全免费来源：找同标题的工作论文版本，并从 OpenAlex 取各版本的开放获取地址（单篇查询不耗检索额度）。"""
    if p.lang == "zh":
        return p
    if p.title and not p.title.startswith("10."):
        for d in await crossref.find_versions(client, p.title):
            if d != p.doi and d not in p.alt_dois:
                p.alt_dois.append(d)
    dois = ([p.doi] if p.doi and "openalex" not in p.sources else []) + p.alt_dois
    for d in dois[:5]:
        try:
            oa = await openalex.get_by_doi(client, d)
        except (httpx.HTTPError, openalex.QuotaExceeded):
            continue
        if not oa:
            continue
        for u in oa.pdf_urls:
            if u not in p.pdf_urls:
                p.pdf_urls.append(u)
        for u in oa.oa_landings:
            if u not in p.oa_landings:
                p.oa_landings.append(u)
        p.arxiv_id = p.arxiv_id or oa.arxiv_id
        if d == p.doi:
            p.citations = p.citations if p.citations is not None else oa.citations
    return p


# 学校没订阅时再找作者公开的版本：这些数据源常收录预印本、工作论文、机构仓储里的全文
FALLBACK_SOURCES = ["core", "base", "openaire", "semantic", "citeseerx", "ssrn", "zenodo", "google_scholar"]


_PUBLISHER_HOSTS = ("sciencedirect.com", "elsevier.com", "wiley.com", "tandfonline.com", "sagepub.com", "springer.com",
                    "informs.org", "aom.org", "jstor.org", "emerald.com", "cambridge.org", "oup.com", "doi.org",
                    "aeaweb.org", "uchicago.edu/doi")


def _publisher_host(url: str) -> bool:
    """出版社自己的地址学校没订就下不了，不必再试。"""
    return any(h in url for h in _PUBLISHER_HOSTS)


def _hard_host(url: str) -> bool:
    """这些站点通常要登录或有强验证，直接下载基本拿不到。"""
    return any(h in url for h in ("academia.edu", "researchgate.net"))


def _same_title(a: str, b: str) -> bool:
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return False
    return na == nb or difflib.SequenceMatcher(None, na, nb).ratio() > 0.92


async def _fallback_search(client: httpx.AsyncClient, p: Paper, dest: Path, cfg: Config,
                           oa_tried: bool) -> tuple[Path | None, str, str]:
    """返回 (路径, 途径, 来源地址或说明)。"""
    notes = []
    if not oa_tried:
        path, info, _ = await download_oa(client, p, dest, cfg.unpaywall_email)
        if path:
            return path, "开放获取", info
        notes.append("开放获取：无")
    if p.title and not p.title.startswith("10.") and papersearch.available():
        found, _ = await papersearch.search(p.title, FALLBACK_SOURCES, limit=5, timeout=45)
        urls: list[str] = []
        for q in found:
            if not _same_title(q.title, p.title):
                continue
            urls += [u for u in q.pdf_urls if u not in urls and u not in p.pdf_urls and not _publisher_host(u)]
            if q.doi.startswith("10.2139/") and q.doi not in p.alt_dois:
                p.alt_dois.append(q.doi)       # SSRN 工作论文版，后面用 Chrome 下
        if urls:
            path, info = await download_from(client, p, urls, dest)
            if path:
                return path, "其他公开版本", info
        notes.append(f"多源检索找到 {len(urls)} 个全文地址，均未取到 PDF" if urls else "多源检索没找到公开全文")
    return None, "", "；".join(notes)


# ---------------- 下载 ----------------

def _with_oa(info: str, oa_reason: str) -> str:
    if not oa_reason or oa_reason == "知网文献":
        return info
    return f"{info}（开放获取：{oa_reason[:80]}）"

@dataclass
class Result:
    input: str
    title: str
    ok: bool
    path: str = ""
    via: str = ""
    reason: str = ""


async def download(
    cfg: Config,
    items: list[str],
    dest: Path,
    mode: str = "auto",           # auto / oa / inst
    headless: bool | None = None,
    bib: bool = True,
) -> list[Result]:
    last = load_last()
    items = _expand_ranges(items)
    results: list[Result] = []
    todo: list[tuple[str, Paper]] = []

    async with httpx.AsyncClient() as client:
        resolved = await asyncio.gather(*(resolve_one(client, t, last) for t in items))
        for tok, p in zip(items, resolved):
            if p is None:
                results.append(Result(tok, "", False, reason="无法识别：既不是检索序号、DOI，也没按标题找到"))
            else:
                todo.append((tok, p))

        # 第零阶段：先交给 paper-search（数据源原生下载 → 开放仓储 → Unpaywall；不用 Sci-Hub），并发
        rest = todo
        if mode in ("auto", "oa") and papersearch.available():
            en_todo = [(t, p) for t, p in todo if p.lang != "zh"]
            if en_todo:
                _log(f"先用 paper-search 下载 {len(en_todo)} 篇……")
                sem = asyncio.Semaphore(4)

                async def ps_one(tok: str, p: Paper):
                    async with sem:
                        try:
                            data, info = await asyncio.wait_for(
                                papersearch.download(p, cfg.unpaywall_email, timeout=75), 120)
                        except asyncio.TimeoutError:
                            data, info = None, "paper-search 超时"
                    return tok, p, data, info

                ps_failed: dict[str, str] = {}
                for tok, p, data, info in await asyncio.gather(*(ps_one(t, p) for t, p in en_todo)):
                    if data:
                        dest.mkdir(parents=True, exist_ok=True)
                        path = unique_path(dest, safe_filename(p))
                        path.write_bytes(data)
                        results.append(Result(tok, p.title, True, str(path), "paper-search", info))
                        _log(f"  ✓ {p.title[:60]}（{info}）")
                    else:
                        ps_failed[tok] = info
                rest = [(t, p) for t, p in todo if p.lang == "zh" or t in ps_failed]
                if ps_failed:
                    _log(f"paper-search 没拿到 {len(ps_failed)} 篇，改用 litfetch 原有途径……")
        await asyncio.gather(*(_enrich(client, p) for _, p in rest))

        # 第一阶段：开放获取（并发）
        need_browser: list[tuple[str, Paper, str]] = []
        if mode in ("auto", "oa"):
            sem = asyncio.Semaphore(4)

            async def oa_one(tok: str, p: Paper):
                if p.lang == "zh":
                    return tok, p, None, "知网文献"
                async with sem:
                    path, info, _ = await download_oa(client, p, dest, cfg.unpaywall_email)
                return tok, p, path, info

            for tok, p, path, info in await asyncio.gather(*(oa_one(t, p) for t, p in rest)):
                if path:
                    results.append(Result(tok, p.title, True, str(path), "开放获取", info))
                else:
                    need_browser.append((tok, p, info))
        else:
            need_browser = [(t, p, "") for t, p in rest]

    # 第二阶段：机构订阅（你的 Chrome）+ 知网（专用浏览器），串行并带随机间隔
    if need_browser and mode in ("auto", "inst"):
        from . import syschrome

        _log(f"开放获取未覆盖 {len(need_browser)} 篇，改用学校登录状态下载……")
        zh = [(t, p, r) for t, p, r in need_browser if p.lang == "zh"]
        en = [(t, p, r) for t, p, r in need_browser if p.lang != "zh"]
        use_chrome = cfg.inst_browser == "chrome" and syschrome.chrome_installed()

        if en and use_chrome:
            async with httpx.AsyncClient() as client:
                outs = await syschrome.download_many(
                    client, [p for _, p, _ in en], dest, (cfg.delay_min, cfg.delay_max), _log,
                    auto_accept_terms=cfg.auto_accept_terms, user_wait=cfg.user_wait,
                )
            for (tok, p, oa_reason), (path, info) in zip(en, outs):
                if path:
                    results.append(Result(tok, p.title, True, str(path), "机构订阅（Chrome）", info))
                else:
                    results.append(Result(tok, p.title, False, reason=_with_oa(info, oa_reason)))
            en = []

        if en or zh:
            from .browser import Browser
            from .sources import cnki

            async with Browser(cfg, headless=headless) as br:
                for i, (tok, p, oa_reason) in enumerate(en + zh):
                    if i:
                        lo, hi = (cfg.cnki_delay_min, cfg.cnki_delay_max) if p.lang == "zh" else (cfg.delay_min, cfg.delay_max)
                        await asyncio.sleep(random.uniform(lo, hi))
                    _log(f"  [{i + 1}/{len(en) + len(zh)}] {p.title[:70] or tok}")
                    try:
                        if p.lang == "zh":
                            path, info = await cnki.download(br, p, dest)
                            via = "知网"
                        else:
                            path, info = await br.institutional_download(p, dest)
                            via = "机构订阅"
                    except Exception as e:  # noqa: BLE001  单篇失败不影响其余
                        path, info, via = None, f"{type(e).__name__}: {str(e)[:120]}", ""
                    if path:
                        results.append(Result(tok, p.title, True, str(path), via, info))
                    else:
                        results.append(Result(tok, p.title, False, reason=_with_oa(info, oa_reason)))
    else:
        for tok, p, info in need_browser:
            results.append(Result(tok, p.title, False, reason=info or "未尝试机构下载"))

    # 第三阶段：学校没订阅 / 机构下载失败的英文文献，换其他途径：
    #   ① 多源检索（CORE、BASE、OpenAIRE、Semantic Scholar、SSRN、Zenodo…）里作者公开的全文
    #   ② Google Scholar 右侧的 [PDF] 链接（作者主页、学校仓储、RePEc 等），先直接下，不行再用 Chrome 下
    #   ③ SSRN 工作论文版（用 Chrome 下）
    # 每一步都有超时，不等你操作；拿不到就如实报告。
    if cfg.fallback_search and mode == "auto":
        papers_by_tok = {t: p for t, p in todo}
        failed = [r for r in results if not r.ok and r.input in papers_by_tok and papers_by_tok[r.input].lang != "zh"]
        if failed:
            from . import syschrome
            _log(f"机构下载没拿到 {len(failed)} 篇，改找其他公开版本……")
            notes: dict[str, list[str]] = {r.input: [] for r in failed}

            def done(r: Result, path: Path, via: str, info: str) -> None:
                r.ok, r.path, r.via, r.reason = True, str(path), via, info
                _log(f"  ✓ {r.title[:60]}（{via}）")

            async with httpx.AsyncClient() as client:
                # ① 多源检索：并发，每篇最多 60 秒
                sem = asyncio.Semaphore(2)

                async def fb(r: Result):
                    async with sem:
                        try:
                            return r, await asyncio.wait_for(
                                _fallback_search(client, papers_by_tok[r.input], dest, cfg, oa_tried=True), 60)
                        except asyncio.TimeoutError:
                            return r, (None, "", "多源检索超时")

                for r, (path, via, info) in await asyncio.gather(*(fb(r) for r in failed)):
                    if path:
                        done(r, path, via, info)
                    elif info:
                        notes[r.input].append(info)

                # ② Google Scholar：串行、带间隔，每篇一次查询
                left = [r for r in failed if not r.ok]
                use_gs = syschrome.chrome_installed() and syschrome.js_allowed()
                if left and not use_gs:
                    for r in left:
                        notes[r.input].append("Google Scholar：Chrome 未允许 Apple 事件中的 JavaScript，未查")
                gs_blocked = False
                for i, r in enumerate(left if use_gs else []):
                    if gs_blocked:
                        notes[r.input].append("Google Scholar：要求人机验证，未查")
                        continue
                    if i:
                        await asyncio.sleep(random.uniform(cfg.delay_min, cfg.delay_max))
                    p = papers_by_tok[r.input]
                    _log(f"  Google Scholar：{p.title[:60]}")
                    gs_items, why = await syschrome.scholar_links(p.title, _log)
                    if why:
                        notes[r.input].append(f"Google Scholar：{why}")
                        gs_blocked = gs_blocked or "人机验证" in why
                        continue
                    links: list[str] = []
                    versions: list[str] = []
                    for t, ls, ver in gs_items:
                        if _same_title(t, p.title):
                            links += [u for u in ls if u.startswith("http") and not _publisher_host(u) and u not in links]
                            if ver and ver not in versions:
                                versions.append(ver)
                    # 第一屏只有 academia.edu / ResearchGate 这类常要登录的链接时，再看“All versions”里的其他版本（最多 2 组）
                    if versions and all(_hard_host(u) for u in links):
                        for vurl in versions[:2]:
                            await asyncio.sleep(random.uniform(cfg.delay_min, cfg.delay_max))
                            more, _ = await syschrome.scholar_links("", _log, url=vurl)
                            for _t, ls, _v in more:
                                links += [u for u in ls if u.startswith("http") and not _publisher_host(u) and u not in links]
                        links.sort(key=_hard_host)     # 好下的放前面
                        _log(f"    查了“All versions”，共 {len(links)} 个公开链接")
                    if not links:
                        notes[r.input].append("Google Scholar：没有公开 PDF 链接")
                        continue
                    _log(f"    找到 {len(links)} 个公开链接：{', '.join(u.split('/')[2] for u in links[:3])}")
                    path, info = await download_from(client, p, links, dest)
                    if path:
                        done(r, path, "Google Scholar 公开版本", info)
                        continue
                    for u in links[:2]:            # 直接下被拦（Cloudflare 等），换你的 Chrome 下
                        path, info = await syschrome.fetch_via_chrome(u, p, dest)
                        if path:
                            done(r, path, "Google Scholar 公开版本（Chrome）", info)
                            break
                    else:
                        notes[r.input].append(f"Google Scholar：{len(links)} 个链接都没取到 PDF")

                # ③ SSRN 工作论文版
                ssrn_todo: list[tuple[Result, Paper]] = []
                for r in failed:
                    if r.ok:
                        continue
                    p = papers_by_tok[r.input]
                    ssrn = next((d for d in p.alt_dois if d.startswith("10.2139/ssrn.")), "")
                    if ssrn:
                        ssrn_todo.append((r, dc_replace(p, doi=ssrn)))
                if ssrn_todo:
                    _log(f"  有 {len(ssrn_todo)} 篇找到 SSRN 工作论文版，用 Chrome 下载……")
                    outs = await syschrome.download_many(
                        client, [p for _, p in ssrn_todo], dest, (cfg.delay_min, cfg.delay_max), _log,
                        auto_accept_terms=cfg.auto_accept_terms, user_wait=cfg.user_wait,
                    )
                    for (r, p), (path, how) in zip(ssrn_todo, outs):
                        if path:
                            done(r, path, "SSRN 工作论文版", how)
                        else:
                            notes[r.input].append(f"SSRN 版：{how[:60]}")

            for r in failed:
                if not r.ok:
                    r.reason += "（其他途径：" + "；".join(notes[r.input] or ["无"]) + "）"
                    r.reason += " —— 可走图书馆文献传递 / 馆际互借，或写信向作者索取"

    if bib:
        by_title = {p.title: p for _, p in todo}
        bib_path = dest / "references.bib"
        for r in results:
            if r.ok and r.title in by_title:
                dest.mkdir(parents=True, exist_ok=True)
                append_bib(bib_path, by_title[r.title])
    order = {t: i for i, t in enumerate(items)}
    results.sort(key=lambda r: order.get(r.input, 0))
    return results
