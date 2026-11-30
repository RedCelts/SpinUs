"""Auto-fix metadata for the whole library, started from the web page.

Sources: Deezer (names, albums, track lists, years, labels, genres, covers),
TheAudioDB (biographies, artist photos, backdrops) and Wikipedia (biography
when TheAudioDB has none).

Everything goes through the same edit layer as the web editor: fixes are
stored as edits flagged "_auto", never touch the music files, never
overwrite a field the person edited by hand, and can all be undone at once.
Names are only corrected when the online name is the same name spelled
differently (accents, capitals, small typos), never swapped for a
different album or artist.
"""
from __future__ import annotations

import collections
import json
import logging
import re
import time
import urllib.error
import urllib.parse
from difflib import SequenceMatcher
from pathlib import Path

from .library import fold
from .artwork import API as DEEZER, RETRY_WAITS, Transient, default_get, norm, placeholder, transient

log = logging.getLogger("spinus.autotag")

AUDIODB = "https://www.theaudiodb.com/api/v1/json/123"
WIKI = "https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title}"
GAP = {"deezer": 0.25, "audiodb": 2.1, "wiki": 0.5}  # TheAudioDB: 30 requests / minute
PAUSE_AFTER, PAUSE_SECONDS, MAX_PAUSES = 5, 60, 60
REBUILD_EVERY = 20  # items; so fixes show up while the pass runs

MATCH = 0.85  # how alike two names must be to count as the same thing
MUSIC_WORDS = ("cantante", "músico", "musico", "banda", "grupo musical", "cantautor", "rapero", "compositor",
               "singer", "musician", "band", "rapper", "songwriter", "duo", "group", "worship", "adoración", "ministerio")

DEFAULTS = {"split": True, "names": True, "details": True, "genres": True, "replaceGenres": False, "bios": True,
            "pictures": True, "replacePictures": False, "redo": False}

# "X feat. Y", "X ft. Y", "X con Y", "X featuring Y", "X with Y"
_FEAT = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|con|with)\s+", re.I)
_TITLE_FEAT = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|con|with)\s+([^\)\]]+)[\)\]]", re.I)
_TITLE_FEAT_TAIL = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+(.+)$", re.I)
_LIST = re.compile(r"\s*(?:,|&|/|\+)\s*")
_LIST_WORDS = re.compile(r"\s+(?:y|x|and|vs\.?)\s+", re.I)


def _dedupe(names):
    out, seen = [], set()
    for n in names:
        n = n.strip(" .")
        if n and fold(n) not in seen:
            seen.add(fold(n))
            out.append(n)
    return out


def _split_list(text: str, known: set[str], free: bool) -> list[str]:
    """Split "A & B, C y D". Symbols always split a featured list (free);
    otherwise a split only counts when every part is an artist we know,
    so band names like "Simon & Garfunkel" stay whole."""
    def ok(parts):
        return len(parts) > 1 and all(fold(p.strip()) in known for p in parts)
    parts = _LIST.split(text)
    if not free and not ok(parts):
        parts = [text]
    out = []
    for p in parts:
        sub = _LIST_WORDS.split(p)
        out.extend(sub if ok(sub) else [p])
    return [p.strip() for p in out if p.strip()]


def split_credit(name: str, known: set[str]) -> list[str]:
    """"Barak Feat. Christine D'Clario & Miel San Marcos" ->
    ["Barak", "Christine D'Clario", "Miel San Marcos"]: main artist first."""
    feats = [m.group(1) for m in _TITLE_FEAT.finditer(name)]
    name = _TITLE_FEAT.sub("", name).strip()
    main, *rest = _FEAT.split(name, maxsplit=1)
    m = _FEAT.search(name)
    if rest and m and m.group(0).strip().lower() in ("con", "with") and fold(main.strip()) not in known:
        main, rest = name, []  # "Arroz con Leche": a name, not a credit
    out = _split_list(main, known, free=False)
    for f in rest + feats:
        out += _split_list(f, known, free=True)
    return _dedupe(out) or [name]


def title_features(title: str) -> tuple[str, list[str]]:
    """"Song (feat. X & Y)" -> ("Song", ["X & Y"])."""
    feats = [m.group(1) for m in _TITLE_FEAT.finditer(title)]
    clean = _TITLE_FEAT.sub("", title).strip()
    m = _TITLE_FEAT_TAIL.search(clean)
    if m:
        feats.append(m.group(1))
        clean = clean[:m.start()].strip()
    return (clean or title), feats


_TRAILING_BRACKETS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]\s*$")


def strict(text: str) -> str:
    """Like norm, but keeps "(Live)" / "feat. X" parts: for deciding whether
    two names are the *same* name spelled differently."""
    return re.sub(r"[^\w]+", " ", fold(text)).strip()


def sim(a: str | None, b: str | None, exact: bool = False) -> float:
    """How alike two names are (0-1). Names with a different number of
    words count as different ("Mi Generación" is not "Generación")."""
    key = strict if exact else norm
    a, b = key(a or ""), key(b or "")
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a.split()) != len(b.split()):
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def keep_style(local: str, remote: str) -> str:
    """The online spelling, minus "(Deluxe)" / "(feat. X)" style suffixes the
    local name doesn't have, so a fix never renames an album to an edition."""
    if not re.search(r"[\(\[]", local or ""):
        while _TRAILING_BRACKETS.search(remote):
            remote = _TRAILING_BRACKETS.sub("", remote)
        remote = re.sub(r"\s+(feat\.?|ft\.?|featuring)\s.*$", "", remote, flags=re.I)
    return remote.strip() or local


def spelling_fix(local: str | None, remote: str | None) -> str | None:
    """Remote's spelling if it's the same name written differently, else None."""
    if not local or not remote:
        return None
    fixed = keep_style(local, remote)
    if fixed != local and sim(local, fixed, exact=True) >= 0.88:
        return fixed
    return None


class AutoTagger:
    def __init__(self, library, db, fetcher, data_dir: Path, rebuild, http_get=default_get):
        self.library = library
        self.db = db
        self.fetcher = fetcher  # its folder holds pictures that fill gaps
        self.rebuild = rebuild
        self.get = http_get
        self.state_file = Path(data_dir) / "autotag.json"
        self.running = False
        self.stop = False
        self.progress: dict = {}
        self.last_run: dict = {}
        self.options = dict(DEFAULTS)
        self._resolved: dict = {}
        self._last = collections.defaultdict(float)
        self.state = self._load()
        self.last_run = self.state.get("lastRun", {})
        self.options.update(self.state.get("options", {}))

    # ---- state (what was checked, which pictures we wrote)

    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_state(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), "utf-8")
        tmp.replace(self.state_file)

    # ---- network

    def _pace(self, site: str):
        wait = GAP[site] - (time.time() - self._last[site])
        if wait > 0:
            time.sleep(wait)
        self._last[site] = time.time()

    def _json(self, site: str, url: str):
        self._pace(site)
        try:
            data = json.loads(self.get(url, timeout=20))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        if site == "deezer" and isinstance(data, dict) and "error" in data:
            err = data["error"]
            if isinstance(err, dict) and err.get("code") in (4, 700):
                raise Transient(str(err))
            return None
        return data

    def deezer(self, path: str, **params):
        q = urllib.parse.urlencode(params)
        return self._json("deezer", f"{DEEZER}{path}" + (f"?{q}" if q else "")) or {}

    def audiodb_artist(self, name: str) -> dict | None:
        data = self._json("audiodb", f"{AUDIODB}/search.php?s={urllib.parse.quote(name)}") or {}
        # Exact name only: TheAudioDB has many artists with similar names.
        return next((a for a in data.get("artists") or [] if strict(a.get("strArtist") or "") == strict(name)), None)

    def wiki_bio(self, name: str, langs: list[str]) -> str | None:
        for lang in langs:
            url = WIKI.format(lang=lang, title=urllib.parse.quote(name.replace(" ", "_")))
            try:
                page = self._json("wiki", url) or {}
            except urllib.error.HTTPError:
                continue
            text = (page.get("extract") or "").strip()
            about = (page.get("description") or "").lower()
            same = strict(re.sub(r"\s*\(.*\)$", "", page.get("title") or "")) == strict(name)
            if page.get("type") == "standard" and same and len(text) > 80 and any(w in about for w in MUSIC_WORDS):
                return text
        return None

    def _download(self, url: str) -> bytes | None:
        try:
            data = self.get(url, timeout=30)
        except Exception as e:
            if transient(e):
                raise
            return None
        return data if len(data) > 1000 else None

    # ---- edits

    def _set(self, kind: str, item_id: str, field: str, value, current) -> bool:
        """Store one fix, unless the person edited that field by hand."""
        e = self.db.get_edit(kind, item_id)
        auto = set(e.get("_auto", []))
        if field in e and field not in auto:
            return False
        if value == current or value in (None, "", []):
            return False
        e[field] = value
        auto.add(field)
        e["_auto"] = sorted(auto)
        self.db.set_edit(kind, item_id, e)
        self.changes += 1
        self.progress["changes"] = self.changes
        return True

    def _picture(self, kind: str, item_id: str, url: str | None, have: bool) -> bool:
        """Save a picture: fills a gap (fetched folder) or, with
        "replace pictures", goes over the current one (custom folder,
        removable like an upload). Never replaces the person's own upload."""
        if not url or placeholder(url):
            return False
        replace = self.options["replacePictures"]
        if have and not replace:
            return False
        custom = self.library.custom_path(kind, item_id)
        mine = set(self.state.setdefault("files", []))
        if custom is not None and custom.is_file() and custom.name not in mine:
            return False  # uploaded by the person
        data = self._download(url)
        if not data:
            return False
        if have and custom is not None:
            out = custom
            mine.add(custom.name)
            self.state["files"] = sorted(mine)
        else:
            out = self.fetcher.path(kind, item_id)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(out)
        self.changes += 1
        self.progress["changes"] = self.changes
        return True

    # ---- several artists on one song (local, no internet)

    def split_pass(self):
        idx = self.library.index
        known = {fold(a.name) for a in idx.artists.values()}
        for t in idx.tracks.values():
            title, feats = title_features(t.title)
            artists = []
            for a in t.artists:
                artists += split_credit(a, known)
            for f in feats:
                artists += _split_list(f, known, free=True)
            artists = _dedupe(artists)
            if artists and artists != t.artists:
                self._set("track", t.id, "artists", artists, t.artists)
            if feats and title != t.title:
                self._set("track", t.id, "title", title, t.title)
            if t.album_artist and (_FEAT.search(t.album_artist) or _TITLE_FEAT.search(t.album_artist)):
                main = split_credit(t.album_artist, known)[0]
                self._set("track", t.id, "albumArtist", main, t.album_artist)

    # ---- artists: everything starts from a confirmed artist

    def _local_titles(self, art) -> tuple[list[str], list[str]]:
        idx = self.library.index
        albums = [idx.albums[a].name for a in art.album_ids if a in idx.albums]
        songs = [idx.tracks[t].title for t in art.track_ids if t in idx.tracks]
        return albums, songs

    def resolve(self, art) -> dict | None:
        """Find this artist on Deezer and confirm it's really them: the
        name must match and their catalog must contain at least one of
        the albums or songs in this library. Cached per run."""
        if art.id in self._resolved:
            return self._resolved[art.id]
        found = None
        local_albums, local_songs = self._local_titles(art)
        hits = (self.deezer("/search/artist", q=art.name, limit=10) or {}).get("data", [])
        hits = [h for h in hits if sim(art.name, h.get("name"), True) >= 0.88]
        hits.sort(key=lambda h: (-sim(art.name, h.get("name"), True), -(h.get("nb_fan") or 0)))
        for h in hits[:3]:
            albums = (self.deezer(f"/artist/{h['id']}/albums", limit=500) or {}).get("data", [])
            titles = [a.get("title") for a in albums]
            confirmed = any(sim(x, y) >= 0.92 for x in local_albums + local_songs for y in titles)
            if not confirmed and local_songs:
                top = (self.deezer(f"/artist/{h['id']}/top", limit=100) or {}).get("data", [])
                confirmed = any(sim(x, d.get("title_short") or d.get("title")) >= 0.92 for x in local_songs for d in top)
            if confirmed:
                found = {"id": h["id"], "name": h.get("name"), "picture": h.get("picture_xl"), "albums": albums}
                break
        self._resolved[art.id] = found
        return found

    def do_artist(self, art) -> bool:
        o = self.options
        dz = self.resolve(art)
        if not dz:
            return False  # not confirmed: change nothing
        name = art.name
        if o["names"] and (fixed := spelling_fix(art.name, dz["name"])):
            self._set("artist", art.id, "name", fixed, art.name)
            name = fixed
        e = self.library.edits.get(("artist", art.id), {})
        old_auto_bio = "bio" in e.get("_auto", [])  # earlier runs could pick Spanish: redo those
        has_bio = bool((e.get("bio") and not old_auto_bio)
                       or self.library.nfo_text(art.folder, "artist.nfo", ("biography", "plot", "outline")))
        adb = self.audiodb_artist(name) if ((o["bios"] and not has_bio) or o["pictures"]) else None
        if o["bios"] and not has_bio:
            # English only.
            bio = ((adb or {}).get("strBiographyEN") or (adb or {}).get("strBiography") or "").strip() or None
            bio = bio or self.wiki_bio(name, ["en"])
            if bio:
                self._set("artist", art.id, "bio", bio, e.get("bio"))
            elif old_auto_bio:
                kept = {k: v for k, v in e.items() if k != "bio"}
                kept["_auto"] = [f for f in e.get("_auto", []) if f != "bio"]
                if not kept["_auto"]:
                    kept.pop("_auto")
                self.db.set_edit("artist", art.id, kept)
                self.changes += 1
        if o["pictures"]:
            photo = (adb or {}).get("strArtistThumb") or dz.get("picture")
            self._picture("artist", art.id, photo, art.image_tag is not None)
            fanart = (adb or {}).get("strArtistFanart") or (adb or {}).get("strArtistWideThumb")
            self._picture("backdrop", art.id, fanart, bool(art.backdrop_files))
        return True

    # ---- albums: only among the confirmed artist's own albums

    def _artist_obj(self, name: str | None, artist_id: str | None = None):
        idx = self.library.index
        if artist_id and artist_id in idx.artists:
            return idx.artists[artist_id]
        aid = idx.artist_by_name.get(fold(name or ""))
        return idx.artists.get(aid) if aid else None

    def do_album(self, alb) -> bool:
        o, idx = self.options, self.library.index
        art = self._artist_obj(alb.artist, alb.artist_id)
        dz = self.resolve(art) if art else None
        if not dz:
            return False
        local = [idx.tracks[t] for t in alb.track_ids if t in idx.tracks]
        cands = [a for a in dz["albums"] if sim(alb.name, a.get("title")) >= 0.9]
        cands.sort(key=lambda a: (-sim(alb.name, a.get("title")), abs((a.get("nb_tracks") or len(local)) - len(local))))
        hit = tracks = None
        for c in cands[:3]:
            online = (self.deezer(f"/album/{c['id']}/tracks", limit=300) or {}).get("data", [])
            pairs = self._pair_tracks(local, online)
            # Same album only if most of its songs are on it.
            if online and len(pairs) >= max(1, (min(len(local), len(online)) + 1) // 2):
                hit, tracks = c, (online, pairs)
                break
        if not hit:
            return False
        full = self.deezer(f"/album/{hit['id']}") or hit
        online, pairs = tracks
        same_edition = abs(len(online) - len(local)) <= 1
        if o["names"] and (fixed := spelling_fix(alb.name, full.get("title"))):
            self._set("album", alb.id, "name", fixed, alb.name)
        year = _year(full.get("release_date"))
        if o["details"]:
            if year and (not alb.year or same_edition):
                self._set("album", alb.id, "year", year, alb.year)
            if not alb.label:
                self._set("album", alb.id, "label", full.get("label"), alb.label)
        genres = [g["name"] for g in (full.get("genres") or {}).get("data", []) if g.get("name")]
        if o["genres"] and genres and (not alb.genres or o["replaceGenres"]):
            self._set("album", alb.id, "genres", genres, alb.genres)
        if o["pictures"]:
            self._picture("album", alb.id, full.get("cover_xl") or full.get("cover_big"), alb.image_tag is not None)
        for t, d in pairs:
            if o["names"] and (fixed := spelling_fix(t.title, d.get("title"))):
                self._set("track", t.id, "title", fixed, t.title)
            if o["details"] and same_edition:
                self._set("track", t.id, "track", d.get("track_position"), t.track)
                disc = d.get("disk_number")
                if disc and not (disc == 1 and not t.disc):
                    self._set("track", t.id, "disc", disc, t.disc)
        if o["genres"] and genres:
            for t in local:
                if not t.genres or o["replaceGenres"]:
                    self._set("track", t.id, "genres", genres, t.genres)
        return True

    @staticmethod
    def _pair_tracks(local, online) -> list:
        """Each local song with the online song of the same name (each used once)."""
        pairs, used = [], set()
        for t in local:
            best, score = None, 0.0
            for i, d in enumerate(online):
                if i in used:
                    continue
                s = max(sim(t.title, d.get("title_short")), sim(t.title, d.get("title")))
                s += 0.02 if d.get("track_position") == t.track else 0
                if s > score:
                    best, score = i, s
            if best is not None and score >= 0.92:
                used.add(best)
                pairs.append((t, online[best]))
        return pairs

    # ---- singles: only songs by the confirmed artist

    def do_single(self, t) -> bool:
        o = self.options
        art = self._artist_obj(t.artists[0] if t.artists else t.album_artist, t.artist_ids[0] if t.artist_ids else None)
        dz = self.resolve(art) if art else None
        if not dz:
            return False
        best, score = None, 0.0
        for q in (f'artist:"{dz["name"]}" track:"{t.title}"', f'{dz["name"]} {t.title}'):
            for h in (self.deezer("/search/track", q=q, limit=15) or {}).get("data", []):
                if (h.get("artist") or {}).get("id") != dz["id"]:
                    continue  # someone else's song with the same name
                s = max(sim(t.title, h.get("title_short")), sim(t.title, h.get("title")))
                if s >= 0.92 and s > score:
                    best, score = h, s
            if best:
                break
        if not best:
            return False
        if o["names"] and (fixed := spelling_fix(t.title, best.get("title"))):
            self._set("track", t.id, "title", fixed, t.title)
        alb = best.get("album") or {}
        if (o["details"] or o["genres"]) and alb.get("id"):
            full = self.deezer(f"/album/{alb['id']}") or {}
            if o["details"] and (year := _year(full.get("release_date"))):
                self._set("track", t.id, "year", year, t.year)
            genres = [g["name"] for g in (full.get("genres") or {}).get("data", []) if g.get("name")]
            if o["genres"] and genres and (not t.genres or o["replaceGenres"]):
                self._set("track", t.id, "genres", genres, t.genres)
        if o["pictures"]:
            self._picture("track", t.id, alb.get("cover_xl") or alb.get("cover_big"), t.image_tag is not None)
        return True

    # ---- the pass

    def _wait(self, seconds: float, why: str):
        until = time.time() + seconds
        self.progress["paused"] = {"reason": why, "until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until))}
        while not self.stop and time.time() < until:
            time.sleep(min(1.0, until - time.time()))
        self.progress.pop("paused", None)

    def jobs(self) -> list[tuple[str, str]]:
        idx = self.library.index
        checked = {} if self.options["redo"] else self.state.get("checked", {})
        out = [("artist", a.id) for a in sorted(idx.artists.values(), key=lambda a: a.folded)]
        out += [("album", a.id) for a in sorted(idx.albums.values(), key=lambda a: (fold_key(a.artist), a.folded))]
        out += [("single", t.id) for t in sorted(idx.tracks.values(), key=lambda t: t.folded) if t.album_id is None]
        return [(k, i) for k, i in out if f"{k}:{i}" not in checked]

    def run(self, options: dict | None = None, claimed: bool = False) -> dict:
        """Blocking; run in a worker thread. claimed: the caller already set running."""
        if self.running and not claimed:
            return {"status": "already-running"}
        self.running, self.stop, self.changes = True, False, 0
        self._resolved = {}
        self.options = {**DEFAULTS, **{k: v for k, v in (options or {}).items() if k in DEFAULTS}}
        self.state["options"] = self.options
        started = time.time()
        matched = missed = failed = 0
        try:
            if self.options["split"]:
                self.progress = {"done": 0, "total": 0, "changes": 0, "current": {"kind": "split", "name": "separating artists"}}
                self.split_pass()
                if self.changes:
                    self.rebuild()
            if not self.state.get("bioEnglishOnly"):
                # Once: re-check artists whose biography an older version picked (maybe Spanish).
                checked = self.state.setdefault("checked", {})
                for (kind, item_id), e in self.db.edits().items():
                    if kind == "artist" and "bio" in e.get("_auto", []):
                        checked.pop(f"artist:{item_id}", None)
                self.state["bioEnglishOnly"] = True
            jobs = self.jobs()
            counts = collections.Counter(k for k, _ in jobs)
            self.progress = {"done": 0, "total": len(jobs), "changes": self.changes, "matched": 0, "current": None,
                             "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
                             "byKind": {k: {"done": 0, "total": n} for k, n in counts.items()}}
            log.info("auto-fix: %d items", len(jobs))
            recent: collections.deque = collections.deque(maxlen=40)
            in_a_row = pauses = 0
            checked = self.state.setdefault("checked", {})
            since_rebuild = 0
            for kind, item_id in jobs:
                if self.stop:
                    break
                idx = self.library.index
                item = {"artist": idx.artists, "album": idx.albums, "single": idx.tracks}[kind].get(item_id)
                t0 = time.time()
                ok, error = None, None
                if item is not None:
                    name = getattr(item, "name", None) or getattr(item, "title", "")
                    self.progress["current"] = {"kind": kind, "name": name}
                    fn = {"artist": self.do_artist, "album": self.do_album, "single": self.do_single}[kind]
                    for attempt in range(len(RETRY_WAITS) + 1):
                        try:
                            ok, error = fn(item), None
                            break
                        except Exception as e:
                            error = e
                            if not transient(e) or attempt == len(RETRY_WAITS):
                                break
                            self._wait(RETRY_WAITS[attempt], f"{type(e).__name__}: retrying")
                self.progress["done"] += 1
                self.progress["byKind"][kind]["done"] += 1
                recent.append(time.time() - t0)
                left = self.progress["total"] - self.progress["done"]
                self.progress["etaSeconds"] = round(left * sum(recent) / len(recent))
                if error is not None:
                    failed += 1
                    self.progress["errors"] = failed
                    log.info("auto-fix %s %s failed: %s", kind, item_id, error, exc_info=error)
                    if transient(error):
                        in_a_row += 1
                        if in_a_row >= PAUSE_AFTER:
                            if pauses >= MAX_PAUSES:
                                break
                            pauses += 1
                            self._wait(PAUSE_SECONDS, "can't reach the music sites")
                            in_a_row = 0
                    continue
                in_a_row = 0
                checked[f"{kind}:{item_id}"] = int(time.time())
                if ok:
                    matched += 1
                    self.progress["matched"] = matched
                else:
                    missed += 1
                since_rebuild += 1
                if since_rebuild >= REBUILD_EVERY:
                    since_rebuild = 0
                    self._save_state()
                    self.rebuild()
            self.last_run = {"changes": self.changes, "matched": matched, "notFound": missed, "errors": failed,
                             "stopped": self.stop, "seconds": round(time.time() - started),
                             "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            self.state["lastRun"] = self.last_run
            log.info("auto-fix: %s", self.last_run)
            return self.last_run
        finally:
            self._save_state()
            try:
                self.rebuild()
            finally:
                self.running = False
                self.progress = {}

    def undo(self) -> int:
        """Remove every automatic fix (hand edits stay). Returns how many."""
        n = 0
        for (kind, item_id), e in self.db.edits().items():
            auto = e.get("_auto")
            if not auto:
                continue
            kept = {k: v for k, v in e.items() if k not in auto and k != "_auto"}
            n += len(auto)
            self.db.set_edit(kind, item_id, kept)
        if self.library.custom_dir is not None:
            for name in self.state.get("files", []):
                (self.library.custom_dir / name).unlink(missing_ok=True)
        self.state["files"] = []
        self.state["checked"] = {}
        self.state["lastRun"] = self.last_run = {}
        self._save_state()
        self.rebuild()
        return n


def _year(date: str | None) -> int | None:
    if date and re.match(r"^\d{4}", date) and not date.startswith("0000"):
        return int(date[:4])
    return None


def fold_key(s: str | None) -> str:
    return norm(s or "")
