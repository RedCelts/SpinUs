"""Home "Inspired by friends": a mix per friend from what they listen to,
plus one Friends Mix blending everyone.

Per friend (about 30 songs, new every day):
- ~50% their most played and liked songs you haven't played much,
- ~30% discoveries: other songs by their top artists that neither of you plays,
- ~20% their favorites you already like too (familiar anchors);
at most 3 songs per artist, shuffled so the same artist isn't back to back.
"""
from __future__ import annotations

import random
import time
from collections import Counter

MIX_SIZE = 30
MAX_PER_ARTIST = 3
MIN_KNOWN = 5  # friends who've played fewer songs than this get no mix


def _artist(t) -> str:
    return (t.artists[0] if t.artists else t.album_artist or "").casefold()


def _space(tracks: list, rng: random.Random) -> list:
    """Shuffle, cap per artist, and avoid the same artist twice in a row."""
    rng.shuffle(tracks)
    counts, kept = Counter(), []
    for t in tracks:
        a = _artist(t)
        if counts[a] < MAX_PER_ARTIST:
            counts[a] += 1
            kept.append(t)
    out = []
    while kept:
        for i, t in enumerate(kept):
            if not out or _artist(t) != _artist(out[-1]):
                out.append(kept.pop(i))
                break
        else:
            out.append(kept.pop(0))
    return out


def _weight(n: int, last: str | None, fav: bool) -> float:
    w = n + (8 if fav else 0)
    if last:
        try:
            age_days = (time.time() - time.mktime(time.strptime(last[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400
            w *= 2.0 if age_days < 30 else 1.0
        except ValueError:
            pass
    return w


def friend_mix(db, idx, me: str, friend: str, rng: random.Random) -> list:
    tracks = idx.tracks
    fp, ff = db.plays(friend), db.favorites(friend)
    mp, mf = db.plays(me), db.favorites(me)
    theirs = {tid for tid, (n, _) in fp.items() if n > 0 and tid in tracks} | {t for t in ff if t in tracks}
    if len(theirs) < MIN_KNOWN:
        return []
    weight = {tid: _weight(fp.get(tid, (0, None))[0], fp.get(tid, (0, None))[1], tid in ff) for tid in theirs}
    ranked = sorted(theirs, key=lambda t: -(weight[t] * (0.7 + 0.6 * rng.random())))
    mine_much = {tid for tid, (n, _) in mp.items() if n >= 3}

    fresh = [tracks[t] for t in ranked if t not in mine_much and t not in mf]
    shared = [tracks[t] for t in ranked if t in mf or t in mine_much]
    top_artists = [a for a, _ in Counter(_artist(tracks[t]) for t in ranked[:60]).most_common(8)]
    discover = [t for t in tracks.values()
                if _artist(t) in top_artists and t.id not in theirs and mp.get(t.id, (0,))[0] == 0
                and t.duration_ms >= 60_000]
    rng.shuffle(discover)

    picked, seen = [], set()

    def take(src, n):
        for t in src:
            if n <= 0:
                break
            if t.id in seen:
                continue
            seen.add(t.id)
            picked.append(t)
            n -= 1

    take(fresh, MIX_SIZE // 2)
    take(discover, MIX_SIZE * 3 // 10)
    take(shared, MIX_SIZE // 5)
    take(fresh + discover + shared, MIX_SIZE - len(picked))  # fill up
    return _space(picked, rng)


def blend_mix(db, idx, me: str, friends: list[str], rng: random.Random) -> list:
    """Friends Mix: songs your friends play, the ones more of them play first."""
    tracks = idx.tracks
    score: Counter = Counter()
    fans: Counter = Counter()
    for f in friends:
        fp, ff = db.plays(f), db.favorites(f)
        for tid in {t for t, (n, _) in fp.items() if n > 0} | ff:
            if tid in tracks:
                fans[tid] += 1
                score[tid] += _weight(fp.get(tid, (0, None))[0], fp.get(tid, (0, None))[1], tid in ff)
    if not score:
        return []
    ranked = sorted(score, key=lambda t: -(fans[t] * 100 + score[t]) * (0.8 + 0.4 * rng.random()))
    return _space([tracks[t] for t in ranked[:MIX_SIZE * 2]], rng)[:MIX_SIZE]
