# tv-live

TVBox 自动分析更新直播源仓库，供小米电视（192.168.31.93）使用。当前输出 **56 频道 / 193 条互备线路**，含独立的 **4K 分组**（实测 3840×2160）。

## 电视端配置

TVBox 直播地址填：

```text
https://gh-proxy.org/https://raw.githubusercontent.com/mark-zhaofei/tv-live/main/live.txt
```

电视无需代理、无需 root、无需常开电脑，也不必随源变更修改配置。`gh-proxy.org` 仅用于绕过 `raw.githubusercontent.com` 的直连限制，备用镜像：

```text
https://ghproxy.net/https://raw.githubusercontent.com/mark-zhaofei/tv-live/main/live.txt
```

## 自动分析与更新机制

- `.github/workflows/update.yml`：**北京时间每 2 小时整点**自动运行，也可在 Actions 页面点 **Run workflow** 手动触发；带并发保护，有变更才提交；
- `update.py`：四步分析后生成 `live.txt`
  1. 上游国内测活证据：Guovin/iptv-api gd 分支每日国内测活结果，出现在当日清单中的线路视为存活；
  2. 分辨率证据：ffprobe 明确 <720P 直接淘汰，1080P/720P 加分，探测超时只降权不淘汰；
  3. 连续失效淘汰：基线线路连续 2 次未出现在上游测活结果中自动淘汰，由上游活线路顶替；
  4. 质量评分排序：上游存活 > 高分辨率 > 历史实测，每频道最多保留 4 条互备；
- **4K 分组**：从 4K 专用上游自动发现新线路，硬门槛 `3840×2160` 且上游存活，绝不拿 1080P 冒充 4K；最多 12 个 4K 频道；
- `state.json` / `UPDATE_LOG.md`：记录每条线路的连续缺席次数与每次运行的新上位/低清剔除/失效淘汰统计。

## 自定义

- 增删频道或调整首选线路：改 `baseline.txt`（分组行 `央视,#genre#`，频道行 `频道名,url1#url2`）；
- 更换上游源：改 `update.py` 里的 `UPSTREAMS` / `UPSTREAMS_4K` 与 `UPSTREAM_GROUP_MAP`；
- 调整清晰度门槛：改 `MIN_W` / `MIN_H`（4K 分组为 `MIN_4K_W` / `MIN_4K_H`）；
- 调整自动更新时间：改 workflow 里的 `cron`（UTC 时间，北京时间减 8 小时）。

## 设计说明

GitHub Actions 运行在海外，直接探测国内 IPTV 线路容易误杀。因此以「上游国内测活证据 + 分辨率硬门槛」为主、ffprobe 为辅，基线线路通过连续缺席机制渐进淘汰，避免一次性换血导致电视体验波动。
