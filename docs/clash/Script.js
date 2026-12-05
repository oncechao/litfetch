// litfetch：学术出版社走学校 VPN（EasyConnect），其余流量保持原来的国内直连 / 国外代理
//
// 原理：这些域名在 Clash 里设为 DIRECT，连接交给 macOS 路由表；
//       EasyConnect 连上后会把学校开通的资源路由进它的隧道，出版社就看到学校 IP。
//       EasyConnect 没连时，这些网站只是直连访问，不影响使用。
// 这些域名用系统 DNS 解析，以便 EasyConnect 下发的 DNS 生效。

const ACADEMIC_DOMAINS = [
  // 综合出版社
  "sciencedirect.com", "sciencedirectassets.com", "elsevier.com", "els-cdn.com",
  "wiley.com", "tandfonline.com", "sagepub.com",
  "springer.com", "springernature.com", "nature.com",
  "cambridge.org", "oup.com", "emerald.com", "degruyter.com",
  // 经管专业学会 / 期刊平台
  "informs.org", "aom.org", "aeaweb.org", "journals.uchicago.edu",
  "annualreviews.org", "apa.org", "jstor.org", "muse.jhu.edu",
  "ssrn.com", "nber.org",
  // 数据库与索引
  "webofscience.com", "clarivate.com", "scopus.com",
  "ebsco.com", "ebscohost.com", "proquest.com",
  "ieee.org", "acm.org",
  // 中文数据库
  "cnki.net", "cnki.com.cn", "wanfangdata.com.cn", "cqvip.com",
  // 机构登录
  "carsi.edu.cn",
];

function main(config, profileName) {
  const rules = ACADEMIC_DOMAINS.map((d) => `DOMAIN-SUFFIX,${d},DIRECT`);
  config.rules = rules.concat(config.rules || []);

  config.dns = config.dns || {};
  const policy = config.dns["nameserver-policy"] || {};
  for (const d of ACADEMIC_DOMAINS) {
    policy[`+.${d}`] = "system";
  }
  config.dns["nameserver-policy"] = policy;
  return config;
}
