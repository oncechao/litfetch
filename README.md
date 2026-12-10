# litfetch：经管文献检索与下载

面向管理学、经济学研究者的命令行工具 + Claude Code 插件。

- **检索**：先用 [paper-search-mcp](https://github.com/openags/paper-search-mcp) 查多个数据源
  （OpenAlex、Crossref、Semantic Scholar、SSRN、CORE、OpenAIRE、Europe PMC、DOAJ、BASE），
  再并上 litfetch 自己的 OpenAlex（限经济+管理领域）；中文查知网。
  多源结果按 DOI/标题去重，期刊版与 SSRN/NBER 工作论文版合并为一条；
  按“查询词覆盖 + 数据源相关度 + 被引 + 期刊等级”排序，标注 UTD24 / FT50 / Top5 / 中文顶刊。
- **引用扩展**：`refs` 看参考文献，`cites` 看施引文献。
- **下载**，每篇依次尝试，拿到就停：
  0. paper-search 的 `download_with_fallback`：数据源原生下载 → 开放仓储 → Unpaywall（Sci-Hub 选项始终关闭）；
  1. 开放获取：arXiv、NBER、OpenAlex、Unpaywall、Semantic Scholar 记录的全文地址（并发）；
  2. 学校订阅：在你自己的 Chrome 里打开出版社 PDF 链接（学校 VPN 或 CARSI 登录生效）；
     能从页面读出“学校没订这篇”时立即跳过，不干等；
  3. 作者公开版本：CORE、BASE、OpenAIRE、Semantic Scholar、SSRN、Zenodo、CiteSeerX 检索，
     以及 Google Scholar 右侧的 [PDF] 链接（作者主页、学校仓储、RePEc 等）；
  4. 知网文献用专用浏览器窗口下载。

  文件统一命名 `作者_年份_标题.pdf`，并追加 `references.bib`。

## 安装

```bash
uv tool install git+https://github.com/oncechao/litfetch
uv tool install git+https://github.com/openags/paper-search-mcp     # 多源检索
```

作为 Claude Code 插件：

```bash
claude plugin marketplace add oncechao/litfetch
claude plugin install litfetch@litfetch
```

依赖本机的 Google Chrome。开放获取以外的英文期刊下载目前只支持 macOS。

## 第一次使用

1. Chrome 设置 → 隐私和安全 → 网站设置 → PDF 文档 → 选“下载 PDF 文件”（Springer、Elsevier 需要）。
2. Chrome 菜单“查看 → 开发者 → 允许 Apple 事件中的 JavaScript”：用于读出版社页面的权限提示和 Google Scholar 结果。
3. macOS 系统设置 → 隐私与安全性 → 自动化：允许终端（或 Claude）控制 Google Chrome。
4. 校外使用：连学校 VPN，或 `litfetch login` 逐个出版社做 CARSI 登录；知网用 `litfetch login cnki`。
   学校 VPN 与 Clash 等代理同时使用的配置见 [docs/clash](docs/clash)。

## 常用命令

```bash
litfetch search "CEO overconfidence investment" --top          # 只看顶刊
litfetch search "consumer behavior" -j "Acta Psychologica" -y 2026- --sort year   # 只看某本期刊（刊名或 ISSN）
litfetch search "数字化转型 企业绩效" -y 2020-                    # 中文自动查知网
litfetch get 1 3 5                                             # 下载上次结果的第 1、3、5 篇（支持 1-10）
litfetch get 10.1111/j.1540-6261.2005.00813.x                  # 按 DOI
litfetch get --from refs.bib -o ~/Documents/综述                 # 批量
litfetch refs 10.1111/j.1540-6261.2005.00813.x                 # 参考文献
litfetch status                                                # 配置与登录状态
```

## 配置

`~/.litfetch/config.toml`：

| 项 | 说明 |
|---|---|
| `download_dir` | 默认保存目录 |
| `openalex_api_key` | OpenAlex 免费 key，检索额度 ×10 |
| `unpaywall_email` | 填了才启用 Unpaywall |
| `delay_min` / `delay_max` | 两次机构下载之间的随机间隔（秒） |
| `user_wait` | 需要你操作（登录、验证、条款）时最多等几秒，默认 30 |
| `auto_accept_terms` | JSTOR 等“接受使用条款”页是否由 litfetch 代点 Accept |
| `fallback_search` | 学校没订阅时是否去找作者公开版本 |

人机验证、登录始终由你本人完成；litfetch 不使用 Sci-Hub 等未经授权的来源。

## 致谢

- 多源检索：[openags/paper-search-mcp](https://github.com/openags/paper-search-mcp)（MIT）
- 知网检索与下载链路：改编自 [wuruiqi/cnki-mcp](https://github.com/wuruiqi/cnki-mcp)（MIT）
- 元数据与开放获取地址：[OpenAlex](https://openalex.org)、[Unpaywall](https://unpaywall.org)、[Crossref](https://www.crossref.org)
