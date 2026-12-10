"""litfetch 命令行入口。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import __version__, core
from .config import CONFIG_FILE, HOME, PROFILE_DIR, load_config
from .models import Paper

console = Console(stderr=False)
err = Console(stderr=True)


def _authors(p: Paper) -> str:
    if not p.authors:
        return ""
    first = p.authors[0]
    return first + (" 等" if p.lang == "zh" else " et al.") if len(p.authors) > 1 else first


def _print_table(papers: list[Paper], title: str = "") -> None:
    t = Table(title=title or None, show_lines=False, header_style="bold", expand=True)
    t.add_column("#", justify="right", no_wrap=True)
    t.add_column("年份", no_wrap=True)
    t.add_column("被引", justify="right", no_wrap=True)
    t.add_column("标题", ratio=5)
    t.add_column("作者", ratio=2)
    t.add_column("期刊/来源", ratio=3)
    t.add_column("标签", no_wrap=True)
    for i, p in enumerate(papers, 1):
        tags = list(p.tier)
        if p.pdf_urls or p.arxiv_id:
            tags.append("OA")
        if any(d.startswith("10.2139/ssrn") for d in [p.doi, *p.alt_dois]):
            tags.append("SSRN")
        t.add_row(
            str(i), str(p.year or ""), str(p.citations if p.citations is not None else ""),
            p.title, _authors(p), p.venue, " ".join(tags),
        )
    console.print(t)


def _paper_json(p: Paper) -> dict:
    d = p.to_dict()
    d["abstract"] = d["abstract"][:500]
    for k in ("rank_hint", "openalex_id", "ps_ids"):
        d.pop(k, None)
    return d


async def cmd_search(a) -> int:
    cfg = load_config()
    sources = [s.strip() for s in a.sources.split(",")] if a.sources else None
    if a.zh:
        sources = ["cnki"]
    papers, notes = await core.search(
        cfg, a.query, a.n, a.years, a.field, sources, a.top, a.sort, headless=a.headless,
        journal=a.journal,
    )
    if a.json:
        print(json.dumps({"query": a.query, "notes": notes, "papers": [_paper_json(p) for p in papers]},
                         ensure_ascii=False, indent=1))
        return 0
    for n in notes:
        err.print(f"[yellow]提示：{n}[/yellow]")
    if not papers:
        console.print("没有找到结果。")
        return 1
    _print_table(papers, f"“{a.query}” 共 {len(papers)} 条")
    console.print("下载：[bold]litfetch get 1 3 5[/bold]（或 1-10）  只看顶刊：加 --top  按被引排序：--sort cites")
    return 0


async def cmd_snowball(a, direction: str) -> int:
    cfg = load_config()
    seed, papers = await core.snowball(cfg, a.paper, direction, a.n)
    if seed is None:
        err.print("没找到这篇论文。")
        return 1
    if a.json:
        print(json.dumps({"seed": _paper_json(seed), "papers": [_paper_json(p) for p in papers]},
                         ensure_ascii=False, indent=1))
        return 0
    label = "参考文献" if direction == "refs" else "施引文献（谁引用了它）"
    _print_table(papers, f"{seed.title[:60]} 的{label}：{len(papers)} 条")
    console.print("下载：[bold]litfetch get 1 3 5[/bold]")
    return 0


async def cmd_get(a) -> int:
    cfg = load_config()
    items = core.expand_inputs(a.items, a.from_file)
    if not items:
        err.print("请给出要下载的论文：检索序号（如 1 3 5 或 1-10）、DOI、arXiv 号或标题；或用 --from 文件")
        return 2
    dest = Path(a.output).expanduser() if a.output else cfg.download_dir
    mode = "oa" if a.oa_only else ("inst" if a.inst_only else "auto")
    results = await core.download(cfg, items, dest, mode, headless=a.headless, bib=not a.no_bib)
    if a.json:
        print(json.dumps([r.__dict__ for r in results], ensure_ascii=False, indent=1))
    else:
        ok = [r for r in results if r.ok]
        for r in results:
            if r.ok:
                console.print(f"[green]✓[/green] {r.title[:80]}\n   → {r.path}  [dim]({r.via})[/dim]")
            else:
                console.print(f"[red]✗[/red] {r.title[:80] or r.input}\n   [dim]{r.reason}[/dim]")
        console.print(f"\n完成：{len(ok)}/{len(results)} 篇，保存在 {dest}")
    return 0 if all(r.ok for r in results) else 1


async def cmd_login(a) -> int:
    from . import syschrome
    from .browser import Browser, write_login_page

    cfg = load_config()
    wants_cnki = bool(a.only) and a.only.lower() in ("cnki", "知网")
    if not wants_cnki and cfg.inst_browser == "chrome" and syschrome.chrome_installed():
        page = write_login_page(a.only)
        syschrome.open_in_chrome(page.as_uri(), background=False)
        console.print("已在你的 Chrome 里打开登录起始页，请用学校账号逐个登录需要的数据库。\n"
                      "知网需另外运行：[bold]litfetch login cnki[/bold]")
        return 0
    async with Browser(cfg, headless=False) as br:
        await br.login("知网" if wants_cnki else a.only)
    console.print("登录状态已保存到 litfetch 专用浏览器。")
    return 0


async def cmd_status(a) -> int:
    from .browser import Browser

    cfg = load_config()
    console.print(f"配置文件：{CONFIG_FILE}\n下载目录：{cfg.download_dir}\n浏览器配置：{PROFILE_DIR}")
    if not PROFILE_DIR.exists():
        console.print("还没有登录过任何站点。运行 [bold]litfetch login[/bold]。")
        return 0
    async with Browser(cfg, headless=True) as br:
        rows = await br.session_report()
    t = Table(title="已保存登录 Cookie 的站点（仅显示名称，过期与否以实际下载为准）")
    t.add_column("站点")
    t.add_column("Cookie 名")
    for d, names in rows:
        t.add_row(d, names)
    console.print(t)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="litfetch",
        description="经管文献检索与下载：先用 paper-search 多源检索和下载，再用 OpenAlex、学校登录（CARSI / VPN）、知网补充。",
    )
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="检索文献（英文默认 paper-search 多源 + OpenAlex，含中文默认知网）")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=20, help="返回条数（默认 20）")
    s.add_argument("-y", "--years", help="年份，如 2015-  2018-2023  2024")
    s.add_argument("--field", default="econmgmt", choices=["econmgmt", "econ", "mgmt", "all"],
                   help="OpenAlex 学科过滤（默认经济+管理，all 不过滤）")
    s.add_argument("-s", "--sources", help="数据源，逗号分隔：papersearch（paper-search 默认多源）,openalex,ssrn,crossref,semantic,core,cnki …")
    s.add_argument("--zh", action="store_true", help="强制只查知网")
    s.add_argument("--top", action="store_true", help="只保留 UTD24 / FT50 / Top5 / 中文顶刊")
    s.add_argument("-j", "--journal", help="只看某本期刊：刊名或 ISSN，如 \"Acta Psychologica\" 或 1355-5855")
    s.add_argument("--sort", default="score", choices=["score", "cites", "year"])
    s.add_argument("--headless", action="store_true", default=None, help="知网检索时隐藏浏览器窗口")
    s.add_argument("--json", action="store_true", help="输出 JSON（给脚本或 Claude 用）")

    for name, help_ in (("refs", "列出一篇论文的参考文献"), ("cites", "列出引用了这篇论文的文献")):
        r = sub.add_parser(name, help=help_)
        r.add_argument("paper", help="DOI、标题或上次检索的序号")
        r.add_argument("-n", type=int, default=50)
        r.add_argument("--json", action="store_true")

    g = sub.add_parser("get", help="下载：检索序号 / DOI / arXiv 号 / 标题，可混用")
    g.add_argument("items", nargs="*")
    g.add_argument("-o", "--output", help="保存目录（默认见配置文件）")
    g.add_argument("--from", dest="from_file", help="从文件批量读取：每行一个 DOI/标题/参考文献，或 .bib")
    g.add_argument("--oa-only", action="store_true", help="只用 paper-search 和开放获取，不开浏览器")
    g.add_argument("--inst-only", action="store_true", help="跳过开放获取，直接用学校登录下载")
    g.add_argument("--headless", action="store_true", default=None, help="隐藏浏览器窗口（更容易被人机验证拦截）")
    g.add_argument("--no-bib", action="store_true", help="不写 references.bib")
    g.add_argument("--json", action="store_true")

    lg = sub.add_parser("login", help="打开浏览器，用学校账号（CARSI）登录各数据库和知网")
    lg.add_argument("only", nargs="?", help="只打开某个库，如 cnki、wiley、jstor")

    sub.add_parser("status", help="查看配置和已保存的登录状态")
    return ap


def main(argv: list[str] | None = None) -> None:
    a = build_parser().parse_args(argv)
    HOME.mkdir(parents=True, exist_ok=True)
    handlers = {
        "search": cmd_search,
        "get": cmd_get,
        "login": cmd_login,
        "status": cmd_status,
        "refs": lambda a: cmd_snowball(a, "refs"),
        "cites": lambda a: cmd_snowball(a, "cites"),
    }
    try:
        code = asyncio.run(handlers[a.cmd](a))
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
