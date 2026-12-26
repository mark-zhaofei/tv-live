#!/usr/bin/env python3
"""国内网络增量实测 + 自动推送，供本机定时任务调用。

只重测已通过线路 + 新候选中的一部分，低并发 6，约 4~6 分钟完成。
已通过线路本次偶发失败时保留（防抖动），保证电视体验不倒退。
"""
import concurrent.futures
import json
import os
import subprocess
import sys
import time

from domestic_probe import probe

BASE = os.path.dirname(os.path.abspath(__file__))
QPATH = os.path.join(BASE, 'quality.json')
CPATH = os.path.join(BASE, 'candidates.txt')
q = json.load(open(QPATH, encoding='utf-8'))
existing = {r['url']: r for r in q.get('records', [])}

# 新候选：优先移动 CDN 与官方域名
cand = []
if os.path.exists(CPATH):
    for line in open(CPATH, encoding='utf-8'):
        if ',' not in line:
            continue
        name, u = line.strip().split(',', 1)
        if u not in existing and u.startswith('http'):
            pref = (0 if any(h in u for h in ('chinamobile.com', 'cmvideo.cn', '139.com'))
                    else 1 if any(h in u for h in ('bestv.cn', 'chinaunicom.com', 'unicom',
                                                   'chinatelecom.com', 'mgtv.com', 'cztv.com',
                                                   'nmtv.cn', 'hebtv.com'))
                    else 2)
            cand.append((pref, name, u))
cand.sort(key=lambda x: x[0])
items = list(existing.values()) + [
    {'name': n, 'url': u} for _, n, u in cand[:200]
]
print(f'[refresh] retest {len(existing)} passed + {min(len(cand), 200)} new candidates', flush=True)

done = 0
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
    futs = [ex.submit(probe, ((r['name'], r['url']), 'refresh')) for r in items]
    for f in concurrent.futures.as_completed(futs):
        r = f.result()
        done += 1
        if r['ok']:
            existing[r['url']] = r
        elif done % 50 == 0:
            print(f'  progress {done}/{len(items)} passed={len(existing)}', flush=True)

good = sorted(existing.values(), key=lambda x: (-x['margin'], -x['h'], x['bitrate']))
q['records'] = good
q['passed'] = len(good)
q['network'] = 'domestic-lowconc'
q['generated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
with open(QPATH, 'w', encoding='utf-8') as f:
    json.dump(q, f, ensure_ascii=False, indent=1)

subprocess.run([sys.executable, os.path.join(BASE, 'update.py')], check=True, cwd=BASE)

# 有变更才提交推送
p = subprocess.run(['git', 'status', '--porcelain', 'quality.json', 'live.txt', 'UPDATE_LOG.md'],
                   capture_output=True, text=True, cwd=BASE)
if p.stdout.strip():
    subprocess.run(['git', 'add', 'quality.json', 'live.txt', 'UPDATE_LOG.md'], check=True, cwd=BASE)
    subprocess.run(['git', '-c', 'user.name=mark-zhaofei',
                    '-c', 'user.email=mark-zhaofei@users.noreply.github.com',
                    'commit', '-qm', f'chore: domestic quality refresh {q["generated_at"]}'],
                   check=True, cwd=BASE)
    # Actions 可能同时提交，先 rebase 再推送；自动日志冲突采用本地版本继续
    p = subprocess.run(['git', 'pull', '--rebase', 'origin', 'main'],
                       capture_output=True, text=True, cwd=BASE)
    if p.returncode != 0:
        subprocess.run(['git', 'checkout', '--theirs', 'UPDATE_LOG.md'], cwd=BASE)
        subprocess.run(['git', 'add', '-A'], check=True, cwd=BASE)
        env = dict(os.environ, GIT_EDITOR='true')
        subprocess.run(['git', '-c', 'user.name=mark-zhaofei',
                        '-c', 'user.email=mark-zhaofei@users.noreply.github.com',
                        'rebase', '--continue'], env=env, check=True, cwd=BASE)
    subprocess.run(['git', 'push', 'origin', 'main'], check=True, cwd=BASE)
    print('[refresh] pushed', len(good), 'verified URLs', flush=True)
else:
    print('[refresh] no change', flush=True)
