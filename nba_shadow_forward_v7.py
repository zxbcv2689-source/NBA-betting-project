#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Forward-only NBA experimental shadow prediction log (2027).

Reads original pre-game Top3 and descriptive current-team player PPG coverage data.
Builds a *deliberately weak*, unvalidated offensive adjustment hypothesis; it is
NOT an official pick or a validated betting model. Does not touch official files.
This code refuses retrospective shadow predictions and protects existing snapshots.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import math
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

TW = timezone(timedelta(hours=8))
SEASON = 2027
CANON_ABBR = {"SA": "SAS", "NY": "NYK", "GS": "GSW", "NO": "NOP", "UTAH": "UTA", "UT": "UTA", "WSH": "WAS", "PHO": "PHX"}
# Hypothesis coefficients, NOT estimated from data and NOT probability/confidence.
SPREAD_POINTS_PER_Z = 0.75
TOTAL_POINTS_PER_Z = 0.50
MAX_ABS_Z = 2.0
MAX_FEATURE_AGE_HOURS = 72
FIELDS = [
    "影子建立時間台灣", "球員快照時間台灣", "來源檔SHA256", "實驗版本", "球季", "預測目標日期", "game_id",
    "台灣開賽時間", "推薦等級", "推薦類型", "客隊", "主隊", "客隊縮寫", "主隊縮寫",
    "正式預測建立時間台灣", "正式推薦狀態", "正式信心分數", "正式推薦內容",
    "正式主隊預測分差", "影子主隊預測分差", "主隊讓分盤", "客隊讓分盤",
    "正式預測總分", "影子預測總分", "大小分盤", "影子候選方向", "與正式方向相同",
    "主隊球員得分覆蓋", "客隊球員得分覆蓋", "主隊得分覆蓋z", "客隊得分覆蓋z",
    "主隊資料品質", "客隊資料品質", "研究備註"
]

def read_csv(path: Path):
    if not path.is_file():
        raise SystemExit(f"ERROR：找不到 {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise SystemExit(f"ERROR：沒有欄位：{path}")
        return list(reader), set(reader.fieldnames)

def twdate(raw):
    val = str(raw or "").strip()
    if not val:
        raise ValueError("缺少時間")
    dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    return dt.replace(tzinfo=TW) if dt.tzinfo is None else dt.astimezone(TW)

def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError):
        return None

def fmt(v, digits=2):
    return "" if v is None else f"{v:.{digits}f}"

def abbrev(raw):
    text = str(raw or "").strip().upper()
    return CANON_ABBR.get(text, text)

def key(r):
    return (r.get("預測目標日期", ""), str(r.get("game_id", "")), r.get("推薦等級", ""), r.get("推薦類型", ""))

def safe_team_signal(row):
    point = num(row.get("points_covered_proxy"))
    if point is None or not 40 <= point <= 160:
        raise SystemExit(f"ERROR：{row.get('team')} 球員得分覆蓋值異常")
    if not str(row.get("quality", "")).startswith("reviewable"):
        raise SystemExit(f"ERROR：{row.get('team')} 未通過輪替資料審核")
    return point

def candidate_from_shadow(r, margin, total):
    kind = str(r.get("推薦類型", "")).strip()
    if kind == "大小分":
        line = num(r.get("total"))
        if line is None:
            return None, None
        return ("大分" if total > line else "小分" if total < line else "走水"), line
    if kind == "讓分":
        home = num(r.get("home_spread"))
        if home is None:
            return None, None
        cover_margin = margin + home
        return ("主隊" if cover_margin > 0 else "客隊" if cover_margin < 0 else "走水"), home
    return None, None

def official_direction(r):
    kind = str(r.get("推薦類型", "")).strip()
    pick = str(r.get("推薦內容", "")).strip()
    if kind == "大小分":
        return "大分" if "大分" in pick else "小分" if "小分" in pick else ""
    if kind == "讓分":
        home = str(r.get("主隊", "")).strip()
        away = str(r.get("客隊", "")).strip()
        if home and home in pick and away not in pick:
            return "主隊"
        if away and away in pick and home not in pick:
            return "客隊"
        return ""
    return ""

def save_atomic(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
        wr.writeheader()
        wr.writerows(rows)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)

def main():
    parser = argparse.ArgumentParser(description="2027 前瞻影子預測 (非正式、不回填)")
    parser.add_argument("--season", type=int, default=SEASON)
    parser.add_argument("--signal", type=Path, default=Path("output/player_stats_shadow/team_signals_2027.csv"))
    parser.add_argument("--log", type=Path, default=Path("data/prediction_log_v3.csv"))
    parser.add_argument("--out", type=Path, default=Path("output/player_stats_shadow/forward_shadow_2027.csv"))
    args = parser.parse_args()
    if args.season != SEASON:
        parser.error("目前僅接受已建立資料的 2027 球季")
    if args.out.resolve() == args.log.resolve() or args.out.resolve() == args.signal.resolve():
        raise SystemExit("ERROR：禁止覆寫正式預測或球員資料")
    signals, cols = read_csv(args.signal)
    required_s = {"snapshot_tw", "team", "points_covered_proxy", "quality", "season"}
    if not required_s.issubset(cols) or len(signals) != 30:
        raise SystemExit("ERROR：球隊訊號檔應有完整 30 隊與必要欄位")
    if any(str(r["season"]) != "2027" for r in signals):
        raise SystemExit("ERROR：球員訊號不是 2027 球季")
    teams = {str(r["team"]).strip(): r for r in signals}
    if len(teams) != 30:
        raise SystemExit("ERROR：球隊訊號有重複代號")
    for team, s in teams.items():
        safe_team_signal(s)
    stamps = {twdate(s["snapshot_tw"]) for s in signals}
    if len(stamps) != 1:
        raise SystemExit("ERROR：30 隊球員訊號時間不一致，禁止混用")
    snap = next(iter(stamps))
    now = datetime.now(TW)
    if snap > now + timedelta(minutes=5):
        raise SystemExit("ERROR：球員快照時間晚於現在")
    age = (now - snap).total_seconds()/3600
    if age > MAX_FEATURE_AGE_HOURS:
        raise SystemExit(f"ERROR：球員快照已過期 {age:.1f} 小時；須先更新 v4-v6，禁止拿舊名單作賽前分析")
    vals = [safe_team_signal(s) for s in signals]
    mean = statistics.mean(vals)
    std = statistics.pstdev(vals)
    if std < 0.01:
        raise SystemExit("ERROR：球隊得分覆蓋值缺少可用差異")
    zscores = {t: max(-MAX_ABS_Z, min(MAX_ABS_Z, (safe_team_signal(s)-mean)/std)) for t,s in teams.items()}
    predictions, pc = read_csv(args.log)
    required_p = {"game_id", "預測目標日期", "台灣開賽時間", "推薦等級", "推薦類型", "客隊", "主隊", "客隊縮寫", "主隊縮寫", "created_at", "推薦狀態", "信心分數", "推薦內容", "預測主隊分差", "預測總分"}
    if not required_p.issubset(pc):
        raise SystemExit(f"ERROR：正式推薦紀錄缺欄：{sorted(required_p - pc)}")
    existing = []
    if args.out.is_file():
        existing, ec = read_csv(args.out)
        if set(FIELDS) - ec:
            raise SystemExit("ERROR：已存在的影子紀錄欄位不同；不覆寫")
    existing_keys = [key(r) for r in existing]
    if len(existing_keys) != len(set(existing_keys)):
        raise SystemExit("ERROR：原有影子紀錄出現重複 key；禁止覆寫")
    seen = set(existing_keys)
    new = []
    skips = {}
    invalid_notes=[]
    rawhash = hashlib.sha256(args.signal.read_bytes()).hexdigest()
    eligible = sorted(predictions, key=lambda r:(str(r.get("預測目標日期")), str(r.get("推薦等級"))))
    for r in eligible:
        target = str(r.get("預測目標日期", ""))
        if not target.startswith("2026-") and not target.startswith("2027-"):
            continue
        try:
            tip = twdate(r.get("台灣開賽時間"))
        except (TypeError, ValueError):
            skips["開賽時間缺失"] = skips.get("開賽時間缺失",0)+1
            continue
        # Strict forward-only: no after-tip predictions or backdating of shadow runs.
        if tip <= now or tip <= snap:
            skips["已開賽/球員資料非賽前"] = skips.get("已開賽/球員資料非賽前",0)+1
            continue
        if tip - now > timedelta(days=7):
            continue
        k = key(r)
        if k in seen:
            skips["影子預測已儲存"] = skips.get("影子預測已儲存",0)+1
            continue
        try:
            initial = twdate(r["created_at"])
        except (TypeError, ValueError):
            skips["原始賽前時間缺失"] = skips.get("原始賽前時間缺失",0)+1
            continue
        if initial > now or initial >= tip:
            skips["原始預測非賽前"] = skips.get("原始預測非賽前",0)+1
            continue
        home_t, away_t = abbrev(r["主隊縮寫"]), abbrev(r["客隊縮寫"])
        if home_t not in teams or away_t not in teams or home_t == away_t:
            skips["隊伍不明"] = skips.get("隊伍不明",0)+1
            continue
        home_margin, baseline_total = num(r.get("預測主隊分差")), num(r.get("預測總分"))
        if home_margin is None or baseline_total is None:
            skips["正式分差/總分缺失"] = skips.get("正式分差/總分缺失",0)+1
            continue
        zh, za = zscores[home_t], zscores[away_t]
        # IMPORTANT: heuristic only. These are NOT calibrated coefficients.
        exp_margin = home_margin + SPREAD_POINTS_PER_Z*(zh-za)
        exp_total = baseline_total + TOTAL_POINTS_PER_Z*(zh+za)
        shadow_pick, _ = candidate_from_shadow(r, exp_margin, exp_total)
        original = official_direction(r)
        if shadow_pick is None or original == "":
            skips["盤口/方向不完整"] = skips.get("盤口/方向不完整",0)+1
            continue
        official = str(r.get("推薦內容", ""))
        row = {
            "影子建立時間台灣":now.isoformat(timespec="seconds"),"球員快照時間台灣":snap.isoformat(timespec="seconds"),
            "來源檔SHA256":rawhash,"實驗版本":"official_baseline_plus_ppg_v2_unvalidated","球季":SEASON,
            "預測目標日期":target,"game_id":str(r.get("game_id", "")),
            "台灣開賽時間":tip.isoformat(timespec="minutes"),"推薦等級":r.get("推薦等級", ""),
            "推薦類型":r.get("推薦類型", ""),"客隊":r.get("客隊", ""),"主隊":r.get("主隊", ""),
            "客隊縮寫":away_t,"主隊縮寫":home_t,
            "正式預測建立時間台灣":initial.isoformat(timespec="seconds"),
            "正式推薦狀態":r.get("推薦狀態", ""),"正式信心分數":r.get("信心分數", ""),
            "正式推薦內容":official,
            "正式主隊預測分差":fmt(home_margin),"影子主隊預測分差":fmt(exp_margin),
            "主隊讓分盤":r.get("home_spread", ""),"客隊讓分盤":r.get("away_spread", ""),
            "正式預測總分":fmt(baseline_total),"影子預測總分":fmt(exp_total),
            "大小分盤":r.get("total", ""),"影子候選方向":shadow_pick,
            "與正式方向相同":"是" if original == shadow_pick else "否",
            "主隊球員得分覆蓋":teams[home_t]["points_covered_proxy"],
            "客隊球員得分覆蓋":teams[away_t]["points_covered_proxy"],
            "主隊得分覆蓋z":fmt(zh,3),"客隊得分覆蓋z":fmt(za,3),
            "主隊資料品質":teams[home_t]["quality"],"客隊資料品質":teams[away_t]["quality"],
            "研究備註":"實驗假設非正式推薦；球員得分覆蓋非進攻實力，尚未調整傷病、防守、節奏及對手強弱；不提供影子信心百分比"
        }
        new.append(row)
        seen.add(k)
    if new:
        save_atomic(args.out, existing + new)
        print(f"FORWARD_SNAPSHOT_OK：新增 {len(new)} 筆，原有 {len(existing)} 筆不變")
        for r in new:
            print(f"  {r['預測目標日期']} {r['推薦等級']} {r['客隊縮寫']}-{r['主隊縮寫']} | 正式 {r['正式推薦內容']} ({r['正式推薦狀態']}) | 影子 {r['影子候選方向']} | 同方向 {r['與正式方向相同']}")
    else:
        print("NO_NEW_FUTURE_PICKS：目前沒有新的、可合法記錄的賽前 Top3；未回填歷史")
    print("SKIPS：", skips)
    print(f"OUTPUT：{args.out}")
    print("NO_OFFICIAL_CHANGE：不修改 daily_report_v3.py、正式預測、信心分數、歷史 CSV 或 GitHub Actions")
    print("LIMITATION：這是未經回測的球員進攻指標實驗；不能從此宣稱勝率提高")

if __name__ == "__main__":
    main()
