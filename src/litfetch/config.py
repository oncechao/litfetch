"""配置与路径。

所有状态放在 ~/.litfetch/ 下：
  config.toml      用户配置（可选）
  profile/         浏览器持久化 profile（保存 CARSI / 知网登录状态）
  last_search.json 最近一次检索结果（供 `litfetch get 1 3 5` 按序号下载）
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path(os.environ.get("LITFETCH_HOME", Path.home() / ".litfetch"))
CONFIG_FILE = HOME / "config.toml"
PROFILE_DIR = HOME / "profile"
LAST_SEARCH = HOME / "last_search.json"

DEFAULT_CONFIG = """\
# litfetch 配置文件

# 论文默认保存目录（可被 -o 参数覆盖）
download_dir = "~/Documents/文献下载"

# OpenAlex 免费 API key（在 https://openalex.org 注册后获取）。
# 不填时每天约可检索 100 次；填了约 1000 次。也可用环境变量 OPENALEX_API_KEY。
openalex_api_key = ""

# Unpaywall 需要一个邮箱作为调用标识（可留空；留空时仍会用 OpenAlex 的开放获取信息）
unpaywall_email = ""

# 机构订阅的英文期刊用哪个浏览器下载：
#   chrome     = 你自己日常的 Chrome（推荐：能通过出版社的 Cloudflare 验证，平时的 CARSI 登录直接生效）
#   playwright = litfetch 专用的自动化浏览器（会被 Wiley、Elsevier 等站点的验证拦住，仅作备用）
inst_browser = "chrome"

# 专用浏览器（知网、以及 inst_browser = "playwright" 时）是否隐藏窗口。出版社的人机验证在隐藏模式下更容易拦截，默认显示窗口。
headless = false

# 两次机构下载之间的随机间隔（秒），避免触发出版社 / 学校的批量下载封禁
delay_min = 3.0
delay_max = 8.0

# 知网下载间隔（秒），知网风控更严
cnki_delay_min = 6.0
cnki_delay_max = 12.0

# 出版社第一次下载要求“接受使用条款”时（如 JSTOR），是否由 litfetch 在你的 Chrome 里代你点 Accept。
# 打开后视为你已同意这些出版社的使用条款。需要 Chrome 菜单“查看 → 开发者 → 允许 Apple 事件中的 JavaScript”。
auto_accept_terms = false

# 学校没订阅、机构下载失败时，再去 CORE、BASE、OpenAIRE、Semantic Scholar、Google Scholar、SSRN 等处找作者公开的版本
fallback_search = true

# 需要你操作（登录、验证、接受条款）时最多等多少秒，超时就跳到下一篇 / 下一个途径
user_wait = 30
"""


@dataclass
class Config:
    download_dir: Path = field(default_factory=lambda: Path("~/Documents/文献下载").expanduser())
    unpaywall_email: str = ""
    openalex_api_key: str = ""
    headless: bool = False
    inst_browser: str = "chrome"
    delay_min: float = 3.0
    delay_max: float = 8.0
    cnki_delay_min: float = 6.0
    cnki_delay_max: float = 12.0
    auto_accept_terms: bool = False
    fallback_search: bool = True
    user_wait: float = 30


def ensure_home() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(DEFAULT_CONFIG, encoding="utf-8")


def load_config() -> Config:
    ensure_home()
    try:
        data = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    cfg = Config()
    if data.get("download_dir"):
        cfg.download_dir = Path(data["download_dir"]).expanduser()
    for key in ("unpaywall_email", "inst_browser", "openalex_api_key"):
        if isinstance(data.get(key), str):
            setattr(cfg, key, data[key].strip())
    for key in ("headless", "auto_accept_terms", "fallback_search"):
        if isinstance(data.get(key), bool):
            setattr(cfg, key, data[key])
    for key in ("delay_min", "delay_max", "cnki_delay_min", "cnki_delay_max", "user_wait"):
        if isinstance(data.get(key), (int, float)):
            setattr(cfg, key, float(data[key]))
    if cfg.openalex_api_key:
        from .sources import openalex
        openalex.set_api_key(cfg.openalex_api_key)
    return cfg
