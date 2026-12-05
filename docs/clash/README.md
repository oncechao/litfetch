# 学校 VPN（aTrust 等）与 Clash Verge 同时使用

- `bypass.txt`：粘贴到 Clash Verge → 设置 → 系统代理 → 代理绕过（保留“使用默认绕过”）。
  浏览器访问这些出版社域名时不经过 Clash，由系统 DNS（被学校 VPN 接管）解析，流量进入学校隧道。
- `Script.js`：Clash Verge 全局扩展脚本，把同样的域名设为 DIRECT 并用系统 DNS 解析（兜底）。
- 同时把 Chrome / Edge 的“使用安全 DNS”关掉，否则浏览器自己解析域名会绕过学校 VPN。
