#!/usr/bin/env python3
"""TVBox 直播源生成器（国内实测准入版）。

唯一准入证据：quality.json —— 由 domestic_probe.py 在国内网络环境实测产出，
且经 verify_lowconc.py 低并发复核（移动 CDN 高并发会限速误判）。
准入条件：分辨率 >=720P 且分片吞吐余量 >=1.5x。

海外 GitHub Actions 绝不做任何国内线路探测、存活判定或排序加权，
避免把海外能通、国内卡顿的转发线路顶到首选。
"""
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(BASE, "baseline.txt")
QUALITY = os.path.join(BASE, "quality.json")
OUTPUT = os.path.join(BASE, "live.txt")
CANDIDATES = os.path.join(BASE, "candidates.txt")
LOG = os.path.join(BASE, "UPDATE_LOG.md")

GROUPS = ["央视", "卫视", "港澳台", "4K", "咪咕体育"]
MAX_URLS = 4
MIN_MARGIN = 1.5
MIN_W, MIN_H = 1280, 720
MIN_4K_W, MIN_4K_H = 3840, 2160
MAX_MG_CHANNELS = 24

UPSTREAMS = [
    "https://raw.githubusercontent.com/yeyinghai/livecr/master/live.m3u",
    "https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.txt",
    "https://raw.githubusercontent.com/ballplayer11/iptv-sources/main/cn_all_status.m3u8",
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.txt",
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

# 已抽帧确认台标的官方/可信源归属；上游错标一律以此为准
TRUSTED = {
    'ali-m-l.cztv.com/channels/lantian/channel001/1080p.m3u8': ('浙江卫视',),
    'hlsal-ldvt.qing.mgtv.com': ('湖南卫视',),
    'txmov2.a.kwimgs.com': ('湖南卫视',),
    '120.224.84.170:8085': ('山东卫视',),
    'event.pull.hebtv.com/live/live101.m3u8': ('河北卫视4K',),
    'live.zohi.tv/video/s10001-fztv-3': ('东南卫视',),
    'play1-qk.nmtv.cn': ('内蒙古卫视',),
    'bp-resource-dfl.bestv.cn': ('东方卫视',),
    'pili-live-hls-zdzz-tv.zzxwcm.cn': ('西藏卫视',),
    'dbiptv.sn.chinamobile.com/PLTV/88888890/224/3221226984': ('CCTV·风云足球',),
    'srs.iyb983.cn': ('延边卫视',),
    'hrtv.118138.xyz/hr/5rCR6KeG5b2x5Ymn': ('民视影剧台',),
    'hrtv.118138.xyz/hr/5Lic5qOu5rSL54mH': ('东森洋片',),
    'tylive.kan0512.com/norecord/csztv4k_4k.m3u8': ('苏州4K',),
}


# 家里宽带为中国移动（陕西西安）：同网移动 CDN 优先，其次运营商/广电官方，最后第三方
def cdn_tier(u):
    if any(h in u for h in ('chinamobile.com', 'cmvideo.cn', '139.com')):
        return 0
    if any(h in u for h in ('bestv.cn', 'chinaunicom.com', 'unicom', 'chinatelecom.com',
                            'mgtv.com', 'cztv.com', 'nmtv.cn', 'hebtv.com',
                            'kan0512.com', 'zohi.tv')):
        return 1
    return 2


def rank_key(r):
    return (cdn_tier(r['url']), -r['margin'], -r['h'], r['bitrate'])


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
        ulist = [u.strip() for u in urls.split("#") if u.strip().startswith("http")]
        if name.strip() and ulist:
            result[group].append((name.strip(), ulist))
    return result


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


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def collect_candidates():
    urls = []
    for u in UPSTREAMS:
        try:
            text = fetch(u)
            print(f"[candidates] ok {u} ({len(text)} bytes)")
        except Exception as e:
            print(f"[candidates] skip {u}: {e}")
            continue
        name, group = "", ""
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("#EXTINF"):
                name = line.rsplit(",", 1)[-1].strip()
                continue
            if line.endswith(",#genre#"):
                group = line.split(",", 1)[0]
                name = ""
                continue
            if line.startswith("http"):
                u_ = line
            elif ",http" in line:
                n, us = line.split(",", 1)
                name = n.strip()
                u_ = us.split("#")[0].strip()
            else:
                continue
            if u_.startswith("http") and any(
                k in (name + group) for k in ("CCTV", "卫视", "翡翠", "明珠", "TVB", "东森", "民视", "台视", "4K")
            ):
                urls.append(f"{name or '未命名'},{u_}")
    seen, uniq = set(), []
    for line in urls:
        u = line.split(",", 1)[1]
        if u not in seen:
            seen.add(u)
            uniq.append(line)
    with open(CANDIDATES, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(uniq[:3000]) + "\n")
    print(f"[candidates] saved {min(len(uniq), 3000)} unique URLs")


def main():
    if not os.path.exists(QUALITY):
        raise RuntimeError("quality.json missing: run domestic_probe.py on a domestic network first")
    with open(QUALITY, encoding="utf-8") as f:
        q = json.load(f)
    records = [r for r in q.get("records", [])
               if r.get("w", 0) >= MIN_W and r.get("h", 0) >= MIN_H
               and r.get("margin", 0) >= MIN_MARGIN]
    print(f"[quality] domestic verified {len(records)} URLs ({q.get('generated_at')})")
    if not records:
        raise RuntimeError("no domestic verified URL in quality.json, abort")

    with open(BASELINE, encoding="utf-8") as f:
        base = parse_txt(f.read())
    cmap = canon_map(base)

    pool = {}
    mg_pool = []
    for r in records:
        name, u = r["name"], r["url"]
        # 咪咕匿名体育线路（已抽帧确认）：单独归入咪咕体育分组
        if 'zteres.sn.chinamobile.com' in u and ('咪咕直播-' in name or '咪咕4K-' in name):
            if r["w"] >= MIN_4K_W and r["h"] >= MIN_4K_H:
                pool.setdefault(("4K", '咪咕4K-2' if '15686' in u else '咪咕4K-1'), []).append(r)
            else:
                mg_pool.append(r)
            continue
        trusted_name = None
        for host, names in TRUSTED.items():
            if host in u:
                trusted_name = names[0]
                break
        if trusted_name:
            canonical = normalize_name(trusted_name, cmap) or trusted_name
        else:
            # 未确认台标的线路不作为央视/卫视主频道（上游错标普遍）
            continue
        if r["w"] >= MIN_4K_W and r["h"] >= MIN_4K_H:
            key = ("4K", canonical)
        else:
            grp = next((g for g in ("央视", "卫视", "港澳台")
                        if any(canonical == n for n, _ in base[g])), None)
            if grp is None:
                if trusted_name:
                    grp = ("央视" if "CCTV" in trusted_name or "中央" in trusted_name
                           else "港澳台" if any(k in trusted_name for k in ("翡翠", "明珠", "TVB", "东森", "民视", "台视"))
                           else "卫视")
                else:
                    continue
            key = (grp, canonical)
        pool.setdefault(key, []).append(r)

    out = []
    total_channels = total_urls = 0
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    covered = []

    for grp in ("央视", "卫视", "港澳台"):
        lines = []
        for name, _ in base[grp]:
            rs = sorted(pool.get((grp, name), []), key=rank_key)
            if not rs:
                continue  # 无国内实测达标线路，宁缺毋滥
            urls = list(dict.fromkeys(r["url"] for r in rs))[:MAX_URLS]
            lines.append(name + "," + "#".join(urls))
            covered.append((grp, name))
        # 补充可信来源中新增、基线未收录的频道（如移动 IPTV 官方 CCTV·风云足球）
        known = {n for n, _ in base[grp]}
        for (kg, kn), rs in pool.items():
            if kg != grp or kn in known:
                continue
            rs = sorted(rs, key=rank_key)
            urls = list(dict.fromkeys(r["url"] for r in rs))[:MAX_URLS]
            lines.append(kn + "," + "#".join(urls))
            known.add(kn)
            covered.append((grp, kn))
        if lines:
            out.append(grp + ",#genre#")
            out.extend(lines)
            total_channels += len(lines)
            total_urls += sum(len(l.split(",", 1)[1].split("#")) for l in lines)

    # 4K 分组：只收国内实测 >=3840x2160 且余量达标的线路
    lines_4k = []
    seen_4k = set()
    for r in sorted([r for k, rs in pool.items() if k[0] == "4K" for r in rs],
                    key=rank_key):
        if r["url"] in seen_4k:
            continue
        seen_4k.add(r["url"])
        nm = '咪咕4K-2' if '15686' in r['url'] else ('咪咕4K-1' if '5180' in r['url'] else r['name'])
        if nm in ('咪咕4K-1', '咪咕4K-2'):
            lines_4k.append(f'{nm},{r["url"]}')
        else:
            lines_4k.append(f'{r["name"]},{r["url"]}')
    if lines_4k:
        out.append("4K,#genre#")
        out.extend(lines_4k[:MAX_MG_CHANNELS])
        total_channels += len(lines_4k[:MAX_MG_CHANNELS])
        total_urls += len(lines_4k[:MAX_MG_CHANNELS])

    # 咪咕体育分组：30+ 条实测高余量 1080P 线路
    lines_mg = []
    for i, r in enumerate(sorted(mg_pool, key=lambda x: -x["margin"])[:MAX_MG_CHANNELS], 1):
        lines_mg.append(f'咪咕体育-{i:02d} 1080P,{r["url"]}')
    if lines_mg:
        out.append("咪咕体育,#genre#")
        out.extend(lines_mg)
        total_channels += len(lines_mg)
        total_urls += len(lines_mg)

    if total_channels < 5:
        raise RuntimeError(f"too few verified channels: {total_channels}, abort")

    with open(OUTPUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    try:
        collect_candidates()
    except Exception as e:
        print(f"[candidates] ignore error: {e}")

    entry = (f"- {now} (UTC+8) | 国内实测频道 {total_channels} | 线路 {total_urls} | "
             f"央视/卫视/港澳台 {len(covered)} | quality.json {q.get('generated_at')}\n")
    header = "# 直播源自动分析日志\n\n"
    old = ""
    if os.path.exists(LOG):
        with open(LOG, encoding="utf-8") as f:
            old = f.read()
    body = (old[len(header):] if old.startswith(header) else old) + entry
    with open(LOG, "w", encoding="utf-8", newline="\n") as f:
        f.write(header + "\n".join(body.splitlines()[-120:]) + "\n")
    print(f"[done] channels={total_channels} urls={total_urls} covered={covered}")


if __name__ == "__main__":
    main()
