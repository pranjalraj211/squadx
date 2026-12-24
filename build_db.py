#!/usr/bin/env python3
"""
Build SQLite database + JSON/CSV exports for the IPL Chase 250 backend
from official Cricsheet IPL ball-by-ball JSON data (2008-2026).

Produces:
  - data/ipl_players.db
  - data/players.json
  - data/players.csv
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
ZIP_PATH = DATA_DIR / "ipl_json.zip"
PEOPLE_CSV = DATA_DIR / "people.csv"
DB_PATH = DATA_DIR / "ipl_players.db"
JSON_PATH = DATA_DIR / "players.json"
CSV_PATH = DATA_DIR / "players.csv"

BOWLER_WICKET_KINDS = {
    "bowled",
    "caught",
    "caught and bowled",
    "lbw",
    "stumped",
    "hit wicket",
}

TEAM_RENAMES = {
    "Delhi Daredevils": "Delhi Capitals",
    "Kings XI Punjab": "Punjab Kings",
    "Royal Challengers Bangalore": "Royal Challengers Bengaluru",
    "Rising Pune Supergiants": "Rising Pune Supergiant",
}


def normalize_season(raw: Any) -> int:
    s = str(raw).strip()
    if s == "2007/08":
        return 2008
    if s == "2009/10":
        return 2010
    if s == "2020/21":
        return 2020
    return int(s.split("/")[0])


def normalize_team(name: str) -> str:
    return TEAM_RENAMES.get(name, name)


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def load_people_registry() -> dict[str, dict[str, str]]:
    registry: dict[str, dict[str, str]] = {}
    if not PEOPLE_CSV.exists():
        return registry
    with PEOPLE_CSV.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            pid = (row.get("identifier") or "").strip()
            if pid:
                registry[pid] = {
                    "name": (row.get("name") or "").strip(),
                    "unique_name": (row.get("unique_name") or "").strip(),
                    "cricinfo_id": (row.get("key_cricinfo") or "").strip(),
                    "cricbuzz_id": (row.get("key_cricbuzz") or "").strip(),
                    "bcci_id": (row.get("key_bcci") or "").strip(),
                }
    return registry


def new_player_bucket(pid: str, name: str) -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "matches": set(),
        "teams": set(),
        "team_history": [],  # (season, date, team)
        "seasons": set(),
        "player_of_match": 0,
        "stumpings_effected": 0,
        # Batting
        "bat_innings": set(),
        "runs": 0,
        "balls_faced": 0,
        "outs": 0,
        "fours": 0,
        "sixes": 0,
        "bat_dots": 0,
        "highest_score": 0,
        "highest_not_out": False,
        "thirties": 0,
        "fifties": 0,
        "hundreds": 0,
        # Batting phases
        "pp_runs": 0,
        "pp_balls": 0,
        "mid_runs": 0,
        "mid_balls": 0,
        "death_runs": 0,
        "death_balls": 0,
        "death_fours": 0,
        "death_sixes": 0,
        # Bowling
        "bowl_innings": set(),
        "bowl_legal_balls": 0,
        "bowl_runs": 0,
        "wickets": 0,
        "bowl_dots": 0,
        "wides_conceded": 0,
        "noballs_conceded": 0,
        "four_wickets": 0,
        "five_wickets": 0,
        "best_bowl_wkts": 0,
        "best_bowl_runs": 999,
        # Bowling phases
        "bowl_pp_balls": 0,
        "bowl_pp_runs": 0,
        "bowl_pp_wkts": 0,
        "bowl_death_balls": 0,
        "bowl_death_runs": 0,
        "bowl_death_wkts": 0,
        # Era-weighted expected runs (for fair era-adjusted comparisons)
        "expected_bowl_runs": 0.0,
        "expected_bat_runs": 0.0,
        # Season breakdown
        "by_season": defaultdict(
            lambda: {
                "matches": set(),
                "teams": set(),
                "bat_innings": set(),
                "runs": 0,
                "balls_faced": 0,
                "outs": 0,
                "fours": 0,
                "sixes": 0,
                "highest_score": 0,
                "bowl_legal_balls": 0,
                "bowl_runs": 0,
                "wickets": 0,
                "bowl_dots": 0,
            }
        ),
    }


def parse_archive() -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, float]], dict[str, Any]]:
    # Pass 1: compute league baseline run rate per season (for era-adjusted ratings)
    season_league = defaultdict(lambda: {"runs": 0, "legal_balls": 0, "bat_runs": 0, "bat_balls": 0, "matches": 0})
    all_matches = []
    min_date = "9999-99-99"
    max_date = "0000-00-00"

    with zipfile.ZipFile(ZIP_PATH) as z:
        json_names = sorted(n for n in z.namelist() if n.endswith(".json"))
        for fname in json_names:
            match_id = Path(fname).stem
            data = json.loads(z.read(fname))
            info = data["info"]
            season = normalize_season(info.get("season", 0))
            dates = info.get("dates", [])
            match_date = min(dates) if dates else ""
            if match_date:
                min_date = min(min_date, match_date)
                max_date = max(max_date, match_date)

            season_league[season]["matches"] += 1
            for inn in data.get("innings", []):
                if inn.get("super_over"):
                    continue
                for ov in inn.get("overs", []):
                    for deliv in ov.get("deliveries", []):
                        extras = deliv.get("extras", {})
                        wides = int(extras.get("wides", 0))
                        noballs = int(extras.get("noballs", 0))
                        runs = deliv.get("runs", {})
                        batter_runs = int(runs.get("batter", 0))
                        bowler_runs = batter_runs + wides + noballs
                        if wides == 0 and noballs == 0:
                            season_league[season]["legal_balls"] += 1
                        season_league[season]["runs"] += bowler_runs
                        if wides == 0:
                            season_league[season]["bat_balls"] += 1
                            season_league[season]["bat_runs"] += batter_runs

            all_matches.append((match_id, season, match_date, data))

    league_rates: dict[int, dict[str, float]] = {}
    for s, st in season_league.items():
        rpo = (st["runs"] / st["legal_balls"] * 6.0) if st["legal_balls"] else 8.0
        rpb = (st["bat_runs"] / st["bat_balls"]) if st["bat_balls"] else 1.3
        league_rates[s] = {
            "matches": st["matches"],
            "rpo": rpo,
            "rpb": rpb,
        }

    # Pass 2: aggregate player career & season statistics
    players: dict[str, dict[str, Any]] = {}

    def ensure_player(pid: str, name: str) -> dict[str, Any]:
        if pid not in players:
            players[pid] = new_player_bucket(pid, name)
        return players[pid]

    for match_id, season, match_date, data in all_matches:
        info = data["info"]
        reg = info.get("registry", {}).get("people", {})
        s_rpo = league_rates[season]["rpo"]
        s_rpb = league_rates[season]["rpb"]

        # Register all players listed in the match squad / playing XI
        for raw_team, plist in info.get("players", {}).items():
            team = normalize_team(raw_team)
            for pname in plist:
                pid = reg[pname]
                p = ensure_player(pid, pname)
                p["matches"].add(match_id)
                p["teams"].add(team)
                p["team_history"].append((season, match_date, team))
                p["seasons"].add(season)
                ps = p["by_season"][season]
                ps["matches"].add(match_id)
                ps["teams"].add(team)

        # Player of the match awards
        for pom in info.get("player_of_match", []):
            if pom in reg:
                pid = reg[pom]
                if pid in players:
                    players[pid]["player_of_match"] += 1

        # Track per-match batting & bowling figures for milestones
        match_bat_runs: dict[str, int] = defaultdict(int)
        match_bat_out: dict[str, bool] = defaultdict(bool)
        match_bat_faced: dict[str, int] = defaultdict(int)
        match_bowl_wkts: dict[str, int] = defaultdict(int)
        match_bowl_runs: dict[str, int] = defaultdict(int)
        match_bowl_balls: dict[str, int] = defaultdict(int)

        for inn_idx, inn in enumerate(data.get("innings", [])):
            if inn.get("super_over"):
                continue
            inn_key = f"{match_id}_{inn_idx}"

            for ov in inn.get("overs", []):
                over_num = int(ov.get("over", 0))
                is_pp = over_num < 6
                is_mid = 6 <= over_num < 15
                is_death = over_num >= 15

                for deliv in ov.get("deliveries", []):
                    batter_name = deliv["batter"]
                    bowler_name = deliv["bowler"]
                    non_striker_name = deliv.get("non_striker")
                    batter_id = reg[batter_name]
                    bowler_id = reg[bowler_name]

                    bp = ensure_player(batter_id, batter_name)
                    wp = ensure_player(bowler_id, bowler_name)
                    bps = bp["by_season"][season]
                    wps = wp["by_season"][season]

                    extras = deliv.get("extras", {})
                    wides = int(extras.get("wides", 0))
                    noballs = int(extras.get("noballs", 0))
                    runs = deliv.get("runs", {})
                    batter_runs = int(runs.get("batter", 0))
                    non_boundary = bool(deliv.get("non_boundary", False))
                    bowler_runs = batter_runs + wides + noballs
                    is_legal_bowl = (wides == 0 and noballs == 0)
                    is_ball_faced = (wides == 0)

                    # Batter stats
                    bp["bat_innings"].add(inn_key)
                    bps["bat_innings"].add(inn_key)
                    if is_ball_faced:
                        bp["balls_faced"] += 1
                        bps["balls_faced"] += 1
                        match_bat_faced[batter_id] += 1
                        bp["expected_bat_runs"] += s_rpb
                        if batter_runs == 0:
                            bp["bat_dots"] += 1
                        if is_pp:
                            bp["pp_balls"] += 1
                        elif is_mid:
                            bp["mid_balls"] += 1
                        elif is_death:
                            bp["death_balls"] += 1

                    bp["runs"] += batter_runs
                    bps["runs"] += batter_runs
                    match_bat_runs[batter_id] += batter_runs

                    if is_pp:
                        bp["pp_runs"] += batter_runs
                    elif is_mid:
                        bp["mid_runs"] += batter_runs
                    elif is_death:
                        bp["death_runs"] += batter_runs

                    if batter_runs == 4 and not non_boundary:
                        bp["fours"] += 1
                        bps["fours"] += 1
                        if is_death:
                            bp["death_fours"] += 1
                    elif batter_runs == 6 and not non_boundary:
                        bp["sixes"] += 1
                        bps["sixes"] += 1
                        if is_death:
                            bp["death_sixes"] += 1

                    # Ensure non-striker has innings counted if they appeared
                    if non_striker_name and non_striker_name in reg:
                        ns_id = reg[non_striker_name]
                        nsp = ensure_player(ns_id, non_striker_name)
                        nsp["bat_innings"].add(inn_key)
                        nsp["by_season"][season]["bat_innings"].add(inn_key)

                    # Bowler stats
                    wp["bowl_innings"].add(inn_key)
                    wp["bowl_runs"] += bowler_runs
                    wps["bowl_runs"] += bowler_runs
                    match_bowl_runs[bowler_id] += bowler_runs
                    wp["wides_conceded"] += wides
                    wp["noballs_conceded"] += noballs

                    if is_legal_bowl:
                        wp["bowl_legal_balls"] += 1
                        wps["bowl_legal_balls"] += 1
                        match_bowl_balls[bowler_id] += 1
                        wp["expected_bowl_runs"] += s_rpo / 6.0
                        if bowler_runs == 0:
                            wp["bowl_dots"] += 1
                            wps["bowl_dots"] += 1
                        if is_pp:
                            wp["bowl_pp_balls"] += 1
                        elif is_death:
                            wp["bowl_death_balls"] += 1

                    if is_pp:
                        wp["bowl_pp_runs"] += bowler_runs
                    elif is_death:
                        wp["bowl_death_runs"] += bowler_runs

                    # Wickets
                    for w in deliv.get("wickets", []):
                        kind = (w.get("kind") or "").lower()
                        po_name = w.get("player_out")
                        if po_name and po_name in reg and kind not in ("retired hurt",):
                            po_id = reg[po_name]
                            out_p = ensure_player(po_id, po_name)
                            out_p["outs"] += 1
                            out_p["by_season"][season]["outs"] += 1
                            match_bat_out[po_id] = True
                        if kind in BOWLER_WICKET_KINDS:
                            wp["wickets"] += 1
                            wps["wickets"] += 1
                            match_bowl_wkts[bowler_id] += 1
                            if is_pp:
                                wp["bowl_pp_wkts"] += 1
                            elif is_death:
                                wp["bowl_death_wkts"] += 1
                        if kind == "stumped":
                            for f in w.get("fielders", []):
                                fn = f.get("name")
                                if fn and fn in reg:
                                    players[reg[fn]]["stumpings_effected"] += 1

        # Apply match-level batting milestones
        for pid, r in match_bat_runs.items():
            p = players[pid]
            not_out = not match_bat_out[pid]
            if r > p["highest_score"] or (r == p["highest_score"] and not_out and not p["highest_not_out"]):
                p["highest_score"] = r
                p["highest_not_out"] = not_out
            ps = p["by_season"][season]
            if r > ps["highest_score"]:
                ps["highest_score"] = r
            if r >= 100:
                p["hundreds"] += 1
            elif r >= 50:
                p["fifties"] += 1
            elif r >= 30:
                p["thirties"] += 1

        # Apply match-level bowling milestones
        for pid, wkts in match_bowl_wkts.items():
            p = players[pid]
            runs_c = match_bowl_runs[pid]
            if wkts >= 5:
                p["five_wickets"] += 1
            elif wkts >= 4:
                p["four_wickets"] += 1
            if wkts > p["best_bowl_wkts"] or (wkts == p["best_bowl_wkts"] and runs_c < p["best_bowl_runs"]):
                p["best_bowl_wkts"] = wkts
                p["best_bowl_runs"] = runs_c

    meta = {
        "total_matches": len(all_matches),
        "date_start": min_date,
        "date_end": max_date,
        "seasons": sorted(league_rates.keys()),
        "league_rates": {str(k): v for k, v in sorted(league_rates.items())},
        "source": "Cricsheet IPL Ball-by-Ball JSON Dataset (2008-2026)",
    }
    return players, league_rates, meta


def compute_ratings(p: dict[str, Any]) -> dict[str, Any]:
    """
    Compute fair, calibrated 1-99 ratings for Batting, Power, and Bowling
    using Bayesian shrinkage toward replacement-level baselines plus era-adjustment.
    """
    runs = p["runs"]
    balls = p["balls_faced"]
    outs = p["outs"]
    fours = p["fours"]
    sixes = p["sixes"]
    bat_dots = p["bat_dots"]
    bat_inn = len(p["bat_innings"])
    death_runs = p["death_runs"]
    death_balls = p["death_balls"]
    death_sixes = p["death_sixes"]
    expected_bat_runs = p["expected_bat_runs"]

    bowl_balls = p["bowl_legal_balls"]
    bowl_runs = p["bowl_runs"]
    wickets = p["wickets"]
    bowl_dots = p["bowl_dots"]
    expected_bowl_runs = p["expected_bowl_runs"]
    bowl_inn = len(p["bowl_innings"])

    # Raw batting metrics
    raw_avg = (runs / outs) if outs > 0 else (runs * 1.0)
    raw_sr = (runs / balls * 100.0) if balls > 0 else 0.0
    raw_bndry_pct = ((fours + sixes) / balls * 100.0) if balls > 0 else 0.0
    raw_six_pct = (sixes / balls * 100.0) if balls > 0 else 0.0
    raw_bndry_rpb = ((4 * fours + 6 * sixes) / balls) if balls > 0 else 0.0
    raw_bat_dot_pct = (bat_dots / balls * 100.0) if balls > 0 else 0.0
    death_sr = (death_runs / death_balls * 100.0) if death_balls > 0 else 0.0

    # --- 1. BATTING RATING (overall quality, consistency, era-adjusted efficiency, volume) ---
    if balls == 0:
        batting_score = 18.0
    else:
        # Smoothed batting average (prior = 14.0 over 10 outs so small samples stay realistic)
        eff_avg = (runs + 14.0 * 10.0) / (outs + 10.0)
        # Era-adjusted strike rate (ratio to season average SR, centered around 132)
        exp_sr = (expected_bat_runs / balls * 100.0) if balls > 0 else 132.0
        era_sr = (raw_sr / exp_sr) * 132.0 if exp_sr > 0 else raw_sr
        # Smoothed era-adjusted SR (prior = 102 over 140 balls)
        eff_sr = (era_sr * balls + 102.0 * 140.0) / (balls + 140.0)
        # Consistency: 30+ / 50+ / 100+ rate per innings with smoothing
        milestone_pts = p["hundreds"] * 3.0 + p["fifties"] * 1.5 + p["thirties"] * 0.6
        eff_milestone = (milestone_pts + 0.0) / (bat_inn + 10.0)

        # Component scores (scaled roughly 0..1)
        avg_comp = clamp((eff_avg - 8.0) / 32.0, 0.0, 1.20)
        sr_comp = clamp((eff_sr - 90.0) / 56.0, 0.0, 1.20)
        cons_comp = clamp(eff_milestone / 0.78, 0.0, 1.15)
        # Volume bonus rewards proven run-scorers without shutting out stars with ~400+ balls
        vol_comp = clamp(math.log10(runs + 1) / math.log10(5500), 0.0, 1.08)

        bat_raw = 0.40 * avg_comp + 0.24 * sr_comp + 0.14 * cons_comp + 0.22 * vol_comp
        # Map cleanly onto FIFA-style 18..98 scale (legends hit 90-97, good batters 75-89)
        batting_score = 18.0 + 84.0 * bat_raw
        if batting_score > 91:
            batting_score = 91 + (batting_score - 91) * 0.58

    batting = int(round(clamp(batting_score, 15, 97)))

    # --- 2. POWER RATING (strike rate, sixes, boundaries, death-overs explosiveness) ---
    if balls == 0:
        power_score = 15.0
    else:
        exp_sr = (expected_bat_runs / balls * 100.0) if balls > 0 else 132.0
        era_sr = (raw_sr / exp_sr) * 136.0 if exp_sr > 0 else raw_sr
        # Blend raw SR (60%) and era-adjusted SR (40%) so classic & modern power hitters both shine
        blend_sr = 0.60 * raw_sr + 0.40 * era_sr

        # Priors tuned to reward genuine hitters while filtering 2-ball cameos
        k_sr = 130.0
        k_bndry = 130.0
        k_six = 145.0
        eff_pwr_sr = (blend_sr * balls + 100.0 * k_sr) / (balls + k_sr)
        eff_bndry_pct = (raw_bndry_pct * balls + 10.0 * k_bndry) / (balls + k_bndry)
        eff_six_pct = (raw_six_pct * balls + 2.4 * k_six) / (balls + k_six)
        eff_bndry_rpb = (raw_bndry_rpb * balls + 0.48 * k_bndry) / (balls + k_bndry)

        # Death-over power bonus (overs 16-20)
        eff_death_sr = (death_sr * death_balls + 135.0 * 70.0) / (death_balls + 70.0)
        death_comp = clamp((eff_death_sr - 122.0) / 70.0, 0.0, 1.20)

        sr_c = clamp((eff_pwr_sr - 92.0) / 68.0, 0.0, 1.22)
        bndry_c = clamp((eff_bndry_pct - 9.0) / 16.0, 0.0, 1.22)
        six_c = clamp((eff_six_pct - 1.8) / 8.5, 0.0, 1.25)
        brpb_c = clamp((eff_bndry_rpb - 0.42) / 0.78, 0.0, 1.22)
        # Six-volume credit so serial six-hitters (Gayle, Russell, Rohit, Pollard, Dhoni, Kohli, Pooran, ABD) stand tall
        six_vol = clamp(math.log10(sixes + 1) / math.log10(240), 0.0, 1.10)

        pwr_raw = (
            0.27 * sr_c
            + 0.22 * six_c
            + 0.14 * bndry_c
            + 0.11 * brpb_c
            + 0.11 * death_comp
            + 0.15 * six_vol
        )
        power_score = 16.0 + 89.0 * pwr_raw
        if power_score > 91:
            power_score = 91 + (power_score - 91) * 0.56

    power = int(round(clamp(power_score, 12, 98)))

    # --- 3. BOWLING RATING (era-adjusted economy, strike rate, average, dot %, volume) ---
    overs = bowl_balls / 6.0
    raw_econ = (bowl_runs / overs) if overs > 0 else 0.0
    raw_bowl_avg = (bowl_runs / wickets) if wickets > 0 else 0.0
    raw_bowl_sr = (bowl_balls / wickets) if wickets > 0 else 0.0
    raw_bowl_dot_pct = (bowl_dots / bowl_balls * 100.0) if bowl_balls > 0 else 0.0

    if bowl_balls == 0:
        bowling_score = 16.0
    else:
        # Era-adjusted economy: compare actual runs conceded to expected runs for the exact seasons bowled
        exp_econ = (expected_bowl_runs / overs) if overs > 0 else 8.2
        econ_diff = exp_econ - raw_econ  # positive is better (conceded fewer runs than era avg)
        # Smooth economy diff (prior = -1.6 RPO over 200 balls so 1-season cameos don't jump ahead of legends)
        eff_econ_diff = (econ_diff * bowl_balls + (-1.6) * 200.0) / (bowl_balls + 200.0)

        # Wickets per ball (smoothed toward replacement rate: ~1 wicket every 38 balls)
        eff_wpb = (wickets + 1.0 * (220.0 / 38.0)) / (bowl_balls + 220.0)
        eff_bowl_sr = 1.0 / eff_wpb

        # Bowling average (smoothed with prior equivalent to avg 42 over 10 wickets)
        eff_bowl_avg = (bowl_runs + 42.0 * 10.0) / (wickets + 10.0)

        # Dot ball % (smoothed toward 26% over 180 balls)
        eff_dot_pct = (raw_bowl_dot_pct * bowl_balls + 26.0 * 180.0) / (bowl_balls + 180.0)

        econ_comp = clamp((eff_econ_diff + 1.8) / 3.1, 0.0, 1.22)
        sr_b_comp = clamp((34.0 - eff_bowl_sr) / 16.5, 0.0, 1.22)
        avg_b_comp = clamp((40.0 - eff_bowl_avg) / 19.5, 0.0, 1.22)
        dot_comp = clamp((eff_dot_pct - 24.0) / 17.5, 0.0, 1.18)
        vol_b_comp = clamp(math.log10(wickets + 1) / math.log10(190), 0.0, 1.08)

        bowl_raw = (
            0.27 * econ_comp
            + 0.21 * avg_b_comp
            + 0.16 * sr_b_comp
            + 0.11 * dot_comp
            + 0.25 * vol_b_comp
        )
        bowling_score = 16.0 + 88.0 * bowl_raw
        if bowling_score > 91:
            bowling_score = 91 + (bowling_score - 91) * 0.56

    bowling = int(round(clamp(bowling_score, 12, 97)))

    # Derive role accurately from actual match usage
    if bowling >= 62 and max(batting, power) >= 62 and balls >= 150 and bowl_balls >= 180:
        role = "All-Rounder"
    elif bowl_balls >= balls * 1.15 and bowling >= max(batting, power) - 5:
        role = "Bowler"
    elif power >= batting + 5 and power >= 72:
        role = "Power Hitter"
    elif bowling >= 64 and bowl_balls >= 180 and batting < 58:
        role = "Bowler"
    else:
        role = "Batter"

    # Overall rating: reflect primary role strength without penalizing pure specialists
    # for not bowling / not batting (matches intuitive game-card OVR scales)
    best_bat = 0.60 * max(batting, power) + 0.40 * min(batting, power)
    if role == "All-Rounder":
        # All-rounders get rewarded for dual-threat versatility
        overall = int(round(clamp(0.45 * best_bat + 0.45 * bowling + 0.16 * max(batting, power, bowling), 15, 97)))
    elif role == "Bowler":
        overall = int(round(clamp(bowling + (0.04 * max(0, best_bat - 45)), 15, 97)))
    elif role == "Power Hitter":
        overall = int(round(clamp(0.60 * power + 0.40 * batting + (0.04 * max(0, bowling - 45)), 15, 97)))
    else:
        overall = int(round(clamp(0.62 * batting + 0.38 * power + (0.04 * max(0, bowling - 45)), 15, 97)))

    return {
        "batting": batting,
        "power": power,
        "bowling": bowling,
        "overall": overall,
        "role": role,
        "raw_avg": round(raw_avg, 2),
        "raw_sr": round(raw_sr, 2),
        "raw_bndry_pct": round(raw_bndry_pct, 2),
        "raw_six_pct": round(raw_six_pct, 2),
        "raw_bat_dot_pct": round(raw_bat_dot_pct, 2),
        "death_sr": round(death_sr, 2),
        "raw_econ": round(raw_econ, 2),
        "raw_bowl_avg": round(raw_bowl_avg, 2),
        "raw_bowl_sr": round(raw_bowl_sr, 2),
        "raw_bowl_dot_pct": round(raw_bowl_dot_pct, 2),
    }


def format_overs(legal_balls: int) -> float:
    return float(f"{legal_balls // 6}.{legal_balls % 6}")


def build_outputs() -> None:
    if not ZIP_PATH.exists():
        raise FileNotFoundError(f"Missing Cricsheet archive at {ZIP_PATH}")

    people = load_people_registry()
    players_raw, league_rates, meta = parse_archive()

    player_records: list[dict[str, Any]] = []
    season_records: list[dict[str, Any]] = []

    for pid, p in players_raw.items():
        ratings = compute_ratings(p)
        seasons_sorted = sorted(p["seasons"])
        teams_sorted = sorted(p["teams"])
        # Most recent franchise played for
        last_team = sorted(p["team_history"], key=lambda x: (x[0], x[1]))[-1][2] if p["team_history"] else ""
        first_season = seasons_sorted[0] if seasons_sorted else 0
        last_season = seasons_sorted[-1] if seasons_sorted else 0
        person_info = people.get(pid, {})

        best_bowling = (
            f"{p['best_bowl_wkts']}/{p['best_bowl_runs']}" if p["best_bowl_wkts"] > 0 else "-"
        )
        hs_str = f"{p['highest_score']}{'*' if p['highest_not_out'] and p['highest_score'] > 0 else ''}"

        pp_sr = round(p["pp_runs"] / p["pp_balls"] * 100.0, 2) if p["pp_balls"] else 0.0
        mid_sr = round(p["mid_runs"] / p["mid_balls"] * 100.0, 2) if p["mid_balls"] else 0.0
        bowl_pp_econ = round(p["bowl_pp_runs"] / (p["bowl_pp_balls"] / 6.0), 2) if p["bowl_pp_balls"] else 0.0
        bowl_death_econ = round(p["bowl_death_runs"] / (p["bowl_death_balls"] / 6.0), 2) if p["bowl_death_balls"] else 0.0

        rec = {
            "id": pid,
            "name": p["name"],
            "unique_name": person_info.get("unique_name") or p["name"],
            "cricinfo_id": person_info.get("cricinfo_id", ""),
            "cricbuzz_id": person_info.get("cricbuzz_id", ""),
            "role": ratings["role"],
            "is_wicketkeeper": int(p["stumpings_effected"] > 0),
            "ratings": {
                "batting": ratings["batting"],
                "power": ratings["power"],
                "bowling": ratings["bowling"],
                "overall": ratings["overall"],
            },
            "matches": len(p["matches"]),
            "player_of_match": p["player_of_match"],
            "first_season": first_season,
            "last_season": last_season,
            "seasons_count": len(seasons_sorted),
            "seasons": seasons_sorted,
            "is_active": int(last_season >= 2025),
            "last_team": last_team,
            "teams": teams_sorted,
            "batting_stats": {
                "innings": len(p["bat_innings"]),
                "runs": p["runs"],
                "balls_faced": p["balls_faced"],
                "outs": p["outs"],
                "average": ratings["raw_avg"],
                "strike_rate": ratings["raw_sr"],
                "fours": p["fours"],
                "sixes": p["sixes"],
                "boundary_pct": ratings["raw_bndry_pct"],
                "six_pct": ratings["raw_six_pct"],
                "dot_pct": ratings["raw_bat_dot_pct"],
                "highest_score": p["highest_score"],
                "highest_score_str": hs_str,
                "thirties": p["thirties"],
                "fifties": p["fifties"],
                "hundreds": p["hundreds"],
                "pp_runs": p["pp_runs"],
                "pp_balls": p["pp_balls"],
                "pp_sr": pp_sr,
                "mid_runs": p["mid_runs"],
                "mid_balls": p["mid_balls"],
                "mid_sr": mid_sr,
                "death_runs": p["death_runs"],
                "death_balls": p["death_balls"],
                "death_sr": ratings["death_sr"],
                "death_sixes": p["death_sixes"],
            },
            "bowling_stats": {
                "innings": len(p["bowl_innings"]),
                "legal_balls": p["bowl_legal_balls"],
                "overs": format_overs(p["bowl_legal_balls"]),
                "runs_conceded": p["bowl_runs"],
                "wickets": p["wickets"],
                "economy": ratings["raw_econ"],
                "average": ratings["raw_bowl_avg"],
                "strike_rate": ratings["raw_bowl_sr"],
                "dot_pct": ratings["raw_bowl_dot_pct"],
                "wides": p["wides_conceded"],
                "noballs": p["noballs_conceded"],
                "four_wickets": p["four_wickets"],
                "five_wickets": p["five_wickets"],
                "best_bowling": best_bowling,
                "pp_econ": bowl_pp_econ,
                "pp_wickets": p["bowl_pp_wkts"],
                "death_econ": bowl_death_econ,
                "death_wickets": p["bowl_death_wkts"],
            },
        }
        player_records.append(rec)

        for s, ps in sorted(p["by_season"].items()):
            sr_s = round(ps["runs"] / ps["balls_faced"] * 100.0, 2) if ps["balls_faced"] else 0.0
            avg_s = round(ps["runs"] / ps["outs"], 2) if ps["outs"] else float(ps["runs"])
            econ_s = round(ps["bowl_runs"] / (ps["bowl_legal_balls"] / 6.0), 2) if ps["bowl_legal_balls"] else 0.0
            season_records.append(
                {
                    "player_id": pid,
                    "season": s,
                    "teams": ",".join(sorted(ps["teams"])),
                    "matches": len(ps["matches"]),
                    "bat_innings": len(ps["bat_innings"]),
                    "runs": ps["runs"],
                    "balls_faced": ps["balls_faced"],
                    "outs": ps["outs"],
                    "average": avg_s,
                    "strike_rate": sr_s,
                    "fours": ps["fours"],
                    "sixes": ps["sixes"],
                    "highest_score": ps["highest_score"],
                    "bowl_legal_balls": ps["bowl_legal_balls"],
                    "overs": format_overs(ps["bowl_legal_balls"]),
                    "bowl_runs": ps["bowl_runs"],
                    "wickets": ps["wickets"],
                    "economy": econ_s,
                    "bowl_dots": ps["bowl_dots"],
                }
            )

    player_records.sort(key=lambda r: (-r["ratings"]["overall"], -r["matches"], r["name"]))
    meta["total_players"] = len(player_records)

    # Write SQLite DB
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE players (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            unique_name TEXT NOT NULL,
            cricinfo_id TEXT,
            cricbuzz_id TEXT,
            role TEXT NOT NULL,
            is_wicketkeeper INTEGER NOT NULL DEFAULT 0,
            batting INTEGER NOT NULL,
            power INTEGER NOT NULL,
            bowling INTEGER NOT NULL,
            overall INTEGER NOT NULL,
            matches INTEGER NOT NULL,
            player_of_match INTEGER NOT NULL,
            first_season INTEGER NOT NULL,
            last_season INTEGER NOT NULL,
            seasons_count INTEGER NOT NULL,
            seasons_json TEXT NOT NULL,
            is_active INTEGER NOT NULL,
            last_team TEXT NOT NULL,
            teams_json TEXT NOT NULL,
            bat_innings INTEGER NOT NULL,
            runs INTEGER NOT NULL,
            balls_faced INTEGER NOT NULL,
            outs INTEGER NOT NULL,
            bat_avg REAL NOT NULL,
            strike_rate REAL NOT NULL,
            fours INTEGER NOT NULL,
            sixes INTEGER NOT NULL,
            boundary_pct REAL NOT NULL,
            six_pct REAL NOT NULL,
            bat_dot_pct REAL NOT NULL,
            highest_score INTEGER NOT NULL,
            highest_score_str TEXT NOT NULL,
            thirties INTEGER NOT NULL,
            fifties INTEGER NOT NULL,
            hundreds INTEGER NOT NULL,
            pp_runs INTEGER NOT NULL,
            pp_balls INTEGER NOT NULL,
            pp_sr REAL NOT NULL,
            mid_runs INTEGER NOT NULL,
            mid_balls INTEGER NOT NULL,
            mid_sr REAL NOT NULL,
            death_runs INTEGER NOT NULL,
            death_balls INTEGER NOT NULL,
            death_sr REAL NOT NULL,
            death_sixes INTEGER NOT NULL,
            bowl_innings INTEGER NOT NULL,
            bowl_legal_balls INTEGER NOT NULL,
            overs REAL NOT NULL,
            bowl_runs INTEGER NOT NULL,
            wickets INTEGER NOT NULL,
            economy REAL NOT NULL,
            bowl_avg REAL NOT NULL,
            bowl_sr REAL NOT NULL,
            bowl_dot_pct REAL NOT NULL,
            wides INTEGER NOT NULL,
            noballs INTEGER NOT NULL,
            four_wickets INTEGER NOT NULL,
            five_wickets INTEGER NOT NULL,
            best_bowling TEXT NOT NULL,
            bowl_pp_econ REAL NOT NULL,
            bowl_pp_wickets INTEGER NOT NULL,
            bowl_death_econ REAL NOT NULL,
            bowl_death_wickets INTEGER NOT NULL
        );

        CREATE TABLE player_seasons (
            player_id TEXT NOT NULL,
            season INTEGER NOT NULL,
            teams TEXT NOT NULL,
            matches INTEGER NOT NULL,
            bat_innings INTEGER NOT NULL,
            runs INTEGER NOT NULL,
            balls_faced INTEGER NOT NULL,
            outs INTEGER NOT NULL,
            average REAL NOT NULL,
            strike_rate REAL NOT NULL,
            fours INTEGER NOT NULL,
            sixes INTEGER NOT NULL,
            highest_score INTEGER NOT NULL,
            bowl_legal_balls INTEGER NOT NULL,
            overs REAL NOT NULL,
            bowl_runs INTEGER NOT NULL,
            wickets INTEGER NOT NULL,
            economy REAL NOT NULL,
            bowl_dots INTEGER NOT NULL,
            PRIMARY KEY (player_id, season),
            FOREIGN KEY (player_id) REFERENCES players(id)
        );

        CREATE INDEX idx_players_name ON players(name);
        CREATE INDEX idx_players_role ON players(role);
        CREATE INDEX idx_players_batting ON players(batting DESC);
        CREATE INDEX idx_players_power ON players(power DESC);
        CREATE INDEX idx_players_bowling ON players(bowling DESC);
        CREATE INDEX idx_players_overall ON players(overall DESC);
        CREATE INDEX idx_players_last_team ON players(last_team);
        CREATE INDEX idx_player_seasons_season ON player_seasons(season);
        """
    )

    for k, v in meta.items():
        cur.execute("INSERT INTO metadata (key, value) VALUES (?, ?)", (k, json.dumps(v)))

    cur.executemany(
        """
        INSERT INTO players VALUES (
            ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
            ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
            ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
            ?,?,?,?
        )
        """,
        [
            (
                r["id"],
                r["name"],
                r["unique_name"],
                r["cricinfo_id"],
                r["cricbuzz_id"],
                r["role"],
                r["is_wicketkeeper"],
                r["ratings"]["batting"],
                r["ratings"]["power"],
                r["ratings"]["bowling"],
                r["ratings"]["overall"],
                r["matches"],
                r["player_of_match"],
                r["first_season"],
                r["last_season"],
                r["seasons_count"],
                json.dumps(r["seasons"]),
                r["is_active"],
                r["last_team"],
                json.dumps(r["teams"]),
                r["batting_stats"]["innings"],
                r["batting_stats"]["runs"],
                r["batting_stats"]["balls_faced"],
                r["batting_stats"]["outs"],
                r["batting_stats"]["average"],
                r["batting_stats"]["strike_rate"],
                r["batting_stats"]["fours"],
                r["batting_stats"]["sixes"],
                r["batting_stats"]["boundary_pct"],
                r["batting_stats"]["six_pct"],
                r["batting_stats"]["dot_pct"],
                r["batting_stats"]["highest_score"],
                r["batting_stats"]["highest_score_str"],
                r["batting_stats"]["thirties"],
                r["batting_stats"]["fifties"],
                r["batting_stats"]["hundreds"],
                r["batting_stats"]["pp_runs"],
                r["batting_stats"]["pp_balls"],
                r["batting_stats"]["pp_sr"],
                r["batting_stats"]["mid_runs"],
                r["batting_stats"]["mid_balls"],
                r["batting_stats"]["mid_sr"],
                r["batting_stats"]["death_runs"],
                r["batting_stats"]["death_balls"],
                r["batting_stats"]["death_sr"],
                r["batting_stats"]["death_sixes"],
                r["bowling_stats"]["innings"],
                r["bowling_stats"]["legal_balls"],
                r["bowling_stats"]["overs"],
                r["bowling_stats"]["runs_conceded"],
                r["bowling_stats"]["wickets"],
                r["bowling_stats"]["economy"],
                r["bowling_stats"]["average"],
                r["bowling_stats"]["strike_rate"],
                r["bowling_stats"]["dot_pct"],
                r["bowling_stats"]["wides"],
                r["bowling_stats"]["noballs"],
                r["bowling_stats"]["four_wickets"],
                r["bowling_stats"]["five_wickets"],
                r["bowling_stats"]["best_bowling"],
                r["bowling_stats"]["pp_econ"],
                r["bowling_stats"]["pp_wickets"],
                r["bowling_stats"]["death_econ"],
                r["bowling_stats"]["death_wickets"],
            )
            for r in player_records
        ],
    )

    cur.executemany(
        """
        INSERT INTO player_seasons VALUES (
            ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
        )
        """,
        [
            (
                sr["player_id"],
                sr["season"],
                sr["teams"],
                sr["matches"],
                sr["bat_innings"],
                sr["runs"],
                sr["balls_faced"],
                sr["outs"],
                sr["average"],
                sr["strike_rate"],
                sr["fours"],
                sr["sixes"],
                sr["highest_score"],
                sr["bowl_legal_balls"],
                sr["overs"],
                sr["bowl_runs"],
                sr["wickets"],
                sr["economy"],
                sr["bowl_dots"],
            )
            for sr in season_records
        ],
    )

    conn.commit()
    conn.close()

    # Write static JSON export
    with JSON_PATH.open("w", encoding="utf-8") as f:
        json.dump({"metadata": meta, "players": player_records}, f, indent=2)

    # Write flat CSV export
    csv_fields = [
        "id", "name", "role", "is_wicketkeeper",
        "batting", "power", "bowling", "overall",
        "matches", "first_season", "last_season", "is_active", "last_team",
        "runs", "balls_faced", "bat_avg", "strike_rate", "fours", "sixes",
        "highest_score_str", "fifties", "hundreds", "death_sr",
        "overs", "wickets", "economy", "bowl_avg", "bowl_sr", "best_bowling",
        "cricinfo_id", "cricbuzz_id",
    ]
    with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        for r in player_records:
            writer.writerow(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "role": r["role"],
                    "is_wicketkeeper": r["is_wicketkeeper"],
                    "batting": r["ratings"]["batting"],
                    "power": r["ratings"]["power"],
                    "bowling": r["ratings"]["bowling"],
                    "overall": r["ratings"]["overall"],
                    "matches": r["matches"],
                    "first_season": r["first_season"],
                    "last_season": r["last_season"],
                    "is_active": r["is_active"],
                    "last_team": r["last_team"],
                    "runs": r["batting_stats"]["runs"],
                    "balls_faced": r["batting_stats"]["balls_faced"],
                    "bat_avg": r["batting_stats"]["average"],
                    "strike_rate": r["batting_stats"]["strike_rate"],
                    "fours": r["batting_stats"]["fours"],
                    "sixes": r["batting_stats"]["sixes"],
                    "highest_score_str": r["batting_stats"]["highest_score_str"],
                    "fifties": r["batting_stats"]["fifties"],
                    "hundreds": r["batting_stats"]["hundreds"],
                    "death_sr": r["batting_stats"]["death_sr"],
                    "overs": r["bowling_stats"]["overs"],
                    "wickets": r["bowling_stats"]["wickets"],
                    "economy": r["bowling_stats"]["economy"],
                    "bowl_avg": r["bowling_stats"]["average"],
                    "bowl_sr": r["bowling_stats"]["strike_rate"],
                    "best_bowling": r["bowling_stats"]["best_bowling"],
                    "cricinfo_id": r["cricinfo_id"],
                    "cricbuzz_id": r["cricbuzz_id"],
                }
            )

    print(f"Built {DB_PATH.name}, {JSON_PATH.name}, {CSV_PATH.name}")
    print(f"Matches: {meta['total_matches']} ({meta['date_start']} to {meta['date_end']})")
    print(f"Players: {meta['total_players']} | Player-season rows: {len(season_records)}")


if __name__ == "__main__":
    build_outputs()
