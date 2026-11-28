#!/usr/bin/env python3
"""NBA 陣容變化審核器（影子模式，不修改預測公式或歷史紀錄）。

初次執行建立球員名單基準，之後逐次比較球員 ESPN ID 與所屬隊伍。
--probe 只查 BOS/SAS，無檔案寫入；--all 全隊成功後才原子保存資料。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

TEAM_IDS = {
    "ATL": 1, "BOS": 2, "BKN": 17, "CHA": 30, "CHI": 4,
    "CLE": 5, "DAL": 6, "DEN": 7, "DET": 8, "GSW": 9,
    "HOU": 10, "IND": 11, "LAC": 12, "LAL": 13, "MEM": 29,
    "MIA": 14, "MIL": 15, "MIN": 16, "NOP": 3, "NYK": 18,
    "OKC": 25, "ORL": 19, "PHI": 20, "PHX": 21, "POR": 22,
    "SAC": 23, "SAS": 24, "TOR": 28, "UTA": 26, "WAS": 27,
}
FIELDS = ["snapshot_tw", "team_abbr", "athlete_id", "player_name", "position", "jersey"]
CHANGE_FIELDS = ["detected_tw", "athlete_id", "player_name", "old_team", "new_team", "change_type"]
TZ_TW = timezone(timedelta(hours=8))
ROSTER_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/roster"


def now_tw() -> str:
    return datetime.now(TZ_TW).isoformat(timespec="seconds")


def roster_items(payload: dict) -> list[dict]:
    """容忍 ESPN 平面 athletes 與分位置的 athletes[].items 格式。"""
    athletes = payload.get("athletes") or []
    if isinstance(athletes, dict):
        athletes = athletes.get("items") or []
    if not isinstance(athletes, list):
        return []
    out = []
    for x in athletes:
        if not isinstance(x, dict):
            continue
        if isinstance(x.get("items"), list):
            out.extend(i for i in x["items"] if isinstance(i, dict))
        else:
            out.append(x)
    return out


def parse_team(abbr: str, payload: dict, stamp: str) -> list[dict]:
    output = []
    seen = set()
    for athlete in roster_items(payload):
        aid = str(athlete.get("id") or "").strip()
        name = str(athlete.get("displayName") or athlete.get("fullName") or "").strip()
        if not aid or not name or aid in seen:
            continue
        seen.add(aid)
        position = athlete.get("position") or {}
        if isinstance(position, dict):
            position = position.get("abbreviation") or position.get("displayName") or ""
        output.append({
            "snapshot_tw": stamp, "team_abbr": abbr,
            "athlete_id": aid, "player_name": name,
            "position": str(position), "jersey": str(athlete.get("jersey") or ""),
        })
    return sorted(output, key=lambda r: (r["player_name"], r["athlete_id"]))


def fetch_team(abbr: str, stamp: str) -> tuple[str, list[dict]]:
    url = ROSTER_URL.format(team_id=TEAM_IDS[abbr])
    error = None
    for attempt in range(2):
        try:
            response = requests.get(url, timeout=(6, 12), headers={"User-Agent": "nba-roster-audit/1.0", "Accept": "application/json"})
            response.raise_for_status()
            data = response.json()
            players = parse_team(abbr, data, stamp)
            if not 8 <= len(players) <= 35:
                raise ValueError(f"球員人數異常 {len(players)}（可能是 API 格式或來源問題）")
            return abbr, players
        except Exception as exc:
            error = str(exc)
            if attempt == 0:
                time.sleep(0.5)
    raise RuntimeError(f"{abbr}: {error}")


def read_csv_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def player_index(rows: list[dict]) -> dict[str, dict]:
    # 若同時在兩隊，視為來源衝突，不以此自動判定交易。
    index = {}
    duplicates = set()
    for row in rows:
        aid = row.get("athlete_id", "")
        if aid in index and index[aid]["team_abbr"] != row["team_abbr"]:
            duplicates.add(aid)
        index[aid] = row
    for aid in duplicates:
        index.pop(aid, None)
    return index


def diff_rosters(previous: list[dict], current: list[dict], stamp: str) -> list[dict]:
    if not previous:
        return []  # 第一次建立基準，不將所有球員誤標為新加入
    old, new = player_index(previous), player_index(current)
    changes = []
    for aid in sorted(old.keys() | new.keys()):
        o, n = old.get(aid), new.get(aid)
        if o and n and o["team_abbr"] == n["team_abbr"]:
            continue
        kind = "疑似換隊" if o and n else ("新增至名單" if n else "離開名單")
        row = n or o
        changes.append({
            "detected_tw": stamp, "athlete_id": aid,
            "player_name": row["player_name"],
            "old_team": o["team_abbr"] if o else "",
            "new_team": n["team_abbr"] if n else "",
            "change_type": kind,
        })
    return changes


def atomic_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".nba_roster_", suffix=".csv", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as h:
            writer = csv.DictWriter(h, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def atomic_json(path: Path, data: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=".nba_roster_", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            json.dump(data, h, ensure_ascii=False, indent=2)
            h.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ESPN NBA 30 隊陣容快照及交易／異動審核（不改預測模型）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true", help="僅查 BOS/SAS；不寫檔")
    mode.add_argument("--all", action="store_true", help="全 30 隊成功才儲存快照")
    args = parser.parse_args(argv)
    teams = ["BOS", "SAS"] if args.probe else list(TEAM_IDS)
    stamp = now_tw()
    results = {}
    errors = []
    with ThreadPoolExecutor(max_workers=3) as executor:
        jobs = {executor.submit(fetch_team, abbr, stamp): abbr for abbr in teams}
        for future in as_completed(jobs):
            abbr = jobs[future]
            try:
                _, players = future.result()
                results[abbr] = players
            except Exception as exc:
                errors.append(str(exc))
    for abbr in sorted(results):
        players = results[abbr]
        print(f"{abbr}: {len(players)} 人" + (f"，例如 {players[0]['player_name']}" if players else ""))
    if errors:
        print("FETCH_FAILED（未更新任何檔案）：" + "；".join(errors), file=sys.stderr)
        return 2
    if args.probe:
        print("PROBE_OK：兩隊名單可解析；未寫任何檔案，不影響預測")
        return 0
    if len(results) != 30:
        print(f"FETCH_FAILED：只取得 {len(results)}/30 隊；未寫檔", file=sys.stderr)
        return 2
    rows = [r for abbr in sorted(results) for r in results[abbr]]
    if len(rows) < 300:
        print("FETCH_FAILED：30 隊總球員數異常；未寫檔", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parent
    data_dir = root / "data"
    data_dir.mkdir(exist_ok=True)
    roster_file = data_dir / "roster_current.csv"
    changes_file = data_dir / "roster_changes.csv"
    previous = read_csv_rows(roster_file)
    baseline_file = data_dir / "roster_baseline.csv"
    changes = diff_rosters(previous, rows, stamp)
    prior_changes = read_csv_rows(changes_file)
    # 每日同名異動避免反覆寫入；保留曾偵測到的事件，供研究使用。
    seen = {(r.get("detected_tw", "")[:10], r.get("athlete_id"), r.get("old_team"), r.get("new_team")) for r in prior_changes}
    novel = [r for r in changes if (stamp[:10], r["athlete_id"], r["old_team"], r["new_team"]) not in seen]
    if not baseline_file.is_file():
        # 保留起始基準，讓往後的異動歷史有可追溯的原點。
        atomic_csv(baseline_file, rows, FIELDS)
    atomic_csv(roster_file, rows, FIELDS)
    atomic_csv(changes_file, prior_changes + novel, CHANGE_FIELDS)
    atomic_json(data_dir / "roster_status.json", {
        "updated_tw": stamp, "source": "ESPN team roster API",
        "teams": 30, "players": len(rows),
        "new_changes": len(novel), "baseline_only": not bool(previous),
        "feeds_prediction_model": False,
    })
    print(f"ROSTER_OK：30 隊 / {len(rows)} 人；本次異動 {len(novel)} 筆")
    print("首次抓取是基準快照，不代表全部球員新加入；這些資料目前不參與正式推薦計算。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
