#!/usr/bin/env python3
"""Review season roster coverage. Read-only with respect to model/history/repo.

HTTP 404 is an unresolved athlete statistics endpoint. It does NOT prove DNP,
non-membership, or zero ability. It is retained as a data gap, but by itself
is not a showstopper for *exploratory* team rotation summaries if sufficient
other player evidence is present. Never use the CSV as a pregame rating.
"""
import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

TEAM_COLUMNS = [
    'season','team','roster_players','current_team_stats_players',
    'rotation_qualifying_players','missing_current_team_stats',
    'unresolved_404','other_fetch_errors','quality','top8_rotation',
    'warning',
]
ISSUE_COLUMNS = ['season','team','player_name','athlete_id','status','error']


def read_csv(path):
    if not path.is_file():
        raise SystemExit(f'ERROR：缺少 {path}；請先完成第四階段')
    with path.open(encoding='utf-8-sig',newline='') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise SystemExit(f'ERROR：{path} 是空檔案')
    return rows


def number(value):
    try:
        x = float(value)
        if not 0 <= x <= 1000:
            raise ValueError()
        return x
    except (TypeError, ValueError):
        return None


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore',lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def classify(row):
    if row['status'] != 'fetch_error':
        return row['status']
    error=(row.get('error') or '').lower()
    # This category includes an ESPN 404: it is *unknown*, never a confirmed DNP.
    if '404' in error and ('http' in error or 'not found' in error):
        return 'unresolved_404'
    return 'other_fetch_error'


def audit(players, season):
    teams=defaultdict(list)
    ids=set()
    for p in players:
        for key in ('team','player_name','athlete_id','status','games','avg_minutes'):
            if key not in p:
                raise SystemExit(f'ERROR：球員 CSV 缺少欄位 {key}')
        if str(p.get('season','')).strip() != str(season):
            raise SystemExit(f"ERROR：混入不同賽季資料 {p.get('season')}")
        uid=str(p.get('athlete_id','')).strip()
        if not uid or uid in ids:
            raise SystemExit('ERROR：球員 ID 缺漏或重複')
        ids.add(uid)
        team=p['team'].strip()
        if not team:
            raise SystemExit('ERROR：球隊代號缺漏')
        teams[team].append(p)
    if len(teams) != 30:
        raise SystemExit(f'ERROR：盤點缺少球隊，目前只有 {len(teams)} 隊')

    summary=[]
    issues=[]
    total=Counter()
    for team, rows in sorted(teams.items()):
        ok=[p for p in rows if p['status']=='OK']
        eligible=[]
        for p in ok:
            gp=number(p.get('games'))
            minutes=number(p.get('avg_minutes'))
            if gp is None or minutes is None or gp>110 or minutes>60:
                raise SystemExit(f"ERROR：{team} / {p.get('player_name')} GP/MIN 資料無效")
            if gp>=3 and minutes>=8:
                eligible.append((minutes * gp/(gp+8),p))
        eligible.sort(key=lambda pair:pair[0],reverse=True)
        counts=Counter(classify(p) for p in rows)
        for p in rows:
            if p['status']!='OK':
                issues.append({'season':season,'team':team,'player_name':p['player_name'],
                               'athlete_id':p['athlete_id'],'status':classify(p),
                               'error':p.get('error','')})
        total.update(counts)
        # Only an *exploratory* rotation analysis gate. NOT pregame model-ready.
        exploratory = len(ok)>=10 and len(eligible)>=8 and counts['other_fetch_error']==0
        state='reviewable_with_gaps' if exploratory and counts['unresolved_404'] else (
              'reviewable' if exploratory else 'insufficient_or_unresolved')
        summary.append({'season':season,'team':team,'roster_players':len(rows),
            'current_team_stats_players':len(ok),'rotation_qualifying_players':len(eligible),
            'missing_current_team_stats':sum(1 for p in rows if p['status']!='OK'),
            'unresolved_404':counts['unresolved_404'],
            'other_fetch_errors':counts['other_fetch_error'],
            'quality':state,
            'top8_rotation':' / '.join(f"{p['player_name']} {p['avg_minutes']}m ({p['games']}g)" for _,p in eligible[:8]),
            'warning':'僅可做描述性輪替分析；未驗證傷兵、賽前名單或預測增益，禁止直接作正式預測輸入'})
    return summary,issues,total


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--season',type=int,default=2027)
    ap.add_argument('--folder',type=Path,default=Path('output/player_stats_shadow'))
    args=ap.parse_args()
    if not 2026<=args.season<=2040:
        ap.error('season 僅限 2026～2040')
    src=args.folder/f'player_stats_{args.season}.csv'
    players=read_csv(src)
    summary,issues,total=audit(players,args.season)
    out1=args.folder/f'team_rotation_review_{args.season}.csv'
    out2=args.folder/f'player_data_gaps_{args.season}.csv'
    write_csv(out1,TEAM_COLUMNS,summary)
    write_csv(out2,ISSUE_COLUMNS,issues)
    ready=sum(t['quality'].startswith('reviewable') for t in summary)
    print(f'REVIEWABLE：{ready}/30 隊可做初步輪替分析；這不是正式預測可用率')
    print('STATUSES：'+' / '.join(f'{k}={v}' for k,v in sorted(total.items())))
    for t in summary:
        if t['quality']!='reviewable':
            print(f"{t['team']}：{t['quality']} | 有數據={t['current_team_stats_players']} 輪替={t['rotation_qualifying_players']} 404={t['unresolved_404']} 其他錯誤={t['other_fetch_errors']}")
    print('REVIEW_CSV：'+str(out1))
    print('GAPS_CSV：'+str(out2))
    print('NO_PREDICTION_CHANGE：未改預測程式、推薦分數、歷史資料或 GitHub 工作流程')
    print('WARNING：404 仍是未解決資料缺口；不得把 404 當作無上場或零貢獻。')

if __name__=='__main__':
    main()
