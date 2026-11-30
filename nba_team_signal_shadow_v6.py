#!/usr/bin/env python3
"""NBA 2026-27 team rotation/production signal -- descriptive shadow audit only.

Inputs: v4 player_stats_2027.csv + v5 team_rotation_review_2027.csv,
        roster_current.csv and official Python model source (AST-read only).
Outputs: local output/player_stats_shadow/team_signals_2027.csv.

NO predictive odds, historic backfills, modifications to live recommendations,
GitHub workflow edits, or network requests.
"""
from __future__ import annotations
import argparse
import ast
import csv
import math
import os
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

COLS = [
    "snapshot_tw", "season", "team", "roster_count", "ok_players",
    "rotation_players", "no_season_data", "unresolved_404", "quality",
    "team_games_proxy", "minutes_covered_proxy", "points_covered_proxy",
    "assists_covered_proxy", "rebounds_covered_proxy", "top8_minutes_share",
    "under8_games_rotation", "old_fixed_power", "old_fixed_rank",
    "covered_points_rank", "rank_difference", "interpretation_warning",
]


def read_rows(path: Path):
    if not path.is_file():
        raise SystemExit(f"ERROR：缺少 {path}；先完成第四／第五階段")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise SystemExit(f"ERROR：檔案沒有欄位：{path}")
        rows = list(reader)
    if not rows:
        raise SystemExit(f"ERROR：檔案沒有內容：{path}")
    return rows


def number(v, lo=0.0, hi=1e6):
    try:
        f = float(v)
        if not math.isfinite(f) or not lo <= f <= hi:
            return None
        return f
    except (ValueError, TypeError):
        return None


def base_strengths(path: Path):
    if not path.is_file():
        raise SystemExit(f"ERROR：找不到正式程式：{path}")
    root = ast.parse(path.read_text(encoding="utf-8-sig"))
    funcs = [n for n in root.body if isinstance(n, ast.FunctionDef)
             and n.name == "get_team_power_v3_base"]
    if len(funcs) != 1:
        raise SystemExit("ERROR：找不到唯一的 get_team_power_v3_base，停止比較舊固定強度")
    for node in funcs[0].body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "power_map" for t in node.targets):
            try:
                mapping = ast.literal_eval(node.value)
            except (TypeError, ValueError) as exc:
                raise SystemExit(f"ERROR：無法安全讀取 power_map：{exc}")
            if not isinstance(mapping, dict) or len(mapping) != 30:
                raise SystemExit("ERROR：固定基準不是 30 隊，停止比較")
            if any(not isinstance(k, str) or number(v, -100, 100) is None for k,v in mapping.items()):
                raise SystemExit("ERROR：固定基準格式異常")
            return mapping
    raise SystemExit("ERROR：找不到舊版 power_map")


def ranking(rows, key, reverse=True):
    arr = sorted(rows, key=lambda r: ((-r[key]) if reverse else r[key], r["team"]))
    return {row["team"]: rank for rank, row in enumerate(arr, 1)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--season", type=int, default=2027)
    p.add_argument("--folder", type=Path, default=Path("output/player_stats_shadow"))
    p.add_argument("--roster", type=Path, default=Path("data/roster_current.csv"))
    p.add_argument("--model", type=Path, default=Path("daily_report_v3.py"))
    args = p.parse_args()
    if args.season != 2027:
        p.error("目前只針對已驗證的 2027 球季，不能默認其他年份")

    players = read_rows(args.folder / f"player_stats_{args.season}.csv")
    review = read_rows(args.folder / f"team_rotation_review_{args.season}.csv")
    roster = read_rows(args.roster)
    power = base_strengths(args.model)
    expected = set(power)

    if len(roster) < 350 or len({r.get("team_abbr") for r in roster}) != 30:
        raise SystemExit("ERROR：最新陣容不足 30 隊，停止")
    if len({r.get("athlete_id") for r in roster}) != len(roster):
        raise SystemExit("ERROR：最新陣容有重複球員 ID，停止")
    roster_key = {str(r["athlete_id"]):r["team_abbr"] for r in roster}
    if set(r.get("team_abbr") for r in roster) != expected:
        raise SystemExit("ERROR：最新陣容球隊集合與 30 隊基準不一致")

    quality = {}
    for r in review:
        t = r.get("team", "").strip()
        if t in quality:
            raise SystemExit(f"ERROR：審核資料重複球隊 {t}")
        quality[t] = r
    if set(quality) != expected:
        raise SystemExit("ERROR：審核檔缺少球隊或有其他隊伍")
    if not all(str(r.get("quality", "")).startswith("reviewable") for r in review):
        raise SystemExit("ERROR：有隊伍未達可審核條件，停止")

    seen=set()
    groups=defaultdict(list)
    stamps=[]
    for r in players:
        athlete = str(r.get("athlete_id", ""))
        team = r.get("team", "").strip()
        if athlete in seen or not athlete or roster_key.get(athlete) != team:
            raise SystemExit(f"ERROR：球員重複或與最新陣容不一致：{team}/{athlete}")
        seen.add(athlete)
        if str(r.get("season")) != str(args.season) or team not in expected:
            raise SystemExit(f"ERROR：球季或隊伍錯誤：{team}/{athlete}")
        rawstamp=(r.get("checked_at_tw") or "").strip()
        if rawstamp:
            try:
                stamps.append(datetime.fromisoformat(rawstamp))
            except ValueError:
                raise SystemExit(f"ERROR：球員快照時間格式錯誤：{rawstamp}")
        groups[team].append(r)
    if set(roster_key) != seen or len(groups) != 30:
        raise SystemExit("ERROR：v4 球員紀錄與最新名單未完全一致；請先重新盤點再進行本次分析")

    snap = max(stamps).isoformat(timespec="seconds") if stamps else "unknown"
    if stamps and any(v.tzinfo is None for v in stamps):
        raise SystemExit("ERROR：球員快照必須有時區")
    if stamps and (max(stamps)-min(stamps)).total_seconds()>72*3600:
        raise SystemExit("ERROR：球員資料混合超過 72 小時的快照，停止")
    warnings=[]
    if stamps and (datetime.now(timezone.utc)-max(stamps).astimezone(timezone.utc)).total_seconds()>48*3600:
        warnings.append("球員數據快照已超過 48 小時，僅供離線示範")

    out=[]
    for team in sorted(expected):
        rows=groups[team]
        good=[r for r in rows if r.get("status")=="OK"]
        if len(good) < 10:
            raise SystemExit(f"ERROR：{team} 當季有效統計不足 10 人")
        games=[number(r.get("games"), 1, 110) for r in good]
        if any(g is None for g in games):
            raise SystemExit(f"ERROR：{team} 出賽場數無效")
        team_games=max(games)
        valid=[]
        for r, gp in zip(good, games):
            mins=number(r.get("avg_minutes"),0,60)
            pts=number(r.get("avg_points"),0,100)
            if mins is None or pts is None:
                raise SystemExit(f"ERROR：{team}/{r.get('player_name')} 分鐘/得分數值錯誤")
            valid.append((r,gp,mins,pts,number(r.get("avg_assists"),0,30),number(r.get("avg_rebounds"),0,40)))
        elig=[x for x in valid if x[1]>=3 and x[2]>=8]
        if len(elig)<8:
            raise SystemExit(f"ERROR：{team} 可分析輪替不足 8 人")
        # Weighted by estimated player participation in team games; descriptive only.
        def covered(x, i):
            value=x[i]
            return 0.0 if value is None else value*min(1.0, x[1]/team_games)
        minutes=sum(covered(x,2) for x in valid)
        points=sum(covered(x,3) for x in valid)
        assists=sum(covered(x,4) for x in valid)
        rebounds=sum(covered(x,5) for x in valid)
        rot_by_minutes=sorted(elig,key=lambda x: covered(x,2),reverse=True)
        top8_share=sum(covered(x,2) for x in rot_by_minutes[:8])/minutes if minutes>0 else 0.0
        issues=Counter(r.get("status") for r in rows)
        # Missing data is explicitly unknown, NEVER converted to an assumed zero player value.
        status=quality[team].get("quality", "")
        out.append({
            "snapshot_tw":snap,"season":args.season,"team":team,
            "roster_count":len(rows), "ok_players":len(good),
            "rotation_players":len(elig), "no_season_data":issues["no_2027_stats"]+issues["current_team_not_in_stats"],
            "unresolved_404":int(quality[team].get("unresolved_404") or 0),"quality":status,
            "team_games_proxy":int(team_games),
            "minutes_covered_proxy":round(minutes,1),"points_covered_proxy":round(points,1),
            "assists_covered_proxy":round(assists,1),"rebounds_covered_proxy":round(rebounds,1),
            "top8_minutes_share":round(top8_share*100,1),
            "under8_games_rotation":sum(1 for x in elig if x[1]<8),
            "old_fixed_power":power[team],
            "interpretation_warning":"覆蓋率/進攻產出描述指標；未校正對手/防守/傷病，禁止直接當點差或命中率",
        })
    old_rank=ranking(out,"old_fixed_power")
    prod_rank=ranking(out,"points_covered_proxy")
    for r in out:
        r["old_fixed_rank"] = old_rank[r["team"]]
        r["covered_points_rank"] = prod_rank[r["team"]]
        r["rank_difference"] = r["old_fixed_rank"]-r["covered_points_rank"]
    path=args.folder/f"team_signals_{args.season}.csv"
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+".tmp")
    with tmp.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=COLS,extrasaction="ignore",lineterminator="\n")
        writer.writeheader()
        writer.writerows(out)
    os.replace(tmp,path)
    print(f"SHADOW_SIGNALS_OK：{len(out)}/30 隊；快照 {snap}")
    print(f"DATA_GAPS：404={sum(r['unresolved_404'] for r in out)} / 無當季統計={sum(r['no_season_data'] for r in out)}（保留未知，不當作零）")
    if warnings:
        print("WARNING："+"；".join(warnings))
    print("=== 舊固定基準排名 vs 已取得球員得分覆蓋指標排名：差異最大五隊（僅供研究） ===")
    for r in sorted(out,key=lambda r:(-abs(r["rank_difference"]),r["team"]))[:5]:
        print(f"{r['team']}：舊固定第 {r['old_fixed_rank']} / 球員得分覆蓋第 {r['covered_points_rank']} / 差 {r['rank_difference']:+d}，已涵蓋 {r['points_covered_proxy']:.1f} 分")
    print(f"OUTPUT_CSV：{path}")
    print("IMPORTANT：兩種排名量測的不是同一件事；不能從排名差判定新方法更準")
    print("NO_PREDICTION_CHANGE：不修改正式預測、信心分數、歷史紀錄、GitHub Actions；沒有回測歷史賽事")
    print("NEXT：建立帶賽前時間戳的每日影子預測，再對照未來實際結果；不得用今日球員資料回填過去比賽")

if __name__=="__main__":
    main()
