#!/usr/bin/env python3
"""TVBox 直播源自动分析与更新引擎。

每 2 小时由 GitHub Actions 运行，输出 live.txt / state.json / UPDATE_LOG.md。

分析维度（规避海外 runner 对国内线路的探测误杀）：
  1. 上游国内测活证据：Guovin/iptv-api 每日在国内测活，出现在当日 result.txt 中的线路视为存活；
  2. 分辨率证据：ffprobe 明确 <720P 的直接淘汰，>=1080P / >=720P 加分，探测超时只降权不淘汰；
  3. 连续失效淘汰：基线线路若连续 MISS_LIMIT 次未出现在上游测活结果中，自动淘汰；
  4. 质量评分：上游存活 > 高分辨率 > 历史实测 > 共识次数，每频道取前 MAX_URLS 条互备。

保护机制：
  - 上游拉取失败时直接退出（不覆盖 live.txt）；
  - 每频道至少保留 1 条线路，频道数不得少于基线 52 个。
"""
import concurrent.futures
import json
import os
import re
import subprocess
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(BASE, "baseline.txt")
OUTPUT = os.path.join(BASE, "live.txt")
STATE = os.path.join(BASE, "state.json")
LOG = os.path.join(BASE, "UPDATE_LOG.md")

GROUPS = ["央视", "卫视", "港澳台", "4K"]
MAX_URLS = 4
MAX_CANDIDATES_PER_CHANNEL = 8
MIN_W, MIN_H = 1280, 720
MIN_4K_W, MIN_4K_H = 3840, 2160
MAX_4K_CHANNELS = 12
MISS_LIMIT = 2

UPSTREAMS = [
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.txt",
]
UPSTREAM_GROUP_MAP = {
    "央视频道": "央视",
    "卫视频道": "卫视",
    "港·澳·台": "港澳台",
}
# 4K 专用上游，用于自动发现新的真 4K 线路
UPSTREAMS_4K = [
    "https://raw.githubusercontent.com/yeyinghai/livecr/master/live.m3u",
    "https://raw.githubusercontent.com/ballplayer11/iptv-sources/main/cn_all_status.m3u8",
    "https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.txt",
]

ALIASES = {
    "翡翠台": ["翡翠台", "TVB翡翠台", "无线翡翠台", "香港翡翠台"],
    "明珠台": ["明珠台", "TVB明珠台", "无线明珠台", "香港明珠台"],
    "TVB新闻台": ["TVB新闻台", "无线新闻台", "TVB新闻", "无线新闻"],
    "TVBS亚洲台": ["TVBS亚洲台", "TVBS亚洲"],
    "TVBS新闻台": ["TVBS新闻台", "TVBS新闻", "TVBS-N"],
    "台视新闻": ["台视新闻", "台视", "TTV新闻"],
    "民视新闻台": ["民视新闻台", "民视新闻", "民视"],
    "东森电影": ["东森电影", "东森电影台"],
    "东森洋片": ["东森洋片", "东森洋片台"],
    "民视影剧台": ["民视影剧台", "民视影剧"],
}

SUFFIX_RE = re.compile(
    r"(高清|超清|蓝光|标清|频道|直播|4K|1080P|720P|HD|SD|\(.*?\)|（.*?）)", re.I
)
CCTV_RE = re.compile(r"^(CCTV-\d+\+?)", re.I)


def parse_txt(text):
    result = {g: [] for g in GROUPS}
    group = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.endswith(",#genre#"):
            g = line.split(",", 1)[0].strip()
            group = g if g in GROUPS else None
            continue
        if group is None or ",http" not in line:
            continue
        name, urls = line.split(",", 1)
        name = name.strip()
        ulist = [u.strip() for u in urls.split("#") if u.strip().startswith("http")]
        if name and ulist:
            result[group].append((name, ulist))
    return result


def load_baseline():
    with open(BASELINE, encoding="utf-8") as f:
        return parse_txt(f.read())


def load_state():
    if os.path.exists(STATE):
        try:
            with open(STATE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def canon_map(base):
    m = {}
    for canonical, variants in ALIASES.items():
        for v in variants + [canonical]:
            m[re.sub(r"\s+", "", v).lower()] = canonical
    for chs in base.values():
        for name, _ in chs:
            key = re.sub(r"\s+", "", name).lower()
            m.setdefault(key, name)
            cctv = CCTV_RE.match(name)
            if cctv:
                m.setdefault(cctv.group(1).upper(), name)
    return m


def normalize_name(name, cmap):
    s = re.sub(r"\s+", "", name)
    if s.lower() in cmap:
        return cmap[s.lower()]
    cctv = CCTV_RE.match(s)
    if cctv and cctv.group(1).upper() in cmap:
        return cmap[cctv.group(1).upper()]
    s2 = SUFFIX_RE.sub("", s)
    return cmap.get(s2.lower())


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def probe(url):
    try:
        p = subprocess.run(
            [
                "ffprobe", "-v", "error", "-probesize", "400000",
                "-analyzeduration", "1500000", "-show_entries", "stream=width,height",
                "-of", "csv=p=0", url,
            ],
            capture_output=True, text=True, timeout=7,
        )
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                m = re.match(r"(\d+),(\d+)", line.strip())
                if m:
                    return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return 0, 0


def iter_entries(text):
    """同时兼容 TVBox TXT 逗号格式与 M3U/#EXTINF 格式，产出 (组名, 频道名, [url])"""
    group = None
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending = line.rsplit(",", 1)[-1].strip() if "," in line else ""
            continue
        if line.endswith(",#genre#"):
            group = line.split(",", 1)[0].strip()
            pending = ""
            continue
        if ",http" in line:
            name, urls = line.split(",", 1)
            yield group, name.strip(), [
                u.strip() for u in urls.split("#") if u.strip().startswith("http")
            ]
            pending = ""
        elif line.startswith("http") and pending:
            yield group, pending, [line]
            pending = ""


def collect_upstream(cmap):
    """返回 ({(grp, canonical): [url]}, 上游全部存活 URL 集合, {4K频道名: [url]})"""
    pool = {}
    pool_4k = {}
    alive = set()
    ok_any = False
    for url in UPSTREAMS + UPSTREAMS_4K:
        try:
            text = fetch(url)
            ok_any = True
            print(f"[upstream] ok {url} ({len(text)} bytes)")
        except Exception as e:
            print(f"[upstream] skip {url}: {e}")
            continue
        is_4k_src = url in UPSTREAMS_4K
        for group, name, ulist in iter_entries(text):
            for u in ulist:
                alive.add(u)
            if is_4k_src:
                if any(k in name for k in ("4K", "8K", "超高清")):
                    bucket = pool_4k.setdefault(name, [])
                    for u in ulist:
                        if u not in bucket:
                            bucket.append(u)
                continue
            mapped_group = next(
                (v for k, v in UPSTREAM_GROUP_MAP.items() if group and k in group), None
            )
            if mapped_group is None:
                continue
            canonical = normalize_name(name, cmap)
            if canonical is None:
                continue
            bucket = pool.setdefault((mapped_group, canonical), [])
            for u in ulist:
                if u not in bucket:
                    bucket.append(u)
    if not ok_any:
        raise RuntimeError("all upstream sources failed")
    return pool, alive, pool_4k


def score_url(u, in_up, in_base, miss, res):
    w, h = res
    s = 0
    if in_up:
        s += 50
    if in_base:
        s += 20
    if w >= 1920 and h >= 1080:
        s += 25
    elif w >= MIN_W and h >= MIN_H:
        s += 15
    elif h == 0:
        s -= 20  # 未验证，降权但保留
    s -= 12 * min(miss, 3)
    return s


def main():
    base = load_baseline()
    state = load_state()
    cmap = canon_map(base)
    pool, alive, pool_4k = collect_upstream(cmap)

    candidates = {}
    for grp in GROUPS:
        if grp == "4K":
            continue
        for name, base_urls in base[grp]:
            key = (grp, name)
            seen = set()
            ordered = []
            for u in pool.get(key, []) + base_urls:
                if u not in seen:
                    seen.add(u)
                    ordered.append(u)
            candidates[key] = ordered[: MAX_CANDIDATES_PER_CHANNEL + len(base_urls)]

    # 4K 候选：基线 4K 线路 + 4K 专用上游
    base_4k_urls = [u for _, urls in base["4K"] for u in urls]
    extra_4k = [u for urls in pool_4k.values() for u in urls]
    to_probe = list(dict.fromkeys(
        [u for urls in candidates.values() for u in urls] + base_4k_urls + extra_4k
    ))
    print(f"[probe] {len(to_probe)} total candidate URLs")
    res_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futures = {ex.submit(probe, u): u for u in to_probe}
        for fut in concurrent.futures.as_completed(futures):
            u = futures[fut]
            res_map[u] = fut.result()

    out = []
    total_channels = total_urls = dropped = lowres = promoted = 0
    base_urls_all = {u for chs in base.values() for _, urls in chs for u in urls}
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    new_state = {}

    for grp in GROUPS:
        if grp == "4K":
            continue
        out.append(grp + ",#genre#")
        for name, base_urls in base[grp]:
            ranked = []
            for u in candidates[(grp, name)]:
                w, h = res_map.get(u, (0, 0))
                if h > 0 and (w < MIN_W or h < MIN_H):
                    lowres += 1
                    continue
                in_up = u in alive
                in_base = u in base_urls_all
                rec = state.get(u, {})
                miss = int(rec.get("miss", 0))
                if in_base and not in_up and miss >= MISS_LIMIT:
                    dropped += 1
                    continue
                sc = score_url(u, in_up, in_base, miss, (w, h))
                ranked.append((sc, u, in_up, in_base, w, h))
                new_state[u] = {
                    "miss": 0 if in_up else miss + 1,
                    "last_seen": now if in_up else rec.get("last_seen", now),
                }
            ranked.sort(key=lambda x: (-x[0], x[1]))
            urls = []
            for _, u, in_up, in_base, w, h in ranked:
                if u and u not in urls:
                    urls.append(u)
                if len(urls) >= MAX_URLS:
                    break
            if not urls:
                urls = list(base_urls[:1])
            promoted += sum(1 for u in urls if u not in base_urls_all)
            out.append(name + "," + "#".join(urls))
            total_channels += 1
            total_urls += len(urls)

    # 4K 分组：严格只收实测 >=3840x2160 的线路；基线已国内实测、海外探测超时者保留
    out.append("4K,#genre#")
    used_4k = set()
    for name, base_urls in base["4K"]:
        urls = []
        for u in base_urls:
            w, h = res_map.get(u, (0, 0))
            if (w >= MIN_4K_W and h >= MIN_4K_H) or h == 0:
                urls.append(u)
        if urls:
            urls = urls[:2]
            out.append(name + "," + "#".join(urls))
            total_channels += 1
            total_urls += len(urls)
            used_4k.update(urls)

    # 自动发现上游新增的真 4K 线路
    discovered = []
    for name, urls in pool_4k.items():
        for u in urls:
            if u in used_4k:
                continue
            w, h = res_map.get(u, (0, 0))
            if w >= MIN_4K_W and h >= MIN_4K_H and u in alive:
                discovered.append((name, u))
                used_4k.add(u)
    by_name = {}
    for name, u in discovered:
        by_name.setdefault(name, []).append(u)
    slots = max(0, MAX_4K_CHANNELS - len(base["4K"]))
    for name, urls in list(by_name.items())[:slots]:
        urls = urls[:2]
        out.append(name + "," + "#".join(urls))
        total_channels += 1
        total_urls += len(urls)
        promoted += len(urls)

    base_count = sum(len(v) for v in base.values())
    if total_channels < base_count:
        raise RuntimeError(f"channels {total_channels} < baseline {base_count}, abort")

    with open(OUTPUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    with open(STATE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(new_state, f, ensure_ascii=False, indent=0)

    entry = (
        f"- {now} (UTC+8) | 频道 {total_channels} | 线路 {total_urls} | "
        f"上游新上位 {promoted} | 低清剔除 {lowres} | 连续失效淘汰 {dropped}\n"
    )
    old = ""
    if os.path.exists(LOG):
        with open(LOG, encoding="utf-8") as f:
            old = f.read()
    header = "# 直播源自动分析日志\n\n"
    body = (old[len(header):] if old.startswith(header) else old) + entry
    lines = body.splitlines()
    body = "\n".join(lines[-120:]) + "\n"
    with open(LOG, "w", encoding="utf-8", newline="\n") as f:
        f.write(header + body)

    print(f"[done] channels={total_channels} urls={total_urls} promoted={promoted} "
          f"lowres={lowres} dropped={dropped}")


if __name__ == "__main__":
    main()
