# IPLDRAFT · 1v1 XI (2008–2026)

Zero-dependency **2-player multiplayer IPL draft & head-to-head T20 battle game** powered by real [Cricsheet](https://cricsheet.org/) ball-by-ball data (`1,243` matches, **`809` unique players**, `3,354` player-season rows from `2008-04-18` to `2026-05-31`).

---

## Features
- **Play Modes:**
  - **Random Matchmaking:** Queue pairs 2 players automatically (`POST /api/rooms/matchmake`).
  - **Private Friend Room:** 5-letter shareable room code + `?room=CODE` invite link.
  - **Pass & Play (Local 2P):** Alternating turns on one device.
  - **Solo vs AI Bot:** Smart bot drafts a balanced XI and takes its own coin toss decision.
- **Unrestricted Draft:** Spin real IPL franchise-season squads (up to 18 players per squad, champion trophy badges for real IPL winners 2008–2026). Place **any** available player into **any** empty batting slot (`1`–`11`), with recommended slots highlighted in gold. Shared global pool prevents duplicate players across both teams.
- **Interactive 3D Coin Toss:** Caller picks `HEADS`/`TAILS`; winner chooses **`BAT FIRST`** or **`BOWL FIRST`**.
- **Head-to-Head 20-Over T20 Simulation:** Both XIs clash using real `BAT`, `PWR`, and `BWL` ratings (1–99) + captain composure bonus, featuring live Manhattan runs-per-over chart, wicket dots, impact flashes, commentary, synthesized cricket SFX (muteable), `FIELD XI` oval preview, player career modal, and full 2-innings scorecards + Player of the Match.

---

## Quick Start

Requires only **Python 3.10+** — zero `pip install` needed!

```bash
python3 server.py
# Open http://127.0.0.1:8000
```

Custom port/host (also automatically reads `PORT` and `HOST` env vars for cloud deployments):
```bash
PORT=8080 python3 server.py
```

Rebuild SQLite DB & exports from `data/ipl_json.zip` if desired:
```bash
python3 build_db.py
```

---

## Key API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Status, DB counts, active rooms |
| `GET` | `/api/squad-meta` | Team colors, real IPL champions (2008–2026) |
| `GET` | `/api/players` | Search, filter, sort all 809 players |
| `GET` | `/api/players/{id}` | Full career stats, phase splits, season breakdown |
| `GET` | `/api/leaderboard?stat=overall\|batting\|power\|bowling` | Top players leaderboard |
| `GET` | `/api/spin-squad` | Spin a real IPL franchise-season squad |
| `POST` | `/api/rooms/create` | Create private or bot room |
| `POST` | `/api/rooms/join` | Join room by 5-char code |
| `POST` | `/api/rooms/matchmake` | Join or wait in random matchmaking queue |
| `GET` | `/api/rooms/{code}` | Live room state & match result |
| `POST` | `/api/rooms/{code}/{spin\|reroll\|pick\|captain\|toss-call\|toss-choose\|add-bot\|rematch}` | Turn-based room actions |
| `POST` | `/api/simulate-h2h` | Standalone 2-innings T20 simulation |

---

## Deploying to Render / Railway / Fly.io
- **Runtime:** Python 3.10+ (stdlib only, no `requirements.txt` needed)
- **Start Command:** `python3 server.py`
- **Health Check Path:** `/api/health`
- **Required files at runtime:** `server.py`, `public/`, and `data/ipl_players.db` (`784 KB`). Raw archives (`data/ipl_json.zip`, `data/people.csv`) are only needed when re-running `build_db.py`.

> **Note:** Active multiplayer rooms are held in memory — restarting the server clears open rooms.
