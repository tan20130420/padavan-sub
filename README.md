# padavan-sub

给 Redmi AC2100（Padavan 固件）用的 ss 节点订阅。GitHub Actions 每 6 小时自动跑一次：
抓取多个免费源 → 只留 Padavan 支持的加密方式 → 用 xray 真连一遍 HTTPS
→ 按延迟排序取前 12 个 → 覆盖写回 `sub.txt`。

路由器订阅地址（固定不变，内容自动更新）：

```
https://cdn.jsdelivr.net/gh/tan20130420/padavan-sub@main/sub.txt
```

GitHub 原始地址（国内可能被墙，仅备用）：
`https://raw.githubusercontent.com/tan20130420/padavan-sub/main/sub.txt`

## 为什么不用 aka 短链

`aka.doubaocdn.com/s/xxxx` 是一次上传的快照，内容不可原地覆盖，
换节点就得换 URL，路由器每次都要手动改订阅。仓库文件可以被 Actions 直接覆盖，
URL 永远不变，这才叫「自动更新」。

## 两个关键设计

- **测的是 `https://www.gstatic.com/generate_204`，不是 http**：
  有些节点 80 端口 204 正常、443 完全不通，用 http 测会全判可用，浏览器里打不开。
- **源列表第一项是「存量池」**：正在用的那批节点也当源塞进去，每轮先重测它们，
  只有它们全挂了才靠免费源补新的，避免某一轮筛空导致断网。

## 本地跑

```bash
python3 refresh_sub.py --max-test 150 --workers 12 -n 12
```

需要 `xray` 在同一目录（或用 `--xray` 指定）。输出 `sub.txt`（base64）和 `sub_plain.txt`（明文）。

## 限制

- Padavan 只认 SS / SSR。vmess、vless、trojan、hysteria2 无法转成 ss，协议由服务器决定。
- 免费源死亡率高，一轮 200 来个候选一般能出 3~12 个活的。
- jsDelivr 对分支缓存最长 12 小时，路由器每 6 小时拉一次，最坏情况拿到的是 12 小时前的版本，不影响可用性。



| # | 订阅地址 | 说明 |
| --- | --- | --- |
| 1 | https://v2rayfree.cc/sub/ss.txt | 独立站，纯 SS 订阅 |
| 2 | https://leidahub.top/by-protocol/shadowsocks.txt | 中文站，按协议筛选的 SS |
| 3 | https://radarhub.top/by-protocol/shadowsocks.txt | 同上（国际版域名） |
| 4 | https://airport.netio.dpdns.org/ss/sub | 聚合站的 SS 专用订阅 |
| # | 镜像订阅地址 |
| --- | --- |
| 5 | https://cdn.jsdelivr.net/gh/zengfr/free-vpn-subscribe@main/vpn_sub_shadowsocks.txt |
| 6 | https://cdn.jsdelivr.net/gh/zengfr/free-vpn-subscribe@main/vpn_sub_raw_shadowsocks.txt |
| 7 | https://cdn.jsdelivr.net/gh/0xRadikal/Free-v2ray-Configs@main/protocols/shadowsocks_base64.txt |
| 8 | https://cdn.jsdelivr.net/gh/MatinGhanbari/v2ray-configs@main/subscriptions/filtered/subs/ss.txt |
| 9 | https://ghfast.top/https://raw.githubusercontent.com/morpheusadam/v2ray-config/main/subs/bundles/shadowsocks.txt |
| 10 | https://cdn.jsdelivr.net/gh/geek-spot/Free-Config@main/ss |
