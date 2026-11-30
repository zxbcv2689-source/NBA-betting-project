#!/usr/bin/env python3
"""NBA 當季球員統計盤點（影子模式）。

Consumes data/roster_current.csv and ESPN athletes/{id}/stats.
Only matches the specified NBA regular season year *and* current team ESPN ID.
Saves an auditable player snapshot + rotation-coverage report in output/.
No prediction, confidence, website, history CSV or GitHub Actions writes.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from nba_roster_audit import TEAM_IDS
except ImportError:
    # Fail instead of silently guessing ESPN team IDs.
    raise SystemExit("ERROR：找不到 nba_roster_audit.py；請在 NBA 專案根目錄執行")

ESPN_URL = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{aid}/stats"
TZ_TW = timezone(timedelta(hours=8))
PLAYER_COLUMNS = [
    "checked_at_tw", "season", "team", "athlete_id", "player_name", "position",
    "status", "games", "avg_minutes", "avg_points", "avg_rebounds", "avg_assists",
    "rotation_score", "reliability", "source", "error",
]
TEAM_COLUMNS = [
    "season", "team", "roster_players", "current_team_stats_players", "no_current_season_stats",
    "fetch_errors", "rotation_qualifying_players", "team_games_proxy",
    "top_rotation_players", "quality", "note",
]


def now_tw():
    return datetime.now(TZ_TW).isoformat(timespec="seconds")


def parse_number(value):
    if isinstance(value, dict):
        value = value.get("value", value.get("displayValue"))
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip().replace(",", "")
    if not s or s in {"--", "-", "N/A", "DNP"}:
        return None
    if ":" in s:
        try:
            mins, secs = s.split(":", 1)
            result = float(mins) + float(secs) / 60
            return result if math.isfinite(result) else None
        except (ValueError, TypeError):
            return None
    try:
        result = float(s)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def get_metric(mapping, *names):
    flattened = {re.sub(r"[^a-z0-9]", "", str(k).lower()): v for k,v in mapping.items()}
    for name in names:
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if key in flattened:
            n = parse_number(flattened[key])
            if n is not None:
                return n
    return None


def parse_season(value):
    if isinstance(value, dict):
        return parse_season(value.get("year") or value.get("displayName"))
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    if re.fullmatch(r"20\d{2}", s):
        return int(s)
    m = re.fullmatch(r"(20\d{2})[-–](\d{2})", s)
    if m:
        start, end = int(m.group(1)), int(m.group(2))
        yr = (start//100)*100 + end
        if yr <= start:
            yr += 100
        return yr
    return None


def parse_player_stats(payload, season, team_id):
    if not isinstance(payload, dict):
        raise ValueError("ESPN 回傳不是 JSON object")
    # ESPN: categories[n].statistics = season records. Each record.stats = numerical array.
    any_season = False
    matched = []
    for cat in payload.get("categories", []):
        if not isinstance(cat, dict):
            continue
        name = str(cat.get("displayName") or cat.get("name") or "").lower()
        if "regular" not in name or "averag" not in name:
            continue
        names = cat.get("names") or []
        rows = cat.get("statistics") or []
        if not isinstance(rows, list) or not isinstance(names, list):
            raise ValueError("ESPN 類別欄位格式改變")
        for row in rows:
            if not isinstance(row, dict) or parse_season(row.get("season")) != season:
                continue
            any_season = True
            if str(row.get("teamId")) != str(team_id):
                continue
            values = row.get("stats") or []
            if not isinstance(values, list) or len(values) != len(names):
                raise ValueError("當季平均 stats / names 欄位數不相同")
            stats = dict(zip(names, values))
            gp = get_metric(stats,"gamesPlayed", "GP")
            avg_min = get_metric(stats,"avgMinutes", "minutes", "minutesPerGame")
            avg_pts = get_metric(stats,"avgPoints", "pointsPerGame")
            avg_reb = get_metric(stats,"avgRebounds", "reboundsPerGame")
            avg_ast = get_metric(stats,"avgAssists", "assistsPerGame")
            if any(v is None for v in (gp,avg_min,avg_pts)):
                raise ValueError("當季現隊 GP/MIN/PTS 其中一項缺失")
            if not (0 <= gp <= 110 and 0 <= avg_min <= 60 and 0 <= avg_pts <= 100):
                raise ValueError("當季 GP/MIN/PTS 超出安全範圍")
            matched.append({"games": int(gp),"avg_minutes": round(avg_min,2),
                            "avg_points":round(avg_pts,2),
                            "avg_rebounds":round(avg_reb,2) if avg_reb is not None else None,
                            "avg_assists":round(avg_ast,2) if avg_ast is not None else None})
    if len(matched) == 1:
        return "OK", matched[0]
    if len(matched) > 1:
        # Avoid ambiguous per-team season rows including overall totals on trades.
        return "ambiguous_current_team_rows", {}
    if any_season:
        return "current_team_not_in_stats", {}
    return "no_2027_stats" if season == 2027 else "no_current_season_stats", {}


def load_roster(path):
    if not path.is_file():
        raise SystemExit(f"ERROR：缺少 {path}")
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows=list(csv.DictReader(f))
    if len({r.get("team_abbr") for r in rows}) != 30 or len(rows) < 350:
        raise SystemExit("ERROR：球員名單不足 30 隊或少於 350 人；禁止產生完整盤點")
    ids=[r.get("athlete_id", "") for r in rows]
    if not all(i.isdigit() for i in ids) or len(ids) != len(set(ids)):
        raise SystemExit("ERROR：球員 ESPN ID 缺漏或重複")
    if any(r.get("team_abbr") not in TEAM_IDS for r in rows):
        raise SystemExit("ERROR：球隊代號不在 ESPN ID 對應表")
    return rows


def fetch(session, athlete_id, season, cache_dir, ttl_hours, offline):
    cache_path=cache_dir/f"{season}_{athlete_id}_stats.json"
    if cache_path.is_file():
        hours=(time.time()-cache_path.stat().st_mtime)/3600
        if offline or 0 <= hours <= ttl_hours:
            return json.loads(cache_path.read_text(encoding="utf-8")), "cache"
    if offline:
        raise FileNotFoundError(f"缺快取：{cache_path.name}")
    import requests
    url=ESPN_URL.format(aid=athlete_id)
    last_error=None
    for attempt in range(3):
        try:
            response=session.get(url,params={"season":season,"seasontype":2},timeout=(7,18))
            if response.status_code in {429,500,502,503,504}:
                retry_after=response.headers.get("Retry-After", "")
                wait=(min(float(retry_after),10) if retry_after.replace(".","",1).isdigit() else 1.5*(attempt+1))
                time.sleep(wait)
                last_error=RuntimeError(f"HTTP {response.status_code}")
                continue
            response.raise_for_status()
            obj=response.json()
            if not isinstance(obj,dict):
                raise ValueError("ESPN JSON 格式異常")
            cache_dir.mkdir(parents=True,exist_ok=True)
            tmp=cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(obj,ensure_ascii=False),encoding="utf-8")
            os.replace(tmp,cache_path)
            return obj, "ESPN"
        except (requests.RequestException, ValueError) as exc:
            last_error=exc
            if attempt<2:
                time.sleep(0.8*(attempt+1))
    raise RuntimeError(str(last_error)[:140])


def safe_atomic_csv(path, fields, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp_path=path.with_name(path.name+".tmp")
    with temp_path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore",lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temp_path,path)


def assess_team(players, season, team):
    ok=[p for p in players if p["status"]=="OK"]
    max_games=max((p["games"] for p in ok),default=0)
    # Rotation ranking is descriptive only, not a predicted player rating or injury forecast.
    qualified=[]
    for p in ok:
        # 4 games with 34 minutes is not comparable to 20 games with 34 minutes.
        reliability=(p["games"]/(p["games"]+8)) if p["games"] else 0.0
        # Mark low GP and team games-relative involvement separately from actual NBA availability.
        score=p["avg_minutes"]*reliability
        p["rotation_score"]=round(score,2)
        p["reliability"]="low_sample" if p["games"]<8 else "provisional"
        if p["avg_minutes"]>=8 and p["games"]>=3:
            qualified.append(p)
    qualified.sort(key=lambda r: r["rotation_score"],reverse=True)
    errors=sum(p["status"]=="fetch_error" for p in players)
    match=len(ok)
    quality="ready_for_review" if len(qualified)>=8 and match>=10 and errors==0 else "incomplete"
    return {
      "season":season,"team":team,"roster_players":len(players),
      "current_team_stats_players":match,"no_current_season_stats":sum(p["status"] in {"no_current_season_stats","no_2027_stats","current_team_not_in_stats"} for p in players),
      "fetch_errors":errors,"rotation_qualifying_players":len(qualified),
      "team_games_proxy":max_games,
      "top_rotation_players":" / ".join(f'{p["player_name"]}({p["games"]}G,{p["avg_minutes"]:.1f}M)' for p in qualified[:8]),
      "quality":quality,
      "note":"候選輪替不等於確認可出賽；需另接傷兵與賽前名單；不得直接當勝率模型",
    }


def main(argv=None):
    ap=argparse.ArgumentParser(description="NBA 全聯盟球員統計影子盤點；不改正式預測")
    ap.add_argument("--season",type=int,default=2027)
    ap.add_argument("--roster",type=Path,default=Path("data/roster_current.csv"))
    ap.add_argument("--out",type=Path,default=Path("output/player_stats_shadow"))
    ap.add_argument("--workers",type=int,default=4)
    ap.add_argument("--cache-hours",type=float,default=12)
    ap.add_argument("--offline",action="store_true",help="只從上次儲存的 API JSON 讀取，不連線")
    args=ap.parse_args(argv)
    if not 2026<=args.season<=2040 or not 1<=args.workers<=8:
        ap.error("季別僅 2026～2040；工作執行緒僅 1～8")
    roster=load_roster(args.roster)
    by_team=defaultdict(list)
    stamp=now_tw()
    cache_dir=args.out/"cache"

    def one(row):
        import requests
        team=row["team_abbr"]
        base={"checked_at_tw":stamp,"season":args.season,"team":team,
              "athlete_id":row["athlete_id"],"player_name":row["player_name"],
              "position":row.get("position", ""), "status":"", "games":None,"avg_minutes":None,
              "avg_points":None,"avg_rebounds":None,"avg_assists":None,"rotation_score":None,
              "reliability":"", "source":"", "error":""}
        try:
            with requests.Session() as session:
                session.headers.update({"User-Agent":"Mozilla/5.0 (NBA roster shadow analysis)","Accept":"application/json"})
                payload,source=fetch(session,row["athlete_id"],args.season,cache_dir,args.cache_hours,args.offline)
            status, data=parse_player_stats(payload,args.season,TEAM_IDS[team])
            base.update(data)
            base.update({"status":status,"source":source})
        except Exception as exc:
            base["status"]="fetch_error"
            base["error"]=f"{type(exc).__name__}: {str(exc)[:140]}"
        return base

    print(f"START：{args.season} NBA 30 隊 / {len(roster)} 人（影子模式）",flush=True)
    print("不修改 daily_report_v3.py、正式預測、歷史 CSV、勝率與 GitHub Actions。",flush=True)
    results=[]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(one,row):row for row in roster}
        for fut in as_completed(futures):
            results.append(fut.result())
            if len(results)%50==0 or len(results)==len(roster):
                n_ok=sum(p["status"]=="OK" for p in results)
                n_err=sum(p["status"]=="fetch_error" for p in results)
                print(f"PROGRESS：{len(results)}/{len(roster)}，當季現隊資料 {n_ok}，API/快取失敗 {n_err}",flush=True)
    results.sort(key=lambda r:(r["team"],-float(r.get("avg_minutes") or 0),r["player_name"]))
    for p in results:by_team[p["team"]].append(p)
    summaries=[assess_team(by_team[t],args.season,t) for t in sorted(TEAM_IDS)]
    player_path=args.out/f"player_stats_{args.season}.csv"
    team_path=args.out/f"team_rotation_coverage_{args.season}.csv"
    safe_atomic_csv(player_path,PLAYER_COLUMNS,results)
    safe_atomic_csv(team_path,TEAM_COLUMNS,summaries)
    count=Counter(p["status"] for p in results)
    passed=sum(t["quality"]=="ready_for_review" for t in summaries)
    print("\nSTATS_STATUS："+" / ".join(f"{key}={value}" for key,value in sorted(count.items())))
    print(f"TEAM_COVERAGE：{passed}/30 隊達到基本輪替資料完整度")
    print("PLAYERS_CSV："+str(player_path))
    print("TEAMS_CSV："+str(team_path))
    print("NO_PREDICTION_CHANGE：影子盤點，不推送 GitHub，不改正式預測或任何勝率")
    print("NOTE：即使 30/30，也尚未驗證傷兵、可出賽狀態與歷史回測，不可直接作正式預測輸入。")
    if count["fetch_error"]>0:
        print("NOTICE：有部分 API/快取失敗，可重跑（成功的快取不需重新下載）。")

if __name__=="__main__":
    main()
