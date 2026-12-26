# tv-live — 国内实测准入的 TVBox 直播源

## 核心原则

**电视在国内使用，所以任何线路是否可用、是否流畅，只以国内网络实测为准。**

早期版本让 GitHub Actions（海外 IP）做测活与排序，结果把海外能通、国内卡顿的转发线路顶到首选，电视实测 56 条首选线路中 48 条在国内直接超时。现已彻底改为「国内实测准入」架构：

| 环节 | 执行位置 | 职责 |
|---|---|---|
| `domestic_probe.py` | **国内网络**（用户电脑） | 拉取候选 → `ffprobe` 验分辨率 → 低并发下载 3 个分片算吞吐余量 → 产出 `quality.json` |
| `update.py` | GitHub Actions（每 2 小时） | 只消费 `quality.json`，按可信源归属分组、余量排序，生成 `live.txt`；同时采集新候选到 `candidates.txt` |
| TVBox | 电视 | 通过 gh-proxy 读 `live.txt`，多线路互备自动切换 |

准入硬门槛：**分辨率 ≥1280×720，吞吐余量 `min(下载速率)/码率 ≥ 1.5x`**（4K 分组必须 3840×2160）。并发限制 6，避免移动 CDN 高并发限速导致误判；上游频道名错标普遍，央视/卫视归属以抽帧确认的可信源映射为准。

**运营商同网优先**：家里宽带为中国移动（陕西西安，IPv4 `111.18.3.99` / IPv6 `2409:8a70::/32`）。排序与实测顺序均按「移动同网 CDN（`chinamobile.com` / `cmvideo.cn` → 电信/联通及省级广电官方 CDN → 第三方国内线路）」分级，海外转发线路一律剔除。

**自动更新闭环**：本机 Windows 计划任务 `TVBox-Domestic-Quality-Refresh` 每天 02:00 / 08:00 / 14:00 / 20:00 运行 `refresh_domestic.py`（低并发复测已通过线路 + 200 条新候选，自动 rebase 提交推送 `quality.json` / `live.txt`）；GitHub Actions 每 2 小时按 `quality.json` 重建 `live.txt`。电脑关机时任务跳过，已通过的 `quality.json` 仍生效，电视体验不退化。

## 电视端配置

```text
https://gh-proxy.org/https://raw.githubusercontent.com/mark-zhaofei/tv-live/main/live.txt?v=cn18
```

末尾版本参数用于绕开 gh-proxy 缓存，TVBox 配置后无需再改。备用镜像 `ghproxy.net` 电视端曾个别时段拉取失败，优先主镜像。

## 当前清单构成

39 频道 / 45 条线路，全部经国内实测：

- **央视**：CCTV·风云足球（1080P，移动 IPTV 官方，余量 7.46x）
- **卫视**：湖南、浙江、东方、山东、东南、西藏、延边、内蒙古（1080P，余量 3.9x~42x）
- **港澳台**：东森洋片（1080P，余量 11.25x）
- **4K**：河北卫视4K、苏州4K、咪咕4K-1、咪咕4K-2、咪咕直播-50（3840×2160，余量 1.73x~5.44x）
- **咪咕体育**：24 条 1080P 咪咕体育线路（NBA/CBA/足球/网球等，余量 1.78x~5.39x）

> 说明：公开免鉴权、国内直连、1080P 且高余量的央视/卫视综合频道客观稀缺。本清单宁缺毋滥，不再塞入海外转发线路。若需要央视全套 + 全部卫视稳定高清，需在国内常开设备部署央视频官方取流中转（如 `akiralereal/iptv`），或在客厅办理运营商 IPTV。

## 文件说明

| 文件 | 作用 |
|---|---|
| `quality.json` | **唯一准入证据**，国内实测通过的线路与余量数据 |
| `domestic_probe.py` | 国内网络全量实测脚本，产出 `quality.json` |
| `update.py` | Actions 侧生成器，只按 `quality.json` 产出 `live.txt`，并采集新候选 |
| `candidates.txt` | 上游新候选 URL，供下轮国内实测准入 |
| `baseline.txt` | 频道结构基线（仅用于名称规范化） |
| `live.txt` | 电视直接读取的生成物 |
| `.github/workflows/update.yml` | 每 2 小时 + 手动触发 |

## 手动刷新国内实测

```bash
python domestic_probe.py      # 全量实测（约 6 分钟）
python update.py              # 由 quality.json 重新生成 live.txt
git add quality.json live.txt && git commit -m "chore: refresh domestic quality" && git push
```
