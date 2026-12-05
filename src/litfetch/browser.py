"""浏览器会话：复用你在出版社 / 知网的 CARSI 登录状态。

设计要点
- 用一个独立的持久化 Chrome profile（~/.litfetch/profile），和你日常的 Chrome 互不干扰。
- 登录永远由你本人在弹出的窗口里完成，工具不接触账号密码。
- 遇到人机验证就暂停，等你在窗口里自己完成；工具不做任何绕过验证的处理。
- Chrome 设置为“PDF 直接下载而不是在浏览器里打开”，这样点开 PDF 链接即可拿到文件。
"""

from __future__ import annotations

import asyncio
import html
import json
import sys
from pathlib import Path

from playwright.async_api import BrowserContext, Error as PWError, Page, async_playwright

from .config import HOME, PROFILE_DIR, Config
from .fetch import is_pdf, safe_filename, unique_path
from .models import Paper
from .publishers import (
    CHALLENGE_MARKERS,
    LOGIN_ENTRIES,
    NO_ACCESS_MARKERS,
    fix_meta_pdf_url,
    landing_url,
    rule_pdf_urls,
)

TMP_DL = HOME / ".downloads_tmp"


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _prepare_profile() -> None:
    """写入 Chrome 偏好：PDF 直接下载、不弹保存对话框。"""
    default = PROFILE_DIR / "Default"
    default.mkdir(parents=True, exist_ok=True)
    TMP_DL.mkdir(parents=True, exist_ok=True)
    pref_file = default / "Preferences"
    prefs: dict = {}
    if pref_file.exists():
        try:
            prefs = json.loads(pref_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prefs = {}
    prefs.setdefault("plugins", {})["always_open_pdf_externally"] = True
    dl = prefs.setdefault("download", {})
    dl["prompt_for_download"] = False
    dl["default_directory"] = str(TMP_DL)
    pref_file.write_text(json.dumps(prefs), encoding="utf-8")
    # 上次被强制结束时残留的单例锁会让启动失败
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        p = PROFILE_DIR / name
        try:
            if p.is_symlink() or p.exists():
                p.unlink()
        except OSError:
            pass


def write_login_page(only: str | None = None, for_cnki_profile: bool = False) -> Path:
    entries = LOGIN_ENTRIES
    if only:
        entries = [e for e in LOGIN_ENTRIES if only.lower() in e[0].lower()] or LOGIN_ENTRIES
    items = "\n".join(
        f'<li><a href="{html.escape(u)}" target="_blank">{html.escape(n)}</a></li>' for n, u in entries
    )
    HOME.mkdir(parents=True, exist_ok=True)
    start = HOME / "login.html"
    start.write_text(
        f"""<!doctype html><meta charset="utf-8"><title>litfetch 登录</title>
<style>body{{font:16px -apple-system,sans-serif;max-width:720px;margin:40px auto;line-height:1.7;color:#222}}
li{{margin:6px 0}} code{{background:#f2f2f2;padding:2px 5px;border-radius:4px}}</style>
<h2>litfetch：用学校账号登录数据库</h2>
<p>逐个点开下面的数据库，选择“机构登录 / Access through your institution / CARSI”，找到你的学校并用学校账号登录。
不常用的库可以先不登，下载时提示无权限再来。</p>
<ol>{items}</ol>
<p style="color:#666">英文出版社在你日常的 Chrome 里登录即可（litfetch 会用这个 Chrome 下载）。
知网下载走 litfetch 专用浏览器，需要单独运行 <code>litfetch login cnki</code> 在那个窗口里登录。
登录一般能保持几天到几周。</p>""",
        encoding="utf-8",
    )
    return start


class Browser:
    def __init__(self, cfg: Config, headless: bool | None = None):
        self.cfg = cfg
        self.headless = cfg.headless if headless is None else headless
        self._pw = None
        self.ctx: BrowserContext | None = None

    async def __aenter__(self) -> "Browser":
        _prepare_profile()
        self._pw = await async_playwright().start()
        kwargs = dict(
            headless=self.headless,
            accept_downloads=True,
            downloads_path=str(TMP_DL),
            locale="zh-CN",
            no_viewport=True,
            args=["--no-first-run", "--no-default-browser-check"],
        )
        try:
            self.ctx = await self._pw.chromium.launch_persistent_context(str(PROFILE_DIR), channel="chrome", **kwargs)
        except PWError:
            # 没装 Google Chrome 时退回 Playwright 自带的 Chromium
            self.ctx = await self._pw.chromium.launch_persistent_context(str(PROFILE_DIR), **kwargs)
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            if self.ctx:
                await self.ctx.close()
        except PWError:
            pass
        if self._pw:
            await self._pw.stop()

    async def new_page(self) -> Page:
        assert self.ctx
        return await self.ctx.new_page()

    # ---------------- 登录 ----------------

    async def login(self, only: str | None = None) -> None:
        """在专用浏览器里打开登录起始页；关闭浏览器窗口即保存。"""
        start = write_login_page(only)
        assert self.ctx
        page = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
        await page.goto(start.as_uri())
        _log("已打开 litfetch 专用浏览器。请在窗口中完成登录，完成后关闭浏览器窗口。")
        closed = asyncio.Event()
        self.ctx.on("close", lambda _: closed.set())
        await closed.wait()

    async def session_report(self) -> list[tuple[str, str]]:
        """列出 profile 里各站点的登录相关 Cookie（只看名字，不读内容）。"""
        assert self.ctx
        cookies = await self.ctx.cookies()
        signals = ("shib", "session", "sess", "token", "auth", "login", "ecp_", "sid_fsso", "last_org")
        by_domain: dict[str, set[str]] = {}
        for c in cookies:
            name = c.get("name", "")
            if any(s in name.lower() for s in signals):
                by_domain.setdefault(c.get("domain", "").lstrip("."), set()).add(name)
        return sorted((d, ", ".join(sorted(n))[:80]) for d, n in by_domain.items())

    # ---------------- 机构下载 ----------------

    async def _wait_challenge(self, page: Page, wait_s: int = 120) -> bool:
        """检测人机验证；窗口可见时等你手动完成。返回 True 表示页面已可用。"""
        async def has_challenge() -> bool:
            try:
                title = await page.title()
                body = await page.evaluate("document.body ? document.body.innerText.slice(0, 3000) : ''")
            except PWError:
                return False
            text = f"{title}\n{body}"
            return any(m.lower() in text.lower() for m in CHALLENGE_MARKERS)

        if not await has_challenge():
            return True
        if self.headless:
            return False
        _log(f"  ⚠ 页面出现人机验证，请在浏览器窗口中完成（最多等 {wait_s} 秒）……")
        for _ in range(wait_s // 3):
            await asyncio.sleep(3)
            if not await has_challenge():
                await asyncio.sleep(1.5)
                return True
        return False

    async def _pdf_links_on_page(self, page: Page, doi: str) -> list[str]:
        found: list[str] = []
        try:
            meta = await page.eval_on_selector_all(
                'meta[name="citation_pdf_url"]', "els => els.map(e => e.content)"
            )
        except PWError:
            meta = []
        for u in meta:
            if u:
                found.append(fix_meta_pdf_url(u, doi))
        found.extend(rule_pdf_urls(page.url, doi))
        try:
            hrefs = await page.eval_on_selector_all(
                "a[href*='pdfft'], a[href*='/doi/pdf'], a[href*='Delivery.cfm'], a[href*='/content/pdf/'], "
                "a[href*='/stable/pdf/'], a[href$='.pdf']",
                "els => els.map(e => e.href)",
            )
        except PWError:
            hrefs = []
        found.extend(h for h in hrefs[:5] if h)
        seen, out = set(), []
        for u in found:
            if u.startswith("http") and u not in seen:
                seen.add(u)
                out.append(u)
        return out

    async def _grab_pdf(self, page: Page, url: str, referer: str) -> bytes | None:
        """先用浏览器的 Cookie 直接请求；不行再在页面里打开链接，接住下载。"""
        assert self.ctx
        try:
            resp = await self.ctx.request.get(url, headers={"Referer": referer}, timeout=60_000)
            body = await resp.body()
            if is_pdf(body):
                return body
        except PWError:
            pass
        try:
            async with page.expect_download(timeout=45_000) as dl_info:
                try:
                    resp = await page.goto(url, wait_until="commit", timeout=45_000)
                except PWError as e:
                    # 触发下载时 goto 会抛 "Download is starting"，属正常
                    if "Download is starting" not in str(e) and "net::ERR_ABORTED" not in str(e):
                        raise
                    resp = None
                if resp is not None:
                    try:
                        body = await resp.body()
                        if is_pdf(body):
                            return body
                    except PWError:
                        pass
                    # 页面停在验证或中转页上，给你机会处理
                    await page.wait_for_load_state("domcontentloaded")
                    if not await self._wait_challenge(page):
                        raise PWError("challenge")
            dl = await dl_info.value
            path = await dl.path()
            data = Path(path).read_bytes() if path else b""
            return data if is_pdf(data) else None
        except PWError:
            return None

    async def institutional_download(self, p: Paper, dest_dir: Path) -> tuple[Path | None, str]:
        target = landing_url(p.doi, p.url)
        if not target:
            return None, "没有 DOI 或落地页，无法走机构下载"
        page = await self.new_page()
        try:
            try:
                await page.goto(target, wait_until="domcontentloaded", timeout=45_000)
            except PWError as e:
                if "Download is starting" not in str(e):
                    return None, f"打开落地页失败：{str(e).splitlines()[0][:100]}"
            await page.wait_for_timeout(2500)
            if not await self._wait_challenge(page):
                return None, "被出版社人机验证拦住（隐藏窗口模式下无法处理，去掉 --headless 再试）"
            landing = page.url
            links = await self._pdf_links_on_page(page, p.doi)
            for link in links:
                data = await self._grab_pdf(page, link, landing)
                if data:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    path = unique_path(dest_dir, safe_filename(p))
                    path.write_bytes(data)
                    return path, link
            # 判断失败原因
            try:
                await page.goto(landing, wait_until="domcontentloaded", timeout=30_000)
                text = await page.evaluate("document.body ? document.body.innerText.slice(0, 20000) : ''")
            except PWError:
                text = ""
            host = landing.split("/")[2] if "//" in landing else landing
            if any(m.lower() in text.lower() for m in NO_ACCESS_MARKERS):
                return None, f"无访问权限（{host}）：可能还没在这个出版社登录，或学校未订阅。运行 `litfetch login` 登录后重试"
            if not links:
                return None, f"在 {host} 没找到 PDF 链接"
            return None, f"{host} 的 PDF 链接都没拿到文件（试了 {len(links)} 个）"
        finally:
            try:
                await page.close()
            except PWError:
                pass
