"""Guess the Song and Cover Reveal: turn-based games between two friends.

The challenger's server picks up to 10 songs both players know (liked or
played by both first, then songs either one plays a lot, then anything
either played, then the rest of the library). Each round is a 8-second
clip from a random spot in the middle of the song with 4 titles to pick
from. Both players answer the same rounds, each in their own time; a
round goes to whoever was right fastest. The game goes to whoever won
more rounds (then more right answers, then less total time).
"""
from __future__ import annotations

import json
import random
import re
import secrets
import time

from .library import fold

ROUNDS = 10
CHOICES = 4
CLIP_MS = 15_000  # the clip plays for the whole answer time
MAX_MS = 15_000  # time allowed to answer, from the clip starting
EXPIRE_S = 48 * 3600  # a game ends 48 hours after the challenge
EXPIRED = -2  # choice recorded for rounds not played before the game expired
BOT = "bot"  # the practice opponent (practice games store player_b = player_a)
BOT_NAME = "SpinUs Bot"
DAILY_LIMIT = 2  # new challenges per game per day (practice is unlimited)
HISTORY_DAYS = 30  # finished games shown for this long

# Called with a game id when a game ends by expiring (set by the server, for notifications).
on_expired_finish = None


class Taste:
    """What two players know: songs each played or liked, and the artists and
    genres those songs are by. Used to pick songs/albums they both know (or
    that are like what they both know) and similar-sounding wrong answers."""

    def __init__(self, db, idx, a: str, b: str):
        self.idx = idx
        self.known = []  # per player: set of track ids
        self.artists = []  # per player: set of folded artist names
        self.genres = []  # per player: set of folded genres
        for uid in (a, b):
            plays, favs = db.plays(uid), db.favorites(uid)
            ids = {tid for tid, (n, _) in plays.items() if n > 0} | set(favs)
            # Albums and artists can be liked too: count their songs as known.
            for fid in favs:
                if alb := idx.albums.get(fid):
                    ids.update(alb.track_ids)
                elif art := idx.artists.get(fid):
                    ids.update(art.track_ids)
            ids = {t for t in ids if t in idx.tracks}
            self.known.append(ids)
            self.artists.append({fold(x) for t in ids for x in (idx.tracks[t].artists or [idx.tracks[t].album_artist]) if x})
            self.genres.append({fold(g) for t in ids for g in idx.tracks[t].genres})

    @staticmethod
    def _names(t) -> set[str]:
        return {fold(x) for x in (t.artists or [t.album_artist]) if x}

    def song_tier(self, t) -> int:
        """0 both know it · 1 one knows it, by an artist the other knows ·
        2 by an artist both know · 3 one knows it, in a genre the other knows ·
        4 in a genre both know · 5 one of them knows it · 6 the rest."""
        ka, kb = t.id in self.known[0], t.id in self.known[1]
        names, genres = self._names(t), {fold(g) for g in t.genres}
        aa, ab = bool(names & self.artists[0]), bool(names & self.artists[1])
        ga, gb = bool(genres & self.genres[0]), bool(genres & self.genres[1])
        if ka and kb:
            return 0
        if (ka and ab) or (kb and aa):
            return 1
        if aa and ab:
            return 2
        if (ka and gb) or (kb and ga):
            return 3
        if ga and gb:
            return 4
        if ka or kb:
            return 5
        return 6

    def album_tier(self, alb) -> int:
        tiers = [self.song_tier(self.idx.tracks[t]) for t in alb.track_ids if t in self.idx.tracks]
        return min(tiers) if tiers else 6


def _similarity(x_genres: set, x_names: set, x_year, o_genres: set, o_names: set, o_year, familiar: bool) -> float:
    score = 0.0
    if x_genres & o_genres:
        score += 3
    if x_names & o_names:
        score += 2
    if x_year and o_year and abs(x_year - o_year) <= 5:
        score += 1
    if familiar:
        score += 1
    return score


def _pick_similar(answer_key: str, candidates: list, sim, key, rng: random.Random, n: int = CHOICES - 1) -> list:
    """n candidates most like the answer (with a little shuffle), distinct by key."""
    ranked = sorted(candidates, key=lambda c: -(sim(c) + rng.random() * 1.5))
    out, seen = [], {answer_key}
    for c in ranked:
        k = key(c)
        if k in seen:
            continue
        seen.add(k)
        out.append(c)
        if len(out) == n:
            break
    return out


_NOT_SUNG = re.compile(r"^\W*(instrumental|intro|interlude|outro|solo|music|m[uú]sica|coro|chorus)?\W*$", re.I)


def sung_starts(lines: list[dict] | None) -> list[int]:
    """Start times of lines that are actually sung (synced lyrics only)."""
    if not lines or "startMs" not in lines[0]:
        return []
    return [ln["startMs"] for ln in lines if ln.get("text", "").strip() and not _NOT_SUNG.match(ln["text"].strip())]


def clip_start(d: int, sung: list[int], rng: random.Random) -> int:
    """Where the clip starts. With synced lyrics: just before a sung line in
    the middle of the song, so the clip has singing in it. Without: the
    middle (30-55%), where songs are almost always sung."""
    if d <= CLIP_MS:
        return 0
    last = d - CLIP_MS
    if sung:
        # Lines in the middle, with more singing following inside the clip.
        mid = [ms for ms in sung if d * 0.15 <= ms <= d * 0.75]
        good = [ms for ms in mid if sum(1 for x in sung if ms <= x < ms + CLIP_MS) >= 2] or mid
        if good:
            return max(0, min(rng.choice(good) - 400, last))
    lo, hi = int(d * 0.30), int(d * 0.55)
    return max(0, min(rng.randint(lo, max(lo, hi)), last))


def pick_rounds(db, idx, a: str, b: str, rng: random.Random | None = None,
                avoid: set[str] | None = None, lyrics_for=None) -> list[dict]:
    """Guess the Song: up to 10 songs both know (else like what they know).
    Within the same tier, songs with synced lyrics come first, so the clip
    can be placed on singing. [lyrics_for](track) gives a track's lyric lines."""
    rng = rng or random.Random()
    avoid = avoid or set()
    taste = Taste(db, idx, a, b)
    tracks = [t for t in idx.tracks.values() if t.duration_ms >= 1_000 and t.title]
    if len(tracks) < CHOICES:
        return []
    tiers = {t.id: taste.song_tier(t) for t in tracks}
    ordered = sorted(tracks, key=lambda t: (tiers[t.id], t.id in avoid, rng.random()))
    sung_of: dict[str, list[int]] = {}

    def sung(t) -> list[int]:
        if t.id not in sung_of:
            try:
                sung_of[t.id] = sung_starts(lyrics_for(t)) if lyrics_for else []
            except Exception:
                sung_of[t.id] = []
        return sung_of[t.id]

    picked, titles = [], set()
    checks = 0
    for tier in sorted({tiers[t.id] for t in ordered}):
        group = [t for t in ordered if tiers[t.id] == tier and fold(t.title) not in titles]
        need = ROUNDS - len(picked)
        # Look at a handful more than needed, then take the ones with synced singing first.
        looked = []
        for t in group:
            if fold(t.title) in {fold(x.title) for x in looked}:
                continue
            looked.append(t)
            checks += 1
            sung(t)
            if len(looked) >= need * 3 or checks > 400:
                break
        looked.sort(key=lambda t: (not sung(t), t.id in avoid))
        for t in looked[:need]:
            titles.add(fold(t.title))
            picked.append(t)
        if len(picked) >= ROUNDS:
            break

    rounds = []
    for t in picked:
        tg, tn = {fold(g) for g in t.genres}, Taste._names(t)
        # Wrong answers that sound like the right one: same genre, same artist,
        # same era, songs they know.
        wrong = _pick_similar(
            fold(t.title), [o for o in tracks if o.id != t.id],
            lambda o: _similarity(tg, tn, t.year, {fold(g) for g in o.genres}, Taste._names(o), o.year,
                                  tiers[o.id] <= 4),
            lambda o: fold(o.title), rng)
        if len(wrong) < CHOICES - 1:
            continue
        options = [o.id for o in wrong] + [t.id]
        rng.shuffle(options)
        start = clip_start(t.duration_ms, sung(t), rng)
        rounds.append({"t": t.id, "s": start, "o": options, "a": options.index(t.id)})
    return rounds


COVER_ROUNDS = 5


def pick_cover_rounds(db, idx, a: str, b: str, has_art, rng: random.Random | None = None,
                      avoid: set[str] | None = None) -> list[dict]:
    """Cover Reveal: 5 album covers they both know (else like what they know).
    Each round asks for the album or the artist, with 4 similar choices."""
    rng = rng or random.Random()
    avoid = avoid or set()
    taste = Taste(db, idx, a, b)
    albums = [al for al in idx.albums.values() if al.name and al.track_ids]
    if len(albums) < 2:
        return []
    tiers = {al.id: taste.album_tier(al) for al in albums}
    ordered = sorted(albums, key=lambda al: (tiers[al.id], al.id in avoid, rng.random()))
    picked, names, artists_used = [], set(), set()
    for al in ordered:
        k = fold(al.name)
        if k in names or not has_art(al):
            continue
        # Prefer different artists across rounds.
        if fold(al.artist) in artists_used and len(ordered) > COVER_ROUNDS * 2 and tiers[al.id] > 0:
            continue
        names.add(k)
        artists_used.add(fold(al.artist))
        picked.append(al)
        if len(picked) == COVER_ROUNDS:
            break

    all_artists = {}
    for al in albums:
        if al.artist:
            all_artists.setdefault(fold(al.artist), (al.artist, set()))[1].update(fold(g) for g in al.genres)
    known_artists = taste.artists[0] | taste.artists[1]

    rounds = []
    for al in picked:
        ag, an = {fold(g) for g in al.genres}, {fold(al.artist)}
        ask_artist = len(all_artists) >= CHOICES and rng.random() < 0.5
        if ask_artist:
            key = fold(al.artist)
            cands = [(k, v) for k, v in all_artists.items() if k != key]
            wrong = _pick_similar(key, cands,
                                  lambda kv: (3 if ag & kv[1][1] else 0) + (1 if kv[0] in known_artists else 0),
                                  lambda kv: kv[0], rng)
            if len(wrong) == CHOICES - 1:
                labels = [{"title": v[0], "artist": ""} for _, v in wrong] + [{"title": al.artist, "artist": ""}]
                order = list(range(CHOICES))
                rng.shuffle(order)
                rounds.append({"k": "artist", "al": al.id, "ol": [labels[i] for i in order],
                               "a": order.index(CHOICES - 1)})
                continue
        wrong = _pick_similar(
            fold(al.name), [o for o in albums if o.id != al.id],
            lambda o: _similarity(ag, an, al.year, {fold(g) for g in o.genres}, {fold(o.artist)}, o.year,
                                  tiers[o.id] <= 4),
            lambda o: fold(o.name), rng)
        if len(wrong) < CHOICES - 1:
            continue
        labels = [{"title": o.name, "artist": o.artist} for o in wrong] + [{"title": al.name, "artist": al.artist}]
        order = list(range(CHOICES))
        rng.shuffle(order)
        rounds.append({"k": "album", "al": al.id, "ol": [labels[i] for i in order], "a": order.index(CHOICES - 1)})
    return rounds


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  id TEXT PRIMARY KEY,
  created REAL NOT NULL,
  player_a TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  player_b TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rounds TEXT NOT NULL,
  finished REAL,
  kind TEXT NOT NULL DEFAULT 'song'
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
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(games)")}
        if "kind" not in cols:
            db.conn.execute("ALTER TABLE games ADD COLUMN kind TEXT NOT NULL DEFAULT 'song'")
        if "practice" not in cols:
            db.conn.execute("ALTER TABLE games ADD COLUMN practice INTEGER NOT NULL DEFAULT 0")


def create(db, a: str, b: str, rounds: list[dict], kind: str = "song") -> str:
    gid = secrets.token_hex(10)
    db.x("INSERT INTO games (id, created, player_a, player_b, rounds, finished, kind) VALUES (?,?,?,?,?,NULL,?)",
         (gid, time.time(), a, b, json.dumps(rounds), kind))
    return gid


def create_practice(db, uid: str, rounds: list[dict], kind: str, rng: random.Random | None = None) -> str:
    """A game against the bot: its answers are decided now (right about 2 times
    in 3, in 2-9 s for songs / 3.5-11 s for covers) and stay hidden until you
    answer each round. Practice gives no XP and doesn't count in records."""
    rng = rng or random.Random()
    gid = secrets.token_hex(10)
    now = time.time()
    with db.lock:
        db.conn.execute("INSERT INTO games (id, created, player_a, player_b, rounds, finished, kind, practice) "
                        "VALUES (?,?,?,?,?,NULL,?,1)", (gid, now, uid, uid, json.dumps(rounds), kind))
        lo, hi = (3_500, 11_000) if kind == "cover" else (2_000, 9_000)
        for i, r in enumerate(rounds):
            right = rng.random() < 0.65
            choice = r["a"] if right else rng.choice([k for k in range(CHOICES) if k != r["a"]])
            db.conn.execute("INSERT INTO game_answers VALUES (?,?,?,?,?,?,?)",
                            (gid, BOT, i, choice, rng.randint(lo, hi), int(right), now))
    return gid


def expire(db, now: float | None = None) -> list[str]:
    """End games older than 48 hours. Rounds not played count as wrong; a
    challenge nobody started is just removed. Returns the ids that ended."""
    now = now or time.time()
    ended = []
    for row in db.q("SELECT id, player_a, player_b, rounds, practice FROM games WHERE finished IS NULL AND created < ?",
                    (now - EXPIRE_S,)):
        answered = {(r["user_id"], r["round"]) for r in
                    db.q("SELECT user_id, round FROM game_answers WHERE game_id=?", (row["id"],))}
        if not answered:
            delete(db, row["id"])
            ended.append(row["id"])
            continue
        n = len(json.loads(row["rounds"]))
        with db.lock:
            for p in (row["player_a"], BOT if row["practice"] else row["player_b"]):
                for i in range(n):
                    if (p, i) not in answered:
                        db.conn.execute("INSERT OR IGNORE INTO game_answers VALUES (?,?,?,?,?,?,?)",
                                        (row["id"], p, i, EXPIRED, MAX_MS, 0, now))
            db.conn.execute("UPDATE games SET finished=? WHERE id=?", (now, row["id"]))
        ended.append(row["id"])
        if on_expired_finish:
            try:
                on_expired_finish(row["id"])
            except Exception:
                pass
    return ended


def started_today(db, uid: str, kind: str, tz_offset_min: int = 0, now: float | None = None) -> int:
    """New (non-practice) games of [kind] this player started since their local midnight."""
    now = now or time.time()
    local = now + tz_offset_min * 60
    midnight = now - (local % 86400)
    return db.q("SELECT COUNT(*) c FROM games WHERE player_a=? AND kind=? AND practice=0 AND created>=?",
                (uid, kind, midnight))[0]["c"]


def get(db, gid: str) -> dict | None:
    expire(db)
    return _load(db, gid)


def get_raw(db, gid: str) -> dict | None:
    return _load(db, gid)


def _load(db, gid: str) -> dict | None:
    rows = db.q("SELECT * FROM games WHERE id=?", (gid,))
    if not rows:
        return None
    g = dict(rows[0])
    g["rounds"] = json.loads(g["rounds"])
    if g.get("practice"):
        g["player_b"] = BOT
    g["answers"] = {}
    for r in db.q("SELECT * FROM game_answers WHERE game_id=?", (gid,)):
        g["answers"][(r["user_id"], r["round"])] = {"choice": r["choice"], "ms": r["ms"], "correct": bool(r["correct"])}
    return g


def games_of(db, uid: str) -> list[dict]:
    expire(db)
    ids = [r["id"] for r in db.q("SELECT id FROM games WHERE player_a=? OR player_b=? ORDER BY created DESC",
                                 (uid, uid))]
    return [g for g in (_load(db, i) for i in ids) if g]


def recent_items(db, a: str, b: str, kind: str = "song", games: int = 3) -> set[str]:
    """Songs (or albums) used in their last few games of this kind, to vary the next one."""
    rows = db.q("""SELECT rounds FROM games WHERE kind=? AND
                   ((player_a=? AND player_b=?) OR (player_a=? AND player_b=?))
                   ORDER BY created DESC LIMIT ?""", (kind, a, b, b, a, games))
    return {r.get("t") or r.get("al") for row in rows for r in json.loads(row["rounds"])}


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
        if g.get("practice"):
            continue
        s = score(g)
        rounds += s["players"][uid]["won"]
        if s["winner"] == uid:
            wins += 1
    return rounds, wins
