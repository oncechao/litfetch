"""中国知网检索与下载（浏览器方式，复用 CARSI 机构登录）。

检索表单、结果表格选择器和下载链路改编自 wuruiqi/cnki-mcp（MIT License，
https://github.com/wuruiqi/cnki-mcp），其 2026 年实测结论：
- 旧的 GET 检索参数已失效，必须在 kns8s 首页填表提交；
- 点“PDF下载”后真实文件来自 docdown.cnki.net 的一次性签名链接，
  浏览器一旦请求就会消耗令牌，所以要先截住、中止，再用独立 HTTP 请求带 Cookie 去取。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from playwright.async_api import Error as PWError

from ..fetch import BROWSER_UA, is_pdf, safe_filename, unique_path
from ..models import Paper

if TYPE_CHECKING:
    from ..browser import Browser

SEARCH_HOME = "https://kns.cnki.net/kns8s/"
_INPUTS = ["input#txt_search", "input.search-input", "input[name='kw']"]
_BUTTONS = ["input.search-btn", ".search-btn", "button.search-btn"]
_ROWS = [".result-table-list tbody tr", "#gridTable tbody tr", "table.result-table-list tr"]
_DL_BUTTONS = [
    "a#pdfDown", "li.btn-dlpdf a", "a:has-text('PDF下载')",
    "a#cajDown", "li.btn-dlcaj a", "a:has-text('CAJ下载')",
]
_DB_TAB = {"journal": "学术期刊", "phd": "博士", "master": "硕士"}

_EXTRACT_JS = r"""
rows => rows.map(r => {
  const q = s => r.querySelector(s);
  const t = s => (q(s)?.textContent || '').trim();
  const a = q('td.name a') || q('a.fz14') || q('.name a');
  return {
    title: a ? a.textContent.trim() : '',
    href: a ? a.href : '',
    authors: t('td.author') || t('.author'),
    journal: t('td.source') || t('.source'),
    date: t('td.date') || t('.date'),
    cites: t('td.quote') || t('.quote'),
    downloads: t('td.download') || t('.download'),
  };
})
"""


async def _wait_ready(browser: "Browser", page) -> bool:
    return await browser._wait_challenge(page)


async def search(
    browser: "Browser", query: str, limit: int = 20, years: str | None = None, db: str = "journal"
) -> tuple[list[Paper], str]:
    """返回 (论文列表, 提示信息)。"""
    page = await browser.new_page()
    try:
        await page.goto(SEARCH_HOME, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(2500)
        if not await _wait_ready(browser, page):
            if browser.headless:
                return [], "知网要求滑块验证。去掉 --headless（或把配置里 headless 设为 false），在弹出的窗口里拖动滑块即可"
            return [], "知网滑块验证超时未完成"
        filled = False
        for sel in _INPUTS:
            if await page.locator(sel).count():
                await page.fill(sel, query)
                filled = True
                break
        if not filled:
            return [], "知网检索页结构变了（找不到检索框）"
        clicked = False
        for sel in _BUTTONS:
            if await page.locator(sel).count():
                await page.locator(sel).first.click()
                clicked = True
                break
        if not clicked:
            await page.press(_INPUTS[0], "Enter")
        try:
            await page.wait_for_selector(", ".join(_ROWS), timeout=20_000)
        except PWError:
            if not await _wait_ready(browser, page):
                return [], "知网出现人机验证，未能检索"
            body = await page.evaluate("document.body.innerText")
            if any(k in body for k in ("抱歉", "没有找到", "未检索到")):
                return [], "知网无匹配结果"
            return [], "知网结果页未加载出来"
        tab = _DB_TAB.get(db)
        if tab:
            loc = page.locator(f"a:has-text('{tab}')").first
            try:
                if await loc.count() and await loc.is_visible():
                    await loc.click()
                    await page.wait_for_timeout(3000)
            except PWError:
                pass
        raw = []
        for sel in _ROWS:
            raw = await page.eval_on_selector_all(sel, _EXTRACT_JS)
            if raw:
                break
    finally:
        await page.close()

    y0, y1 = _year_range(years)
    papers: list[Paper] = []
    for i, r in enumerate(raw):
        if not r.get("title") or len(r["title"]) < 4:
            continue
        m = re.search(r"(19|20)\d{2}", r.get("date") or "")
        year = int(m.group()) if m else None
        if year and not (y0 <= year <= y1):
            continue
        cm = re.search(r"\d+", r.get("cites") or "")
        papers.append(Paper(
            title=r["title"],
            authors=[a for a in re.split(r"[;；,，\s]+", r.get("authors") or "") if a],
            year=year,
            venue=r.get("journal") or "",
            url=r.get("href") or "",
            cnki_url=r.get("href") or "",
            citations=int(cm.group()) if cm else 0,
            sources=["cnki"],
            lang="zh",
            rank_hint=1 - i / max(len(raw), 1),
        ))
        if len(papers) >= limit:
            break
    return papers, ""


def _year_range(years: str | None) -> tuple[int, int]:
    if not years:
        return 0, 9999
    if "-" in years:
        a, b = (years.split("-", 1) + [""])[:2]
        return int(a or 0), int(b or 9999)
    return int(years), int(years)


async def download(browser: "Browser", p: Paper, dest_dir: Path) -> tuple[Path | None, str]:
    assert browser.ctx
    if not p.cnki_url:
        return None, "没有知网详情页地址"
    ctx = browser.ctx
    page = await browser.new_page()
    captured: dict = {"url": None}

    async def route_handler(route):
        if "docdown.cnki.net" in route.request.url:
            captured["url"] = captured["url"] or route.request.url
            await route.abort()
        else:
            await route.continue_()

    pattern = re.compile(r"docdown\.cnki\.net")
    try:
        await page.goto(p.cnki_url, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(2500)
        if not await _wait_ready(browser, page):
            return None, "知网出现人机验证"
        btn, fmt = None, "pdf"
        for sel in _DL_BUTTONS:
            loc = page.locator(sel).first
            try:
                if await loc.count() and await loc.is_visible():
                    btn, fmt = loc, ("caj" if "caj" in sel.lower() or "CAJ" in sel else "pdf")
                    break
            except PWError:
                continue
        if btn is None:
            text = await page.evaluate("document.body.innerText.slice(0, 3000)")
            if "机构登录" in text or "登录" in text[:500]:
                return None, "知网未登录或无权限：运行 `litfetch login cnki` 用学校账号登录"
            return None, "知网详情页上没有下载按钮"
        # 先快照 Cookie：知网下载后可能关闭页面
        cookie_header = "; ".join(
            f"{c['name']}={c['value']}" for c in await ctx.cookies() if c.get("value", "").isascii()
        )
        await ctx.route(pattern, route_handler)
        try:
            await btn.click()
        except PWError:
            pass
        for i in range(150):
            if captured["url"]:
                break
            await asyncio.sleep(0.2)
            if i % 15 == 14:
                # 点击后弹出验证时，等你在窗口里处理
                for pg in list(ctx.pages):
                    if not captured["url"]:
                        try:
                            await browser._wait_challenge(pg, wait_s=90)
                        except PWError:
                            pass
        await ctx.unroute(pattern, route_handler)
        if not captured["url"]:
            return None, "没有捕获到知网下载链接（可能需要登录或触发了验证）"
        async with httpx.AsyncClient(follow_redirects=True, timeout=120) as client:
            r = await client.get(captured["url"], headers={
                "User-Agent": BROWSER_UA, "Referer": p.cnki_url, "Cookie": cookie_header,
                "Accept": "application/pdf,*/*",
            })
        data = r.content
        if fmt == "pdf" and not is_pdf(data):
            if len(data) > 10_000 and not data.lstrip()[:1] == b"<":
                fmt = "caj"   # 知网有时只给 CAJ
            else:
                return None, f"知网返回的不是文件（HTTP {r.status_code}）"
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = unique_path(dest_dir, safe_filename(p, f".{fmt}"))
        path.write_bytes(data)
        return path, "cnki"
    finally:
        # 知网下载后可能已关闭页面
        for pg in list(ctx.pages):
            if pg is not page and pg.url.startswith(("https://bar.cnki.net", "https://docdown.cnki.net")):
                try:
                    await pg.close()
                except PWError:
                    pass
        try:
            await page.close()
        except PWError:
            pass
