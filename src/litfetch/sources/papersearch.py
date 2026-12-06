"""接入 openags/paper-search-mcp（https://github.com/openags/paper-search-mcp）。

它覆盖 20 多个数据源（SSRN、Crossref、Semantic Scholar、CORE 等），
我们通过它的命令行 `paper-search` 调用，拿到 JSON 后转成统一的 Paper。
检索和下载都先走它：检索时与 litfetch 自己的 OpenAlex / 知网结果合并；
下载时先用它的 download_with_fallback（数据源原生下载 → 开放仓储 → Unpaywall），
始终关闭其中的 Sci-Hub 选项。没装它时自动跳过，不影响 litfetch 原有流程。
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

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
        citations=_int(p.get("citations")),
        abstract=p.get("abstract") or "",
        sources=[source],
        arxiv_id=extract_arxiv_id(doi) or extract_arxiv_id(p.get("url") or ""),
        rank_hint=rank_hint,
        ps_ids=[f"{source}|{p.get('paper_id')}"] if p.get("paper_id") else [],
    )


def _int(v) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


async def search(query: str, sources: list[str], limit: int = 10, timeout: float = 60,
                 years: str | None = None) -> tuple[list[Paper], dict]:
    """返回 (论文列表, 各数据源错误)。"""
    if not available() or not sources:
        return [], {}
    args = ["paper-search", "search", query, "-n", str(limit), "-s", ",".join(sources),
            "--source-timeout", str(int(max(10, timeout - 15)))]
    if years:
        args += ["-y", years]                  # 只对 Semantic Scholar 生效，其余结果由 litfetch 按年份再筛
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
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


# download_with_fallback 支持“原生下载”的数据源；其他来源（如 openalex）改用 DOI 走 crossref
_NATIVE = {"arxiv", "biorxiv", "medrxiv", "iacr", "semantic", "pubmed", "crossref", "pmc", "core",
           "europepmc", "citeseerx", "doaj", "base", "zenodo", "hal", "ssrn", "openreview"}


def _targets(p: Paper) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for ref in p.ps_ids:
        src, _, pid = ref.partition("|")
        if src in _NATIVE and pid and (src, pid) not in out:
            out.append((src, pid))
    if p.arxiv_id and ("arxiv", p.arxiv_id) not in out:
        out.insert(0, ("arxiv", p.arxiv_id))
    if p.doi and ("crossref", p.doi) not in out:
        out.append(("crossref", p.doi))
    if not out and p.title:
        out.append(("crossref", ""))          # 没有编号时只靠标题查开放仓储
    return out[:2]


async def _run_download(src: str, pid: str, p: Paper, tmp: str, timeout: float, env: dict) -> str:
    args = ["paper-search", "tool", "download_with_fallback", src, pid,
            "--save-path", tmp, "--no-use-scihub"]          # 不使用 Sci-Hub
    if p.doi:
        args += ["--doi", p.doi]
    if p.title and not p.title.startswith("10."):
        args += ["--title", p.title]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return f"超时（{timeout:.0f}s）"
    lines = [ln.strip() for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()]
    return lines[-1] if lines else "无输出"


async def download(p: Paper, unpaywall_email: str = "", timeout: float = 90) -> tuple[bytes | None, str]:
    """用 paper-search 下载一篇。返回 (PDF 内容或 None, 来源说明或失败原因)。"""
    if not available():
        return None, "未安装 paper-search"
    targets = _targets(p)
    if not targets:
        return None, "paper-search：没有可用的编号"
    env = {k: v for k, v in os.environ.items() if "SCIHUB" not in k.upper()}
    if unpaywall_email:
        env["PAPER_SEARCH_MCP_UNPAYWALL_EMAIL"] = unpaywall_email
    errors = []
    with tempfile.TemporaryDirectory(prefix="litfetch-ps-") as tmp:
        for src, pid in targets:
            msg = await _run_download(src, pid, p, tmp, timeout, env)
            path = Path(msg) if msg.lower().endswith(".pdf") and len(msg) < 1000 else None
            try:
                ok = bool(path) and path.is_file() and str(path.resolve()).startswith(str(Path(tmp).resolve()))
            except OSError:
                ok = False
            if ok:
                data = path.read_bytes()
                if b"%PDF" in data[:1024]:
                    pre = path.stem.split("_", 1)[0]       # unpaywall_… / core_… 等，文件名前缀就是来源
                    how = pre if pre.isalpha() else "原生下载"
                    return data, f"paper-search {src}（{how}）"
                errors.append(f"{src}: 文件不是 PDF")
            else:
                errors.append(f"{src}: {msg[:160]}")
    return None, "paper-search：" + "；".join(errors)
