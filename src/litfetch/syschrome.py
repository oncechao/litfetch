"""用你自己日常的 Chrome 下载（机构订阅的英文期刊走这里）。

为什么不用程序控制的浏览器：Wiley、T&F、SAGE、Elsevier 等站点前面有 Cloudflare，
会把自动化浏览器挡在“请稍候…”页面。你自己的 Chrome 是真实浏览器，
而且你平时做的 CARSI 机构登录直接生效。

流程：推算 PDF 直链 → 在 Chrome 里打开 → 监视下载文件夹 → 接住新文件 → 校验是 PDF → 改名移到目标目录。
推不出直链的出版社（OUP、Cambridge 等）就打开文章页，由你点一下 PDF，后面照样自动接住。
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .fetch import is_pdf, safe_filename, unique_path
from .models import Paper

CHROME_BASE = Path.home() / "Library/Application Support/Google/Chrome"

# DOI 前缀 → PDF 直链模板（{doi} 会被替换）。带 download=true 的会强制下载，不受 Chrome 的 PDF 查看器设置影响。
DIRECT = {
    "10.1002": "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true",     # Wiley
    "10.1111": "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true",     # Wiley-Blackwell（JF、JMS 等）
    "10.3982": "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true",     # Econometrica / QE / TE
    "10.1080": "https://www.tandfonline.com/doi/pdf/{doi}?download=true",               # Taylor & Francis
    "10.1177": "https://journals.sagepub.com/doi/pdf/{doi}?download=true",              # SAGE（ASQ 等）
    "10.1287": "https://pubsonline.informs.org/doi/pdf/{doi}?download=true",            # INFORMS
    "10.5465": "https://journals.aom.org/doi/pdf/{doi}?download=true",                  # Academy of Management
    "10.1086": "https://www.journals.uchicago.edu/doi/pdf/{doi}?download=true",         # Chicago（JPE 等）
    "10.1257": "https://www.aeaweb.org/articles/pdf/doi/{doi}",                         # AEA
    "10.1007": "https://link.springer.com/content/pdf/{doi}.pdf",                       # Springer
    "10.1057": "https://link.springer.com/content/pdf/{doi}.pdf",                       # Palgrave（JIBS 等）
    "10.1186": "https://link.springer.com/content/pdf/{doi}.pdf",
    "10.1108": "https://www.emerald.com/insight/content/doi/{doi}/full/pdf",            # Emerald
}


def chrome_installed() -> bool:
    return sys.platform == "darwin" and Path("/Applications/Google Chrome.app").exists()


def chrome_settings() -> dict:
    """读取 Chrome 的下载目录和 PDF 设置（只读设置项，不碰 Cookie）。"""
    info = {"download_dir": Path.home() / "Downloads", "pdf_external": False, "profile": "Default"}
    try:
        state = json.loads((CHROME_BASE / "Local State").read_text(encoding="utf-8"))
        info["profile"] = (state.get("profile") or {}).get("last_used") or "Default"
    except (OSError, ValueError):
        pass
    try:
        prefs = json.loads((CHROME_BASE / info["profile"] / "Preferences").read_text(encoding="utf-8"))
        d = (prefs.get("download") or {}).get("default_directory")
        if d:
            info["download_dir"] = Path(d)
        info["pdf_external"] = bool((prefs.get("plugins") or {}).get("always_open_pdf_externally"))
    except (OSError, ValueError):
        pass
    return info


async def _resolve_doi_target(client: httpx.AsyncClient, doi: str) -> str:
    """问 doi.org 这个 DOI 指向哪里（doi.org 本身没有 Cloudflare）。"""
    try:
        r = await client.get(f"https://doi.org/api/handles/{doi}", timeout=15)
        for v in (r.json() or {}).get("values", []):
            if v.get("type") == "URL":
                return (v.get("data") or {}).get("value") or ""
    except (httpx.HTTPError, ValueError):
        pass
    return ""


async def pdf_url_for(client: httpx.AsyncClient, p: Paper) -> tuple[str, bool]:
    """返回 (要打开的地址, 是否是 PDF 直链)。不是直链时需要你在页面上点 PDF。"""
    doi = p.doi
    m = re.match(r"10\.2307/(\d+)$", doi)
    if m:
        return f"https://www.jstor.org/stable/pdf/{m.group(1)}.pdf", True
    m = re.match(r"10\.2139/ssrn\.(\d+)$", doi)
    if m:
        return f"https://papers.ssrn.com/sol3/Delivery.cfm?abstractid={m.group(1)}", True
    prefix = doi.split("/", 1)[0] if doi else ""
    if prefix in DIRECT:
        return DIRECT[prefix].format(doi=doi), True
    if prefix == "10.1016":
        target = await _resolve_doi_target(client, doi)
        pii = re.search(r"/pii/([A-Z0-9]+)", target or "", re.I)
        if pii:
            # 不带 md5 的 pdfft?isDTMRedir 会被转去机器人检查（crasolve）；带 pid 的这种和页面上“View PDF”等效
            pii = pii.group(1).upper()
            return f"https://www.sciencedirect.com/science/article/pii/{pii}/pdfft?pid=1-s2.0-{pii}-main.pdf", True
    if doi:
        return f"https://doi.org/{doi}", False
    # 没有期刊 DOI 时，试试 SSRN 版本
    for d in p.alt_dois:
        m = re.match(r"10\.2139/ssrn\.(\d+)$", d)
        if m:
            return f"https://papers.ssrn.com/sol3/Delivery.cfm?abstractid={m.group(1)}", True
    return p.url, False


def open_in_chrome(url: str, background: bool = True) -> None:
    """background=True 时不把 Chrome 切到前台，不打扰你手头的工作。"""
    args = ["open", "-g", "-a", "Google Chrome", url] if background else ["open", "-a", "Google Chrome", url]
    subprocess.run(args, check=False)


def _snapshot(d: Path) -> dict[str, float]:
    out = {}
    try:
        for f in d.iterdir():
            if f.is_file():
                out[f.name] = f.stat().st_mtime
    except OSError:
        pass
    return out


# ---------------- 用 AppleScript 跟踪我们打开的标签页 ----------------
# 第一次使用时 macOS 会询问“是否允许 终端 控制 Google Chrome”，允许后 litfetch 才能看到页面卡在哪一步。

def _osa(script: str, timeout: float = 8) -> str | None:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _as_str(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def tab_open(url: str) -> tuple[str, str] | None:
    """在 Chrome 里新开标签页（不把 Chrome 切到前台），返回 (窗口 id, 标签 id)。"""
    out = _osa(f"""
tell application "Google Chrome"
  if (count of windows) = 0 then make new window
  set w to front window
  set t to make new tab at end of tabs of w with properties {{URL:{_as_str(url)}}}
  return (id of w as text) & "," & (id of t as text)
end tell""")
    if not out or "," not in out:
        return None
    w, t = out.split(",", 1)
    return w, t


def tab_state(ref: tuple[str, str]) -> tuple[str, str] | None:
    """返回 (网址, 标题)；标签页已关闭（下载开始后 Chrome 常会自动关掉）时返回 None。"""
    w, t = ref
    out = _osa(f"""
tell application "Google Chrome"
  try
    set tb to (first tab of (first window whose id is {w}) whose id is {t})
    return (URL of tb) & linefeed & (title of tb)
  on error
    return "__CLOSED__"
  end try
end tell""")
    if out is None or out == "__CLOSED__":
        return None
    url, _, title = out.partition("\n")
    return url, title


def tab_set_url(ref: tuple[str, str], url: str) -> None:
    w, t = ref
    _osa(f"""
tell application "Google Chrome"
  try
    set URL of (first tab of (first window whose id is {w}) whose id is {t}) to {_as_str(url)}
  end try
end tell""")


def tab_close(ref: tuple[str, str]) -> None:
    w, t = ref
    _osa(f"""
tell application "Google Chrome"
  try
    close (first tab of (first window whose id is {w}) whose id is {t})
  end try
end tell""")


def tab_focus(ref: tuple[str, str]) -> None:
    """把这个标签页切到前台，方便你在上面操作（登录 / 验证 / 点 PDF）。"""
    w, t = ref
    _osa(f"""
tell application "Google Chrome"
  try
    set win to (first window whose id is {w})
    set idx to 1
    repeat with tb in tabs of win
      if (id of tb as text) is "{t}" then exit repeat
      set idx to idx + 1
    end repeat
    set active tab index of win to idx
    set index of win to 1
    activate
  end try
end tell""")


def js_allowed() -> bool:
    """Chrome 是否打开了“允许 Apple 事件中的 JavaScript”（只读设置项）。"""
    try:
        prof = chrome_settings()["profile"]
        prefs = json.loads((CHROME_BASE / prof / "Preferences").read_text(encoding="utf-8"))
        return bool((prefs.get("browser") or {}).get("allow_javascript_apple_events"))
    except (OSError, ValueError):
        return False


def tab_js(ref: tuple[str, str], code: str) -> str | None:
    """在这个标签页里执行一段 JavaScript，返回结果；Chrome 没允许时返回 None。"""
    w, t = ref
    out = _osa(f"""
tell application "Google Chrome"
  try
    return execute (first tab of (first window whose id is {w}) whose id is {t}) javascript {_as_str(code)}
  on error e
    return "__ERR__" & e
  end try
end tell""")
    if out is None or out.startswith("__ERR__"):
        return None
    return out


# 读文章页上的权限提示（需要 Chrome 允许 Apple 事件中的 JavaScript）
ACCESS_JS = r"""(() => {
  const tx = (document.body && document.body.innerText || '').slice(0, 20000);
  const by = (tx.match(/(?:Access provided by|Access brought to you by|Brought to you by)\s*:?\s*([^\n]{2,80})/i) || [])[1] || '';
  const noLic = /does not have access to this|does not license this|not have access to this (content|article)|institution does not (subscribe|have)|您的机构没有|未订购/i.test(tx);
  const login = /Access through your institution|Log in through your (institution|library)|Institutional (login|access)|Sign in via your institution/i.test(tx);
  return JSON.stringify({by: by.trim(), noLic, login});
})()"""


def tab_access(ref: tuple[str, str]) -> dict | None:
    """返回 {"by": 页面显示的机构名, "noLic": 认出学校但没订这篇, "login": 页面提供机构登录}；读不到返回 None。"""
    out = tab_js(ref, ACCESS_JS)
    try:
        return json.loads(out) if out else None
    except ValueError:
        return None


# 在“接受使用条款”页上：先勾选同一表单里的复选框，再点文字为 Accept / Agree / 同意 / 接受 的按钮
ACCEPT_JS = r"""(() => {
  const label = e => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim();
  const els = [...document.querySelectorAll('button, input[type=submit], input[type=button], a[role=button], a')];
  const b = els.find(e => /^(i\s+)?(accept|agree|同意|接受)/i.test(label(e)));
  if (!b) return 'none';
  const form = b.closest('form') || document;
  form.querySelectorAll('input[type=checkbox]').forEach(c => { if (!c.checked) c.click(); });
  b.click();
  return 'clicked:' + label(b).slice(0, 40);
})()"""


def tab_accept_terms(ref: tuple[str, str]) -> str | None:
    return tab_js(ref, ACCEPT_JS)


CHALLENGE = ("请稍候", "just a moment", "verify you are human", "确认您是真人", "attention required", "security check",
             "are you a robot", "人机验证", "security verification")
LOGIN_URL = ("login", "signin", "sign-in", "/sso", "ssostart", "idp.", "/idp/", "shibboleth", "wayf", "carsi",
             "/auth", "institution")
CHALLENGE_URL = ("crasolve", "__cf_chl", "/cdn-cgi/challenge", "captcha")   # Elsevier 机器人检查、Cloudflare 验证
BLOCKED = ("access denied", "forbidden", "403", "error", "not found", "404", "无法访问")


def classify(url: str, title: str) -> str:
    u, t = url.lower(), title.lower()
    if any(k in t for k in CHALLENGE) or any(k in u for k in CHALLENGE_URL):
        return "challenge"
    if "accept terms" in t or "terms and conditions" in t:
        return "terms"          # JSTOR 第一次下载要先接受使用条款
    host = u.split("/")[2] if "//" in u else ""
    if not t.strip() or t.strip() == host:
        return "blank"          # 没有标题：多半是还没过验证、内容没加载出来
    if any(k in u for k in LOGIN_URL) or any(k in t for k in ("log in", "sign in", "登录", "登入", "身份认证", "统一认证")):
        return "login"
    if u.split("?")[0].endswith(".pdf") or "pdf.sciencedirectassets.com" in u or "/content/pdf/" in u:
        return "viewer"
    if any(k in t for k in BLOCKED):
        return "blocked"
    return "page"


REASON = {
    "challenge": "页面停在人机验证（{title}）：请在 Chrome 那个标签页里完成验证后重试",
    "login": "页面停在登录页（{host}）：这个出版社的学校登录没有生效，请在该页面选机构登录 / CARSI 重新登录后重试",
    "viewer": "PDF 在 Chrome 里直接打开了、没有保存：请把 Chrome 设置 → 隐私和安全 → 网站设置 → PDF 文档 改为“下载 PDF 文件”",
    "blocked": "出版社拒绝访问（{title}）",
    "nolicense": "出版社认出了学校（{host}），但学校没有订阅这篇",
    "terms": "停在使用条款页（{host}）：第一次下载要你本人在那个标签页点 Accept / 接受，之后重试",
    "blank": "标签页停在没有内容的页面（{host}）：请看一下 Chrome 里那个标签页，多半是人机验证没完成，完成后重试",
    "page": "PDF 链接被出版社转回了文章页（{title}）：出版社没有识别到你的学校权限——这个出版社的登录没生效，或学校没订阅这本刊",
}


async def wait_new_file(d: Path, before: dict[str, float], start: float, idle_timeout: float, hard_timeout: float,
                        tick=None) -> Path | None:
    """等下载目录里出现新文件并下载完成。

    idle_timeout：迟迟没有任何下载开始就放弃；一旦出现 .crdownload，说明正在下载，最多等到 hard_timeout。
    """
    t0 = time.monotonic()
    last_size: dict[str, int] = {}
    downloading = False
    n = 0
    while True:
        elapsed = time.monotonic() - t0
        if elapsed > hard_timeout or (not downloading and elapsed > idle_timeout):
            return None
        await asyncio.sleep(1.5)
        n += 1
        if tick and n % 3 == 0 and not downloading:
            extra = await tick()
            if extra and extra < 0:      # 已确定拿不到（如学校没订阅），不必再等
                return None
            if extra:
                idle_timeout = max(idle_timeout, elapsed + extra)
        for f in sorted(d.iterdir() if d.exists() else [], key=lambda x: x.stat().st_mtime if x.exists() else 0):
            try:
                st = f.stat()
            except OSError:
                continue
            new = f.name not in before or st.st_mtime > before[f.name] + 0.5
            if not new or st.st_mtime < start - 2:
                continue
            if f.suffix in (".crdownload", ".download", ".part", ".tmp") or f.name.startswith("."):
                downloading = True
                continue
            # 大小连续两次不变才算下完
            if last_size.get(f.name) == st.st_size and st.st_size > 0:
                return f
            last_size[f.name] = st.st_size


async def download_many(
    client: httpx.AsyncClient,
    papers: list[Paper],
    dest: Path,
    delay: tuple[float, float],
    log,
    auto_accept_terms: bool = False,
    user_wait: float = 30,
) -> list[tuple[Path | None, str]]:
    settings = chrome_settings()
    dl_dir: Path = settings["download_dir"]
    if not settings["pdf_external"]:
        log("  提示：你的 Chrome 会在浏览器里直接打开 PDF。Springer、Elsevier 等站点需要在 Chrome 设置 → 隐私和安全 → "
            "网站设置 → PDF 文档 中选择“下载 PDF 文件”，否则只能打开不能自动保存。")
    can_track = True
    results: list[tuple[Path | None, str]] = []
    for i, p in enumerate(papers):
        if i:
            await asyncio.sleep(random.uniform(*delay))
        url, direct = await pdf_url_for(client, p)
        if not url:
            results.append((None, "没有可打开的地址"))
            continue
        before = _snapshot(dl_dir)
        start = time.time()
        log(f"  [{i + 1}/{len(papers)}] Chrome 打开：{url[:90]}")
        ref = tab_open(url) if can_track else None
        if ref is None:
            if can_track:
                can_track = False
                log("  提示：litfetch 看不到 Chrome 标签页的状态（macOS 未允许“终端控制 Google Chrome”），"
                    "失败时只能给出笼统原因。可在 系统设置 → 隐私与安全性 → 自动化 中允许。")
            open_in_chrome(url, background=direct)
        if not direct:
            log("     这个出版社推不出 PDF 直链：请在 Chrome 打开的页面上点击 PDF 下载（需要时先点机构登录）。")
            if ref:
                tab_focus(ref)

        state = {"kind": "", "url": "", "title": "", "told": False, "page_ticks": 0, "blank_ticks": 0, "chal_ticks": 0,
                 "left_publisher": False, "retries": 0}
        publisher_host = url.split("/")[2]

        async def tick(url=url, ref=ref) -> float:
            if not ref:
                return 0
            st = tab_state(ref)
            if st is None:          # 标签页关了：多半是下载已开始
                return 30
            state["url"], state["title"] = st
            kind = state["kind"] = classify(*st)
            on_publisher = publisher_host.split(".", 1)[-1] in st[0]

            if kind in ("challenge", "login", "blank", "terms") or not on_publisher:
                state["left_publisher"] = state["left_publisher"] or state["told"]
            state["page_ticks"] = state["page_ticks"] + 1 if kind == "page" else 0
            state["blank_ticks"] = state["blank_ticks"] + 1 if kind == "blank" else 0

            # 需要你操作：人机验证、登录页，或被转回文章页（出版社没认出学校权限）
            state["chal_ticks"] = state["chal_ticks"] + 1 if kind == "challenge" else 0
            # 人机验证常常几秒内自动通过（如 Elsevier 的 Security verification），连续两次仍在才叫你
            needs_user = ((kind == "challenge" and state["chal_ticks"] >= 2) or kind in ("login", "terms") or (kind == "page" and state["page_ticks"] >= 2)
                          or (kind == "blank" and state["blank_ticks"] >= 3))
            # 使用条款页：你在配置里允许了的话，由 litfetch 代你点 Accept（每篇最多一次）
            if kind == "terms" and auto_accept_terms and not state.get("accepted"):
                state["accepted"] = True
                res = tab_accept_terms(ref)
                if res and res.startswith("clicked"):
                    log(f"     已按你的设置在使用条款页点了“{res[8:]}”（{st[0].split('/')[2]}）")
                    state["left_publisher"] = state["told"] = True
                    return 60
                log("     没能自动点 Accept（" + ("Chrome 未允许 Apple 事件中的 JavaScript" if res is None else "页面上没找到按钮")
                    + "），改为请你手动点")
            # 被转回文章页时先读页面：出版社已认出学校但没订这篇，就别让你登录、也别再等
            if kind == "page" and state["page_ticks"] >= 2 and not state.get("access_checked"):
                state["access_checked"] = True
                acc = tab_access(ref)
                if acc:
                    state["inst_name"] = acc.get("by") or ""
                    if acc.get("noLic"):
                        state["kind"] = "nolicense"
                        log(f"     出版社认出了{state['inst_name'] or '学校'}，但学校没订这篇，跳过机构下载")
                        return -1
            if needs_user and not state["told"]:
                state["told"] = True
                if kind == "terms":
                    log(f"     ⚠ 出版社要先接受使用条款，已把 Chrome 切到这个标签页：请你本人阅读并点 Accept，litfetch 会自动接着下载（最多等 {user_wait:.0f} 秒）")
                elif kind == "blank":
                    log(f"     ⚠ 页面一直没加载出内容，已把 Chrome 切到这个标签页：如果是人机验证请完成，litfetch 会自动接着下载（最多等 {user_wait:.0f} 秒）")
                elif kind == "challenge":
                    log(f"     ⚠ 页面停在人机验证，已把 Chrome 切到这个标签页：请完成验证，litfetch 会自动接着下载（最多等 {user_wait:.0f} 秒）")
                else:
                    log("     ⚠ 出版社没认出学校权限，已把 Chrome 切到这个标签页：请点“机构登录 / Access through your institution”，"
                        f"选你的学校登录。登录完 litfetch 会自动重新请求 PDF（最多等 {user_wait:.0f} 秒）")
                tab_focus(ref)
                return user_wait

            # 你登录完、页面回到出版社文章页后，自动重新请求 PDF 链接
            if state["told"] and state["left_publisher"] and kind == "page" and on_publisher and state["retries"] < 2:
                state["retries"] += 1
                state["left_publisher"] = False
                log("     已回到出版社页面，重新请求 PDF……")
                tab_set_url(ref, url)
                return 30
            return 0

        f = await wait_new_file(dl_dir, before, start, idle_timeout=40 if direct else 60, hard_timeout=240, tick=tick)
        if f is None:
            if ref:
                st = tab_state(ref)
                if st and state["kind"] != "nolicense":
                    state["url"], state["title"] = st
                    state["kind"] = classify(*st)
            if state["kind"]:
                host = state["url"].split("/")[2] if "//" in state["url"] else state["url"]
                reason = REASON[state["kind"]].format(title=state["title"][:60], host=host)
                if state["kind"] == "viewer" and ref:
                    tab_close(ref)
            else:
                reason = ("Chrome 里没有开始下载：可能需要先在该出版社用学校账号登录（页面上点 Institutional login / CARSI），"
                          "或页面出现了验证，或 PDF 在浏览器里直接打开了（见上面的 PDF 设置提示）")
            results.append((None, reason))
            continue
        if ref:
            tab_close(ref)
        if not is_pdf(f.read_bytes()[:1024]):
            results.append((None, f"下载到的不是 PDF：{f.name}（已留在下载文件夹）"))
            continue
        dest.mkdir(parents=True, exist_ok=True)
        target = unique_path(dest, safe_filename(p))
        shutil.move(str(f), target)
        results.append((target, url))
    return results


# ---------------- 学校没订阅时的其他途径（都在你的 Chrome 里做，量很小、带间隔） ----------------

GS_JS = r"""(() => {
  const blocked = !!document.querySelector('#gs_captcha_ccl, #captcha-form, form[action*="sorry"], iframe[src*="recaptcha"]')
                  || /unusual traffic|not a robot|异常流量|人机/i.test(document.title + ' ' + (document.body ? document.body.innerText.slice(0, 600) : ''));
  const rows = [...document.querySelectorAll('.gs_r.gs_or, .gs_ri')].length;
  const items = [...document.querySelectorAll('.gs_r.gs_or')].slice(0, 6).map(r => ({
    title: ((r.querySelector('.gs_rt') || {}).innerText || '').replace(/^\[[^\]]+\]\s*/g, ''),
    links: [...r.querySelectorAll('.gs_or_ggsm a, .gs_ggs a')].map(a => a.href),
    versions: ([...r.querySelectorAll('.gs_fl a')].find(a => /cluster=/.test(a.href) && /version|版本/i.test(a.innerText)) || {}).href || '',
  }));
  return JSON.stringify({blocked, ready: document.readyState === 'complete', rows, items});
})()"""


async def scholar_links(title: str, log, timeout: float = 25, url: str = "") -> tuple[list[tuple[str, list[str], str]], str]:
    """在 Google Scholar 里按标题查一次，返回 [(结果标题, 右侧全文链接)] 和状态说明。
    遇到 Google 的人机验证就直接跳过，不替你做验证。"""
    if not js_allowed():
        return [], "Chrome 未允许 Apple 事件中的 JavaScript，跳过 Google Scholar"
    from urllib.parse import quote_plus
    ref = tab_open(url or "https://scholar.google.com/scholar?hl=en&q=" + quote_plus(f'"{title}"'))
    if not ref:
        return [], "打不开 Chrome 标签页"
    t0 = time.monotonic()
    try:
        while time.monotonic() - t0 < timeout:
            await asyncio.sleep(2)
            out = tab_js(ref, GS_JS)
            if not out:
                continue
            try:
                d = json.loads(out)
            except ValueError:
                continue
            if d.get("blocked"):
                return [], "Google Scholar 要求人机验证，已跳过（你在 Chrome 里打开 scholar.google.com 完成一次验证后，之后就能用）"
            if d.get("ready") and (d.get("rows") or time.monotonic() - t0 > 8):
                return [(i["title"], i["links"], i.get("versions") or "") for i in d.get("items") or []], ""
        return [], "Google Scholar 超时"
    finally:
        tab_close(ref)


async def fetch_via_chrome(url: str, p: Paper, dest: Path, timeout: float = 45) -> tuple[Path | None, str]:
    """在你的 Chrome 里打开一个 PDF 地址（作者主页、学校仓储等常有 Cloudflare），接住下载的文件。不等你操作。"""
    dl_dir: Path = chrome_settings()["download_dir"]
    before = _snapshot(dl_dir)
    start = time.time()
    ref = tab_open(url)
    if ref is None:
        open_in_chrome(url)
    f = await wait_new_file(dl_dir, before, start, idle_timeout=timeout, hard_timeout=timeout + 120)
    if ref:
        tab_close(ref)
    if f is None:
        return None, "Chrome 里没有开始下载"
    if not is_pdf(f.read_bytes()[:1024]):
        return None, f"下载到的不是 PDF：{f.name}"
    dest.mkdir(parents=True, exist_ok=True)
    target = unique_path(dest, safe_filename(p))
    shutil.move(str(f), target)
    return target, url
