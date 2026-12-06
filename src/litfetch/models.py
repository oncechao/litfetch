"""统一的论文数据模型。各数据源的结果都先转成 Paper，再合并、排序、下载。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Paper:
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str = ""            # 期刊 / 会议 / 工作论文系列
    publisher: str = ""
    doi: str = ""              # 规范化后的小写 DOI，不带 https://doi.org/
    url: str = ""              # 落地页
    pdf_urls: list[str] = field(default_factory=list)   # 已知的开放获取 PDF 地址
    oa_landings: list[str] = field(default_factory=list)  # 开放获取但只有落地页的地址（如 HAL、机构库）
    citations: int | None = None
    abstract: str = ""
    sources: list[str] = field(default_factory=list)    # 命中的数据源
    alt_dois: list[str] = field(default_factory=list)   # 同一篇的其他版本（如 SSRN 预印本）
    arxiv_id: str = ""
    openalex_id: str = ""
    cnki_url: str = ""         # 知网详情页（知网文献走浏览器下载）
    ps_ids: list[str] = field(default_factory=list)     # paper-search 里的“数据源|编号”，下载时先交给 paper-search
    lang: str = "en"
    tier: list[str] = field(default_factory=list)       # 期刊等级标签，如 UTD24 / FT50
    rank_hint: float = 0.0     # 数据源给出的相关度位置分（0~1，越大越相关）
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Paper":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @property
    def first_author_surname(self) -> str:
        if not self.authors:
            return ""
        name = self.authors[0].strip()
        if self.lang == "zh" or re.search(r"[一-鿿]", name):
            return name
        if "," in name:
            return name.split(",")[0].strip()
        return name.split()[-1] if name.split() else name


_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)


def normalize_doi(raw: str | None) -> str:
    if not raw:
        return ""
    m = _DOI_RE.search(raw)
    if not m:
        return ""
    doi = m.group(0).rstrip(".,;)]}").lower()
    return doi


def extract_arxiv_id(text: str) -> str:
    """从 arXiv 链接、arXiv DOI 或裸编号里取出 arXiv 号。"""
    if not text:
        return ""
    m = re.search(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", text, re.I)
    if m:
        return m.group(1)
    m = re.fullmatch(r"(?:arxiv:)?(\d{4}\.\d{4,5})(?:v\d+)?", text.strip(), re.I)
    return m.group(1) if m else ""


def norm_title(title: str) -> str:
    """标题归一化，用于去重：去重音、去标点、小写、去空白。"""
    t = unicodedata.normalize("NFKD", title or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"<[^>]+>", "", t)            # Crossref 标题里偶尔有 <i> 等标签
    t = re.sub(r"[^\w一-鿿]+", "", t.lower())
    return t[:120]


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[一-鿿]", text or ""))
