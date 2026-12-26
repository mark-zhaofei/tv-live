# tv-live

TVBox 自动更新直播源仓库，供小米电视（192.168.31.93）使用。

## 电视端配置

TVBox 直播地址填：

```text
https://gh-proxy.org/https://raw.githubusercontent.com/mark-zhaofei/tv-live/main/live.txt
```

电视无需代理、无需 root、无需常开电脑。`gh-proxy.org` 仅用于绕过 `raw.githubusercontent.com` 的直连限制，备用镜像：

```text
https://ghproxy.net/https://raw.githubusercontent.com/mark-zhaofei/tv-live/main/live.txt
```

## 更新机制

- `.github/workflows/update.yml`：每天北京时间 08:15 / 16:15 自动运行，也可在 Actions 页面点 **Run workflow** 手动触发；
- `update.py`：以 `baseline.txt`（人工实测 1080P 的 52 频道清单）为基线与首选线路，从 GitHub 日更测活源按频道名补充新线路，剔除明确低于 720P 的线路，每频道最多保留 4 条互备；
- `live.txt`：生成物，TVBox 直接读取；频道数少于基线时自动保护，不覆盖。

## 自定义

- 增删频道或调整首选线路：改 `baseline.txt`（格式：分组行 `央视,#genre#`，频道行 `频道名,url1#url2`）；
- 更换上游源：改 `update.py` 里的 `UPSTREAMS` 与 `UPSTREAM_GROUP_MAP`；
- 调整清晰度门槛：改 `MIN_W` / `MIN_H`；
- 调整自动更新时间：改 workflow 里的 `cron`（UTC 时间，北京时间减 8 小时）。

## 设计说明

GitHub Actions 运行在海外，直接探测国内 IPTV 线路容易误杀。因此探测超时只降权不淘汰，明确 <720P 才剔除；基线实测线路永远排最前，国内可达性由每频道多条互备线路兜底。
