#!/usr/bin/env python3
"""国内网络环境实测直播线路质量，产出 quality.json。

只以「国内实测分辨率 + 分片吞吐余量」作为准入证据，绝不使用海外测活结果。
用法：python domestic_probe.py            # 全量实测并写 quality.json
      python domestic_probe.py --quick    # 只测移动 CDN 与基线国内线路
"""
import concurrent.futures
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urljoin

BASE = os.path.dirname(os.path.abspath(__file__))
CTX = ssl._create_unverified_context()
UA = {'User-Agent': 'Mozilla/5.0'}
QUICK = '--quick' in sys.argv

UPSTREAMS = [
    ('yeyinghai', 'https://raw.githubusercontent.com/yeyinghai/livecr/master/live.m3u'),
    ('vbskycn', 'https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.txt'),
    ('ballplayer', 'https://raw.githubusercontent.com/ballplayer11/iptv-sources/main/cn_all_status.m3u8'),
    ('guovin_gd', 'https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.txt'),
]

# 家里宽带为中国移动（陕西西安，同网直连移动 CDN 最稳）
# 第一优先：移动自有 CDN / 咪咕同网
MOBILE_HOSTS = (
    'chinamobile.com', 'cmvideo.cn', '139.com',
)
# 第二优先：电信/联通等运营商 IPTV 与省级广电官方 CDN
PREFERRED_HOSTS = MOBILE_HOSTS + (
    'bestv.cn', 'chinaunicom.com', 'unicom', 'chinatelecom.com', 'ctcc',
    'mgtv.com', 'cztv.com', 'nmtv.cn', 'hebtv.com', 'kan0512.com',
    'zohi.tv', 'kwimgs.com', '118138.xyz', 'jdshipin.com',
)

# 已知海外转发 IP 段（Actions 海外测活常保留，国内访问必然卡顿）
OVERSEAS_PREFIX = (
    '63.141.', '38.75.', '107.150.', '198.204.', '74.91.', '204.12.',
    '69.30.', '207.56.', '192.151.', '173.208.', '104.152.', '38.64.',
)


def get(url, timeout=7):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=UA), timeout=timeout, context=CTX
    ).read()


def collect():
    """返回 {(name, url): source}，只包含央视/卫视/港澳台/4K 相关频道。"""
    items = {}
    # 1) 本地基线/历史清单
    for fn in ['baseline.txt', 'live_full.txt', 'live.txt']:
        p = os.path.join(BASE, fn)
        if not os.path.exists(p):
            continue
        group = ''
        for raw in open(p, encoding='utf-8'):
            line = raw.strip()
            if line.endswith(',#genre#'):
                group = line.split(',', 1)[0]
                continue
            if ',http' not in line:
                continue
            name, urls = line.split(',', 1)
            for u in urls.split('#'):
                u = u.strip()
                if u.startswith('http'):
                    items[(name, u)] = 'baseline:' + group
    # 2) 上游源
    for tag, url in UPSTREAMS:
        try:
            text = get(url, 18).decode('utf-8', 'ignore')
            print(f'[collect] {tag} ok {len(text)} bytes', flush=True)
        except Exception as e:
            print(f'[collect] {tag} skip {e}', flush=True)
            continue
        name, group = '', ''
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith('#EXTINF:'):
                name = line.split(',', 1)[-1].strip()
                continue
            if line.endswith(',#genre#'):
                group = line.split(',', 1)[0]
                name = ''
                continue
            if line.startswith('http'):
                u = line
            elif ',http' in line:
                n, us = line.split(',', 1)
                name = n.strip()
                u = us.split('#')[0].strip()
            else:
                continue
            if not name or not u.startswith('http'):
                continue
            # 只保留目标频道组或移动 CDN 线路（咪咕匿名编号线路）
            want = any(k in group for k in ('央视频道', '卫视频道', '港·澳·台', '央视', '卫视', '港澳台', '4K'))
            prefer = any(h in u for h in PREFERRED_HOSTS)
            if not (want or prefer):
                continue
            if any(u.startswith('http://' + p) or u.startswith('https://' + p) for p in OVERSEAS_PREFIX):
                continue
            items.setdefault((name, u), tag)
    return items


def probe(item):
    (name, u), src = item
    rec = {'name': name, 'url': u, 'src': src, 'w': 0, 'h': 0, 'bitrate': 0,
           'min_rate': 0, 'margin': 0, 'codec': '', 'ok': False, 'err': ''}
    try:
        p = subprocess.run(
            ['ffprobe', '-v', 'error', '-probesize', '350000', '-analyzeduration', '1200000',
             '-show_entries', 'stream=width,height,codec_name', '-of', 'json', u],
            capture_output=True, text=True, timeout=6)
        if p.returncode == 0:
            vs = [s for s in json.loads(p.stdout).get('streams', []) if s.get('width')]
            if vs:
                rec['w'], rec['h'] = vs[0].get('width', 0), vs[0].get('height', 0)
                rec['codec'] = vs[0].get('codec_name', '')
        m3u = get(u, 5).decode('utf-8', 'ignore')
        if '#EXTM3U' not in m3u:
            rec['err'] = 'not_m3u'
            return rec
        segs, durs = [], []
        for l in m3u.splitlines():
            l = l.strip()
            if l.startswith('#EXTINF:'):
                try:
                    durs.append(float(l.split(':', 1)[1].split(',')[0]))
                except Exception:
                    durs.append(0)
            elif l and not l.startswith('#'):
                segs.append(l)
        if not segs:
            rec['err'] = 'no_segment'
            return rec
        rates, brs = [], []
        for i in range(min(3, len(segs))):
            t0 = time.time()
            b = get(urljoin(u, segs[i]), 5)
            dt = max(0.001, time.time() - t0)
            dur = durs[i] if i < len(durs) and durs[i] > 0 else 5.0
            rates.append(len(b) * 8 / dt / 1000)
            brs.append(len(b) * 8 / dur / 1000)
        br = sum(brs) / len(brs)
        mn = min(rates)
        rec['bitrate'] = round(br)
        rec['min_rate'] = round(mn)
        rec['margin'] = round(mn / br, 2) if br > 0 else 0
        rec['ok'] = rec['h'] >= 720 and rec['w'] >= 1280 and rec['margin'] >= 1.5
    except Exception as e:
        rec['err'] = type(e).__name__
    return rec


def main():
    items = collect()
    if QUICK:
        items = {k: v for k, v in items.items()
                 if any(h in k[1] for h in PREFERRED_HOSTS) or not re.match(r'https?://\d+\.\d+\.\d+\.\d+', k[1])}
    # 同网移动 CDN 最优先，其次运营商/广电官方 CDN，最后第三方国内线路
    def tier(it):
        u = it[0][1]
        if any(h in u for h in MOBILE_HOSTS):
            return 0
        if any(h in u for h in PREFERRED_HOSTS):
            return 1
        return 2
    ordered = sorted(items.items(), key=tier)
    print(f'[probe] {len(ordered)} candidate URLs (domestic network)', flush=True)
    result = []
    done = 0

    def save():
        good = [r for r in result if r['ok']]
        good.sort(key=lambda x: (-x['margin'], -x['h'], x['bitrate']))
        out = {'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
               'network': 'domestic', 'total': len(result), 'passed': len(good),
               'records': good,
               'rejected': [{'name': r['name'], 'url': r['url'], 'w': r['w'], 'h': r['h'],
                             'margin': r['margin'], 'err': r['err']} for r in result if not r['ok']]}
        with open(os.path.join(BASE, 'quality.json'), 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        return good

    # 并发不宜过高：移动 CDN 对同一出口高并发会限速，导致吞吐余量被低估
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(probe, it) for it in ordered]
        for f in concurrent.futures.as_completed(futs):
            result.append(f.result())
            done += 1
            if done % 40 == 0:
                g = save()
                print(f'  progress {done}/{len(ordered)} ok={len(g)}', flush=True)
    good = save()
    print(f'[done] tested={len(result)} passed={len(good)}', flush=True)
    for r in good[:80]:
        print(f'  {r["margin"]:>5}x {r["w"]}x{r["h"]} {r["codec"]:<6} {r["bitrate"]:>6}kbps {r["name"][:22]:<22} {r["url"][:95]}')


if __name__ == '__main__':
    main()
