#!/usr/bin/env python3
"""Safely publish non-official 2027 research artifacts from an ephemeral GitHub runner.

Never force pushes. Every attempt rebases *data*, rather than rebase-merging
newly generated CSV files. Previous forward records always win on duplicate keys.
This program intentionally refuses to run outside GitHub Actions.
"""
from __future__ import annotations

import csv
import io
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SNAPSHOTS = [
    "data/shadow/player_stats_2027.csv",
    "data/shadow/team_rotation_coverage_2027.csv",
    "data/shadow/team_rotation_review_2027.csv",
    "data/shadow/player_data_gaps_2027.csv",
    "data/shadow/team_signals_2027.csv",
]
FORWARD = "data/shadow/forward_shadow_2027.csv"
KEY_FIELDS = ("預測目標日期", "game_id", "推薦等級", "推薦類型")
TIME_FIELDS = ("影子建立時間台灣", "球員快照時間台灣", "台灣開賽時間")


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git", *args]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.stdout.strip():
        print(p.stdout.strip(), flush=True)
    if p.stderr.strip():
        print(p.stderr.strip(), file=sys.stderr, flush=True)
    if check and p.returncode:
        raise RuntimeError(f"git {args[0]} failed with exit {p.returncode}")
    return p


def parse_csv(raw: bytes | None, source: str):
    if raw is None:
        return [], None
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    names = reader.fieldnames
    if not names:
        raise ValueError(f"Empty/invalid CSV header: {source}")
    rows = list(reader)
    if any(None in r for r in rows):
        raise ValueError(f"Row has extra columns: {source}")
    return rows, names


def timestamp(raw: str) -> datetime:
    d = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("Timestamp missing timezone")
    return d.astimezone(timezone.utc)


def signal_stamp(raw: bytes | None):
    if raw is None:
        return None
    rows, names = parse_csv(raw, "team_signals")
    if "snapshot_tw" not in names or len(rows) != 30:
        raise ValueError("Invalid 30-team signal snapshot")
    stamps = {timestamp(r["snapshot_tw"]) for r in rows}
    if len(stamps) != 1:
        raise ValueError("Team signals have inconsistent timestamps")
    return stamps.pop()


def row_key(row):
    return tuple(str(row.get(k, "")) for k in KEY_FIELDS)


def check_forward_time(row):
    try:
        made, snap, tip = (timestamp(row[k]) for k in TIME_FIELDS)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError(f"Forward row has invalid date: {row_key(row)}") from exc
    if made >= tip or snap >= tip:
        raise ValueError(f"Reject after-tip forward row: {row_key(row)}")


def merge_forward(remote: bytes | None, local: bytes | None) -> bytes | None:
    if local is None:
        return remote
    local_rows, local_names = parse_csv(local, "local forward")
    if not set(KEY_FIELDS + TIME_FIELDS).issubset(local_names):
        raise ValueError("Missing required forward fields")
    remote_rows, remote_names = parse_csv(remote, "remote forward")
    if remote_names is not None and remote_names != local_names:
        raise ValueError("Forward CSV schemas differ; refusing to overwrite")
    result, keys = [], set()
    for source, rows in (("remote", remote_rows), ("local", local_rows)):
        local_seen = set()
        for row in rows:
            k = row_key(row)
            if any(not v for v in k):
                raise ValueError(f"Incomplete {source} forward key")
            if k in local_seen:
                raise ValueError(f"Duplicate {source} forward key: {k}")
            local_seen.add(k)
            check_forward_time(row)
            if k not in keys:
                keys.add(k)
                result.append(row)
            elif source == "local":
                # Remote is authoritative for immutable picks; no overwrite.
                print(f"FORWARD_IMMUTABLE_PRESERVED: {k}")
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=local_names, lineterminator="\n", extrasaction="raise")
    writer.writeheader()
    writer.writerows(result)
    return out.getvalue().encode("utf-8")


def read_bytes(path: str) -> bytes | None:
    p = Path(path)
    return p.read_bytes() if p.is_file() else None


def put_bytes(path: str, raw: bytes | None):
    if raw is None:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(raw.replace(b"\r\n", b"\n"))
    git("add", "-f", "--", path)


def publish():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Safety guard: publishing only allowed in GitHub Actions")
    if not os.environ.get("GITHUB_WORKSPACE"):
        raise RuntimeError("GITHUB_WORKSPACE is required")
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    if Path.cwd().resolve() != workspace:
        raise RuntimeError("Must run from the checked-out GitHub workspace")
    if git("branch", "--show-current").stdout.strip() != "main":
        raise RuntimeError("Must publish from main branch")
    # Capture outputs BEFORE resetting ephemeral checkout. Never reset a user's Mac.
    local = {p: read_bytes(p) for p in [*SNAPSHOTS, FORWARD]}
    present = [p for p in SNAPSHOTS if local[p] is not None]
    if present and len(present) != len(SNAPSHOTS):
        raise ValueError(f"Partial local snapshot set: {present}")
    local_stamp = signal_stamp(local[SNAPSHOTS[-1]])
    if local.get(FORWARD) is not None:
        # Validate locally generated records in advance.
        merge_forward(None, local[FORWARD])
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "github-actions[bot]@users.noreply.github.com")
    for attempt in range(1, 6):
        print(f"PUBLISH_SYNC_ATTEMPT: {attempt}/5", flush=True)
        git("fetch", "origin", "main")
        git("reset", "--hard", "origin/main")
        # The first run may have created ignored/untracked files that a Git reset
        # does not remove. Clear ONLY our generated paths before reading remote.
        git("clean", "-fx", "--", *SNAPSHOTS, FORWARD)
        remote_stamp = signal_stamp(read_bytes(SNAPSHOTS[-1]))
        if local_stamp is not None and (remote_stamp is None or local_stamp > remote_stamp):
            for path in SNAPSHOTS:
                put_bytes(path, local[path])
            print("SNAPSHOT_UPDATE: newer local 30-team snapshot")
        else:
            print("SNAPSHOT_PRESERVED: remote snapshot is same/newer")
        candidate = merge_forward(read_bytes(FORWARD), local[FORWARD])
        if candidate is not None:
            if candidate != read_bytes(FORWARD):
                put_bytes(FORWARD, candidate)
        git("diff", "--cached", "--check")
        if not git("diff", "--cached", "--quiet", check=False).returncode:
            print("SHADOW_PUBLISHED_OK: already current; no change")
            return
        git("commit", "-m", "Auto update NBA experimental player snapshots and shadow picks")
        result = git("push", "origin", "HEAD:main", check=False)
        if result.returncode == 0:
            print("SHADOW_PUBLISHED_OK: safe merge and push")
            return
        print("PUSH_RACE: remote changed; retrying data merge without force push")
        time.sleep(2)
    raise RuntimeError("Could not publish after 5 safe retries; original remote data intact")


if __name__ == "__main__":
    try:
        publish()
    except (OSError, ValueError, RuntimeError) as ex:
        print(f"SHADOW_PUBLISH_ERROR: {ex}", file=sys.stderr)
        sys.exit(1)
