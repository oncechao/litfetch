---
name: litfetch
description: 经管（管理学、经济学）文献检索与下载。先用 paper-search（openags/paper-search-mcp）多源检索和下载，再用 OpenAlex + 知网补充，结果去重合并、按相关度/被引/期刊等级（UTD24、FT50、Top5、中文顶刊）排序；下载时先交给 paper-search、再找开放获取版本，找不到再用用户学校的 CARSI 机构登录（通过用户自己的 Chrome）或知网下载，自动命名并生成 references.bib。Use when the user asks to find, search, look up, or download papers/literature/文献/论文, build a reading list, get a paper's references or citing papers, or batch-download from a DOI list or .bib file — especially in management, economics, finance, accounting, marketing, or Chinese-language (知网) literature.
---

# litfetch：经管文献检索与下载

命令行工具 `litfetch`。需要读结果时一律加 `--json`。

如果 `litfetch` 命令不存在，先安装（需要 uv）：`uv tool install git+https://github.com/oncechao/litfetch`，
多源检索还依赖 `uv tool install git+https://github.com/openags/paper-search-mcp`。

## 检索

```bash
litfetch search "<query>" --json [-n 20] [-y 2015-] [--top] [--sort score|cites|year] [--field econmgmt|econ|mgmt|all] [-j <刊名或ISSN>]
```

- 英文查询默认先用 paper-search 查多个数据源（OpenAlex、Crossref、Semantic Scholar、SSRN、CORE、OpenAIRE、Europe PMC、DOAJ、BASE），
  同时用 litfetch 自己的 OpenAlex（限经济+管理领域），合并去重后排序。查询里有中文默认查知网（paper-search 不含知网）。
  `-s papersearch,openalex,ssrn,crossref,semantic,core,cnki` 可自选；`papersearch` 表示上面那组默认数据源。
- 用户要看**某一本期刊**的文章时用 `-j/--journal`，填刊名（如 "Acta Psychologica"、"Asia Pacific Journal of Marketing & Logistics"）或 ISSN。
  litfetch 先在 OpenAlex（额度用完时改用 Crossref）查出这本刊的全部 ISSN，再在刊内检索，其他数据源的结果按刊名筛掉别的期刊；
  学科过滤自动失效。要“最新的”加 `--sort year` 和 `-y`。中文期刊不在 OpenAlex/Crossref 时只按刊名筛知网结果。
- `--top` 只保留 UTD24 / FT50 / 经济学 Top5 / 中文顶刊。用户说“顶刊”“好期刊”时加上。
- 跨学科题目（如心理学、计算机交叉）用 `--field all`。
- 每次检索会把结果按序号存下来，供后续 `litfetch get 1 3 5` 使用。

把结果整理成表格给用户：序号、年份、被引、标题、第一作者、期刊、标签（tier / OA）。不要编造结果里没有的信息。

## 引用扩展（滚雪球）

```bash
litfetch refs  "<DOI 或标题或序号>" --json -n 50   # 这篇引用了谁
litfetch cites "<DOI 或标题或序号>" --json -n 50   # 谁引用了这篇（按被引排序）
```

结果同样按序号保存，可直接 `litfetch get` 下载。

## 下载

```bash
litfetch get 1 3 5            # 上次检索/引用扩展结果里的序号，支持 1-10
litfetch get 10.1111/j.1540-6261.2005.00813.x "CEO Overconfidence and Innovation"   # DOI、标题、arXiv 号可混用
litfetch get --from refs.txt  # 每行一个 DOI / 标题 / 整条参考文献；也支持 .bib
litfetch get ... -o <目录> --json
```

流程：先交给 paper-search 的 download_with_fallback（数据源原生下载 → CORE/OpenAIRE 等开放仓储 → Unpaywall，
始终关闭其 Sci-Hub 选项），并发、每篇最多约 2 分钟；拿不到的再走 litfetch 原有途径：
先并发尝试所有开放获取版本（arXiv、NBER、OpenAlex/Unpaywall 记录的仓储地址），
失败的再用学校权限下载（学校 VPN aTrust 已连上时，出版社按学校 IP 放行；否则靠 CARSI 登录）；
学校也没订阅的（litfetch 会读出版社页面上的“Your institution does not have access”直接判断，不再干等），
最后找作者公开的版本（配置 `fallback_search`）：
1. CORE、BASE、OpenAIRE、Semantic Scholar、SSRN、Zenodo、CiteSeerX 按标题检索全文；
2. 在用户的 Chrome 里查一次 Google Scholar，取右侧 [PDF] 链接（作者主页、学校仓储、RePEc 等），
   第一屏只有 ResearchGate / academia.edu 时再看“All versions”；先直接下，不行用 Chrome 下；
3. SSRN 工作论文版用 Chrome 下。
Google Scholar 出现人机验证时直接跳过，不替用户验证。不使用 Sci-Hub 等未经授权的来源。
需要用户操作（登录、验证、条款）时最多等 `user_wait` 秒（默认 30），超时就跳到下一个途径。
- 英文期刊：在**用户自己的 Chrome** 里打开 PDF 链接（后台标签页），litfetch 监视下载文件夹并改名归档。
  OUP、Cambridge 等推不出直链的会打开文章页，需要用户在页面上点 PDF。
- 知网：在 litfetch 专用浏览器窗口里下载；出现滑块验证时需要用户自己拖动。

下载前告诉用户：会在其 Chrome 里打开标签页；如有知网文献会弹出一个浏览器窗口。
批量下载默认每篇间隔几秒，不要为了提速去掉间隔，以免触发学校或出版社的批量下载封禁。

文件名为 `第一作者_年份_标题.pdf`，同目录追加 `references.bib`。默认目录见 `litfetch status`。

## 失败时怎么办

把每篇的 `reason` 如实转告用户，并按原因给出下一步：
- “Chrome 里没有开始下载 / 无访问权限” → 用户需要在该出版社完成 CARSI 登录：`litfetch login`（在用户的 Chrome 里打开各库的登录入口），或学校没有订阅。
- 一直是 Springer / Elsevier 失败 → 让用户在 Chrome 设置 → 隐私和安全 → 网站设置 → PDF 文档，选“下载 PDF 文件”。
- 知网“未登录或无权限” → `litfetch login cnki`，在弹出的窗口里用学校账号（CARSI）登录。
- 知网“滑块验证” → 不要加 `--headless`，让用户在窗口里拖动滑块。

- JSTOR 等“接受使用条款”页：用户已在配置里打开 `auto_accept_terms` 时由 litfetch 代点 Accept
  （需要 Chrome“查看 → 开发者 → 允许 Apple 事件中的 JavaScript”）；否则请用户本人点。
- 转回文章摘要页、其他途径也没找到：多半是学校没订这本刊或这些年份，建议用户走图书馆文献传递 / 馆际互借，或给作者写信索取。

不要替用户输入账号密码、不要替用户完成验证码；登录和验证都由用户本人在浏览器里完成。

## 其他

- `litfetch status`：配置文件位置、下载目录、专用浏览器里已保存登录的站点。
- 配置文件 `~/.litfetch/config.toml`：下载目录、OpenAlex API key、Unpaywall 邮箱、下载间隔等。
- 提示“OpenAlex 今日免费检索额度已用完”时，告诉用户去 openalex.org 注册免费 API key 填入配置（额度 ×10）；此时检索会自动退回 Crossref/Semantic Scholar，质量较差。
- 检索和下载的第一步都来自 paper-search（openags/paper-search-mcp）；没装时自动跳过，直接用 litfetch 原有流程。需要它支持而默认没开的数据源（如 arxiv、pubmed、zenodo、hal）时用 `-s` 指定。不要调用它的 Sci-Hub 选项。
