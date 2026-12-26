#!/usr/bin/env python3
"""TVBox 直播清单自动更新器。

策略：
  1. baseline.txt 为人工实测的 1080P 基线清单，线路永远排在最前，保证电视体验不倒退；
  2. 从 GitHub 日更测活源补充同频道的新线路，按 >=720P 过滤；
  3. GitHub Actions 运行在海外，探测超时的线路不直接淘汰（避免误杀国内可用线路），
     但明确解析出 <720P 的一律剔除；未知线路只作为末位兜底；
  4. 每频道最多保留 MAX_URLS 条互备线路，TVBox 播放失败时自动切换。
"""
import concurrent.futures
import os
import re
import subprocess
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(BASE, "baseline.txt")
OUTPUT = os.path.join(BASE, "live.txt")

GROUPS = ["央视", "卫视", "港澳台"]
MAX_URLS = 4
MAX_CANDIDATES_PER_CHANNEL = 6
MIN_W, MIN_H = 1280, 720

UPSTREAMS = [
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.txt",
]
UPSTREAM_GROUP_MAP = {
    "央视频道": "央视",
    "卫视频道": "卫视",
    "港·澳·台": "港澳台",
}

# 上游频道名到基线频道名的映射（消除命名差异）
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


def canon_map():
    """返回 {标准化名称: 基线频道名}"""
    m = {}
    for canonical, variants in ALIASES.items():
        for v in variants + [canonical]:
            m[re.sub(r"\s+", "", v).lower()] = canonical
    for name in baseline_channel_names():
        key = re.sub(r"\s+", "", name).lower()
        m.setdefault(key, name)
        cctv = CCTV_RE.match(name)
        if cctv:
            m.setdefault(cctv.group(1).upper(), name)
    return m


def parse_txt(text):
    """解析 TVBox TXT 逗号格式，返回 {分组: [(频道名, [线路...])]}"""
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


def read_baseline():
    with open(BASELINE, encoding="utf-8") as f:
        return parse_txt(f.read())


def baseline_channel_names():
    return [n for chs in read_baseline().values() for n, _ in chs]


def normalize_name(name, cmap):
    """把任意上游频道名映射到基线频道名，匹配不上返回 None"""
    s = re.sub(r"\s+", "", name)
    if s.lower() in cmap:
        return cmap[s.lower()]
    cctv = CCTV_RE.match(s)
    if cctv and cctv.group(1).upper() in cmap:
        return cmap[cctv.group(1).upper()]
    s2 = SUFFIX_RE.sub("", s)
    if s2.lower() in cmap:
        return cmap[s2.lower()]
    return None


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def probe(url):
    """返回 (width, height)；探测失败返回 (0, 0)"""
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


def collect_upstream(cmap):
    """从上游日更源按频道收集候选线路（仅目标分组，仅匹配基线频道）"""
    pool = {}  # (group, canonical) -> [url]
    for url in UPSTREAMS:
        try:
            text = fetch(url)
            print(f"[upstream] ok {url} ({len(text)} bytes)")
        except Exception as e:
            print(f"[upstream] skip {url}: {e}")
            continue
        group = None
        for raw in text.splitlines():
            line = raw.strip()
            if line.endswith(",#genre#"):
                g = line.split(",", 1)[0].strip()
                group = next((grp for key, grp in UPSTREAM_GROUP_MAP.items() if key in g), None)
                continue
            if group is None or ",http" not in line:
                continue
            name, urls = line.split(",", 1)
            canonical = normalize_name(name, cmap)
            if canonical is None:
                continue
            key = (group, canonical)
            bucket = pool.setdefault(key, [])
            for u in urls.split("#"):
                u = u.strip()
                if u.startswith("http") and u not in bucket:
                    bucket.append(u)
    return pool


def main():
    base = read_baseline()
    cmap = canon_map()
    pool = collect_upstream(cmap)

    # 为每个频道选出待验证的上游候选（排除已在基线中的线路）
    to_probe = []
    for grp in GROUPS:
        for name, base_urls in base[grp]:
            seen = set(base_urls)
            picked = 0
            for u in pool.get((grp, name), []):
                if u in seen:
                    continue
                seen.add(u)
                to_probe.append((grp, name, u))
                picked += 1
                if picked >= MAX_CANDIDATES_PER_CHANNEL:
                    break
    print(f"[probe] {len(to_probe)} upstream candidates")

    verified = {}  # (grp, name) -> {"hd": [...], "unknown": [...]}
    if to_probe:
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            futures = {ex.submit(probe, u): (grp, name, u) for grp, name, u in to_probe}
            for fut in concurrent.futures.as_completed(futures):
                grp, name, u = futures[fut]
                w, h = fut.result()
                slot = verified.setdefault((grp, name), {"hd": [], "unknown": []})
                if w >= MIN_W and h >= MIN_H:
                    slot["hd"].append(u)
                elif h > 0:
                    print(f"[drop <720P] {name} {w}x{h} {u[:70]}")
                else:
                    slot["unknown"].append(u)

    out = []
    total_channels = 0
    total_urls = 0
    for grp in GROUPS:
        out.append(grp + ",#genre#")
        for name, base_urls in base[grp]:
            slot = verified.get((grp, name), {"hd": [], "unknown": []})
            urls = []
            for u in base_urls + slot["hd"] + slot["unknown"][:1]:
                if u and u not in urls:
                    urls.append(u)
                if len(urls) >= MAX_URLS:
                    break
            if urls:
                out.append(name + "," + "#".join(urls))
                total_channels += 1
                total_urls += len(urls)

    # 安全护栏：结果频道数不得少于基线，避免上游异常导致电视无台
    base_count = sum(len(v) for v in base.values())
    if total_channels < base_count:
        print(f"[guard] generated {total_channels} < baseline {base_count}, keep baseline")
        with open(BASELINE, encoding="utf-8") as f:
            content = f.read()
    else:
        content = "\n".join(out) + "\n"
        print(f"[done] channels={total_channels} urls={total_urls}")

    with open(OUTPUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


if __name__ == "__main__":
    main()
