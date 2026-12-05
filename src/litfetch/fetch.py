"""开放获取下载：把一篇论文解析成所有可能的免费 PDF 地址，并发尝试，第一个有效的胜出。

候选来源：arXiv、NBER 工作论文、OpenAlex 记录的所有 OA 地址、Unpaywall（配置邮箱后）、
Semantic Scholar openAccessPdf。每个候选都要校验文件头是 %PDF，避免把付费墙页面存成 .pdf。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx

from .models import Paper

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_PDF_BYTES = 150 * 1024 * 1024


def is_pdf(data: bytes | None) -> bool:
    return bool(data) and b"%PDF" in data[:1024]


def safe_filename(p: Paper, ext: str = ".pdf") -> str:
    author = p.first_author_surname or "Unknown"
    year = str(p.year) if p.year else "nd"
    if p.lang == "zh" or re.search(r"[一-鿿]", p.title):
        short = p.title[:40]
    else:
        words = re.findall(r"[A-Za-z0-9]+", p.title)
        short = " ".join(words[:10])
    name = f"{author}_{year}_{short}"
    name = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(".")
    return name[:150] + ext


def unique_path(directory: Path, filename: str) -> Path:
    path = directory / filename
    stem, suffix = path.stem, path.suffix
    i = 2
    while path.exists():
        path = directory / f"{stem} ({i}){suffix}"
        i += 1
    return path


async def _unpaywall(client: httpx.AsyncClient, doi: str, email: str) -> list[str]:
    if not (doi and email):
        return []
    try:
        r = await client.get(f"https://api.unpaywall.org/v2/{doi}", params={"email": email}, timeout=15)
        if r.status_code != 200:
            return []
        data = r.json()
    except (httpx.HTTPError, ValueError):
        return []
    urls = []
    for loc in [data.get("best_oa_location") or {}, *(data.get("oa_locations") or [])]:
        u = (loc or {}).get("url_for_pdf")
        if u and u not in urls:
            urls.append(u)
    return urls


async def _semantic_scholar(client: httpx.AsyncClient, doi: str) -> list[str]:
    if not doi:
        return []
    try:
        r = await client.get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}",
            params={"fields": "openAccessPdf"}, timeout=10,
        )
        if r.status_code != 200:
            return []
        u = ((r.json() or {}).get("openAccessPdf") or {}).get("url")
        return [u] if u else []
    except (httpx.HTTPError, ValueError):
        return []


_META_PDF = re.compile(
    r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']'
    r'|<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
    re.I,
)


async def _landing_pdf(client: httpx.AsyncClient, url: str) -> list[str]:
    """开放仓储（HAL、机构库等）落地页里通常有 citation_pdf_url。"""
    try:
        r = await client.get(url, headers={"User-Agent": BROWSER_UA}, timeout=15, follow_redirects=True)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return []
        return [a or b for a, b in _META_PDF.findall(r.text[:300_000])][:2]
    except httpx.HTTPError:
        return []


async def oa_candidates(client: httpx.AsyncClient, p: Paper, unpaywall_email: str = "") -> list[str]:
    urls: list[str] = []
    if p.arxiv_id:
        urls.append(f"https://arxiv.org/pdf/{p.arxiv_id}")
    for d in [p.doi, *p.alt_dois]:
        m = re.match(r"10\.3386/(w\d+)", d or "")
        if m:
            w = m.group(1)
            urls.append(f"https://www.nber.org/system/files/working_papers/{w}/{w}.pdf")
    urls.extend(p.pdf_urls)
    extra = await asyncio.gather(
        _unpaywall(client, p.doi, unpaywall_email),
        _semantic_scholar(client, p.doi),
        *(_landing_pdf(client, u) for u in p.oa_landings[:3]),
    )
    for lst in extra:
        urls.extend(lst)
    seen, out = set(), []
    for u in urls:
        if u and u not in seen and u.startswith("http"):
            seen.add(u)
            out.append(u)
    return out


async def _try_url(client: httpx.AsyncClient, url: str, attempts: int = 2) -> tuple[str, bytes | None, str]:
    """失败是暂时性的（超时、连接错误、429、5xx）时重试一次。"""
    for i in range(attempts):
        u, data, err = await _try_url_once(client, url)
        if data or not _transient(err) or i == attempts - 1:
            return u, data, err
        await asyncio.sleep(2 * (i + 1))
    return url, None, "重试仍失败"


def _transient(err: str) -> bool:
    return err in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504") or err.endswith(
        ("Timeout", "TimeoutException", "ConnectError", "ReadError", "RemoteProtocolError", "ConnectTimeout", "ReadTimeout"))


async def _try_url_once(client: httpx.AsyncClient, url: str) -> tuple[str, bytes | None, str]:
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/pdf,*/*;q=0.8"}
    try:
        async with client.stream("GET", url, headers=headers, timeout=httpx.Timeout(25, connect=10), follow_redirects=True) as r:
            if r.status_code != 200:
                return url, None, f"HTTP {r.status_code}"
            chunks, size = [], 0
            async for chunk in r.aiter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size == len(chunk) and not is_pdf(chunk[:1024]) and len(chunk) >= 1024:
                    return url, None, "不是 PDF（可能是落地页或付费墙）"
                if size > MAX_PDF_BYTES:
                    return url, None, "文件过大"
            data = b"".join(chunks)
            return (url, data, "") if is_pdf(data) else (url, None, "不是 PDF（可能是落地页或付费墙）")
    except httpx.HTTPError as e:
        return url, None, type(e).__name__


async def download_oa(
    client: httpx.AsyncClient, p: Paper, dest_dir: Path, unpaywall_email: str = ""
) -> tuple[Path | None, str, list[str]]:
    """返回 (保存路径或 None, 来源 URL 或失败原因, 尝试过的地址)。"""
    cands = await oa_candidates(client, p, unpaywall_email)
    if not cands:
        return None, "没有已知的开放获取版本", []
    tasks = [asyncio.create_task(_try_url(client, u)) for u in cands]
    errors = []
    try:
        for fut in asyncio.as_completed(tasks):
            url, data, err = await fut
            if data:
                dest_dir.mkdir(parents=True, exist_ok=True)
                path = unique_path(dest_dir, safe_filename(p))
                path.write_bytes(data)
                return path, url, cands
            errors.append(f"{url[:70]} → {err}")
    finally:
        for t in tasks:
            t.cancel()
    return None, "开放获取地址都没取到 PDF：" + "；".join(errors[:4]), cands


async def download_from(
    client: httpx.AsyncClient, p: Paper, urls: list[str], dest_dir: Path
) -> tuple[Path | None, str]:
    """并发尝试给定地址，第一个拿到真 PDF 的保存下来。返回 (路径或 None, 来源地址或失败原因)。"""
    if not urls:
        return None, "没有地址"
    tasks = [asyncio.create_task(_try_url(client, u)) for u in urls]
    errors = []
    try:
        for fut in asyncio.as_completed(tasks):
            url, data, err = await fut
            if data:
                dest_dir.mkdir(parents=True, exist_ok=True)
                path = unique_path(dest_dir, safe_filename(p))
                path.write_bytes(data)
                return path, url
            errors.append(f"{url[:60]} → {err}")
    finally:
        for t in tasks:
            t.cancel()
    return None, "；".join(errors[:3])


# ---------------- BibTeX ----------------

def _bib_escape(s: str) -> str:
    return (s or "").replace("{", "\\{").replace("}", "\\}")


def bibtex_entry(p: Paper) -> tuple[str, str]:
    surname = re.sub(r"\W+", "", p.first_author_surname) or "anon"
    first_word = next((w for w in re.findall(r"[A-Za-z]+", p.title) if w.lower() not in {"the", "a", "an", "on", "of"}), "")
    key = f"{surname}{p.year or ''}{first_word}".lower() if not re.search(r"[一-鿿]", surname) else f"{surname}{p.year or ''}"
    is_wp = any(k in (p.venue or "").lower() for k in ("ssrn", "working paper", "nber", "arxiv"))
    etype = "misc" if is_wp else "article"
    fields = [
        ("title", "{" + _bib_escape(p.title) + "}"),
        ("author", _bib_escape(" and ".join(p.authors))),
        ("year", str(p.year or "")),
        ("journal" if etype == "article" else "howpublished", _bib_escape(p.venue)),
        ("doi", p.doi),
        ("url", p.url if not p.doi else ""),
    ]
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return key, f"@{etype}{{{key},\n{body}\n}}\n"


def append_bib(bib_path: Path, p: Paper) -> None:
    key, entry = bibtex_entry(p)
    existing = bib_path.read_text(encoding="utf-8") if bib_path.exists() else ""
    if p.doi and p.doi in existing.lower():
        return
    if re.search(r"@\w+\{" + re.escape(key) + ",", existing):
        suffix = "b"
        while re.search(r"@\w+\{" + re.escape(key + suffix) + ",", existing):
            suffix = chr(ord(suffix) + 1)
        entry = entry.replace("{" + key + ",", "{" + key + suffix + ",", 1)
    with bib_path.open("a", encoding="utf-8") as f:
        f.write(("\n" if existing else "") + entry)
