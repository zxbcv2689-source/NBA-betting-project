#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Forward-only NBA shadow experiment verification (2026-27 season).

Uses immutable pregame shadow rows and ESPN final scores from the official project's
existing cache. Does NOT write, re-rank or alter official recommendations. It
publishes derived results only, safely re-calculating against the latest main.

CLI:
  python3 nba_shadow_verify_v10.py --dry-run
  python3 nba_shadow_verify_v10.py --publish      # GitHub Actions ONLY
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SEASON = 2027
FORWARD = Path('data/shadow/forward_shadow_2027.csv')
SCORES = Path('data/espn_day_cache.csv')
VERIFIED = Path('data/shadow/shadow_verified_2027.csv')
SUMMARY = Path('data/shadow/shadow_verification_summary_2027.json')
REQUIRED_FORWARD = {
    '影子建立時間台灣', '球員快照時間台灣', '正式預測建立時間台灣',
    '預測目標日期', 'game_id', '台灣開賽時間', '推薦等級', '推薦類型',
    '主隊縮寫', '客隊縮寫', '主隊', '客隊', '球季', '正式推薦狀態',
    '正式推薦內容', '影子候選方向', '主隊讓分盤', '大小分盤',
    '正式主隊預測分差', '影子主隊預測分差', '正式預測總分', '影子預測總分',
}
REQUIRED_SCORES = {
    'game_id', 'completed', 'status', 'home_score', 'away_score',
    '主隊縮寫', '客隊縮寫',
}
KEY = ('預測目標日期', 'game_id', '推薦等級', '推薦類型')
ALIASES = {'SA': 'SAS', 'NY': 'NYK', 'GS': 'GSW', 'NO': 'NOP',
           'UTAH': 'UTA', 'UT': 'UTA', 'WSH': 'WAS', 'PHO': 'PHX'}
FIELDS = [
    '預測目標日期', 'game_id', '台灣開賽時間', '客隊', '主隊',
    '推薦等級', '推薦類型', '正式推薦狀態', '正式推薦內容', '影子候選方向',
    '正式預測建立時間台灣', '影子建立時間台灣', '球員快照時間台灣',
    '實驗版本', '主隊讓分盤', '大小分盤', '比賽驗證狀態',
    '客隊得分', '主隊得分', '實際主隊分差', '實際總分',
    '正式原候選結果', '影子候選結果',
    '正式主隊分差絕對誤差', '影子主隊分差絕對誤差',
    '正式總分絕對誤差', '影子總分絕對誤差', '備註',
]

def canon(s: str) -> str:
    raw = str(s or '').strip().upper()
    return ALIASES.get(raw, raw)

def read_csv(path: Path, expected: set[str], optional: bool = False):
    if not path.exists():
        if optional:
            return [], None
        raise ValueError(f'找不到資料檔：{path}')
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        dr = csv.DictReader(f)
        names = dr.fieldnames or []
        miss = expected - set(names)
        if miss:
            raise ValueError(f'{path} 缺少必要欄位：{sorted(miss)}')
        rows = list(dr)
        if any(None in r for r in rows):
            raise ValueError(f'{path} 有錯位 CSV 欄位')
        return rows, names

def dt(raw):
    d = datetime.fromisoformat(str(raw).strip().replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('賽前時間沒有時區')
    return d.astimezone(timezone.utc)

def numeric(raw):
    try:
        x = float(raw)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError):
        return None

def score_int(raw):
    x = numeric(raw)
    if x is None or x != int(x) or not 0 <= x <= 250:
        return None
    return int(x)

def norm_num(x):
    if x is None:
        return ''
    return f'{x:.2f}'

def is_final(s):
    return str(s.get('completed','')).strip().lower() in ('true','1','yes') and 'final' in str(s.get('status','')).lower()

def build_score_index(rows):
    # Never accept two mutually inconsistent final results for the same game.
    out = {}
    for r in rows:
        if not is_final(r):
            continue
        game = str(r['game_id']).strip()
        home = score_int(r['home_score'])
        away = score_int(r['away_score'])
        if not game or home is None or away is None:
            continue
        obj = {'game_id': game, 'home_score': home, 'away_score': away,
               'home': canon(r['主隊縮寫']), 'away': canon(r['客隊縮寫'])}
        if game in out and out[game] != obj:
            raise ValueError(f'同一 game_id 有衝突的 Final 結果：{game}')
        out[game] = obj
    return out

def official_side(p):
    kind = p['推薦類型'].strip()
    text = str(p['正式推薦內容']).strip()
    if kind == '大小分':
        above, below = ('大分' in text), ('小分' in text)
        if above != below:
            return '大分' if above else '小分'
        return None
    if kind == '讓分':
        home, away = str(p['主隊']).strip(), str(p['客隊']).strip()
        h, a = bool(home and home in text), bool(away and away in text)
        if h != a:
            return '主隊' if h else '客隊'
    return None

def settle(kind, direction, margin, total, home_line, total_line):
    if kind == '讓分':
        if home_line is None or direction not in ('主隊', '客隊'):
            return '無法驗證'
        measure = margin + home_line
        if abs(measure) < 1e-9:
            return '走水'
        winner = '主隊' if measure > 0 else '客隊'
    elif kind == '大小分':
        if total_line is None or direction not in ('大分', '小分'):
            return '無法驗證'
        measure = total - total_line
        if abs(measure) < 1e-9:
            return '走水'
        winner = '大分' if measure > 0 else '小分'
    else:
        return '無法驗證'
    return '過' if direction == winner else '沒過'

def evaluate(forward, score_rows):
    score_index = build_score_index(score_rows)
    keys = set()
    results = []
    for p in forward:
        key = tuple(str(p.get(x,'')).strip() for x in KEY)
        if any(not x for x in key) or key in keys:
            raise ValueError(f'影子賽前紀錄缺少識別值或重複：{key}')
        keys.add(key)
        if str(p['球季']) != str(SEASON):
            raise ValueError(f'非 2027 賽季影子紀錄：{key}')
        try:
            made, snap, original, tip = (dt(p[field]) for field in (
                '影子建立時間台灣', '球員快照時間台灣',
                '正式預測建立時間台灣', '台灣開賽時間'))
        except (ValueError, TypeError) as exc:
            raise ValueError(f'影子賽前時間無法確認：{key}') from exc
        if not (snap < tip and original < tip and made < tip and original <= made):
            raise ValueError(f'拒絕非賽前紀錄：{key}')
        row = {k: str(p.get(k,'')) for k in FIELDS if k in p}
        row['實驗版本'] = str(p.get('實驗版本', ''))
        result = score_index.get(str(p['game_id']).strip())
        row.update({'比賽驗證狀態': '尚未取得最終比分', '備註': ''})
        if result is None:
            results.append(row)
            continue
        if result['home'] != canon(p['主隊縮寫']) or result['away'] != canon(p['客隊縮寫']):
            row['比賽驗證狀態'] = '比分隊伍不符'
            row['備註'] = '同一 game_id 隊伍不同，禁止計算'
            results.append(row)
            continue
        m = result['home_score']-result['away_score']
        t = result['home_score']+result['away_score']
        kind = str(p['推薦類型']).strip()
        original_side = official_side(p)
        shadow_side = str(p['影子候選方向']).strip()
        spread, total_line = numeric(p.get('主隊讓分盤')), numeric(p.get('大小分盤'))
        official_result = settle(kind,original_side,m,t,spread,total_line)
        shadow_result = settle(kind,shadow_side,m,t,spread,total_line)
        row.update({
            '比賽驗證狀態': '已完成', '客隊得分': str(result['away_score']),
            '主隊得分': str(result['home_score']), '實際主隊分差':str(m), '實際總分':str(t),
            '正式原候選結果': official_result, '影子候選結果':shadow_result,
        })
        for col, prop, actual in [
            ('正式主隊分差絕對誤差','正式主隊預測分差',m),
            ('影子主隊分差絕對誤差','影子主隊預測分差',m),
            ('正式總分絕對誤差','正式預測總分',t),
            ('影子總分絕對誤差','影子預測總分',t)]:
            v = numeric(p.get(prop))
            row[col] = norm_num(abs(v-actual)) if v is not None else ''
        if '無法驗證' in (official_result, shadow_result):
            row['備註'] = '方向或原賽前盤口不足，勝負不納入統計'
        results.append(row)
    return sorted(results, key=lambda r: tuple(str(r.get(x, '')) for x in KEY))

def wins(rows, col):
    valid=[r[col] for r in rows if r.get(col) in ('過','沒過')]
    w=valid.count('過')
    return {'命中':w, '失敗':len(valid)-w, '有效筆數':len(valid),
            '命中率':round(100*w/len(valid),1) if valid else None,
            '走水':sum(r.get(col)=='走水' for r in rows)}

def mae(rows, col):
    vals=[numeric(r.get(col)) for r in rows]
    vals=[v for v in vals if v is not None]
    return round(sum(vals)/len(vals),2) if vals else None

def make_summary(results):
    completed=[r for r in results if r['比賽驗證狀態']=='已完成']
    official=[r for r in completed if r['正式推薦狀態']=='推薦']
    rejected=[r for r in completed if r['正式推薦狀態']!='推薦']
    unique_games={}
    for r in completed:
        unique_games.setdefault(r['game_id'],r)
    games=list(unique_games.values())
    return {
        '球季':SEASON, '影子賽前紀錄總筆數':len(results),
        '已取得Final且隊伍相符':len(completed),
        '待驗證或比分資料不符':len(results)-len(completed),
        '正式推薦_Top3_原版':wins(official,'正式原候選結果'),
        '正式推薦_Top3_影子':wins(official,'影子候選結果'),
        '正式推薦_主推_原版':wins([r for r in official if r['推薦等級']=='主推'],'正式原候選結果'),
        '正式推薦_主推_影子':wins([r for r in official if r['推薦等級']=='主推'],'影子候選結果'),
        '不推薦候選_原版_另計':wins(rejected,'正式原候選結果'),
        '不推薦候選_影子_另計':wins(rejected,'影子候選結果'),
        '同樣本全部候選_原版':wins(completed,'正式原候選結果'),
        '同樣本全部候選_影子':wins(completed,'影子候選結果'),
        '同樣本不同方向筆數':sum(
            r['正式原候選結果'] in ('過','沒過') and
            r['影子候選結果'] in ('過','沒過') and
            r['正式原候選結果'] != r['影子候選結果'] for r in completed),
        '獨立賽事數':len(games),
        '原版_主隊分差MAE_每場一次':mae(games,'正式主隊分差絕對誤差'),
        '影子_主隊分差MAE_每場一次':mae(games,'影子主隊分差絕對誤差'),
        '原版_總分MAE_每場一次':mae(games,'正式總分絕對誤差'),
        '影子_總分MAE_每場一次':mae(games,'影子總分絕對誤差'),
        '統計限制':'僅比較實際賽前封存的同樣本候選；正式推薦與不推薦分開；走水不計入勝負；同場不同候選並非獨立樣本；影子係數尚未回測校準；比分取自既有 ESPN 完賽快取',
    }

def csv_bytes(rows):
    f=io.StringIO(newline='')
    w=csv.DictWriter(f,fieldnames=FIELDS,lineterminator='\n',extrasaction='ignore')
    w.writeheader()
    w.writerows(rows)
    return f.getvalue().encode('utf-8')

def output_bytes(results):
    summary=make_summary(results)
    versions=sorted({r.get('實驗版本','') for r in results})
    summary['依實驗版本分組']={
        version: make_summary([
            r for r in results
            if r.get('實驗版本','') == version
        ])
        for version in versions
    }
    summary['比較基準說明']=(
        '影子預測以當時正式預測為基準再疊加球員指標。'
        '舊實驗可能混合不同正式版本；'
        '整體統計不代表v11相對舊版的改善幅度。'
        '應優先查看各實驗版本分組。'
    )
    return csv_bytes(results),(json.dumps(summary,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode('utf-8'),summary

def git(*args, check=True):
    p=subprocess.run(['git',*args],text=True,capture_output=True)
    if p.stdout.strip(): print(p.stdout.strip(),flush=True)
    if p.stderr.strip():print(p.stderr.strip(),file=sys.stderr,flush=True)
    if check and p.returncode:
        raise RuntimeError(f'git {args[0]} failed: exit {p.returncode}')
    return p

def source_data():
    forward,_=read_csv(FORWARD,REQUIRED_FORWARD,optional=True)
    scores,_=read_csv(SCORES,REQUIRED_SCORES)
    return forward,scores

def print_summary(summary):
    print(f"VERIFY_STATUS：前瞻紀錄 {summary['影子賽前紀錄總筆數']} 筆 / 可驗證 {summary['已取得Final且隊伍相符']} 筆 / 待驗證 {summary['待驗證或比分資料不符']} 筆",flush=True)
    for k in ('正式推薦_Top3_原版','正式推薦_Top3_影子','不推薦候選_原版_另計','不推薦候選_影子_另計'):
        print(f'  {k}: {summary[k]}',flush=True)
    if summary['影子賽前紀錄總筆數']==0:
        print('NO_SHADOW_PREGAME_RECORDS：尚未出現合法賽前影子預測，不回填過去比賽',flush=True)

def publish():
    # Reset is exclusively allowed in a fresh, disposable GitHub Actions checkout.
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise RuntimeError('PUBLISH_SAFETY: GitHub Actions only')
    workspace=os.environ.get('GITHUB_WORKSPACE','')
    if not workspace or Path(workspace).resolve()!=Path.cwd().resolve():
        raise RuntimeError('PUBLISH_SAFETY: outside the checked-out workspace')
    if git('branch','--show-current').stdout.strip()!='main':
        raise RuntimeError('PUBLISH_SAFETY: not on main')
    git('config','user.name','github-actions[bot]')
    git('config','user.email','github-actions[bot]@users.noreply.github.com')
    for attempt in range(1,6):
        print(f'VERIFY_PUBLISH_ATTEMPT：{attempt}/5',flush=True)
        git('fetch','origin','main')
        git('reset','--hard','origin/main')
        forward,scores=source_data()
        results=evaluate(forward,scores)
        table,js,summary=output_bytes(results)
        print_summary(summary)
        for path,raw in ((VERIFIED,table),(SUMMARY,js)):
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(raw)
            git('add','-f','--',str(path))
        git('diff','--cached','--check')
        if git('diff','--cached','--quiet',check=False).returncode==0:
            print('SHADOW_VERIFIED_OK：結果已是最新，無需提交',flush=True)
            return
        git('commit','-m','Auto verify NBA forward shadow picks against final scores')
        p=git('push','origin','HEAD:main',check=False)
        if p.returncode==0:
            print('SHADOW_VERIFIED_OK：已安全發布賽後驗證結果',flush=True)
            return
        print('VERIFY_PUSH_RACE：遠端有新提交，重新同步再計算，不覆寫',flush=True)
        time.sleep(2)
    raise RuntimeError('無法在 5 次嘗試內安全提交；原始資料不受影響')

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--season',type=int,default=SEASON)
    group=ap.add_mutually_exclusive_group(required=True)
    group.add_argument('--dry-run',action='store_true')
    group.add_argument('--publish',action='store_true')
    args=ap.parse_args()
    if args.season!=SEASON:
        ap.error('僅支援 2027 賽季實驗')
    if args.dry_run:
        forward,scores=source_data()
        results=evaluate(forward,scores)
        print_summary(make_summary(results))
        print('READ_ONLY_OK：未寫入檔案、未修改正式預測或歷史紀錄')
    else:
        publish()

if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,RuntimeError) as e:
        print(f'SHADOW_VERIFY_ERROR：{e}',file=sys.stderr)
        sys.exit(1)
