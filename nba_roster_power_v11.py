#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Conservative current-roster baseline for *future* NBA picks.

Uses already-published current-season player coverage snapshots. The numbers
are *not* player impact ratings, certified availability, or win probabilities.
Returns 0 if evidence fails validation; never uses the retired manual rankings.
Do not use this tool for historical backtests without point-in-time snapshots.
"""
from __future__ import annotations
import csv
import math
import statistics
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent
MAX_HOURS = 36
# Conservative hypothetical effect in margin points; NOT calibrated.
MAX_TEAM_POINTS = 0.75
MIN_TEAM_RECORDS = 30


def season_year(now=None):
    d = (now or datetime.now(TZ)).astimezone(TZ)
    return d.year + 1 if d.month >= 10 else d.year


def load_index(now=None, root=None):
    now = (now or datetime.now(TZ)).astimezone(TZ)
    root = Path(root or ROOT)
    year = season_year(now)
    file = root / 'data' / 'shadow' / f'team_signals_{year}.csv'
    if not file.exists():
        return None, 'no_current_season_signal'
    with file.open('r', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    if len(rows) != MIN_TEAM_RECORDS:
        return None, f'incomplete_teams:{len(rows)}'
    teams = {}
    stamps = set()
    for r in rows:
        t = (r.get('team') or '').strip().upper()
        if not t or t in teams:
            return None, 'duplicate_or_blank_team'
        if (r.get('season') or '').strip() != str(year):
            return None, 'season_mismatch'
        if not (r.get('quality') or '').startswith('reviewable'):
            return None, f'not_reviewable:{t}'
        try:
            p = float(r.get('points_covered_proxy', ''))
            if not math.isfinite(p) or not 40 < p < 160:
                return None, f'invalid_production:{t}'
            s = datetime.fromisoformat(r.get('snapshot_tw') or '')
            if s.tzinfo is None:
                return None, 'missing_timezone'
        except (TypeError, ValueError):
            return None, f'invalid_snapshot:{t}'
        teams[t] = p
        stamps.add(s.astimezone(TZ))
    if len(stamps) != 1:
        return None, 'mixed_snapshot_times'
    s = next(iter(stamps))
    age = (now - s).total_seconds()/3600
    if age < -5/60 or age > MAX_HOURS:
        return None, f'stale_or_future:{age:.1f}h'
    values = list(teams.values())
    mean = statistics.mean(values)
    std = statistics.pstdev(values)
    if std < 1:
        return None, 'insufficient_variation'
    scores = {t: round(max(-MAX_TEAM_POINTS, min(MAX_TEAM_POINTS, (p-mean)/std * 0.45)), 3)
              for t, p in teams.items()}
    return scores, f'ready:{year};age={age:.1f}h;cap={MAX_TEAM_POINTS}'


@lru_cache(maxsize=1)
def _today_index():
    return load_index()


def current_roster_component(team):
    """A bounded margin *component*, 0 if today's evidence isn't valid."""
    scores, _ = _today_index()
    if scores is None:
        return 0.0
    code = str(team).strip().upper()
    aliases = {
        "SA": "SAS",
        "NY": "NYK",
        "GS": "GSW",
        "NO": "NOP",
        "UTAH": "UTA",
        "UT": "UTA",
        "WSH": "WAS",
        "PHO": "PHX",
    }
    return scores.get(aliases.get(code, code), 0.0)


def status():
    scores, note = _today_index()
    return ('AVAILABLE' if scores is not None else 'NEUTRAL_FALLBACK'), note

if __name__ == '__main__':
    scores, note = load_index()
    print('ROSTER_V11_STATUS:', 'AVAILABLE' if scores else 'NEUTRAL_FALLBACK', note)
    if scores:
        for team in ('BOS', 'MEM', 'DEN', 'SAS', 'CLE', 'DAL'):
            print(team, f'{scores[team]:+.3f} points')
