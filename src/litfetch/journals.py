"""经管期刊等级标签：UTD24、FT50、经济学 Top5、常见中文权威期刊。

用于检索结果打标签、加权排序，以及 `--top` 只看顶刊。
名单可按需增删；匹配时会忽略大小写、开头的 "The"、标点和 &/and 的差异。
"""

from __future__ import annotations

import re

UTD24 = [
    "The Accounting Review",
    "Journal of Accounting and Economics",
    "Journal of Accounting Research",
    "Journal of Finance",
    "Journal of Financial Economics",
    "Review of Financial Studies",
    "Information Systems Research",
    "INFORMS Journal on Computing",
    "MIS Quarterly",
    "Journal of Consumer Research",
    "Journal of Marketing",
    "Journal of Marketing Research",
    "Marketing Science",
    "Management Science",
    "Operations Research",
    "Journal of Operations Management",
    "Manufacturing & Service Operations Management",
    "Production and Operations Management",
    "Academy of Management Journal",
    "Academy of Management Review",
    "Administrative Science Quarterly",
    "Organization Science",
    "Journal of International Business Studies",
    "Strategic Management Journal",
]

FT50 = [
    "Academy of Management Journal",
    "Academy of Management Review",
    "Accounting, Organizations and Society",
    "Administrative Science Quarterly",
    "American Economic Review",
    "Contemporary Accounting Research",
    "Econometrica",
    "Entrepreneurship Theory and Practice",
    "Harvard Business Review",
    "Human Relations",
    "Human Resource Management",
    "Information Systems Research",
    "Journal of Accounting and Economics",
    "Journal of Accounting Research",
    "Journal of Applied Psychology",
    "Journal of Business Ethics",
    "Journal of Business Venturing",
    "Journal of Consumer Psychology",
    "Journal of Consumer Research",
    "Journal of Finance",
    "Journal of Financial and Quantitative Analysis",
    "Journal of Financial Economics",
    "Journal of International Business Studies",
    "Journal of Management",
    "Journal of Management Information Systems",
    "Journal of Management Studies",
    "Journal of Marketing",
    "Journal of Marketing Research",
    "Journal of Operations Management",
    "Journal of Political Economy",
    "Journal of the Academy of Marketing Science",
    "Management Science",
    "Manufacturing & Service Operations Management",
    "Marketing Science",
    "MIS Quarterly",
    "Operations Research",
    "Organization Science",
    "Organization Studies",
    "Organizational Behavior and Human Decision Processes",
    "Production and Operations Management",
    "Quarterly Journal of Economics",
    "Research Policy",
    "Review of Accounting Studies",
    "Review of Economic Studies",
    "Review of Finance",
    "Review of Financial Studies",
    "MIT Sloan Management Review",
    "Strategic Entrepreneurship Journal",
    "Strategic Management Journal",
    "The Accounting Review",
]

ECON_TOP5 = [
    "American Economic Review",
    "Econometrica",
    "Journal of Political Economy",
    "Quarterly Journal of Economics",
    "Review of Economic Studies",
]

CN_TOP = [
    "中国社会科学", "经济研究", "管理世界", "经济学(季刊)", "中国工业经济",
    "世界经济", "金融研究", "会计研究", "管理科学学报", "南开管理评论",
    "数量经济技术经济研究", "中国农村经济", "经济学动态", "管理评论", "系统工程理论与实践",
]

# 同一期刊的别名
_ALIASES = {
    "management information systems quarterly": "mis quarterly",
    "sloan management review": "mit sloan management review",
    "msom": "manufacturing and service operations management",
    "经济学季刊": "经济学(季刊)",
}


def _norm(name: str) -> str:
    n = (name or "").lower().strip()
    n = re.sub(r"^the\s+", "", n)
    n = n.replace("&", "and")
    n = re.sub(r"[^\w一-鿿()（）]+", " ", n)
    n = n.replace("（", "(").replace("）", ")")
    n = re.sub(r"\s+", " ", n).strip()
    return _ALIASES.get(n, n)


_TIERS: dict[str, list[str]] = {}
for _label, _names in (("UTD24", UTD24), ("FT50", FT50), ("Top5", ECON_TOP5), ("中文顶刊", CN_TOP)):
    for _n in _names:
        _TIERS.setdefault(_norm(_n), []).append(_label)
# 中文期刊名里的括号在不同来源写法不同，额外登记无括号版本
for _n in CN_TOP:
    _TIERS.setdefault(re.sub(r"[()（）]", "", _norm(_n)), ["中文顶刊"])


def tiers_for(venue: str) -> list[str]:
    if not venue:
        return []
    key = _norm(venue)
    return list(_TIERS.get(key) or _TIERS.get(re.sub(r"[()（）]", "", key), []))


TIER_WEIGHT = {"UTD24": 1.0, "Top5": 1.0, "FT50": 0.8, "中文顶刊": 0.8}


# ---------------- 顶刊 → OpenAlex 期刊 ID（供 --top 直接在顶刊范围内检索） ----------------

def all_english_tier_journals() -> list[str]:
    seen, out = set(), []
    for n in UTD24 + FT50 + ECON_TOP5:
        k = _norm(n)
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


# 顶刊 ISSN（2026-12 用 Crossref /journals 逐本核对；只按刊名在线匹配会撞上同名小刊，所以写死）
TIER_ISSN = {
    "The Accounting Review": "0001-4826",
    "Journal of Accounting and Economics": "0165-4101",
    "Journal of Accounting Research": "0021-8456",
    "Journal of Finance": "0022-1082",
    "Journal of Financial Economics": "0304-405X",
    "Review of Financial Studies": "0893-9454",
    "Information Systems Research": "1047-7047",
    "INFORMS Journal on Computing": "0899-1499",
    "MIS Quarterly": "0276-7783",
    "Journal of Consumer Research": "0093-5301",
    "Journal of Marketing": "0022-2429",
    "Journal of Marketing Research": "0022-2437",
    "Marketing Science": "0732-2399",
    "Management Science": "0025-1909",
    "Operations Research": "0030-364X",
    "Journal of Operations Management": "0272-6963",
    "Manufacturing & Service Operations Management": "1523-4614",
    "Production and Operations Management": "1059-1478",
    "Academy of Management Journal": "0001-4273",
    "Academy of Management Review": "0363-7425",
    "Administrative Science Quarterly": "0001-8392",
    "Organization Science": "1047-7039",
    "Journal of International Business Studies": "0047-2506",
    "Strategic Management Journal": "0143-2095",
    "Accounting, Organizations and Society": "0361-3682",
    "American Economic Review": "0002-8282",
    "Contemporary Accounting Research": "0823-9150",
    "Econometrica": "0012-9682",
    "Entrepreneurship Theory and Practice": "1042-2587",
    "Harvard Business Review": "0017-8012",
    "Human Relations": "0018-7267",
    "Human Resource Management": "0090-4848",
    "Journal of Applied Psychology": "0021-9010",
    "Journal of Business Ethics": "0167-4544",
    "Journal of Business Venturing": "0883-9026",
    "Journal of Consumer Psychology": "1057-7408",
    "Journal of Financial and Quantitative Analysis": "0022-1090",
    "Journal of Management": "0149-2063",
    "Journal of Management Information Systems": "0742-1222",
    "Journal of Management Studies": "0022-2380",
    "Journal of Political Economy": "0022-3808",
    "Journal of the Academy of Marketing Science": "0092-0703",
    "Organization Studies": "0170-8406",
    "Organizational Behavior and Human Decision Processes": "0749-5978",
    "Quarterly Journal of Economics": "0033-5533",
    "Research Policy": "0048-7333",
    "Review of Accounting Studies": "1380-6653",
    "Review of Economic Studies": "0034-6527",
    "Review of Finance": "1572-3097",
    "MIT Sloan Management Review": "1532-9194",
    "Strategic Entrepreneurship Journal": "1932-4391",
}


async def tier_issns(client=None) -> list[str]:
    """--top 用：顶刊的 ISSN 列表，OpenAlex 按它过滤即可在顶刊范围内检索。"""
    return [TIER_ISSN[n] for n in all_english_tier_journals() if n in TIER_ISSN]
