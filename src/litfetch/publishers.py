"""出版社规则：给定落地页地址和 DOI，推出 PDF 直链。

优先用页面里的 <meta name="citation_pdf_url">（绝大多数出版社都有，Google Scholar 依赖它），
下面的规则只在 meta 缺失、或 meta 指向在线阅读器而不是文件时补位。
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# CARSI 登录入口：`litfetch login` 打开的起始页会列出这些链接
LOGIN_ENTRIES = [
    ("CARSI 资源列表（可查学校开通了哪些库）", "https://www.carsi.edu.cn/"),
    ("中国知网 CNKI（CARSI 校外访问）", "https://fsso.cnki.net/"),
    ("Elsevier ScienceDirect", "https://www.sciencedirect.com/user/institution/login"),
    ("Wiley Online Library（含 Econometrica 等）", "https://onlinelibrary.wiley.com/action/ssostart"),
    ("Springer Nature", "https://wayf.springernature.com/"),
    ("Taylor & Francis", "https://www.tandfonline.com/action/ssostart"),
    ("SAGE Journals", "https://journals.sagepub.com/action/ssostart"),
    ("INFORMS（Management Science 等）", "https://pubsonline.informs.org/action/ssostart"),
    ("Academy of Management", "https://journals.aom.org/action/ssostart"),
    ("University of Chicago Press（JPE 等）", "https://www.journals.uchicago.edu/action/ssostart"),
    ("Oxford Academic（QJE、REStud 等）", "https://academic.oup.com/"),
    ("Cambridge Core", "https://www.cambridge.org/core/shibboleth"),
    ("Emerald Insight", "https://www.emerald.com/insight/"),
    ("JSTOR", "https://www.jstor.org/action/showLogin"),
    ("American Economic Association（AER 等）", "https://www.aeaweb.org/"),
    ("SSRN（无需机构登录，个人账号可选）", "https://www.ssrn.com/"),
]

_ATYPON_HOSTS = (
    "tandfonline.com", "journals.sagepub.com", "pubsonline.informs.org", "journals.aom.org",
    "journals.uchicago.edu", "onlinelibrary.wiley.com", "aeaweb.org",
)


def landing_url(doi: str, url: str = "") -> str:
    m = re.match(r"10\.2307/(\d+)$", doi or "")
    if m:
        return f"https://www.jstor.org/stable/{m.group(1)}"
    m = re.match(r"10\.2139/ssrn\.(\d+)$", doi or "")
    if m:
        return f"https://papers.ssrn.com/sol3/papers.cfm?abstract_id={m.group(1)}"
    if doi:
        return f"https://doi.org/{doi}"
    return url


def rule_pdf_urls(page_url: str, doi: str) -> list[str]:
    """根据落地页所在出版社，推出 PDF 地址（可能多个，按优先级）。"""
    u = urlparse(page_url)
    host = u.netloc.lower()
    path = u.path
    out: list[str] = []

    if "sciencedirect.com" in host:
        m = re.search(r"/pii/([A-Z0-9]+)", path, re.I)
        if m:
            out.append(f"https://www.sciencedirect.com/science/article/pii/{m.group(1)}/pdfft?isDTMRedir=true&download=true")
    elif "wiley.com" in host and doi:
        out.append(f"https://{host}/doi/pdfdirect/{doi}?download=true")
    elif any(h in host for h in _ATYPON_HOSTS) and doi:
        if "aeaweb.org" in host:
            out.append(f"https://www.aeaweb.org/articles/pdf/doi/{doi}")
        else:
            out.append(f"https://{host}/doi/pdf/{doi}?download=true")
    elif "link.springer.com" in host and doi:
        out.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    elif "emerald.com" in host and doi:
        out.append(f"https://www.emerald.com/insight/content/doi/{doi}/full/pdf")
    elif "jstor.org" in host:
        m = re.search(r"/stable/(?:pdf/)?(\d+)", path)
        if m:
            out.append(f"https://www.jstor.org/stable/pdf/{m.group(1)}.pdf")
    elif "/doi/" in path and doi:
        # 其他 Atypon 平台的通用模式
        out.append(f"https://{host}/doi/pdf/{doi}?download=true")
    return out


def fix_meta_pdf_url(url: str, doi: str) -> str:
    """有些出版社的 citation_pdf_url 指向在线阅读器，改成文件直链。"""
    if "wiley.com" in url and "/doi/pdf/" in url:
        url = url.replace("/doi/pdf/", "/doi/pdfdirect/")
        if "download=" not in url:
            url += ("&" if "?" in url else "?") + "download=true"
        return url
    if "/doi/epdf/" in url:
        return url.replace("/doi/epdf/", "/doi/pdf/")
    return url


# 页面上出现这些字样，通常表示没有访问权限
NO_ACCESS_MARKERS = [
    "Purchase PDF", "Buy article", "Buy this article", "Get access", "Purchase this article",
    "Access through your institution", "Check access", "Rent this article", "Log in via an institution",
    "You do not have access", "Subscribe to", "Purchase access", "Institutional login",
]

# 人机验证页面
CHALLENGE_MARKERS = [
    "Just a moment", "请稍候", "Verify you are human", "确认您是真人", "Checking your browser", "Are you a robot",
    "Please complete the security check", "unusual traffic", "请完成安全验证", "请拖动滑块",
    "人机验证", "异常访问", "访问频次较高",
]
