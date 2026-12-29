#!/usr/bin/env python3
"""
Zero-dependency full-stack multiplayer server for SquadX · 1v1 XI (2008-2026).

Serves:
  - Static frontend UI from ./public (/, /styles.css, /app.js, ...)
  - Player & rating APIs under /api/* (809 players, BAT/PWR/BWL from Cricsheet 2008-2026)
  - Real-time turn-based 2-player multiplayer rooms, matchmaking queue, AI bot opponent,
    and head-to-head 20-over T20 match simulation engine!

Usage:
    python3 server.py                 # http://127.0.0.1:8000
    python3 server.py --port 8080     # custom port
    python3 server.py --host 0.0.0.0  # bind all interfaces
"""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import random
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "ipl_players.db"
ANALYTICS_DB_PATH = Path(os.environ.get("ANALYTICS_DB_PATH", str(ROOT / "data" / "analytics.db")))
PUBLIC_DIR = ROOT / "public"

ALLOWED_SORTS = {
    "overall": "overall",
    "batting": "batting",
    "power": "power",
    "bowling": "bowling",
    "runs": "runs",
    "wickets": "wickets",
    "strike_rate": "strike_rate",
    "economy": "economy",
    "average": "bat_avg",
    "sixes": "sixes",
    "matches": "matches",
    "name": "name",
    "last_season": "last_season",
}

IPL_CHAMPIONS: dict[int, str] = {
    2008: "Rajasthan Royals",
    2009: "Deccan Chargers",
    2010: "Chennai Super Kings",
    2011: "Chennai Super Kings",
    2012: "Kolkata Knight Riders",
    2013: "Mumbai Indians",
    2014: "Kolkata Knight Riders",
    2015: "Mumbai Indians",
    2016: "Sunrisers Hyderabad",
    2017: "Mumbai Indians",
    2018: "Chennai Super Kings",
    2019: "Mumbai Indians",
    2020: "Mumbai Indians",
    2021: "Chennai Super Kings",
    2022: "Gujarat Titans",
    2023: "Chennai Super Kings",
    2024: "Kolkata Knight Riders",
    2025: "Royal Challengers Bengaluru",
    2026: "Royal Challengers Bengaluru",
}

TEAM_META: dict[str, dict[str, str]] = {
    "Chennai Super Kings": {"code": "CSK", "color": "#F9CD05", "accent": "#0081E9"},
    "Mumbai Indians": {"code": "MI", "color": "#004BA0", "accent": "#D1AB3E"},
    "Royal Challengers Bengaluru": {"code": "RCB", "color": "#EC1C24", "accent": "#2B2A29"},
    "Kolkata Knight Riders": {"code": "KKR", "color": "#5B328A", "accent": "#F2C94C"},
    "Sunrisers Hyderabad": {"code": "SRH", "color": "#F26522", "accent": "#111111"},
    "Rajasthan Royals": {"code": "RR", "color": "#EA1A85", "accent": "#254AA5"},
    "Delhi Capitals": {"code": "DC", "color": "#17479E", "accent": "#E31E24"},
    "Punjab Kings": {"code": "PBKS", "color": "#ED1B24", "accent": "#D7C998"},
    "Gujarat Titans": {"code": "GT", "color": "#26436E", "accent": "#C9A24D"},
    "Lucknow Super Giants": {"code": "LSG", "color": "#00AEEF", "accent": "#F7941D"},
    "Deccan Chargers": {"code": "DCH", "color": "#4F6D8A", "accent": "#C0C7CF"},
    "Gujarat Lions": {"code": "GL", "color": "#E66B2B", "accent": "#1A3D6E"},
    "Rising Pune Supergiant": {"code": "RPS", "color": "#7B2D7A", "accent": "#E41E5E"},
    "Pune Warriors": {"code": "PWI", "color": "#2897B8", "accent": "#1C2E3F"},
    "Kochi Tuskers Kerala": {"code": "KTK", "color": "#F15A24", "accent": "#6E2C91"},
}

BOT_NAMES = ["GURU XI", "CAPTAIN BOT", "IPL LEGEND AI", "SUPER XI BOT", "YORKER AI"]
ROOM_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

ROOMS_LOCK = threading.Lock()
ROOMS: dict[str, dict[str, Any]] = {}
MATCH_QUEUE: list[str] = []

# ==================== REAL-TIME USER & GAMEPLAY ANALYTICS ====================

SERVER_STARTED_AT = time.time()
ONLINE_TTL_SEC = 60.0
ANALYTICS_LOCK = threading.Lock()
ANALYTICS_READY = False
PEAK_ONLINE_ALL_TIME = 0
ONLINE_SESSIONS: dict[str, dict[str, Any]] = {}  # sid -> {last_seen, view, device}
ALLOWED_ANALYTICS_COLS = {
    "page_views",
    "rooms_created",
    "rooms_private",
    "rooms_random",
    "rooms_bot",
    "local_matches",
    "matches_completed",
    "super_overs",
}
ALLOWED_VIEWS = {"home", "lobby", "draft", "toss", "sim", "result"}
ALLOWED_DEVICES = {"mobile", "desktop"}


def today_key() -> str:
    # IST (UTC+5:30) day key matches the Indian cricket audience cleanly
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")


def get_analytics_conn() -> sqlite3.Connection:
    ANALYTICS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ANALYTICS_DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_analytics(conn: sqlite3.Connection | None = None) -> None:
    global ANALYTICS_READY, PEAK_ONLINE_ALL_TIME
    if ANALYTICS_READY:
        return
    with ANALYTICS_LOCK:
        if ANALYTICS_READY:
            return
        with get_analytics_conn() as aconn:
            aconn.execute("PRAGMA journal_mode=WAL")
            aconn.execute(
                """
                CREATE TABLE IF NOT EXISTS analytics_daily (
                    day TEXT PRIMARY KEY,
                    page_views INTEGER DEFAULT 0,
                    unique_visitors INTEGER DEFAULT 0,
                    peak_online INTEGER DEFAULT 0,
                    rooms_created INTEGER DEFAULT 0,
                    rooms_private INTEGER DEFAULT 0,
                    rooms_random INTEGER DEFAULT 0,
                    rooms_bot INTEGER DEFAULT 0,
                    local_matches INTEGER DEFAULT 0,
                    matches_completed INTEGER DEFAULT 0,
                    super_overs INTEGER DEFAULT 0
                )
                """
            )
            aconn.execute(
                """
                CREATE TABLE IF NOT EXISTS analytics_visitors (
                    day TEXT NOT NULL,
                    sid TEXT NOT NULL,
                    PRIMARY KEY (day, sid)
                )
                """
            )
            # One-time baseline seed captured right before attaching the persistent Railway volume
            cnt = aconn.execute("SELECT COUNT(*) AS c FROM analytics_daily").fetchone()["c"]
            if cnt == 0:
                aconn.execute(
                    """
                    INSERT OR IGNORE INTO analytics_daily (
                        day, page_views, unique_visitors, peak_online,
                        rooms_created, rooms_private, rooms_random, rooms_bot,
                        local_matches, matches_completed, super_overs
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("2026-12-29", 6, 4, 4, 1, 0, 1, 0, 0, 0, 0),
                )
            # Idempotent pre-volume baseline row (user-reported totals lost before persistent volume was attached)
            aconn.execute(
                """
                INSERT OR IGNORE INTO analytics_daily (
                    day, page_views, unique_visitors, peak_online,
                    rooms_created, rooms_private, rooms_random, rooms_bot,
                    local_matches, matches_completed, super_overs
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("pre-volume", 300, 112, 11, 30, 0, 0, 0, 0, 20, 0),
            )
            aconn.execute(
                "UPDATE analytics_daily SET peak_online = MAX(peak_online, 11), unique_visitors = MAX(unique_visitors, 112) WHERE day = 'pre-volume'"
            )
            cutoff = (datetime.now(timezone(timedelta(hours=5, minutes=30))) - timedelta(days=30)).strftime("%Y-%m-%d")
            aconn.execute("DELETE FROM analytics_visitors WHERE day < ?", (cutoff,))
            row = aconn.execute("SELECT COALESCE(MAX(peak_online), 0) AS p FROM analytics_daily").fetchone()
            PEAK_ONLINE_ALL_TIME = int(row["p"]) if row else 0
            aconn.commit()
        ANALYTICS_READY = True


def _ensure_day_row(conn: sqlite3.Connection, day: str) -> None:
    conn.execute("INSERT OR IGNORE INTO analytics_daily (day) VALUES (?)", (day,))


def _prune_online_locked(now: float) -> None:
    stale = [sid for sid, info in ONLINE_SESSIONS.items() if now - info["last_seen"] > ONLINE_TTL_SEC]
    for sid in stale:
        ONLINE_SESSIONS.pop(sid, None)


def record_event(conn: sqlite3.Connection | None, *metrics: str) -> None:
    valid = [m for m in metrics if m in ALLOWED_ANALYTICS_COLS]
    if not valid:
        return
    init_analytics()
    day = today_key()
    with ANALYTICS_LOCK:
        with get_analytics_conn() as aconn:
            _ensure_day_row(aconn, day)
            set_sql = ", ".join(f"{col} = {col} + 1" for col in valid)
            aconn.execute(f"UPDATE analytics_daily SET {set_sql} WHERE day = ?", (day,))
            aconn.commit()


def record_ping(
    conn: sqlite3.Connection | None,
    sid: str,
    view: str = "home",
    device: str = "desktop",
    is_first: bool = False,
) -> dict[str, Any]:
    global PEAK_ONLINE_ALL_TIME
    init_analytics()
    clean_sid = re.sub(r"[^A-Za-z0-9_-]", "", str(sid or ""))[:40]
    clean_view = view if view in ALLOWED_VIEWS else "home"
    clean_dev = device if device in ALLOWED_DEVICES else "desktop"
    now = time.time()
    day = today_key()
    with ANALYTICS_LOCK:
        if clean_sid:
            ONLINE_SESSIONS[clean_sid] = {"last_seen": now, "view": clean_view, "device": clean_dev}
        _prune_online_locked(now)
        online_now = len(ONLINE_SESSIONS)
        if online_now > PEAK_ONLINE_ALL_TIME:
            PEAK_ONLINE_ALL_TIME = online_now
        with get_analytics_conn() as aconn:
            _ensure_day_row(aconn, day)
            if clean_sid:
                cur = aconn.execute(
                    "INSERT OR IGNORE INTO analytics_visitors (day, sid) VALUES (?, ?)",
                    (day, clean_sid),
                )
                if cur.rowcount > 0:
                    aconn.execute(
                        "UPDATE analytics_daily SET unique_visitors = unique_visitors + 1 WHERE day = ?",
                        (day,),
                    )
            if is_first:
                aconn.execute(
                    "UPDATE analytics_daily SET page_views = page_views + 1 WHERE day = ?",
                    (day,),
                )
            aconn.execute(
                "UPDATE analytics_daily SET peak_online = MAX(peak_online, ?) WHERE day = ?",
                (online_now, day),
            )
            aconn.commit()
    return build_live_summary()


def build_live_summary(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    init_analytics()
    now = time.time()
    day = today_key()
    with ANALYTICS_LOCK:
        _prune_online_locked(now)
        online_now = len(ONLINE_SESSIONS)
        peak_all = PEAK_ONLINE_ALL_TIME
    with ROOMS_LOCK:
        active_rooms = len(ROOMS)
    with get_analytics_conn() as aconn:
        today_row = aconn.execute(
            "SELECT COALESCE(matches_completed, 0) AS m FROM analytics_daily WHERE day = ?", (day,)
        ).fetchone()
        total_row = aconn.execute(
            "SELECT COALESCE(SUM(matches_completed), 0) AS m FROM analytics_daily"
        ).fetchone()
    return {
        "online_now": online_now,
        "peak_online": peak_all,
        "active_rooms": active_rooms,
        "matches_today": int(today_row["m"]) if today_row else 0,
        "total_matches_played": int(total_row["m"]) if total_row else 0,
    }


def build_full_stats(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    init_analytics()
    now = time.time()
    day = today_key()
    with ANALYTICS_LOCK:
        _prune_online_locked(now)
        online_now = len(ONLINE_SESSIONS)
        peak_all = PEAK_ONLINE_ALL_TIME
        views_active: dict[str, int] = {}
        devices_active: dict[str, int] = {}
        for info in ONLINE_SESSIONS.values():
            views_active[info["view"]] = views_active.get(info["view"], 0) + 1
            devices_active[info["device"]] = devices_active.get(info["device"], 0) + 1

    rooms_by_status: dict[str, int] = {
        "waiting": 0,
        "draft_toss": 0,
        "drafting": 0,
        "toss": 0,
        "completed": 0,
    }
    with ROOMS_LOCK:
        cleanup_old_rooms()
        for r in ROOMS.values():
            st = str(r.get("status", "waiting"))
            rooms_by_status[st] = rooms_by_status.get(st, 0) + 1
        total_rooms_live = len(ROOMS)

    empty_day = {
        "day": day,
        "page_views": 0,
        "unique_visitors": 0,
        "peak_online": 0,
        "rooms_created": 0,
        "rooms_private": 0,
        "rooms_random": 0,
        "rooms_bot": 0,
        "local_matches": 0,
        "matches_completed": 0,
        "super_overs": 0,
    }
    with get_analytics_conn() as aconn:
        t_row = aconn.execute("SELECT * FROM analytics_daily WHERE day = ?", (day,)).fetchone()
        today_stats = dict(t_row) if t_row else empty_day

        all_row = aconn.execute(
            """
            SELECT
                COALESCE(SUM(page_views), 0) AS page_views,
                COALESCE(SUM(unique_visitors), 0) AS unique_visitors,
                COALESCE(MAX(peak_online), 0) AS peak_online,
                COALESCE(SUM(rooms_created), 0) AS rooms_created,
                COALESCE(SUM(rooms_private), 0) AS rooms_private,
                COALESCE(SUM(rooms_random), 0) AS rooms_random,
                COALESCE(SUM(rooms_bot), 0) AS rooms_bot,
                COALESCE(SUM(local_matches), 0) AS local_matches,
                COALESCE(SUM(matches_completed), 0) AS matches_completed,
                COALESCE(SUM(super_overs), 0) AS super_overs
            FROM analytics_daily
            """
        ).fetchone()
        last7_rows = aconn.execute(
            "SELECT * FROM analytics_daily ORDER BY CASE WHEN day = 'pre-volume' THEN 1 ELSE 0 END ASC, day DESC LIMIT 30"
        ).fetchall()

    return {
        "online_now": online_now,
        "peak_online_today": int(today_stats.get("peak_online", 0)),
        "peak_online_all_time": peak_all,
        "views_active": views_active,
        "devices_active": devices_active,
        "rooms_live": {"total": total_rooms_live, **rooms_by_status},
        "today": today_stats,
        "all_time": dict(all_row) if all_row else {},
        "last_7_days": [dict(r) for r in last7_rows],
        "persistent": True,
        "server_uptime_sec": int(now - SERVER_STARTED_AT),
        "updated_at": datetime.now(timezone(timedelta(hours=5, minutes=30))).isoformat(timespec="seconds"),
    }


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_team_info(team_name: str) -> dict[str, str]:
    info = TEAM_META.get(team_name)
    if info:
        return {"name": team_name, **info}
    code = "".join(w[0] for w in team_name.split()[:3]).upper() or "IPL"
    return {"name": team_name, "code": code, "color": "#E9B949", "accent": "#0E2A19"}


def infer_positions(d: dict[str, Any]) -> list[int]:
    role = d["role"]
    pp_b = d["pp_balls"]
    mid_b = d["mid_balls"]
    death_b = d["death_balls"]
    total_b = max(1, d["balls_faced"])
    bat = d["batting"]
    pwr = d["power"]
    bwl = d["bowling"]

    pp_share = pp_b / total_b
    death_share = death_b / total_b

    if role == "Bowler" and max(bat, pwr) < 58:
        return [8, 9, 10, 11]
    if role == "Bowler":
        return [7, 8, 9, 10, 11]
    if role == "All-Rounder":
        if pp_share > 0.35:
            return [1, 2, 3, 4, 5, 6]
        if death_share > 0.35:
            return [5, 6, 7, 8]
        return [4, 5, 6, 7, 8]
    if role == "Power Hitter":
        if pp_share > 0.38:
            return [1, 2, 3, 4]
        if death_share > 0.32:
            return [4, 5, 6, 7]
        return [2, 3, 4, 5, 6]
    if pp_share > 0.42:
        return [1, 2, 3]
    if pp_share > 0.22 and mid_b >= death_b:
        return [1, 2, 3, 4, 5]
    if death_share > 0.36:
        return [4, 5, 6, 7]
    if bwl >= 55 and max(bat, pwr) < 62:
        return [6, 7, 8, 9]
    return [3, 4, 5, 6]


def role_badge(role: str) -> str:
    return {
        "Batter": "BAT",
        "Power Hitter": "PWR",
        "All-Rounder": "AR",
        "Bowler": "BWL",
    }.get(role, "BAT")


def row_to_player(row: sqlite3.Row, compact: bool = False) -> dict[str, Any]:
    d = dict(row)
    positions = infer_positions(d)
    t_info = get_team_info(d["last_team"])
    base = {
        "id": d["id"],
        "name": d["name"],
        "unique_name": d["unique_name"],
        "cricinfo_id": d["cricinfo_id"],
        "cricbuzz_id": d["cricbuzz_id"],
        "role": d["role"],
        "role_badge": role_badge(d["role"]),
        "positions": positions,
        "positions_label": f"{positions[0]}-{positions[-1]}" if len(positions) > 1 else str(positions[0]),
        "is_wicketkeeper": bool(d["is_wicketkeeper"]),
        "country": d.get("country") or "India",
        "country_code": d.get("country_code") or "IND",
        "is_overseas": bool(d.get("is_overseas", 0)),
        "ratings": {
            "batting": d["batting"],
            "power": d["power"],
            "bowling": d["bowling"],
            "overall": d["overall"],
        },
        "matches": d["matches"],
        "player_of_match": d["player_of_match"],
        "first_season": d["first_season"],
        "last_season": d["last_season"],
        "seasons_count": d["seasons_count"],
        "is_active": bool(d["is_active"]),
        "last_team": d["last_team"],
        "team_code": t_info["code"],
        "team_color": t_info["color"],
        "teams": json.loads(d["teams_json"]),
        "key_stats": {
            "runs": d["runs"],
            "bat_avg": d["bat_avg"],
            "strike_rate": d["strike_rate"],
            "sixes": d["sixes"],
            "fours": d["fours"],
            "wickets": d["wickets"],
            "economy": d["economy"],
            "overs": d["overs"],
        },
        "phase_skills": {
            "pp_sr": float(d.get("pp_sr") or d.get("strike_rate") or 125.0),
            "pp_balls": float(d.get("pp_balls") or 0),
            "mid_sr": float(d.get("mid_sr") or d.get("strike_rate") or 122.0),
            "mid_balls": float(d.get("mid_balls") or 0),
            "death_sr": float(d.get("death_sr") or d.get("strike_rate") or 148.0),
            "death_balls": float(d.get("death_balls") or 0),
            "bowl_pp_econ": float(d.get("bowl_pp_econ") or d.get("economy") or 7.8),
            "bowl_death_econ": float(d.get("bowl_death_econ") or d.get("economy") or 9.8),
            "bowl_legal_balls": float(d.get("bowl_legal_balls") or 0),
        },
    }
    if compact:
        return base

    base["seasons"] = json.loads(d["seasons_json"])
    base["batting_stats"] = {
        "innings": d["bat_innings"],
        "runs": d["runs"],
        "balls_faced": d["balls_faced"],
        "outs": d["outs"],
        "average": d["bat_avg"],
        "strike_rate": d["strike_rate"],
        "fours": d["fours"],
        "sixes": d["sixes"],
        "boundary_pct": d["boundary_pct"],
        "six_pct": d["six_pct"],
        "dot_pct": d["bat_dot_pct"],
        "highest_score": d["highest_score"],
        "highest_score_str": d["highest_score_str"],
        "thirties": d["thirties"],
        "fifties": d["fifties"],
        "hundreds": d["hundreds"],
        "pp_runs": d["pp_runs"],
        "pp_balls": d["pp_balls"],
        "pp_sr": d["pp_sr"],
        "mid_runs": d["mid_runs"],
        "mid_balls": d["mid_balls"],
        "mid_sr": d["mid_sr"],
        "death_runs": d["death_runs"],
        "death_balls": d["death_balls"],
        "death_sr": d["death_sr"],
        "death_sixes": d["death_sixes"],
    }
    base["bowling_stats"] = {
        "innings": d["bowl_innings"],
        "legal_balls": d["bowl_legal_balls"],
        "overs": d["overs"],
        "runs_conceded": d["bowl_runs"],
        "wickets": d["wickets"],
        "economy": d["economy"],
        "average": d["bowl_avg"],
        "strike_rate": d["bowl_sr"],
        "dot_pct": d["bowl_dot_pct"],
        "wides": d["wides"],
        "noballs": d["noballs"],
        "four_wickets": d["four_wickets"],
        "five_wickets": d["five_wickets"],
        "best_bowling": d["best_bowling"],
        "pp_econ": d["bowl_pp_econ"],
        "pp_wickets": d["bowl_pp_wickets"],
        "death_econ": d["bowl_death_econ"],
        "death_wickets": d["bowl_death_wickets"],
    }
    return base


def build_filter_clause(params: dict[str, list[str]]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    args: list[Any] = []

    def first(k: str) -> str | None:
        vals = params.get(k)
        return vals[0].strip() if vals and vals[0].strip() != "" else None

    search = first("search") or first("q")
    if search:
        like = f"%{search}%"
        clauses.append("(name LIKE ? OR unique_name LIKE ? OR last_team LIKE ?)")
        args.extend([like, like, like])

    role = first("role")
    if role:
        roles = [r.strip() for r in role.split(",") if r.strip()]
        if roles:
            placeholders = ",".join("?" for _ in roles)
            clauses.append(f"LOWER(role) IN ({placeholders})")
            args.extend([r.lower() for r in roles])

    team = first("team")
    if team:
        clauses.append("(LOWER(last_team) = LOWER(?) OR LOWER(teams_json) LIKE LOWER(?))")
        args.extend([team, f'%"{team}"%'])

    season = first("season")
    if season:
        clauses.append("EXISTS (SELECT 1 FROM player_seasons ps WHERE ps.player_id = players.id AND ps.season = ?)")
        args.append(int(season))

    min_season = first("min_season")
    if min_season:
        clauses.append("last_season >= ?")
        args.append(int(min_season))

    max_season = first("max_season")
    if max_season:
        clauses.append("first_season <= ?")
        args.append(int(max_season))

    active_only = first("active_only")
    if active_only and active_only.lower() in ("1", "true", "yes"):
        clauses.append("is_active = 1")

    wk = first("is_wicketkeeper")
    if wk and wk.lower() in ("1", "true", "yes"):
        clauses.append("is_wicketkeeper = 1")

    ov = first("is_overseas")
    if ov is not None:
        clauses.append("is_overseas = ?")
        args.append(1 if ov.lower() in ("1", "true", "yes") else 0)

    for col in ("batting", "power", "bowling", "overall", "matches"):
        val = first(f"min_{col}")
        if val is not None:
            clauses.append(f"{col} >= ?")
            args.append(int(val))

    exclude = first("exclude")
    if exclude:
        ex_ids = [x.strip() for x in exclude.split(",") if x.strip()]
        if ex_ids:
            placeholders = ",".join("?" for _ in ex_ids)
            clauses.append(f"id NOT IN ({placeholders})")
            args.extend(ex_ids)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, args


def spin_squad(
    conn: sqlite3.Connection,
    exclude_ids: set[str],
    exclude_squads: set[str],
    min_season: int | None = None,
    max_season: int | None = None,
    need_wk: bool = False,
    need_indian: bool = False,
    seed: int | None = None,
) -> dict[str, Any]:
    rng = random.Random(seed) if seed is not None else random.SystemRandom()

    query = """
        SELECT ps.season, ps.teams, COUNT(*) as squad_size
        FROM player_seasons ps
        GROUP BY ps.season, ps.teams
        HAVING squad_size >= 11 AND INSTR(ps.teams, ',') = 0
    """
    candidates = []
    for r in conn.execute(query).fetchall():
        s = int(r["season"])
        t = r["teams"]
        if min_season and s < min_season:
            continue
        if max_season and s > max_season:
            continue
        if f"{t}|{s}" in exclude_squads:
            continue
        candidates.append((t, s))

    if not candidates:
        candidates = [(r["teams"], int(r["season"])) for r in conn.execute(query).fetchall()]

    if need_wk:
        ph = ",".join("?" for _ in exclude_ids) or "''"
        ind_cond = "AND p.is_overseas = 0" if need_indian else ""
        wk_squads = {
            (r["teams"], int(r["season"]))
            for r in conn.execute(
                f"""
                SELECT DISTINCT ps.teams, ps.season
                FROM player_seasons ps
                JOIN players p ON p.id = ps.player_id
                WHERE p.is_wicketkeeper = 1
                  {ind_cond}
                  AND INSTR(ps.teams, ',') = 0
                  AND p.id NOT IN ({ph})
                """,
                list(exclude_ids),
            ).fetchall()
        }
        wk_filtered = [c for c in candidates if c in wk_squads]
        if wk_filtered:
            candidates = wk_filtered
    elif need_indian:
        ph = ",".join("?" for _ in exclude_ids) or "''"
        ind_squads = {
            (r["teams"], int(r["season"]))
            for r in conn.execute(
                f"""
                SELECT DISTINCT ps.teams, ps.season
                FROM player_seasons ps
                JOIN players p ON p.id = ps.player_id
                WHERE p.is_overseas = 0
                  AND INSTR(ps.teams, ',') = 0
                  AND p.id NOT IN ({ph})
                """,
                list(exclude_ids),
            ).fetchall()
        }
        ind_filtered = [c for c in candidates if c in ind_squads]
        if ind_filtered:
            candidates = ind_filtered

    weights = [1.5 if IPL_CHAMPIONS.get(s) == t else 1.0 for t, s in candidates]
    team_name, season = rng.choices(candidates, weights=weights, k=1)[0]

    rows = conn.execute(
        """
        SELECT p.*, ps.runs as season_runs, ps.wickets as season_wickets,
               ps.strike_rate as season_sr, ps.matches as season_matches
        FROM player_seasons ps
        JOIN players p ON p.id = ps.player_id
        WHERE ps.season = ? AND (ps.teams = ? OR ps.teams LIKE ?)
        ORDER BY p.overall DESC, ps.matches DESC, p.name ASC
        """,
        (season, team_name, f"%{team_name}%"),
    ).fetchall()

    available = []
    seen = set()
    t_info = get_team_info(team_name)
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        p = row_to_player(r, compact=True)
        p["squad_team"] = team_name
        p["squad_team_code"] = t_info["code"]
        p["squad_team_color"] = t_info["color"]
        p["squad_season"] = season
        p["season_stats"] = {
            "matches": r["season_matches"],
            "runs": r["season_runs"],
            "wickets": r["season_wickets"],
            "strike_rate": r["season_sr"],
        }
        p["already_drafted"] = r["id"] in exclude_ids
        available.append(p)

    wk_in = [p for p in available if p["is_wicketkeeper"] and not p["already_drafted"] and (not need_indian or not p["is_overseas"])]
    picked = available[:18]
    if wk_in and not any(p["is_wicketkeeper"] and not p["already_drafted"] and (not need_indian or not p["is_overseas"]) for p in picked):
        picked[-1] = wk_in[0]
    elif need_indian and not any(not p["is_overseas"] and not p["already_drafted"] for p in picked):
        ind_in = [p for p in available if not p["is_overseas"] and not p["already_drafted"]]
        if ind_in:
            picked[-1] = ind_in[0]

    return {
        "squad_key": f"{team_name}|{season}",
        "team": team_name,
        "team_code": t_info["code"],
        "team_color": t_info["color"],
        "team_accent": t_info["accent"],
        "season": season,
        "is_champion": IPL_CHAMPIONS.get(season) == team_name,
        "players": picked,
    }


# ==================== HEAD-TO-HEAD T20 MATCH ENGINE (v2 MULTINOMIAL) ====================

# Trained via recency-weighted multinomial cross-entropy on 227,658 IPL deliveries (2008-2023),
# phase-intercept calibrated for modern T20 scoring parity (~175 avg random squads / ~186 drafted XIs, 6.28 wkts),
# validated out-of-sample on 211 matches (2024-2026):
#   Ball NLL: 1.5380 -> 1.4994 | 2024-26 Winner Acc: 52.1% -> 56.9% | Brier: 0.2706 -> 0.2493
# Feature order w: [bat_e, pwr_e, bwl_e, wk_e, req_e, bat_phase_sr_delta, bwl_phase_econ_delta]
# Outcome codes (ref = 1 single): 0=dot, 2=two, 3=three, 4=four, 5=six, 6=wicket
MODEL_V2: dict[int, dict[str, list[float]]] = {
    0: {"ph": [0.6423, -0.5381, -0.7046], "w": [-0.2735, 0.2420, 0.0388, 0.2441, -0.0993, -0.0980, -0.0283]},
    2: {"ph": [-1.9124, -2.0704, -1.6933], "w": [0.0626, -0.0951, -0.0591, 0.0386, 0.0042, 0.1875, 0.0885]},
    3: {"ph": [-3.8735, -5.0103, -4.8323], "w": [-0.2585, 0.2044, -0.0449, 0.0631, -0.2573, -0.1894, -0.1114]},
    4: {"ph": [-0.3812, -1.4311, -1.0679], "w": [-0.1003, 0.0533, 0.0172, 0.0369, -0.1024, 0.2687, 0.2395]},
    5: {"ph": [-1.4906, -1.8388, -1.2339], "w": [-0.3967, 0.5115, -0.0990, -0.0117, 0.0284, 0.3956, 0.4130]},
    6: {"ph": [-1.8699, -2.3109, -1.6749], "w": [-0.5537, 0.2230, 0.1188, -0.1116, 0.1861, 0.1593, 0.1657]},
}

_PHASE_CACHE: dict[str, dict[str, float]] = {}

# Authentic IPL venues & pitch tendencies (applied cleanly as additive log-odds adjustments)
IPL_VENUES: list[dict[str, Any]] = [
    {
        "id": "wankhede",
        "name": "Wankhede Stadium, Mumbai",
        "short": "Wankhede · Mumbai",
        "tag": "DEW · CHASING FAVORED",
        "tag_kind": "chase",
        "note": "Heavy evening dew skids onto the bat — captains love chasing here.",
        "dot": -0.06, "four": 0.08, "six": 0.12, "wkt": 0.00,
        "chase_dot": -0.05, "chase_wkt": -0.05, "chase_six": 0.04,
    },
    {
        "id": "chepauk",
        "name": "MA Chidambaram Stadium, Chennai",
        "short": "Chepauk · Chennai",
        "tag": "DEFEND · BAT 1ST FAVORED",
        "tag_kind": "defend",
        "note": "Dry surface grips & slows in the 2nd innings — batting 1st is gold.",
        "dot": 0.12, "four": -0.08, "six": -0.10, "wkt": 0.06,
        "chase_dot": 0.07, "chase_wkt": 0.06, "chase_six": -0.04,
    },
    {
        "id": "chinnaswamy",
        "name": "M. Chinnaswamy Stadium, Bengaluru",
        "short": "Chinnaswamy · Bengaluru",
        "tag": "ROAD · HIGH SCORING",
        "tag_kind": "high",
        "note": "Short boundaries & flat deck — expect 200+ totals and six-fests.",
        "dot": -0.14, "four": 0.12, "six": 0.20, "wkt": -0.02,
        "chase_dot": -0.02, "chase_wkt": -0.03, "chase_six": 0.03,
    },
    {
        "id": "eden",
        "name": "Eden Gardens, Kolkata",
        "short": "Eden Gardens · Kolkata",
        "tag": "BALANCED · TRUE CARRY",
        "tag_kind": "balanced",
        "note": "Good bounce & carry for both bat and ball — back your team strength.",
        "dot": -0.01, "four": 0.04, "six": 0.03, "wkt": 0.01,
        "chase_dot": 0.00, "chase_wkt": 0.00, "chase_six": 0.00,
    },
    {
        "id": "ahmedabad",
        "name": "Narendra Modi Stadium, Ahmedabad",
        "short": "Ahmedabad · Motera",
        "tag": "DEFEND · BIG BOUNDARIES",
        "tag_kind": "defend",
        "note": "Large square boundaries reward tight bowling & defending totals.",
        "dot": 0.05, "four": -0.03, "six": -0.08, "wkt": 0.02,
        "chase_dot": 0.05, "chase_wkt": 0.04, "chase_six": -0.03,
    },
    {
        "id": "hyderabad",
        "name": "Rajiv Gandhi Stadium, Hyderabad",
        "short": "Uppal · Hyderabad",
        "tag": "FLAT · POWER HITTERS",
        "tag_kind": "high",
        "note": "Lightning outfield & true bounce — built for aggressive batting.",
        "dot": -0.09, "four": 0.12, "six": 0.10, "wkt": -0.02,
        "chase_dot": -0.02, "chase_wkt": -0.02, "chase_six": 0.02,
    },
]
VENUE_BY_ID: dict[str, dict[str, Any]] = {v["id"]: v for v in IPL_VENUES}


def pick_venue(venue_id: str | None = None) -> dict[str, Any]:
    if venue_id and venue_id in VENUE_BY_ID:
        return dict(VENUE_BY_ID[venue_id])
    return dict(random.choice(IPL_VENUES))


def public_venue(venue: dict[str, Any] | None) -> dict[str, Any] | None:
    if not venue:
        return None
    return {
        "id": venue["id"],
        "name": venue["name"],
        "short": venue["short"],
        "tag": venue["tag"],
        "tag_kind": venue["tag_kind"],
        "note": venue["note"],
    }


def _get_phase_skills(player: dict[str, Any]) -> dict[str, float]:
    ps = player.get("phase_skills")
    if isinstance(ps, dict):
        return ps
    pid = str(player.get("id", ""))
    if pid in _PHASE_CACHE:
        return _PHASE_CACHE[pid]
    if pid and DB_PATH.exists():
        try:
            with get_conn() as conn:
                r = conn.execute(
                    "SELECT strike_rate, economy, pp_sr, pp_balls, mid_sr, mid_balls, death_sr, death_balls, bowl_pp_econ, bowl_death_econ, bowl_legal_balls FROM players WHERE id = ?",
                    (pid,),
                ).fetchone()
            if r:
                d = {
                    "pp_sr": float(r["pp_sr"] or r["strike_rate"] or 125.0),
                    "pp_balls": float(r["pp_balls"] or 0),
                    "mid_sr": float(r["mid_sr"] or r["strike_rate"] or 122.0),
                    "mid_balls": float(r["mid_balls"] or 0),
                    "death_sr": float(r["death_sr"] or r["strike_rate"] or 148.0),
                    "death_balls": float(r["death_balls"] or 0),
                    "bowl_pp_econ": float(r["bowl_pp_econ"] or r["economy"] or 7.8),
                    "bowl_death_econ": float(r["bowl_death_econ"] or r["economy"] or 9.8),
                    "bowl_legal_balls": float(r["bowl_legal_balls"] or 0),
                }
                _PHASE_CACHE[pid] = d
                return d
        except Exception:
            pass
    return {
        "pp_sr": 128.0, "pp_balls": 0.0,
        "mid_sr": 124.0, "mid_balls": 0.0,
        "death_sr": 158.0, "death_balls": 0.0,
        "bowl_pp_econ": 7.8, "bowl_death_econ": 9.8, "bowl_legal_balls": 0.0,
    }


def simulate_ball(
    batter: dict[str, Any],
    bowler: dict[str, Any],
    over_num: int,
    rng: random.Random,
    aggression: float = 1.0,
    captain_bonus: float = 0.0,
    wickets: int = 2,
    req_rr: float = 0.0,
    is_chase: bool = False,
    is_super_over: bool = False,
    venue: dict[str, Any] | None = None,
) -> tuple[int, bool, str]:
    """
    v2 Data-Trained Multinomial Logistic Ball Simulator (Cricsheet 2008-2026).
    Uses real phase-specific batter SR & bowler economy shrunk by sample size,
    wickets-in-hand state, and live chase required run-rate pressure.
    """
    bat = min(99.0, float(batter["ratings"]["batting"]) + captain_bonus)
    pwr = min(99.0, float(batter["ratings"]["power"]) + captain_bonus * 0.5)
    bwl = float(bowler["ratings"]["bowling"])

    ph = 2 if (is_super_over or over_num >= 15) else (0 if over_num < 6 else 1)
    bat_e = (bat - 70.0) / 20.0
    pwr_e = (pwr - 70.0) / 20.0
    bwl_e = (bwl - 70.0) / 20.0
    wk_e = (min(9, max(0, wickets)) - 3.0) / 3.0
    if is_super_over:
        req_e = 1.25 if is_chase else 0.95
    elif is_chase and req_rr > 0:
        req_e = (min(18.0, req_rr) - 9.0) / 4.0
    else:
        req_e = 0.0

    bat_ps = _get_phase_skills(batter)
    bwl_ps = _get_phase_skills(bowler)
    b_balls = float(bwl_ps.get("bowl_legal_balls", 0.0))
    if ph == 0:
        pp_b = float(bat_ps.get("pp_balls", 0.0))
        sr_d = ((float(bat_ps.get("pp_sr", 128.0)) - 128.0) / 30.0) * (pp_b / (pp_b + 80.0))
        ec_d = ((float(bwl_ps.get("bowl_pp_econ", 7.8)) - 7.8) / 1.5) * (b_balls / (b_balls + 120.0))
    elif ph == 2:
        dth_b = float(bat_ps.get("death_balls", 0.0))
        sr_d = ((float(bat_ps.get("death_sr", 158.0)) - 158.0) / 35.0) * (dth_b / (dth_b + 50.0))
        ec_d = ((float(bwl_ps.get("bowl_death_econ", 9.8)) - 9.8) / 1.8) * (b_balls / (b_balls + 120.0))
    else:
        mid_b = float(bat_ps.get("mid_balls", 0.0))
        sr_d = ((float(bat_ps.get("mid_sr", 124.0)) - 124.0) / 25.0) * (mid_b / (mid_b + 90.0))
        ec_d = 0.0
    sr_d = max(-2.0, min(2.0, sr_d))
    ec_d = max(-2.0, min(2.0, ec_d))

    fv = (bat_e, pwr_e, bwl_e, wk_e, req_e, sr_d, ec_d)
    logits = [0.0] * 7
    for c, params in MODEL_V2.items():
        w = params["w"]
        logits[c] = (
            params["ph"][ph]
            + w[0] * fv[0] + w[1] * fv[1] + w[2] * fv[2]
            + w[3] * fv[3] + w[4] * fv[4] + w[5] * fv[5] + w[6] * fv[6]
        )

    # Apply venue & pitch conditions (2nd-innings dew / wear included)
    if venue:
        logits[0] += float(venue.get("dot", 0.0))
        logits[4] += float(venue.get("four", 0.0))
        logits[5] += float(venue.get("six", 0.0))
        logits[6] += float(venue.get("wkt", 0.0))
        if is_chase and not is_super_over:
            logits[0] += float(venue.get("chase_dot", 0.0))
            logits[5] += float(venue.get("chase_six", 0.0))
            logits[6] += float(venue.get("chase_wkt", 0.0))

    m = max(logits)
    ex = [math.exp(x - m) for x in logits]
    s = sum(ex)
    probs = [x / s for x in ex]

    roll = rng.random()
    cum = 0.0
    # Order: 0=dot, 1=single, 2=two, 3=three, 4=four, 5=six, 6=W
    for oc, prob in enumerate(probs):
        cum += prob
        if roll <= cum:
            if oc == 6:
                dismissal = rng.choices(
                    ["Caught", "Bowled", "LBW", "Caught behind", "Stumped", "Run out"],
                    weights=[54, 19, 10, 8, 5, 4],
                    k=1,
                )[0]
                return (0, True, dismissal)
            return (6 if oc == 5 else oc, False, "")
    return (0, False, "")


def select_bowling_attack(xi: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pick the top 5 bowlers from a player's drafted Playing XI."""
    ranked = sorted(xi, key=lambda p: (-p["ratings"]["bowling"], -p["matches"]))
    return ranked[: min(5, len(ranked))]


def build_bowling_plan(bowlers: list[dict[str, Any]], max_overs: int) -> list[dict[str, Any]]:
    """
    Phase-smart T20 bowling allocation (max 4 overs each, never back-to-back):
      - Death overs (17-20): top 2 death bowlers (shrunk death econ + bowling rating)
      - Powerplay (1-4): top 2 powerplay bowlers (shrunk PP econ + bowling rating)
      - Middle (5-16): remaining overs balanced evenly across all 5 bowlers
    """
    n = len(bowlers)
    if n <= 1 or max_overs <= 1:
        return [bowlers[0]] * max_overs if bowlers else []
    if max_overs < 10:
        return [bowlers[i % n] for i in range(max_overs)]

    def pp_score(b: dict[str, Any]) -> float:
        ps = _get_phase_skills(b)
        wt = ps["bowl_legal_balls"] / (ps["bowl_legal_balls"] + 120.0)
        return float(b["ratings"]["bowling"]) - (ps["bowl_pp_econ"] - 7.8) * 6.0 * wt

    def dth_score(b: dict[str, Any]) -> float:
        ps = _get_phase_skills(b)
        wt = ps["bowl_legal_balls"] / (ps["bowl_legal_balls"] + 120.0)
        return float(b["ratings"]["bowling"]) - (ps["bowl_death_econ"] - 9.8) * 6.0 * wt

    plan: list[dict[str, Any] | None] = [None] * max_overs
    used = {b["id"]: 0 for b in bowlers}
    max_each = max(4, math.ceil(max_overs / n))

    pp_rank = sorted(bowlers, key=pp_score, reverse=True)
    dth_rank = sorted(bowlers, key=dth_score, reverse=True)

    # Assign Death overs (17-20 -> indices 16-19) alternating top 2 death bowlers
    for idx, slot in enumerate((19, 18, 17, 16)):
        if slot < max_overs:
            pick = dth_rank[idx % min(2, n)]
            if used[pick["id"]] < max_each:
                plan[slot] = pick
                used[pick["id"]] += 1

    # Assign Opening Powerplay overs (1-4 -> indices 0-3) alternating top 2 PP bowlers
    for idx, slot in enumerate((0, 1, 2, 3)):
        if slot < max_overs and plan[slot] is None:
            pick = pp_rank[idx % min(2, n)]
            if used[pick["id"]] < max_each:
                plan[slot] = pick
                used[pick["id"]] += 1

    # Fill remaining overs avoiding consecutive spells & respecting max_each
    for slot in range(max_overs):
        if plan[slot] is not None:
            continue
        prev_id = plan[slot - 1]["id"] if slot > 0 and plan[slot - 1] else None
        next_id = plan[slot + 1]["id"] if slot + 1 < max_overs and plan[slot + 1] else None
        cands = sorted(
            [b for b in bowlers if used[b["id"]] < max_each],
            key=lambda b: (
                1 if (b["id"] == prev_id or b["id"] == next_id) else 0,
                used[b["id"]],
                -float(b["ratings"]["bowling"]),
            ),
        )
        pick = cands[0] if cands else bowlers[slot % n]
        plan[slot] = pick
        used[pick["id"]] += 1

    return [b or bowlers[i % n] for i, b in enumerate(plan)]


def simulate_innings(
    batting_team_name: str,
    bowling_team_name: str,
    lineup: list[dict[str, Any]],
    bowlers: list[dict[str, Any]],
    captain_id: str | None,
    rng: random.Random,
    target: int | None = None,
    max_overs: int = 20,
    max_wkts_override: int | None = None,
    is_super_over: bool = False,
    venue: dict[str, Any] | None = None,
) -> dict[str, Any]:
    captain_bonus = 2.0 if captain_id and any(p["id"] == captain_id for p in lineup) else 0.0
    if max_wkts_override is not None:
        max_wkts = max(1, min(max_wkts_override, len(lineup)))
    else:
        max_wkts = min(10, len(lineup) - 1) if len(lineup) > 1 else 1
    score = 0
    wickets = 0
    legal_balls = 0
    total_fours = 0
    total_sixes = 0
    next_team_milestone = 50
    fow: list[str] = []
    events: list[dict[str, Any]] = []
    over_log: list[dict[str, Any]] = []

    bat_card = {
        p["id"]: {
            "id": p["id"],
            "name": p["name"],
            "role_badge": p["role_badge"],
            "team_code": p.get("squad_team_code") or p["team_code"],
            "team_color": p.get("squad_team_color") or p["team_color"],
            "year": p.get("squad_season") or p["last_season"],
            "ratings": p["ratings"],
            "runs": 0,
            "balls": 0,
            "fours": 0,
            "sixes": 0,
            "out": False,
            "dismissal": "",
            "batted": False,
            "m50": False,
            "m100": False,
        }
        for p in lineup
    }
    bowl_card = {
        b["id"]: {
            "id": b["id"],
            "name": b["name"],
            "team_code": b.get("squad_team_code") or b["team_code"],
            "team_color": b.get("squad_team_color") or b["team_color"],
            "ratings": b["ratings"],
            "balls": 0,
            "runs": 0,
            "wickets": 0,
        }
        for b in bowlers
    }

    striker_idx = 0
    non_striker_idx = 1 if len(lineup) > 1 else 0
    bat_card[lineup[striker_idx]["id"]]["batted"] = True
    if len(lineup) > 1:
        bat_card[lineup[non_striker_idx]["id"]]["batted"] = True
    next_idx = 2 if len(lineup) > 2 else len(lineup)
    chased = False

    bowling_plan = build_bowling_plan(bowlers, max_overs)

    for over_num in range(max_overs):
        if wickets >= max_wkts or chased:
            break
        bowler = bowling_plan[over_num]
        over_runs = 0
        over_wkts = 0
        over_balls = []

        for _ in range(6):
            if wickets >= max_wkts or (target is not None and score >= target):
                break
            striker = lineup[striker_idx]
            if is_super_over:
                req_rr = 14.0 if target is not None else 12.5
                eff_over = 19
            elif target is not None:
                balls_left = max_overs * 6 - legal_balls
                req_rr = ((target - score) / (balls_left / 6.0)) if balls_left > 0 else 18.0
                eff_over = over_num
            else:
                req_rr = 0.0
                eff_over = over_num

            runs, is_wkt, dismissal = simulate_ball(
                striker,
                bowler,
                eff_over,
                rng,
                captain_bonus=captain_bonus,
                wickets=wickets,
                req_rr=req_rr,
                is_chase=(target is not None),
                is_super_over=is_super_over,
                venue=venue,
            )
            legal_balls += 1
            ov_now = f"{legal_balls // 6}.{legal_balls % 6}"
            bs = bat_card[striker["id"]]
            ws = bowl_card[bowler["id"]]
            bs["balls"] += 1
            ws["balls"] += 1

            if is_wkt:
                wickets += 1
                over_wkts += 1
                bs["out"] = True
                bs["dismissal"] = dismissal
                ws["wickets"] += 1
                over_balls.append("W")
                fow.append(f"{score}/{wickets} ({striker['name']}, {ov_now})")
                events.append({
                    "type": "wicket",
                    "badge": "W",
                    "title": striker["name"],
                    "subtitle": f"{dismissal} · {bs['runs']}({bs['balls']}) · b {bowler['name']}",
                    "score": f"{score}/{wickets}",
                    "over": ov_now,
                })
                if wickets < max_wkts and next_idx < len(lineup):
                    striker_idx = next_idx
                    bat_card[lineup[striker_idx]["id"]]["batted"] = True
                    next_idx += 1
            else:
                score += runs
                over_runs += runs
                bs["runs"] += runs
                ws["runs"] += runs
                if runs == 4:
                    bs["fours"] += 1
                    total_fours += 1
                elif runs == 6:
                    bs["sixes"] += 1
                    total_sixes += 1
                over_balls.append(str(runs))

                if not bs["m50"] and bs["runs"] >= 50:
                    bs["m50"] = True
                    events.append({
                        "type": "fifty",
                        "badge": "50",
                        "title": striker["name"],
                        "subtitle": f"Half-century off {bs['balls']} balls ({bs['fours']}×4, {bs['sixes']}×6)",
                        "score": f"{score}/{wickets}",
                        "over": ov_now,
                    })
                if not bs["m100"] and bs["runs"] >= 100:
                    bs["m100"] = True
                    events.append({
                        "type": "hundred",
                        "badge": "100",
                        "title": striker["name"],
                        "subtitle": f"CENTURY off {bs['balls']} balls!",
                        "score": f"{score}/{wickets}",
                        "over": ov_now,
                    })
                while score >= next_team_milestone and next_team_milestone <= 300:
                    events.append({
                        "type": "team",
                        "badge": str(next_team_milestone),
                        "title": f"{batting_team_name.upper()} {next_team_milestone}",
                        "subtitle": f"Reached in {ov_now} ov",
                        "score": f"{score}/{wickets}",
                        "over": ov_now,
                    })
                    next_team_milestone += 50

                if runs % 2 == 1 and len(lineup) > 1:
                    striker_idx, non_striker_idx = non_striker_idx, striker_idx

            if target is not None and score >= target:
                chased = True
                break

        over_log.append({
            "over": over_num + 1,
            "bowler": bowler["name"],
            "runs": over_runs,
            "wickets": over_wkts,
            "score_after": score,
            "wickets_after": wickets,
            "events": over_balls,
        })
        if len(lineup) > 1 and not chased:
            striker_idx, non_striker_idx = non_striker_idx, striker_idx

    batting_list = [
        {
            **bat_card[p["id"]],
            "strike_rate": round(bat_card[p["id"]]["runs"] / bat_card[p["id"]]["balls"] * 100.0, 1)
            if bat_card[p["id"]]["balls"] > 0 else 0.0,
        }
        for p in lineup
    ]
    bowling_list = [
        {
            **bowl_card[b["id"]],
            "overs": f"{bowl_card[b['id']]['balls'] // 6}.{bowl_card[b['id']]['balls'] % 6}",
            "economy": round(bowl_card[b["id"]]["runs"] / (bowl_card[b["id"]]["balls"] / 6.0), 2)
            if bowl_card[b["id"]]["balls"] > 0 else 0.0,
        }
        for b in bowlers
    ]

    return {
        "batting_team": batting_team_name,
        "bowling_team": bowling_team_name,
        "score": score,
        "wickets": wickets,
        "overs": f"{legal_balls // 6}.{legal_balls % 6}",
        "balls_used": legal_balls,
        "balls_remaining": max_overs * 6 - legal_balls,
        "run_rate": round(score / (legal_balls / 6.0), 2) if legal_balls else 0.0,
        "fours": total_fours,
        "sixes": total_sixes,
        "target": target,
        "chased": chased,
        "fow": fow,
        "events": events,
        "batting_card": batting_list,
        "bowling_card": bowling_list,
        "over_summary": over_log,
    }


def team_rating_summary(xi: list[dict[str, Any]], bowlers: list[dict[str, Any]], captain_id: str | None = None) -> dict[str, Any]:
    top7 = xi[: min(7, len(xi))]
    bat_avg = round(sum(p["ratings"]["batting"] for p in top7) / max(1, len(top7)))
    pwr_avg = round(sum(p["ratings"]["power"] for p in top7) / max(1, len(top7)))
    bwl_avg = round(sum(b["ratings"]["bowling"] for b in bowlers) / max(1, len(bowlers)))

    # Real cricket team-balance pillars (0-100 scale)
    has_wk = any(p.get("is_wicketkeeper") for p in xi)
    has_cap = bool(captain_id and any(p["id"] == captain_id for p in xi))
    overseas_count = sum(1 for p in xi if p.get("is_overseas"))
    genuine_bowlers = sum(1 for p in xi if p["ratings"]["bowling"] >= 62)
    genuine_batters = sum(1 for p in xi if max(p["ratings"]["batting"], p["ratings"]["power"]) >= 65)
    ar_count = sum(1 for p in xi if p["role"] == "All-Rounder" or (p["ratings"]["bowling"] >= 58 and max(p["ratings"]["batting"], p["ratings"]["power"]) >= 62))

    # Data-backed Team Balance weights (from 2018-2026 IPL win-rate correlation:
    # Bowling 55.5% & All-Rounders 55.6% beat pure Batting 53.3% & Power 51.6%!)
    bat_pts = round(min(24.0, (bat_avg / 92.0) * 24.0), 1)
    pwr_pts = round(min(16.0, (pwr_avg / 90.0) * 16.0), 1)
    bwl_pts = round(min(28.0, (bwl_avg / 90.0) * 28.0), 1)
    bwl_depth_pen = max(0, 5 - genuine_bowlers) * 3.5
    bat_depth_pen = max(0, 5 - genuine_batters) * 2.5
    ar_pts = round(min(12.0, ar_count * 4.0), 1)
    wk_pts = 12.0 if has_wk else -12.0
    cap_pts = 4.0 if has_cap else 0.0
    shape_pts = 4.0 if (genuine_batters >= 5 and genuine_bowlers >= 5) else 0.0

    balance_score = int(round(max(0.0, min(100.0, bat_pts + pwr_pts + bwl_pts + ar_pts + wk_pts + cap_pts + shape_pts - bwl_depth_pen - bat_depth_pen))))

    return {
        "batting": bat_avg,
        "power": pwr_avg,
        "bowling": bwl_avg,
        "overall": round(0.32 * bat_avg + 0.28 * pwr_avg + 0.40 * bwl_avg),
        "balance_score": balance_score,
        "has_wk": has_wk,
        "has_cap": has_cap,
        "overseas_count": overseas_count,
        "genuine_bowlers": genuine_bowlers,
        "genuine_batters": genuine_batters,
        "all_rounders": ar_count,
        "breakdown": {
            "batting": bat_pts,
            "power": pwr_pts,
            "bowling": round(max(0.0, bwl_pts - bwl_depth_pen), 1),
            "versatility": ar_pts,
            "wk_bonus": wk_pts,
            "cap_bonus": cap_pts,
            "shape_bonus": shape_pts,
        },
    }


def run_h2h_match(
    p1_name: str,
    p1_xi: list[dict[str, Any]],
    p1_cap: str | None,
    p2_name: str,
    p2_xi: list[dict[str, Any]],
    p2_cap: str | None,
    max_overs: int = 20,
    seed: int | None = None,
    bat_first: int | None = None,
    toss_text: str | None = None,
    toss_winner: int | None = None,
    venue: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rng = random.Random(seed)
    active_venue = venue if (venue and "dot" in venue) else pick_venue(venue["id"] if isinstance(venue, dict) and "id" in venue else None)
    p1_bowlers = select_bowling_attack(p1_xi)
    p2_bowlers = select_bowling_attack(p2_xi)
    p1_summary = team_rating_summary(p1_xi, p1_bowlers, p1_cap)
    p2_summary = team_rating_summary(p2_xi, p2_bowlers, p2_cap)

    # Apply a subtle, realistic Team Balance edge (strong teams stay favored ~75-80% without eliminating cricket upsets!)
    def balance_mod(summary: dict[str, Any]) -> float:
        mod = (summary["balance_score"] - 70.0) * 0.055
        if not summary["has_wk"]:
            mod -= 3.0
        return max(-4.5, min(3.0, mod))

    p1_eff_cap = (p1_cap if p1_summary["has_cap"] else None)
    p2_eff_cap = (p2_cap if p2_summary["has_cap"] else None)

    # Clone lineup ratings gently nudged by team balance (keeps match outcomes natural & competitive)
    def apply_balance_to_xi(xi: list[dict[str, Any]], mod: float) -> list[dict[str, Any]]:
        out = []
        for p in xi:
            cp = dict(p)
            cp["ratings"] = {
                **p["ratings"],
                "batting": max(12, min(99, round(p["ratings"]["batting"] + mod))),
                "power": max(12, min(99, round(p["ratings"]["power"] + mod * 0.6))),
                "bowling": max(12, min(99, round(p["ratings"]["bowling"] + mod * 0.5))),
            }
            out.append(cp)
        return out

    p1_sim_xi = apply_balance_to_xi(p1_xi, balance_mod(p1_summary))
    p2_sim_xi = apply_balance_to_xi(p2_xi, balance_mod(p2_summary))
    p1_sim_bowlers = select_bowling_attack(p1_sim_xi)
    p2_sim_bowlers = select_bowling_attack(p2_sim_xi)

    # Use explicit interactive toss result when provided, otherwise random toss
    if bat_first in (1, 2):
        toss_winner = toss_winner if toss_winner in (1, 2) else bat_first
    else:
        toss_winner = toss_winner if toss_winner in (1, 2) else rng.choice([1, 2])
        bat_first = toss_winner
    if not toss_text:
        toss_text = f"{p1_name if toss_winner == 1 else p2_name} won the toss and elected to bat first"

    if bat_first == 1:
        inn1 = simulate_innings(p1_name, p2_name, p1_sim_xi, p2_sim_bowlers, p1_eff_cap, rng, target=None, max_overs=max_overs, venue=active_venue)
        inn2 = simulate_innings(p2_name, p1_name, p2_sim_xi, p1_sim_bowlers, p2_eff_cap, rng, target=inn1["score"] + 1, max_overs=max_overs, venue=active_venue)
        bat_second = 2
    else:
        inn1 = simulate_innings(p2_name, p1_name, p2_sim_xi, p1_sim_bowlers, p2_eff_cap, rng, target=None, max_overs=max_overs, venue=active_venue)
        inn2 = simulate_innings(p1_name, p2_name, p1_sim_xi, p2_sim_bowlers, p1_eff_cap, rng, target=inn1["score"] + 1, max_overs=max_overs, venue=active_venue)
        bat_second = 1

    # Strict WK forfeit override if only ONE side fulfilled the mandatory WK rule
    wk_reason = None
    super_over = None
    if p1_summary["has_wk"] and not p2_summary["has_wk"]:
        winner_slot = 1
        winner_name = p1_name
        margin_text = f"{p1_name.upper()} WON — OPPONENT MISSING WICKETKEEPER (WK REQUIRED)"
        wk_reason = "wk_rule"
    elif p2_summary["has_wk"] and not p1_summary["has_wk"]:
        winner_slot = 2
        winner_name = p2_name
        margin_text = f"{p2_name.upper()} WON — OPPONENT MISSING WICKETKEEPER (WK REQUIRED)"
        wk_reason = "wk_rule"
    elif inn2["score"] > inn1["score"]:
        winner_slot = bat_second
        winner_name = p1_name if winner_slot == 1 else p2_name
        max_w = min(10, (len(p1_xi) if winner_slot == 1 else len(p2_xi)) - 1)
        w_left = max_w - inn2["wickets"]
        b_left = inn2["balls_remaining"]
        margin_text = (
            f"{winner_name.upper()} WON BY {w_left} WICKET{'S' if w_left != 1 else ''}"
            f" ({b_left} BALL{'S' if b_left != 1 else ''} LEFT)"
        )
    elif inn1["score"] > inn2["score"]:
        winner_slot = bat_first
        winner_name = p1_name if winner_slot == 1 else p2_name
        diff = inn1["score"] - inn2["score"]
        margin_text = f"{winner_name.upper()} WON BY {diff} RUN{'S' if diff != 1 else ''}"
    else:
        # Authentic IPL Tie-Breaker: Live 1-Over Super Over (max 2 wickets, chasing team bats first!)
        def top3_batters(xi: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return sorted(xi, key=lambda p: (-(p["ratings"]["power"] * 0.55 + p["ratings"]["batting"] * 0.45), -p["matches"]))[: min(3, len(xi))]

        def best_bowler(xi: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return sorted(xi, key=lambda p: (-p["ratings"]["bowling"], -p["matches"]))[:1]

        so_first = bat_second
        so_second = bat_first
        if so_first == 1:
            so_inn1 = simulate_innings(p1_name, p2_name, top3_batters(p1_sim_xi), best_bowler(p2_sim_xi), p1_eff_cap, rng, target=None, max_overs=1, max_wkts_override=2, is_super_over=True, venue=active_venue)
            so_inn2 = simulate_innings(p2_name, p1_name, top3_batters(p2_sim_xi), best_bowler(p1_sim_xi), p2_eff_cap, rng, target=so_inn1["score"] + 1, max_overs=1, max_wkts_override=2, is_super_over=True, venue=active_venue)
        else:
            so_inn1 = simulate_innings(p2_name, p1_name, top3_batters(p2_sim_xi), best_bowler(p1_sim_xi), p2_eff_cap, rng, target=None, max_overs=1, max_wkts_override=2, is_super_over=True, venue=active_venue)
            so_inn2 = simulate_innings(p1_name, p2_name, top3_batters(p1_sim_xi), best_bowler(p2_sim_xi), p1_eff_cap, rng, target=so_inn1["score"] + 1, max_overs=1, max_wkts_override=2, is_super_over=True, venue=active_venue)

        if so_inn2["score"] > so_inn1["score"]:
            winner_slot = so_second
            winner_name = p1_name if winner_slot == 1 else p2_name
            w_left = max(1, 2 - so_inn2["wickets"])
            b_left = so_inn2["balls_remaining"]
            margin_text = (
                f"SUPER OVER! {winner_name.upper()} WON BY {w_left} WICKET{'S' if w_left != 1 else ''}"
                f" ({b_left} BALL{'S' if b_left != 1 else ''} LEFT)"
            )
        elif so_inn1["score"] > so_inn2["score"]:
            winner_slot = so_first
            winner_name = p1_name if winner_slot == 1 else p2_name
            diff = so_inn1["score"] - so_inn2["score"]
            margin_text = f"SUPER OVER! {winner_name.upper()} WON BY {diff} RUN{'S' if diff != 1 else ''}"
        else:
            # Super Over also tied -> boundary count (match + super over), then Team Balance!
            p1_inn_main = inn1 if bat_first == 1 else inn2
            p2_inn_main = inn1 if bat_first == 2 else inn2
            p1_so = so_inn1 if so_first == 1 else so_inn2
            p2_so = so_inn1 if so_first == 2 else so_inn2
            p1_b = p1_inn_main["fours"] + p1_inn_main["sixes"] + p1_so["fours"] + p1_so["sixes"]
            p2_b = p2_inn_main["fours"] + p2_inn_main["sixes"] + p2_so["fours"] + p2_so["sixes"]
            if p1_b > p2_b:
                winner_slot = 1
                winner_name = p1_name
                margin_text = f"SUPER OVER TIED — {p1_name.upper()} WON ON BOUNDARIES ({p1_b} vs {p2_b})"
            elif p2_b > p1_b:
                winner_slot = 2
                winner_name = p2_name
                margin_text = f"SUPER OVER TIED — {p2_name.upper()} WON ON BOUNDARIES ({p2_b} vs {p1_b})"
            elif p1_summary["balance_score"] >= p2_summary["balance_score"]:
                winner_slot = 1
                winner_name = p1_name
                margin_text = f"SUPER OVER TIED — {p1_name.upper()} WON ON TEAM BALANCE ({p1_summary['balance_score']} vs {p2_summary['balance_score']})"
            else:
                winner_slot = 2
                winner_name = p2_name
                margin_text = f"SUPER OVER TIED — {p2_name.upper()} WON ON TEAM BALANCE ({p2_summary['balance_score']} vs {p1_summary['balance_score']})"

        super_over = {
            "bat_first": so_first,
            "innings1": so_inn1,
            "innings2": so_inn2,
            "winner_slot": winner_slot,
            "winner_name": winner_name,
            "result_text": margin_text,
        }

    # Player of the Match (impact points across batting & bowling)
    impacts = []
    for inn in (inn1, inn2):
        for b in inn["batting_card"]:
            pts = b["runs"] + b["sixes"] * 3 + b["fours"] * 1.5 - max(0, b["balls"] - b["runs"]) * 0.4
            impacts.append((pts, {
                "name": b["name"],
                "team": inn["batting_team"],
                "line": f"{b['runs']}{'*' if not b['out'] else ''} ({b['balls']}) · {b['fours']}×4, {b['sixes']}×6",
            }))
        for w in inn["bowling_card"]:
            econ_bonus = max(0, (9.0 - w["economy"]) * 4) if w["balls"] >= 12 else 0
            pts = w["wickets"] * 24 + econ_bonus
            impacts.append((pts, {
                "name": w["name"],
                "team": inn["bowling_team"],
                "line": f"{w['wickets']}/{w['runs']} in {w['overs']} ov (Econ {w['economy']})",
            }))
    potm = max(impacts, key=lambda x: x[0])[1] if impacts else None

    return {
        "max_overs": max_overs,
        "toss_winner": toss_winner,
        "toss_text": toss_text,
        "winner_slot": winner_slot,
        "winner_name": winner_name,
        "result_text": margin_text,
        "potm": potm,
        "p1_name": p1_name,
        "p2_name": p2_name,
        "p1_ratings": p1_summary,
        "p2_ratings": p2_summary,
        "wk_rule_triggered": wk_reason is not None,
        "bat_first": bat_first,
        "venue": public_venue(active_venue),
        "innings1": inn1,
        "innings2": inn2,
        "super_over": super_over,
    }


# ==================== MULTIPLAYER ROOMS & BOT AI ====================

def clean_name(raw: Any, fallback: str) -> str:
    s = re.sub(r"[^A-Za-z0-9 _'-]", "", str(raw or "")).strip()[:18]
    return s.upper() if s else fallback


def gen_room_code() -> str:
    for _ in range(50):
        code = "".join(secrets.choice(ROOM_CHARS) for _ in range(5))
        if code not in ROOMS:
            return code
    return secrets.token_hex(3).upper()


def cleanup_old_rooms() -> None:
    now = time.time()
    stale = [
        c for c, r in ROOMS.items()
        if (now - r["updated_at"] > 7200)
        or (r["status"] == "waiting" and r["mode"] == "random" and (now - r["players"][1].get("last_seen", r["updated_at"]) > 90))
    ]
    for c in stale:
        ROOMS.pop(c, None)
        if c in MATCH_QUEUE:
            MATCH_QUEUE.remove(c)


def new_player_slot(name: str, is_bot: bool = False, sid: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "token": secrets.token_urlsafe(16),
        "sid": re.sub(r"[^A-Za-z0-9_-]", "", str(sid or ""))[:40],
        "is_bot": is_bot,
        "last_seen": time.time(),
        "slots": [None] * 11,
        "captain_id": None,
        "rerolls_left": 1,
    }


def serialize_room(room: dict[str, Any]) -> dict[str, Any]:
    p1 = room["players"][1]
    p2 = room["players"].get(2)
    now = time.time()
    return {
        "code": room["code"],
        "mode": room["mode"],
        "status": room["status"],  # waiting | draft_toss | drafting | toss | completed
        "turn": room["turn"],
        "first_turn": room["first_turn"],
        "current_squad": room["current_squad"],
        "p1": {
            "name": p1["name"],
            "is_bot": p1["is_bot"],
            "idle_sec": 0 if p1["is_bot"] else max(0, int(now - p1.get("last_seen", now))),
            "slots": p1["slots"],
            "filled": sum(1 for x in p1["slots"] if x is not None),
            "overseas_count": sum(1 for x in p1["slots"] if x and x.get("is_overseas")),
            "has_wk": any(x and x.get("is_wicketkeeper") for x in p1["slots"]),
            "captain_id": p1["captain_id"],
            "rerolls_left": p1["rerolls_left"],
        },
        "p2": (
            {
                "name": p2["name"],
                "is_bot": p2["is_bot"],
                "idle_sec": 0 if p2["is_bot"] else max(0, int(now - p2.get("last_seen", now))),
                "slots": p2["slots"],
                "filled": sum(1 for x in p2["slots"] if x is not None),
                "overseas_count": sum(1 for x in p2["slots"] if x and x.get("is_overseas")),
                "has_wk": any(x and x.get("is_wicketkeeper") for x in p2["slots"]),
                "captain_id": p2["captain_id"],
                "rerolls_left": p2["rerolls_left"],
            }
            if p2
            else None
        ),
        "last_pick": room.get("last_pick"),
        "toss": room.get("toss"),
        "venue": public_venue(room.get("venue")),
        "draft_toss": room.get("draft_toss"),
        "draft_toss_text": room.get("draft_toss_text"),
        "match_result": room.get("match_result"),
    }


def room_drafted_ids(room: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for pdata in room["players"].values():
        for p in pdata["slots"]:
            if p:
                ids.add(p["id"])
    return ids


def find_player_slot_num(room: dict[str, Any], token: str) -> int | None:
    for snum, pdata in room["players"].items():
        if pdata["token"] == token:
            return snum
    return None


def start_draft_toss(room: dict[str, Any]) -> None:
    p2 = room["players"].get(2)
    is_bot_match = bool(p2 and p2["is_bot"])
    room["current_squad"] = None
    room["status"] = "draft_toss"
    room["toss"] = {
        "phase": "draft",
        "caller": 1 if is_bot_match else random.choice([1, 2]),
        "call": None,
        "coin": None,
        "winner": None,
        "choice": None,
    }
    room["draft_toss"] = None
    room["draft_toss_text"] = None


def maybe_finish_match(room: dict[str, Any]) -> None:
    p1 = room["players"][1]
    p2 = room["players"].get(2)
    if not p2:
        return
    if all(x is not None for x in p1["slots"]) and all(x is not None for x in p2["slots"]):
        if not p1["captain_id"]:
            p1["captain_id"] = p1["slots"][0]["id"]
        if not p2["captain_id"]:
            p2["captain_id"] = p2["slots"][0]["id"]
        room["current_squad"] = None
        room["status"] = "toss"
        venue = pick_venue()
        room["venue"] = venue
        room["toss"] = {
            "phase": "match",
            "caller": random.choice([1, 2]) if not room["players"][2]["is_bot"] else 1,
            "call": None,
            "coin": None,
            "winner": None,
            "choice": None,
            "venue": public_venue(venue),
        }


def bot_take_turn(conn: sqlite3.Connection, room: dict[str, Any]) -> None:
    """Smart AI opponent picks a strong, balanced player from a fresh random IPL squad."""
    bot_num = room["turn"]
    bot = room["players"].get(bot_num)
    if not bot or not bot["is_bot"] or room["status"] != "drafting":
        return

    empty_slots = [i + 1 for i, x in enumerate(bot["slots"]) if x is None]
    if not empty_slots:
        return

    has_wk = any(x and x.get("is_wicketkeeper") for x in bot["slots"])
    os_count = sum(1 for x in bot["slots"] if x and x.get("is_overseas"))
    need_wk = (not has_wk) and len(empty_slots) <= 3
    need_indian = os_count >= 4
    ex_ids = room_drafted_ids(room)
    squad = spin_squad(conn, ex_ids, set(room["used_squads"]), need_wk=need_wk, need_indian=need_indian)
    room["used_squads"].append(squad["squad_key"])

    candidates = [
        p for p in squad["players"]
        if not p.get("already_drafted") and (not need_indian or not p.get("is_overseas"))
    ]
    if not candidates:
        return

    # Smart scoring: balance batting/power early & bowling depth if lacking bowlers
    bowl_count = sum(1 for x in bot["slots"] if x and x["ratings"]["bowling"] >= 68)
    best_p = None
    best_score = -1.0
    best_slot = empty_slots[0]

    for p in candidates:
        eligible = [s for s in p["positions"] if s in empty_slots] or empty_slots
        score = float(p["ratings"]["overall"])
        if need_wk and p["is_wicketkeeper"]:
            score += 45.0
        elif not has_wk and p["is_wicketkeeper"]:
            score += 8.0
        if bowl_count < 5 and p["ratings"]["bowling"] >= 72:
            score += 12.0
        if any(s <= 6 for s in eligible) and max(p["ratings"]["batting"], p["ratings"]["power"]) >= 82:
            score += 7.0
        if score > best_score:
            best_score = score
            best_p = p
            # Put stronger batters up top, stronger bowlers lower
            if p["role"] == "Bowler":
                best_slot = max(eligible)
            else:
                best_slot = min(eligible)

    if best_p:
        bot["slots"][best_slot - 1] = best_p
        if not bot["captain_id"] and best_p["role"] != "Bowler":
            bot["captain_id"] = best_p["id"]
        room["last_pick"] = {
            "by": bot_num,
            "by_name": bot["name"],
            "player_name": best_p["name"],
            "slot": best_slot,
            "team_code": best_p["squad_team_code"],
            "season": best_p["squad_season"],
        }

    # Switch turn back to other player if they still have empty slots
    other = 1 if bot_num == 2 else 2
    if any(x is None for x in room["players"][other]["slots"]):
        room["turn"] = other
    room["current_squad"] = None
    room["updated_at"] = time.time()
    maybe_finish_match(room)


# ==================== HTTP HANDLER ====================

class IPLHandler(BaseHTTPRequestHandler):
    def _send_cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_cors()
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, rel_path: str) -> bool:
        if not PUBLIC_DIR.exists():
            return False
        clean = rel_path.lstrip("/") or "index.html"
        public_root = PUBLIC_DIR.resolve()
        target = (PUBLIC_DIR / clean).resolve()
        if not str(target).startswith(str(public_root)):
            return False
        if not target.is_file():
            if clean == "stats" and (PUBLIC_DIR / "stats.html").is_file():
                target = PUBLIC_DIR / "stats.html"
            elif "." not in clean and (PUBLIC_DIR / "index.html").is_file():
                target = PUBLIC_DIR / "index.html"
            else:
                return False
        mime, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self._send_cors()
        self.end_headers()
        self.wfile.write(data)
        return True

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = parse_qs(parsed.query)

        if not path.startswith("/api"):
            if self._serve_static(path):
                return
            self._send_json({"error": "Not found"}, 404)
            return

        try:
            with get_conn() as conn:
                if path == "/api/health":
                    rows = conn.execute("SELECT key, value FROM metadata").fetchall()
                    meta = {r["key"]: json.loads(r["value"]) for r in rows}
                    live = build_live_summary(conn)
                    self._send_json({"status": "ok", **live, **meta})
                    return

                if path == "/api/live":
                    self._send_json(build_live_summary(conn))
                    return

                if path == "/api/stats":
                    req_key = os.environ.get("STATS_KEY", "").strip()
                    if req_key and params.get("key", [""])[0] != req_key:
                        self._send_json({"error": "Invalid stats key"}, 403)
                        return
                    self._send_json(build_full_stats(conn))
                    return

                if path == "/api/venues":
                    self._send_json({"venues": [public_venue(v) for v in IPL_VENUES]})
                    return

                if path == "/api/squad-meta":
                    rows = conn.execute("SELECT key, value FROM metadata").fetchall()
                    meta = {r["key"]: json.loads(r["value"]) for r in rows}
                    self._send_json({
                        "total_players": meta.get("total_players", 809),
                        "total_matches": meta.get("total_matches", 1243),
                        "date_start": meta.get("date_start", "2008-04-18"),
                        "date_end": meta.get("date_end", "2026-05-31"),
                        "champions": IPL_CHAMPIONS,
                        "teams": TEAM_META,
                    })
                    return

                if path.startswith("/api/rooms/"):
                    code = path.split("/api/rooms/", 1)[1].split("/")[0].upper()
                    tok = params.get("token", [""])[0]
                    with ROOMS_LOCK:
                        cleanup_old_rooms()
                        room = ROOMS.get(code)
                        if not room:
                            self._send_json({"error": f"Room '{code}' not found"}, 404)
                            return
                        if tok:
                            snum = find_player_slot_num(room, tok)
                            if snum is not None:
                                room["players"][snum]["last_seen"] = time.time()
                        self._send_json(serialize_room(room))
                    return

                if path == "/api/spin-squad":
                    ex_ids = {x.strip() for x in params.get("exclude_ids", [""])[0].split(",") if x.strip()}
                    ex_sq = {x.strip() for x in params.get("exclude_squads", [""])[0].split(",") if x.strip()}
                    need_wk = params.get("need_wk", ["false"])[0].lower() in ("1", "true", "yes")
                    need_ind = params.get("need_indian", ["false"])[0].lower() in ("1", "true", "yes")
                    seed = int(params["seed"][0]) if params.get("seed") else None
                    self._send_json(spin_squad(conn, ex_ids, ex_sq, need_wk=need_wk, need_indian=need_ind, seed=seed))
                    return

                if path == "/api/teams":
                    rows = conn.execute(
                        "SELECT last_team, COUNT(*) as count FROM players GROUP BY last_team ORDER BY last_team"
                    ).fetchall()
                    self._send_json({"teams": [{**get_team_info(r["last_team"]), "last_team_players": r["count"]} for r in rows]})
                    return

                if path == "/api/seasons":
                    row = conn.execute("SELECT value FROM metadata WHERE key = 'league_rates'").fetchone()
                    rates = json.loads(row["value"]) if row else {}
                    pcounts = {
                        str(r["season"]): r["c"]
                        for r in conn.execute("SELECT season, COUNT(*) as c FROM player_seasons GROUP BY season").fetchall()
                    }
                    seasons = [
                        {
                            "season": int(s),
                            "matches": info["matches"],
                            "avg_run_rate": round(info["rpo"], 2),
                            "players": pcounts.get(s, 0),
                            "champion": IPL_CHAMPIONS.get(int(s), ""),
                        }
                        for s, info in sorted(rates.items())
                    ]
                    self._send_json({"seasons": seasons})
                    return

                if path == "/api/leaderboard":
                    stat = (params.get("stat", ["overall"])[0]).lower()
                    if stat not in ("overall", "batting", "power", "bowling"):
                        self._send_json({"error": "Invalid stat"}, 400)
                        return
                    limit = max(1, min(100, int(params.get("limit", ["25"])[0])))
                    where_sql, args = build_filter_clause(params)
                    rows = conn.execute(
                        f"SELECT * FROM players {where_sql} ORDER BY {stat} DESC, matches DESC, name ASC LIMIT ?",
                        (*args, limit),
                    ).fetchall()
                    self._send_json({"stat": stat, "count": len(rows), "players": [row_to_player(r, compact=True) for r in rows]})
                    return

                if path == "/api/random":
                    count = max(1, min(20, int(params.get("count", ["1"])[0])))
                    where_sql, args = build_filter_clause(params)
                    rows = conn.execute(f"SELECT * FROM players {where_sql}", args).fetchall()
                    if not rows:
                        self._send_json({"error": "No players match", "players": []}, 404)
                        return
                    picked = random.sample(rows, min(count, len(rows)))
                    self._send_json({"pool_size": len(rows), "count": len(picked), "players": [row_to_player(r, compact=True) for r in picked]})
                    return

                if path == "/api/players":
                    sort_key = (params.get("sort", ["overall"])[0]).lower()
                    col = ALLOWED_SORTS.get(sort_key, "overall")
                    order_raw = (params.get("order", ["asc" if col in ("name", "economy") else "desc"])[0]).upper()
                    order = "ASC" if order_raw == "ASC" else "DESC"
                    limit = max(1, min(1000, int(params.get("limit", ["50"])[0])))
                    offset = max(0, int(params.get("offset", ["0"])[0]))
                    where_sql, args = build_filter_clause(params)
                    total = conn.execute(f"SELECT COUNT(*) FROM players {where_sql}", args).fetchone()[0]
                    rows = conn.execute(
                        f"SELECT * FROM players {where_sql} ORDER BY {col} {order}, matches DESC, name ASC LIMIT ? OFFSET ?",
                        (*args, limit, offset),
                    ).fetchall()
                    self._send_json({
                        "total": total,
                        "limit": limit,
                        "offset": offset,
                        "count": len(rows),
                        "players": [row_to_player(r, compact=True) for r in rows],
                    })
                    return

                if path.startswith("/api/players/"):
                    pid = path.split("/api/players/", 1)[1].strip()
                    row = conn.execute("SELECT * FROM players WHERE id = ?", (pid,)).fetchone()
                    if not row:
                        self._send_json({"error": "Player not found"}, 404)
                        return
                    player = row_to_player(row, compact=False)
                    s_rows = conn.execute("SELECT * FROM player_seasons WHERE player_id = ? ORDER BY season ASC", (pid,)).fetchall()
                    player["season_breakdown"] = [dict(sr) for sr in s_rows]
                    self._send_json(player)
                    return

                self._send_json({"error": f"Route '{path}' not found"}, 404)
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        try:
            body = self._read_json_body()
            with get_conn() as conn:
                # ---- REAL-TIME HEARTBEAT PING ----
                if path == "/api/ping":
                    res = record_ping(
                        conn,
                        sid=str(body.get("sid", "")),
                        view=str(body.get("view", "home")).lower(),
                        device=str(body.get("device", "desktop")).lower(),
                        is_first=bool(body.get("first", False)),
                    )
                    self._send_json(res)
                    return

                # ---- CREATE PRIVATE / BOT ROOM ----
                if path == "/api/rooms/create":
                    mode = str(body.get("mode", "private")).lower()
                    name = clean_name(body.get("player_name"), "PLAYER 1")
                    with ROOMS_LOCK:
                        cleanup_old_rooms()
                        code = gen_room_code()
                        p1 = new_player_slot(name, is_bot=False)
                        room: dict[str, Any] = {
                            "code": code,
                            "mode": mode,
                            "status": "waiting",
                            "turn": 1,
                            "first_turn": 1,
                            "players": {1: p1},
                            "used_squads": [],
                            "current_squad": None,
                            "last_pick": None,
                            "match_result": None,
                            "updated_at": time.time(),
                        }
                        if mode == "bot":
                            p2 = new_player_slot(random.choice(BOT_NAMES), is_bot=True)
                            room["players"][2] = p2
                            start_draft_toss(room)
                        ROOMS[code] = room
                        record_event(conn, "rooms_created", "rooms_bot" if mode == "bot" else "rooms_private")
                        self._send_json({
                            "code": code,
                            "player_num": 1,
                            "player_token": p1["token"],
                            "room": serialize_room(room),
                        })
                    return

                # ---- JOIN ROOM BY CODE ----
                if path == "/api/rooms/join":
                    code = str(body.get("code", "")).strip().upper()
                    name = clean_name(body.get("player_name"), "PLAYER 2")
                    with ROOMS_LOCK:
                        room = ROOMS.get(code)
                        if not room:
                            self._send_json({"error": f"Room '{code}' not found"}, 404)
                            return
                        if 2 in room["players"]:
                            self._send_json({"error": "This room is already full"}, 400)
                            return
                        if name == room["players"][1]["name"]:
                            name = f"{name} 2"
                        p2 = new_player_slot(name, is_bot=False)
                        room["players"][2] = p2
                        start_draft_toss(room)
                        room["updated_at"] = time.time()
                        if code in MATCH_QUEUE:
                            MATCH_QUEUE.remove(code)
                        self._send_json({
                            "code": code,
                            "player_num": 2,
                            "player_token": p2["token"],
                            "room": serialize_room(room),
                        })
                    return

                # ---- RANDOM MATCHMAKING QUEUE ----
                if path == "/api/rooms/matchmake":
                    name = clean_name(body.get("player_name"), "CHALLENGER")
                    caller_sid = re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("sid", "")))[:40]
                    now = time.time()
                    with ROOMS_LOCK:
                        cleanup_old_rooms()
                        # Deduplicate: if this same tab already has a live waiting room, return it!
                        if caller_sid:
                            for existing_code in list(MATCH_QUEUE):
                                er = ROOMS.get(existing_code)
                                if er and er["status"] == "waiting" and er["players"][1].get("sid") == caller_sid:
                                    er["players"][1]["last_seen"] = now
                                    er["players"][1]["name"] = name
                                    er["updated_at"] = now
                                    self._send_json({
                                        "code": existing_code,
                                        "player_num": 1,
                                        "player_token": er["players"][1]["token"],
                                        "matched": False,
                                        "room": serialize_room(er),
                                    })
                                    return

                        # Try to pair with an ACTIVELY connected waiting room (skip ghosts idle > 20s!)
                        while MATCH_QUEUE:
                            cand_code = MATCH_QUEUE.pop(0)
                            room = ROOMS.get(cand_code)
                            if not room or room["status"] != "waiting" or 2 in room["players"]:
                                continue
                            if caller_sid and room["players"][1].get("sid") == caller_sid:
                                continue
                            if now - room["players"][1].get("last_seen", 0) > 20.0:
                                ROOMS.pop(cand_code, None)
                                continue
                            if name == room["players"][1]["name"]:
                                name = f"{name} 2"
                            p2 = new_player_slot(name, is_bot=False, sid=caller_sid)
                            room["players"][2] = p2
                            start_draft_toss(room)
                            room["updated_at"] = now
                            self._send_json({
                                "code": cand_code,
                                "player_num": 2,
                                "player_token": p2["token"],
                                "matched": True,
                                "room": serialize_room(room),
                            })
                            return

                        # Otherwise create a waiting room and enqueue it
                        code = gen_room_code()
                        p1 = new_player_slot(name, is_bot=False, sid=caller_sid)
                        room = {
                            "code": code,
                            "mode": "random",
                            "status": "waiting",
                            "turn": 1,
                            "first_turn": 1,
                            "players": {1: p1},
                            "used_squads": [],
                            "current_squad": None,
                            "last_pick": None,
                            "match_result": None,
                            "updated_at": now,
                        }
                        ROOMS[code] = room
                        MATCH_QUEUE.append(code)
                        record_event(conn, "rooms_created", "rooms_random")
                        self._send_json({
                            "code": code,
                            "player_num": 1,
                            "player_token": p1["token"],
                            "matched": False,
                            "room": serialize_room(room),
                        })
                    return

                # ---- ROOM ACTIONS (/api/rooms/{code}/{action}) ----
                m = re.match(r"^/api/rooms/([A-Z0-9]+)/([a-z-]+)$", path)
                if m:
                    code, action = m.group(1), m.group(2)
                    token = str(body.get("player_token", ""))
                    with ROOMS_LOCK:
                        room = ROOMS.get(code)
                        if not room:
                            self._send_json({"error": "Room not found"}, 404)
                            return
                        pnum = find_player_slot_num(room, token)
                        if pnum is None:
                            self._send_json({"error": "Invalid player token"}, 403)
                            return
                        me = room["players"][pnum]
                        me["last_seen"] = time.time()

                        if action == "leave":
                            if room["status"] == "waiting":
                                ROOMS.pop(code, None)
                                if code in MATCH_QUEUE:
                                    MATCH_QUEUE.remove(code)
                            else:
                                me["last_seen"] = 0.0
                            self._send_json({"ok": True})
                            return

                        if action == "takeover-bot":
                            opp_num = 2 if pnum == 1 else 1
                            opp = room["players"].get(opp_num)
                            if not opp:
                                self._send_json({"error": "No opponent yet"}, 400)
                                return
                            idle = time.time() - opp.get("last_seen", 0.0)
                            if not opp["is_bot"] and idle < 20.0:
                                self._send_json({"error": "Opponent is still active"}, 409)
                                return
                            opp["is_bot"] = True
                            if "BOT" not in opp["name"]:
                                opp["name"] = f"{opp['name'][:12]} BOT"
                            # Immediately advance whatever the abandoned opponent was stalling!
                            t = room.get("toss")
                            if room["status"] in ("draft_toss", "toss") and t:
                                if t["winner"] is None and t["caller"] == opp_num:
                                    call_val = random.choice(["heads", "tails"])
                                    coin = random.choice(["heads", "tails"])
                                    winner = opp_num if coin == call_val else pnum
                                    t["call"] = call_val
                                    t["coin"] = coin
                                    t["winner"] = winner
                                if t["winner"] == opp_num and not t.get("choice"):
                                    if room["status"] == "draft_toss":
                                        bot_choice = random.choice(["first", "second"])
                                        first_turn = opp_num if bot_choice == "first" else pnum
                                        first_name = room["players"][first_turn]["name"]
                                        t["choice"] = bot_choice
                                        room["first_turn"] = first_turn
                                        room["turn"] = first_turn
                                        room["draft_toss"] = dict(t)
                                        room["draft_toss_text"] = (
                                            f"{opp['name']} won the draft toss ({t['coin'].upper()}) and elected to spin {bot_choice} "
                                            f"({first_name} drafts #1)"
                                        )
                                        room["toss"] = None
                                        room["status"] = "drafting"
                                        if room["turn"] == opp_num:
                                            bot_take_turn(conn, room)
                                    else:
                                        bot_choice = random.choice(["bat", "bowl"])
                                        t["choice"] = bot_choice
                                        bat_first = opp_num if bot_choice == "bat" else pnum
                                        p1r = room["players"][1]
                                        p2r = room["players"][2]
                                        room["status"] = "completed"
                                        room["match_result"] = run_h2h_match(
                                            p1r["name"], p1r["slots"], p1r["captain_id"],
                                            p2r["name"], p2r["slots"], p2r["captain_id"],
                                            max_overs=20,
                                            bat_first=bat_first,
                                            toss_winner=opp_num,
                                            toss_text=f"{opp['name']} won the toss ({t['coin'].upper()}) and elected to {bot_choice} first",
                                            venue=room.get("venue"),
                                        )
                                        record_event(
                                            conn,
                                            "matches_completed",
                                            *(["super_overs"] if room["match_result"].get("super_over") else []),
                                        )
                            elif room["status"] == "drafting" and room["turn"] == opp_num:
                                bot_take_turn(conn, room)
                            room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if action == "add-bot":
                            if room["mode"] == "random":
                                self._send_json({"error": "Random matchmaking only starts when 2 real players join. Use Practice vs AI Bot from Home instead."}, 400)
                                return
                            if 2 in room["players"]:
                                self._send_json(serialize_room(room))
                                return
                            room["players"][2] = new_player_slot(random.choice(BOT_NAMES), is_bot=True)
                            room["mode"] = "bot"
                            start_draft_toss(room)
                            room["updated_at"] = time.time()
                            if code in MATCH_QUEUE:
                                MATCH_QUEUE.remove(code)
                            self._send_json(serialize_room(room))
                            return

                        if action == "captain":
                            cap_id = str(body.get("captain_id", ""))
                            if any(x and x["id"] == cap_id for x in me["slots"]):
                                me["captain_id"] = cap_id
                                room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if action == "rematch":
                            p1 = room["players"][1]
                            p2 = room["players"].get(2)
                            for pd in (p1, p2):
                                if pd:
                                    pd["slots"] = [None] * 11
                                    pd["captain_id"] = None
                                    pd["rerolls_left"] = 1
                            room["used_squads"] = []
                            room["current_squad"] = None
                            room["last_pick"] = None
                            room["match_result"] = None
                            if p2:
                                start_draft_toss(room)
                            else:
                                room["status"] = "waiting"
                                room["toss"] = None
                                room["draft_toss"] = None
                                room["draft_toss_text"] = None
                            room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if action == "toss-call":
                            if 2 not in room["players"]:
                                self._send_json({"error": "Waiting for Player 2 to join!"}, 400)
                                return
                            if room["status"] not in ("draft_toss", "toss") or not room.get("toss"):
                                self._send_json({"error": "Not in toss phase"}, 400)
                                return
                            t = room["toss"]
                            if t["winner"] is not None:
                                self._send_json(serialize_room(room))
                                return
                            if pnum != t["caller"]:
                                self._send_json({"error": "Waiting for toss caller"}, 409)
                                return
                            call_val = str(body.get("call", "")).lower()
                            if call_val not in ("heads", "tails"):
                                self._send_json({"error": "call must be 'heads' or 'tails'"}, 400)
                                return
                            coin = random.choice(["heads", "tails"])
                            winner = t["caller"] if coin == call_val else (2 if t["caller"] == 1 else 1)
                            t["call"] = call_val
                            t["coin"] = coin
                            t["winner"] = winner
                            room["updated_at"] = time.time()

                            # If bot won the toss, bot picks automatically!
                            if room["players"][winner]["is_bot"]:
                                other = 1 if winner == 2 else 2
                                w_name = room["players"][winner]["name"]
                                if room["status"] == "draft_toss":
                                    bot_choice = random.choice(["first", "second"])
                                    first_turn = winner if bot_choice == "first" else other
                                    first_name = room["players"][first_turn]["name"]
                                    t["choice"] = bot_choice
                                    room["first_turn"] = first_turn
                                    room["turn"] = first_turn
                                    room["draft_toss"] = dict(t)
                                    room["draft_toss_text"] = (
                                        f"{w_name} won the draft toss ({coin.upper()}) and elected to spin {bot_choice} "
                                        f"({first_name} drafts #1)"
                                    )
                                    room["toss"] = None
                                    room["status"] = "drafting"
                                    if room["players"][room["turn"]]["is_bot"]:
                                        bot_take_turn(conn, room)
                                else:
                                    bot_choice = random.choice(["bat", "bowl"])
                                    t["choice"] = bot_choice
                                    bat_first = winner if bot_choice == "bat" else other
                                    p1 = room["players"][1]
                                    p2 = room["players"][2]
                                    room["status"] = "completed"
                                    room["match_result"] = run_h2h_match(
                                        p1["name"], p1["slots"], p1["captain_id"],
                                        p2["name"], p2["slots"], p2["captain_id"],
                                        max_overs=20,
                                        bat_first=bat_first,
                                        toss_winner=winner,
                                        toss_text=f"{w_name} won the toss ({coin.upper()}) and elected to {bot_choice} first",
                                        venue=room.get("venue"),
                                    )
                                    record_event(
                                        conn,
                                        "matches_completed",
                                        *(["super_overs"] if room["match_result"].get("super_over") else []),
                                    )
                            self._send_json(serialize_room(room))
                            return

                        if action == "toss-choose":
                            if room["status"] not in ("draft_toss", "toss") or not room.get("toss"):
                                self._send_json({"error": "Not in toss phase"}, 400)
                                return
                            t = room["toss"]
                            if t["winner"] is None:
                                self._send_json({"error": "Flip the coin first"}, 400)
                                return
                            if pnum != t["winner"]:
                                self._send_json({"error": "Only the toss winner can choose"}, 409)
                                return
                            choice = str(body.get("choice", "")).lower()
                            other = 1 if pnum == 2 else 2
                            w_name = room["players"][pnum]["name"]

                            if room["status"] == "draft_toss":
                                if choice not in ("first", "second"):
                                    self._send_json({"error": "choice must be 'first' or 'second'"}, 400)
                                    return
                                first_turn = pnum if choice == "first" else other
                                first_name = room["players"][first_turn]["name"]
                                t["choice"] = choice
                                room["first_turn"] = first_turn
                                room["turn"] = first_turn
                                room["draft_toss"] = dict(t)
                                room["draft_toss_text"] = (
                                    f"{w_name} won the draft toss ({t['coin'].upper()}) and elected to spin {choice} "
                                    f"({first_name} drafts #1)"
                                )
                                room["toss"] = None
                                room["status"] = "drafting"
                                room["updated_at"] = time.time()
                                if room["players"][room["turn"]]["is_bot"]:
                                    bot_take_turn(conn, room)
                                self._send_json(serialize_room(room))
                                return

                            if choice not in ("bat", "bowl"):
                                self._send_json({"error": "choice must be 'bat' or 'bowl'"}, 400)
                                return
                            t["choice"] = choice
                            bat_first = pnum if choice == "bat" else other
                            p1 = room["players"][1]
                            p2 = room["players"][2]
                            room["status"] = "completed"
                            room["match_result"] = run_h2h_match(
                                p1["name"], p1["slots"], p1["captain_id"],
                                p2["name"], p2["slots"], p2["captain_id"],
                                max_overs=20,
                                bat_first=bat_first,
                                toss_winner=pnum,
                                toss_text=f"{w_name} won the toss ({t['coin'].upper()}) and elected to {choice} first",
                                venue=room.get("venue"),
                            )
                            record_event(
                                conn,
                                "matches_completed",
                                *(["super_overs"] if room["match_result"].get("super_over") else []),
                            )
                            room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if room["status"] != "drafting":
                            self._send_json({"error": "Draft is not active"}, 400)
                            return

                        if 2 not in room["players"]:
                            self._send_json({"error": "Waiting for Player 2 to join!"}, 400)
                            return

                        if room["turn"] != pnum:
                            self._send_json({"error": "Not your turn!"}, 409)
                            return

                        if action == "spin":
                            if room["current_squad"]:
                                self._send_json(serialize_room(room))
                                return
                            empty_cnt = sum(1 for x in me["slots"] if x is None)
                            has_wk = any(x and x.get("is_wicketkeeper") for x in me["slots"])
                            os_cnt = sum(1 for x in me["slots"] if x and x.get("is_overseas"))
                            sq = spin_squad(conn, room_drafted_ids(room), set(room["used_squads"]), need_wk=(not has_wk and empty_cnt <= 3), need_indian=(os_cnt >= 4))
                            room["used_squads"].append(sq["squad_key"])
                            room["current_squad"] = sq
                            room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if action == "reroll":
                            if me["rerolls_left"] <= 0:
                                self._send_json({"error": "No re-rolls left"}, 400)
                                return
                            me["rerolls_left"] -= 1
                            empty_cnt = sum(1 for x in me["slots"] if x is None)
                            has_wk = any(x and x.get("is_wicketkeeper") for x in me["slots"])
                            os_cnt = sum(1 for x in me["slots"] if x and x.get("is_overseas"))
                            sq = spin_squad(conn, room_drafted_ids(room), set(room["used_squads"]), need_wk=(not has_wk and empty_cnt <= 3), need_indian=(os_cnt >= 4))
                            room["used_squads"].append(sq["squad_key"])
                            room["current_squad"] = sq
                            room["updated_at"] = time.time()
                            self._send_json(serialize_room(room))
                            return

                        if action == "pick":
                            sq = room["current_squad"]
                            if not sq:
                                self._send_json({"error": "Spin a squad first"}, 400)
                                return
                            pid = str(body.get("player_id", ""))
                            slot_num = int(body.get("slot", 0))
                            if slot_num < 1 or slot_num > 11 or me["slots"][slot_num - 1] is not None:
                                self._send_json({"error": "Invalid or occupied batting slot"}, 400)
                                return
                            picked = next((p for p in sq["players"] if p["id"] == pid and not p.get("already_drafted")), None)
                            if not picked:
                                self._send_json({"error": "Player unavailable in current squad"}, 400)
                                return
                            if pid in room_drafted_ids(room):
                                self._send_json({"error": "Player already drafted"}, 400)
                                return

                            # Enforce authentic IPL limit: MAX 4 overseas (foreign) players per XI
                            os_before = sum(1 for x in me["slots"] if x and x.get("is_overseas"))
                            if picked.get("is_overseas") and os_before >= 4:
                                self._send_json({"error": "Overseas limit reached! Max 4 foreign players allowed per XI."}, 400)
                                return

                            # Enforce mandatory Wicketkeeper (WK) on the final slot if an eligible one is available
                            empty_before = sum(1 for x in me["slots"] if x is None)
                            has_wk_before = any(x and x.get("is_wicketkeeper") for x in me["slots"])
                            sq_has_wk = any(
                                p.get("is_wicketkeeper")
                                and not p.get("already_drafted")
                                and p["id"] not in room_drafted_ids(room)
                                and (not p.get("is_overseas") or os_before < 4)
                                for p in sq["players"]
                            )
                            if empty_before == 1 and not has_wk_before and sq_has_wk and not picked.get("is_wicketkeeper"):
                                self._send_json({"error": "You must pick a Wicketkeeper (WK) for your final slot!"}, 400)
                                return

                            me["slots"][slot_num - 1] = picked
                            if not me["captain_id"] and (picked["role"] != "Bowler" or sum(1 for x in me["slots"] if x) >= 9):
                                me["captain_id"] = picked["id"]
                            room["last_pick"] = {
                                "by": pnum,
                                "by_name": me["name"],
                                "player_name": picked["name"],
                                "slot": slot_num,
                                "team_code": picked["squad_team_code"],
                                "season": picked["squad_season"],
                            }
                            room["current_squad"] = None
                            other = 1 if pnum == 2 else 2
                            if any(x is None for x in room["players"][other]["slots"]):
                                room["turn"] = other
                            room["updated_at"] = time.time()
                            maybe_finish_match(room)
                            if room["status"] == "drafting" and room["players"][room["turn"]]["is_bot"]:
                                bot_take_turn(conn, room)
                            self._send_json(serialize_room(room))
                            return

                    self._send_json({"error": "Unknown room action"}, 404)
                    return

                # ---- STANDALONE 1v1 SIMULATION (for Local Pass & Play mode) ----
                if path == "/api/simulate-h2h":
                    p1_name = clean_name(body.get("p1_name"), "PLAYER 1")
                    p2_name = clean_name(body.get("p2_name"), "PLAYER 2")
                    p1_xi = body.get("p1_xi")
                    p2_xi = body.get("p2_xi")
                    if not isinstance(p1_xi, list) or not isinstance(p2_xi, list) or not p1_xi or not p2_xi:
                        self._send_json({"error": "p1_xi and p2_xi must be non-empty arrays"}, 400)
                        return

                    # Support passing either full player objects or IDs
                    def hydrate(arr: list[Any]) -> list[dict[str, Any]]:
                        out = []
                        for item in arr:
                            if isinstance(item, dict) and "ratings" in item:
                                out.append(item)
                            else:
                                pid = item["id"] if isinstance(item, dict) else str(item)
                                row = conn.execute("SELECT * FROM players WHERE id = ?", (pid,)).fetchone()
                                if row:
                                    out.append(row_to_player(row, compact=True))
                        return out

                    h1 = hydrate(p1_xi)
                    h2 = hydrate(p2_xi)
                    seed = int(body["seed"]) if body.get("seed") is not None else None
                    req_venue = pick_venue(str(body.get("venue_id"))) if body.get("venue_id") else pick_venue()
                    result = run_h2h_match(
                        p1_name, h1, body.get("p1_captain_id"),
                        p2_name, h2, body.get("p2_captain_id"),
                        max_overs=int(body.get("overs", 20)),
                        seed=seed,
                        bat_first=int(body["bat_first"]) if body.get("bat_first") in (1, 2) else None,
                        toss_text=str(body["toss_text"]) if body.get("toss_text") else None,
                        venue=req_venue,
                    )
                    record_event(
                        conn,
                        "local_matches",
                        "matches_completed",
                        *(["super_overs"] if result.get("super_over") else []),
                    )
                    self._send_json(result)
                    return

            self._send_json({"error": f"Route '{path}' not found"}, 404)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body"}, 400)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[API] {self.address_string()} - {format % args}")


def main() -> None:
    env_port = os.environ.get("PORT")
    default_host = os.environ.get("HOST", "0.0.0.0" if env_port else "127.0.0.1")
    default_port = int(env_port) if env_port else 8000

    parser = argparse.ArgumentParser(description="SquadX · 1v1 XI multiplayer server")
    parser.add_argument("--host", default=default_host, help=f"Host to bind (default: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"Port to bind (default: {default_port})")
    args = parser.parse_args()

    if not DB_PATH.exists():
        raise FileNotFoundError(f"{DB_PATH} not found. Run 'python3 build_db.py' first.")

    with get_conn() as conn:
        init_analytics(conn)

    server = ThreadingHTTPServer((args.host, args.port), IPLHandler)
    print(f"SquadX running on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
