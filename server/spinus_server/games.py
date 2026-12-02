"""Guess the Song: a turn-based game between two friends.

The challenger's server picks up to 10 songs both players know (liked or
played by both first, then songs either one plays a lot, then anything
either played, then the rest of the library). Each round is a 5-second
clip from a random spot in the middle of the song with 4 titles to pick
from. Both players answer the same rounds, each in their own time; a
round goes to whoever was right fastest. The game goes to whoever won
more rounds (then more right answers, then less total time).
"""
from __future__ import annotations

import json
import random
import secrets
import time

from .library import fold

ROUNDS = 10
CHOICES = 4
CLIP_MS = 5_000
MAX_MS = 15_000  # time allowed to answer, from the clip starting
EXPIRE_S = 48 * 3600  # a game ends 48 hours after the challenge
EXPIRED = -2  # choice recorded for rounds not played before the game expired


def _known(plays: dict, favs: set, tid: str) -> tuple[bool, bool]:
    """(knows it, knows it well) for one player."""
    n = plays.get(tid, (0, None))[0]
    fav = tid in favs
    return (n > 0 or fav), (n >= 3 or fav)


def pick_rounds(db, idx, a: str, b: str, rng: random.Random | None = None,
                avoid: set[str] | None = None) -> list[dict]:
    rng = rng or random.Random()
    avoid = avoid or set()
    pa, pb = db.plays(a), db.plays(b)
    fa, fb = db.favorites(a), db.favorites(b)
    tracks = [t for t in idx.tracks.values() if t.duration_ms >= 1_000 and t.title]

    def tier(t) -> int:
        ka, wa = _known(pa, fa, t.id)
        kb, wb = _known(pb, fb, t.id)
        if ka and kb:
            return 0
        if wa or wb:
            return 1
        if ka or kb:
            return 2
        return 3

    tiers = {t.id: tier(t) for t in tracks}
    ordered = sorted(tracks, key=lambda t: (tiers[t.id], t.id in avoid, rng.random()))
    picked, titles = [], set()
    for t in ordered:
        key = fold(t.title)
        if key in titles:
            continue
        titles.add(key)
        picked.append(t)
        if len(picked) == ROUNDS:
            break
    if len(tracks) < CHOICES or not picked:
        return []

    rounds = []
    for t in picked:
        key = fold(t.title)
        genres = {fold(g) for g in t.genres}
        others = [o for o in tracks if fold(o.title) != key]
        # Plausible wrong answers: songs they know or of the same genre first.
        others.sort(key=lambda o: (0 if tiers[o.id] <= 2 or genres & {fold(g) for g in o.genres} else 1,
                                   rng.random()))
        wrong, seen = [], {key}
        for o in others:
            k = fold(o.title)
            if k in seen:
                continue
            seen.add(k)
            wrong.append(o.id)
            if len(wrong) == CHOICES - 1:
                break
        if len(wrong) < CHOICES - 1:
            continue
        options = wrong + [t.id]
        rng.shuffle(options)
        d = t.duration_ms
        if d <= CLIP_MS:
            start = 0
        else:
            lo = int(d * 0.25)
            hi = max(lo, int(d * 0.70) - CLIP_MS)
            start = min(rng.randint(lo, hi), d - CLIP_MS)
        rounds.append({"t": t.id, "s": start, "o": options, "a": options.index(t.id)})
    return rounds


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  id TEXT PRIMARY KEY,
  created REAL NOT NULL,
  player_a TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  player_b TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rounds TEXT NOT NULL,
  finished REAL
);
CREATE INDEX IF NOT EXISTS games_a ON games(player_a);
CREATE INDEX IF NOT EXISTS games_b ON games(player_b);
CREATE TABLE IF NOT EXISTS game_answers (
  game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL,
  round INTEGER NOT NULL,
  choice INTEGER NOT NULL,
  ms INTEGER NOT NULL,
  correct INTEGER NOT NULL,
  at REAL NOT NULL,
  PRIMARY KEY (game_id, user_id, round)
);
"""


def install(db):
    with db.lock:
        db.conn.executescript(SCHEMA)


def create(db, a: str, b: str, rounds: list[dict]) -> str:
    gid = secrets.token_hex(10)
    db.x("INSERT INTO games VALUES (?,?,?,?,?,NULL)", (gid, time.time(), a, b, json.dumps(rounds)))
    return gid


def expire(db, now: float | None = None) -> list[str]:
    """End games older than 48 hours. Rounds not played count as wrong; a
    challenge nobody started is just removed. Returns the ids that ended."""
    now = now or time.time()
    ended = []
    for row in db.q("SELECT id, player_a, player_b, rounds FROM games WHERE finished IS NULL AND created < ?",
                    (now - EXPIRE_S,)):
        answered = {(r["user_id"], r["round"]) for r in
                    db.q("SELECT user_id, round FROM game_answers WHERE game_id=?", (row["id"],))}
        if not answered:
            delete(db, row["id"])
            ended.append(row["id"])
            continue
        n = len(json.loads(row["rounds"]))
        with db.lock:
            for p in (row["player_a"], row["player_b"]):
                for i in range(n):
                    if (p, i) not in answered:
                        db.conn.execute("INSERT OR IGNORE INTO game_answers VALUES (?,?,?,?,?,?,?)",
                                        (row["id"], p, i, EXPIRED, MAX_MS, 0, now))
            db.conn.execute("UPDATE games SET finished=? WHERE id=?", (now, row["id"]))
        ended.append(row["id"])
    return ended


def get(db, gid: str) -> dict | None:
    expire(db)
    return _load(db, gid)


def _load(db, gid: str) -> dict | None:
    rows = db.q("SELECT * FROM games WHERE id=?", (gid,))
    if not rows:
        return None
    g = dict(rows[0])
    g["rounds"] = json.loads(g["rounds"])
    g["answers"] = {}
    for r in db.q("SELECT * FROM game_answers WHERE game_id=?", (gid,)):
        g["answers"][(r["user_id"], r["round"])] = {"choice": r["choice"], "ms": r["ms"], "correct": bool(r["correct"])}
    return g


def games_of(db, uid: str) -> list[dict]:
    expire(db)
    ids = [r["id"] for r in db.q("SELECT id FROM games WHERE player_a=? OR player_b=? ORDER BY created DESC",
                                 (uid, uid))]
    return [g for g in (_load(db, i) for i in ids) if g]


def recent_tracks(db, a: str, b: str, games: int = 3) -> set[str]:
    rows = db.q("""SELECT rounds FROM games WHERE (player_a=? AND player_b=?) OR (player_a=? AND player_b=?)
                   ORDER BY created DESC LIMIT ?""", (a, b, b, a, games))
    return {r["t"] for row in rows for r in json.loads(row["rounds"])}


def answer(db, g: dict, uid: str, rnd: int, choice: int, ms: int) -> dict | None:
    """Record one answer (once). Returns it, or None if already answered."""
    if (uid, rnd) in g["answers"]:
        return None
    ms = max(0, min(int(ms), MAX_MS))
    correct = 0 <= choice < CHOICES and choice == g["rounds"][rnd]["a"] and ms < MAX_MS
    with db.lock:
        db.conn.execute("INSERT OR IGNORE INTO game_answers VALUES (?,?,?,?,?,?,?)",
                        (g["id"], uid, rnd, int(choice), ms, int(correct), time.time()))
    a = {"choice": int(choice), "ms": ms, "correct": correct}
    g["answers"][(uid, rnd)] = a
    if all((p, i) in g["answers"] for p in (g["player_a"], g["player_b"]) for i in range(len(g["rounds"]))):
        g["finished"] = time.time()
        db.x("UPDATE games SET finished=? WHERE id=?", (g["finished"], g["id"]))
    return a


def delete(db, gid: str):
    db.x("DELETE FROM games WHERE id=?", (gid,))


# ---------------------------------------------------------------- scoring

def round_winner(g: dict, rnd: int) -> str | None:
    """User id of the round's winner, '' for a tie, None if not both answered / nobody right."""
    a, b = g["player_a"], g["player_b"]
    x, y = g["answers"].get((a, rnd)), g["answers"].get((b, rnd))
    if x is None or y is None:
        return None
    if x["correct"] and y["correct"]:
        return a if x["ms"] < y["ms"] else b if y["ms"] < x["ms"] else ""
    if x["correct"]:
        return a
    if y["correct"]:
        return b
    return None


def expired(g: dict) -> bool:
    return any(a["choice"] == EXPIRED for a in g["answers"].values())


def score(g: dict) -> dict:
    """Rounds won, right answers and time on right answers per player, and the winner once finished."""
    out = {}
    for p in (g["player_a"], g["player_b"]):
        mine = [g["answers"].get((p, i)) for i in range(len(g["rounds"]))]
        out[p] = {
            "won": sum(1 for i in range(len(g["rounds"])) if round_winner(g, i) == p),
            "correct": sum(1 for m in mine if m and m["correct"]),
            "ms": sum(m["ms"] for m in mine if m and m["correct"]),
            "answered": sum(1 for m in mine if m),
        }
    winner = None
    if g.get("finished"):
        a, b = out[g["player_a"]], out[g["player_b"]]
        ka = (a["won"], a["correct"], -a["ms"])
        kb = (b["won"], b["correct"], -b["ms"])
        winner = g["player_a"] if ka > kb else g["player_b"] if kb > ka else ""
    return {"players": out, "winner": winner}


def xp_counts(db, uid: str) -> tuple[int, int]:
    """(rounds won, games won) over all games, for listener levels."""
    rounds = wins = 0
    for g in games_of(db, uid):
        s = score(g)
        rounds += s["players"][uid]["won"]
        if s["winner"] == uid:
            wins += 1
    return rounds, wins
