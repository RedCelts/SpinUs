"""SpinUs server: the HTTP + WebSocket API the SpinUs Android app talks to.

All routes live under /api. Auth is a bearer token from /api/auth/login,
sent as `Authorization: Bearer <token>` (or `?token=` on image and stream
URLs, which the image loader and player fetch directly).
"""
from __future__ import annotations

import asyncio
import collections
import io
import json
import logging
import mimetypes
import os
import random
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web, WSMsgType

from . import __version__
from .db import Database
from . import levels
from .autotag import AutoTagger
from . import games
from . import notices
from . import friendmix
from .artwork import ArtworkFetcher
from .library import Library, TRACK_FIELDS, embedded_picture, file_tag, fold

log = logging.getLogger("spinus")

MIME = {
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".m4b": "audio/mp4",
    ".mp4": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".opus": "audio/ogg", ".wav": "audio/wav", ".webm": "audio/webm",
}
PUBLIC = {"/", "/api/info", "/api/auth/login", "/favicon.ico"}
# All a signed-in user can do while their password is still the temporary one.
TEMP_PASSWORD_OK = {"/api/me", "/api/me/password", "/api/auth/logout"}


def _compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def json_response(data, status: int = 200, **kw) -> web.Response:
    return web.json_response(data, status=status, dumps=_compact, **kw)


@dataclass
class Config:
    music: Path
    data: Path
    port: int = 8484
    rescan_minutes: float = 15
    fetch_artwork: bool = True
    fetch_lyrics: bool = True
    ffmpeg: str | None = None

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            music=Path(os.environ.get("SPINUS_MUSIC", "/music")),
            data=Path(os.environ.get("SPINUS_DATA", "/data")),
            port=int(os.environ.get("SPINUS_PORT", "8484")),
            rescan_minutes=float(os.environ.get("SPINUS_RESCAN_MINUTES", "15")),
            fetch_artwork=os.environ.get("SPINUS_FETCH_ARTWORK", os.environ.get("SPINUS_ARTIST_PHOTOS", "1"))
            not in ("0", "false", "no"),
            fetch_lyrics=os.environ.get("SPINUS_FETCH_LYRICS", "1") not in ("0", "false", "no"),
            ffmpeg=shutil.which("ffmpeg"),
        )


# ---------------------------------------------------------------- presence

@dataclass
class Session:
    id: str
    user_id: str
    user_name: str
    client: str
    device_name: str
    sockets: set = field(default_factory=set)
    now_playing: dict | None = None  # trackId, positionMs, paused, at


class Presence:
    def __init__(self):
        self.sessions: dict[str, Session] = {}

    def get(self, info: dict) -> Session:
        s = self.sessions.get(info["session_id"])
        if s is None:
            s = Session(info["session_id"], info["user_id"], info["user_name"],
                        info.get("client") or "", info.get("device_name") or "")
            self.sessions[s.id] = s
        return s

    async def send(self, session_id: str, payload: dict) -> bool:
        s = self.sessions.get(session_id)
        if not s or not s.sockets:
            return False
        text = json.dumps(payload)
        ok = False
        for ws in list(s.sockets):
            try:
                await ws.send_str(text)
                ok = True
            except Exception:
                s.sockets.discard(ws)
        return ok


# ---------------------------------------------------------------- app

def _drop_empty(d: dict) -> dict:
    """Leave out null / empty fields: smaller lists, and the app treats missing as empty."""
    return {k: v for k, v in d.items() if (v is not None and v != []) or k == "albumId"}


class SpinUs:
    def __init__(self, config: Config):
        self.config = config
        self.db = Database(config.data / "spinus.db")
        games.install(self.db)
        notices.install(self.db)
        games.on_expired_finish = self._game_result_notices
        self.avatars = config.data / "avatars"
        self.fetched = config.data / "fetched"
        self.library = Library(config.music, self.db, fetched_dir=self.fetched, custom_dir=config.data / "custom")
        self.autotag = AutoTagger(self.library, self.db, None, config.data, rebuild=self._rebuild_sync)
        self.fetcher = ArtworkFetcher(self.library, self.fetched,
                                      artwork=config.fetch_artwork, lyrics=config.fetch_lyrics)
        self.autotag.fetcher = self.fetcher
        self.presence = Presence()
        self.cache = config.data / "cache"
        (self.cache / "img").mkdir(parents=True, exist_ok=True)
        self._scan_task = None
        self._fetch_task = None
        self._level_cache: dict[str, tuple[float, dict]] = {}
        self._seen_days: set[tuple[str, str]] = set()

    # ---- lifecycle

    def make_app(self) -> web.Application:
        app = web.Application(middlewares=[self.gzip_middleware, self.auth_middleware],
                              client_max_size=40 * 1024 * 1024)  # photo uploads
        r = app.router
        r.add_get("/", self.admin_page)
        r.add_get("/api/info", self.info)
        r.add_post("/api/auth/login", self.login)
        r.add_post("/api/auth/logout", self.logout)
        r.add_get("/api/me", self.me)
        r.add_post("/api/me/password", self.change_password)
        r.add_get("/api/users", self.users)
        r.add_post("/api/users", self.add_user)
        r.add_delete("/api/users/{name}", self.remove_user)
        r.add_post("/api/users/{name}/password", self.reset_password)
        r.add_get("/api/me/level", self.my_level)
        r.add_get("/api/friends", self.friends)
        r.add_get("/api/friends/mixes", self.friend_mixes)
        r.add_get("/api/friends/requests", self.friend_requests)
        r.add_get("/api/friends/search", self.search_people)
        r.add_post("/api/friends/request", self.request_friend)
        r.add_post("/api/friends/accept", self.accept_friend)
        r.add_post("/api/friends/remove", self.remove_friend)
        r.add_get("/api/friends/code", self.my_friend_code)
        r.add_post("/api/friends/code/reset", self.reset_friend_code)
        r.add_post("/api/friends/code", self.use_friend_code)
        r.add_get("/api/recommendations", self.recommendations)
        r.add_post("/api/recommendations", self.recommend)
        r.add_get("/api/recommendations/unread", self.unread_recommendations)
        r.add_post("/api/recommendations/read", self.read_recommendations)
        r.add_delete("/api/recommendations/{id}", self.delete_recommendation)
        r.add_get("/api/notifications", self.notifications)
        r.add_get("/api/avatars", self.avatar_tags)
        r.add_put("/api/me/avatar", self.set_avatar)
        r.add_delete("/api/me/avatar", self.delete_avatar)
        r.add_get("/api/users/{id}/avatar", self.get_avatar)
        r.add_get("/api/games", self.games_list)
        r.add_post("/api/games", self.game_new)
        r.add_get("/api/games/{id}", self.game_detail)
        r.add_get("/api/games/{id}/clip/{round}", self.game_clip)
        r.add_get("/api/games/{id}/cover/{round}", self.game_cover)
        r.add_post("/api/games/{id}/answer", self.game_answer)
        r.add_delete("/api/games/{id}", self.game_decline)
        r.add_get("/api/library/status", self.library_status)
        r.add_post("/api/library/scan", self.library_scan)

        r.add_get("/api/albums", self.albums)
        r.add_get("/api/albums/{id}/similar", self.similar_albums)
        r.add_get("/api/tracks", self.tracks)
        r.add_get("/api/artists", self.artists)
        r.add_get("/api/artists/by-name", self.artist_by_name)
        r.add_get("/api/genres", self.genres)
        r.add_get("/api/items/{id}", self.item_details)
        r.add_get("/api/items/{id}/mix", self.instant_mix)
        r.add_put("/api/favorites/{id}", self.favorite_on)
        r.add_delete("/api/favorites/{id}", self.favorite_off)
        r.add_post("/api/plays/{id}", self.mark_played)
        r.add_get("/api/playlists", self.playlists)
        r.add_post("/api/playlists", self.create_playlist)
        r.add_get("/api/playlists/{id}/tracks", self.playlist_tracks)
        r.add_post("/api/playlists/{id}/tracks", self.add_playlist_tracks)
        r.add_patch("/api/playlists/{id}", self.rename_playlist)
        r.add_delete("/api/playlists/{id}", self.delete_playlist)
        r.add_get("/api/lyrics/{id}", self.lyrics)
        r.add_get("/api/prefs/{key}", self.get_pref)
        r.add_put("/api/prefs/{key}", self.put_pref)

        r.add_get("/api/stream/{id}", self.stream)
        r.add_get("/api/images/{id}", self.image)

        r.add_get("/api/admin/meta", self.meta_search)
        r.add_get("/api/admin/meta/suggest", self.meta_suggest)
        r.add_post("/api/admin/meta/bulk", self.meta_bulk)
        r.add_post("/api/admin/meta/use-folders", self.meta_use_folders)
        r.add_get("/api/admin/autofix", self.autofix_status)
        r.add_post("/api/admin/autofix", self.autofix_start)
        r.add_delete("/api/admin/autofix", self.autofix_stop)
        r.add_post("/api/admin/autofix/undo", self.autofix_undo)
        r.add_get("/api/admin/meta/{kind}/{id}", self.meta_get)
        r.add_put("/api/admin/meta/{kind}/{id}", self.meta_put)
        r.add_delete("/api/admin/meta/{kind}/{id}", self.meta_reset)
        r.add_put("/api/admin/meta/{kind}/{id}/picture", self.meta_picture_put)
        r.add_delete("/api/admin/meta/{kind}/{id}/picture", self.meta_picture_delete)
        r.add_put("/api/admin/meta/{kind}/{id}/lyrics", self.meta_lyrics_put)
        r.add_get("/api/socket", self.socket)
        r.add_get("/api/sessions", self.sessions)
        r.add_get("/api/sessions/self", self.own_session)
        r.add_post("/api/sessions/playing", self.report_playing)
        r.add_post("/api/sessions/stopped", self.report_stopped)
        r.add_post("/api/sessions/{id}/message", self.message)

        app.on_startup.append(self._startup)
        app.on_cleanup.append(self._cleanup)
        return app

    async def scan(self) -> dict:
        """Rescan the library, then fetch missing artwork / lyrics in the background."""
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, self.library.scan)
        self.fetcher.apply_existing()
        if (self.config.fetch_artwork or self.config.fetch_lyrics) and not self.fetcher.running:
            self._fetch_task = asyncio.create_task(self._fetch())
        return result

    async def _fetch(self):
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.fetcher.run)
        except Exception:
            log.exception("artwork / lyrics fetch failed")

    async def _startup(self, app):
        await self.scan()
        if self.config.rescan_minutes > 0:
            self._scan_task = asyncio.create_task(self._rescan_loop())

    async def _cleanup(self, app):
        self.fetcher.stop = True
        self.autotag.stop = True
        if self._scan_task:
            self._scan_task.cancel()
        for s in self.presence.sessions.values():
            for ws in list(s.sockets):
                await ws.close()

    async def _rescan_loop(self):
        while True:
            await asyncio.sleep(self.config.rescan_minutes * 60)
            try:
                await self.scan()
            except Exception:
                log.exception("rescan failed")

    # ---- auth

    @web.middleware
    async def gzip_middleware(self, request: web.Request, handler):
        """Compress JSON (the song list shrinks ~10x): what makes lists fast over Tailscale."""
        resp = await handler(request)
        if (isinstance(resp, web.Response) and not isinstance(resp, web.FileResponse)
                and resp.content_type == "application/json" and resp.body is not None
                and len(resp.body) > 1024 and "gzip" in request.headers.get("Accept-Encoding", "")):
            resp.enable_compression(web.ContentCoding.gzip)
        return resp

    @web.middleware
    async def auth_middleware(self, request: web.Request, handler):
        if request.path in PUBLIC or request.method == "OPTIONS":
            return await handler(request)
        token = None
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        token = token or request.query.get("token")
        info = self.db.token_info(token) if token else None
        if info is None:
            return json_response({"error": "not signed in"}, status=401)
        if info.get("must_change") and request.path not in TEMP_PASSWORD_OK:
            return json_response({"error": "set a new password first", "code": "must_change_password"}, status=403)
        request["auth"] = info
        request["token"] = token
        # "Days you used SpinUs" (levels): once per user per day.
        day = time.strftime("%Y-%m-%d", time.gmtime())
        if (info["user_id"], day) not in self._seen_days:
            self._seen_days.add((info["user_id"], day))
            self.db.add_listening_day(info["user_id"], day)
        return await handler(request)

    @staticmethod
    def uid(request) -> str:
        return request["auth"]["user_id"]

    @staticmethod
    def require_admin(request):
        if not request["auth"]["is_admin"]:
            raise web.HTTPForbidden(text=json.dumps({"error": "admin only"}), content_type="application/json")

    async def info(self, request):
        return json_response({
            "server": "SpinUs", "version": __version__, "needsSetup": self.db.user_count() == 0,
        })

    async def login(self, request):
        body = await request.json()
        name = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        if not name or not password:
            return json_response({"error": "username and password are required"}, status=400)
        loop = asyncio.get_running_loop()
        user = None
        if self.db.user_count() == 0:
            # First sign-in claims the server: that account becomes the admin.
            user = await loop.run_in_executor(None, lambda: self.db.create_user(name, password, is_admin=True))
            log.warning("first sign-in: created admin account %r", name)
        else:
            user = await loop.run_in_executor(None, self.db.check_login, name, password)
        if user is None:
            await asyncio.sleep(0.5)
            return json_response({"error": "wrong username or password"}, status=401)
        token, session_id = self.db.issue_token(
            user["id"], str(body.get("deviceId") or "unknown"), str(body.get("deviceName") or ""),
            str(body.get("client") or ""), str(body.get("version") or ""))
        return json_response({"token": token, "sessionId": session_id, "user": user})

    async def logout(self, request):
        self.db.revoke_token(request["token"])
        return web.Response(status=204)

    async def me(self, request):
        a = request["auth"]
        return json_response({"id": a["user_id"], "name": a["user_name"], "isAdmin": bool(a["is_admin"]),
                              "sessionId": a["session_id"], "mustChangePassword": bool(a["must_change"])})

    async def change_password(self, request):
        """Set your own password. The current one is required (it is the
        temporary one on a first sign-in). Signs out your other devices."""
        body = await request.json()
        a = request["auth"]
        new = str(body.get("password", ""))
        current = str(body.get("currentPassword", ""))
        if len(new) < 6:
            return json_response({"error": "the new password needs at least 6 characters"}, status=400)
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(None, self.db.check_login, a["user_name"], current) is None:
            return json_response({"error": "the current password is wrong"}, status=403)
        if new == current:
            return json_response({"error": "pick a password different from the current one"}, status=400)
        await loop.run_in_executor(None, self.db.set_password, a["user_name"], new)
        self.db.revoke_other_tokens(a["user_id"], request["token"])
        return web.Response(status=204)

    async def reset_password(self, request):
        """Admin: give someone a new temporary password (they must change it)."""
        self.require_admin(request)
        body = await request.json()
        pw = str(body.get("password", ""))
        if len(pw) < 4:
            return json_response({"error": "password too short"}, status=400)
        name = request.match_info["name"]
        if not self.db.set_password(name, pw, temporary=True):
            raise web.HTTPNotFound()
        rows = self.db.q("SELECT id FROM users WHERE name=?", (name,))
        if rows:
            self.db.revoke_other_tokens(rows[0]["id"], "")
        return web.Response(status=204)

    async def users(self, request):
        self.require_admin(request)
        return json_response({"items": self.db.list_users()})

    async def add_user(self, request):
        self.require_admin(request)
        body = await request.json()
        try:
            user = self.db.create_user(str(body.get("name", "")), str(body.get("password", "")),
                                       bool(body.get("isAdmin", False)),
                                       temporary=bool(body.get("temporary", True)))
        except ValueError as e:
            return json_response({"error": str(e)}, status=400)
        return json_response(user, status=201)

    async def remove_user(self, request):
        self.require_admin(request)
        name = request.match_info["name"]
        if name.casefold() == request["auth"]["user_name"].casefold():
            return json_response({"error": "you can't delete your own account"}, status=400)
        if not self.db.delete_user(name):
            raise web.HTTPNotFound()
        return web.Response(status=204)

    async def library_status(self, request):
        return json_response({"scanning": self.library.scanning, "lastScan": self.library.last_scan,
                                  "fetching": self.fetcher.running, "lastFetch": self.fetcher.last_run,
                                  "fetchProgress": self.fetcher.progress or None,
                                  "musicFolder": str(self.config.music)})

    async def library_scan(self, request):
        self.require_admin(request)
        return json_response(await self.scan())

    # ---- user data helpers

    def user_data(self, request):
        if "ud" not in request:
            uid = self.uid(request)
            request["ud"] = (self.db.favorites(uid), self.db.plays(uid))
        return request["ud"]

    def artist_image_tag(self, art) -> str | None:
        return art.image_tag

    def track_json(self, request, t) -> dict:
        favs, plays = self.user_data(request)
        idx = self.library.index
        pc, last = plays.get(t.id, (0, None))
        alb = idx.albums.get(t.album_id) if t.album_id else None
        return _drop_empty({
            "id": t.id, "title": t.title, "artists": t.artists, "artistIds": t.artist_ids,
            "album": t.album or "", "albumId": t.album_id, "albumArtist": t.album_artist,
            "albumArtistId": t.album_artist_id, "durationMs": t.duration_ms,
            "imageTag": alb.image_tag if alb else t.image_tag, "trackNumber": t.track, "discNumber": t.disc,
            "genres": t.genres, "year": t.year, "date": t.date, "dateAdded": t.added,
            "hasLyrics": t.has_lyrics,
            "userData": {"playCount": pc, "lastPlayed": last, "isFavorite": t.id in favs},
        })

    def album_json(self, request, a) -> dict:
        favs, plays = self.user_data(request)
        pcs = [plays.get(t, (0, None)) for t in a.track_ids]
        lasts = [p[1] for p in pcs if p[1]]
        return {
            "id": a.id, "name": a.name, "artist": a.artist, "artistId": a.artist_id, "year": a.year,
            "date": a.date, "dateAdded": a.added, "imageTag": a.image_tag, "trackCount": len(a.track_ids),
            "genres": a.genres,
            "userData": {"playCount": sum(p[0] for p in pcs), "lastPlayed": max(lasts) if lasts else None,
                         "isFavorite": a.id in favs},
        }

    def artist_json(self, request, art) -> dict:
        favs, _ = self.user_data(request)
        return {"id": art.id, "name": art.name, "imageTag": self.artist_image_tag(art),
                "albumCount": len(art.album_ids), "trackCount": len(art.track_ids),
                "isFavorite": art.id in favs}

    @staticmethod
    def limit(request, default=None) -> int | None:
        v = request.query.get("limit")
        try:
            return max(0, int(v)) if v else default
        except ValueError:
            return default

    @staticmethod
    def ids_param(request, key) -> list[str]:
        v = request.query.get(key, "")
        return [x for x in v.split(",") if x]

    # ---- friends & recommendations

    def level_of(self, user_id: str, fresh: bool = False) -> dict:
        """Level summary, cached for a minute (it walks the user's plays)."""
        hit = self._level_cache.get(user_id)
        if hit and not fresh and time.time() - hit[0] < 60:
            return hit[1]
        data = levels.summary(self.db, self.library.index, user_id)
        self._level_cache[user_id] = (time.time(), data)
        return data

    async def my_level(self, request):
        uid = self.uid(request)
        loop = asyncio.get_running_loop()
        return json_response(await loop.run_in_executor(None, lambda: self.level_of(uid, fresh=True)))

    async def friends(self, request):
        """Your friends (people you connected with), A to Z, with their levels."""
        out = []
        for u in self.db.friends(self.uid(request)):
            lv = self.level_of(u["id"])
            out.append({"id": u["id"], "name": u["name"], "level": lv["level"], "title": lv["title"]})
        return json_response({"items": out})

    async def friend_requests(self, request):
        return json_response(self.db.friend_requests(self.uid(request)))

    async def search_people(self, request):
        q = request.query.get("q", "").strip()
        if len(q) < 2:
            return json_response({"items": []})
        return json_response({"items": self.db.search_users(self.uid(request), q)})

    async def _notify_friends_change(self, user_id: str, kind: str, from_name: str):
        """Live badge update for [user_id]: friend requests count toward it."""
        payload = {"type": kind, "from": from_name, "unread": self.unread_total(user_id)}
        for s in list(self.presence.sessions.values()):
            if s.user_id == user_id:
                await self.presence.send(s.id, payload)

    def unread_total(self, user_id: str) -> int:
        return (self.db.unread_recommendations(user_id) + self.db.incoming_request_count(user_id)
                + self.games_my_turn(user_id))

    async def _other(self, request) -> str:
        body = await request.json()
        other = str(body.get("userId", ""))
        if other == self.uid(request) or self.db.user_name(other) is None:
            raise web.HTTPNotFound()
        return other

    async def request_friend(self, request):
        other = await self._other(request)
        me = request["auth"]
        relation = self.db.request_friend(me["user_id"], other)
        if relation == "requested":
            notices.add(self.db, other, "friend-request", "Friend request", f"{me['user_name']} wants to be friends")
        else:
            notices.add(self.db, other, "friend-accepted", "New friend", f"You and {me['user_name']} are now friends")
        await self._notify_friends_change(other, "friend-request" if relation == "requested" else "friend-accepted",
                                          me["user_name"])
        return json_response({"relation": relation})

    async def accept_friend(self, request):
        other = await self._other(request)
        me = request["auth"]
        if not self.db.accept_friend(me["user_id"], other):
            raise web.HTTPNotFound()
        await self._notify_friends_change(other, "friend-accepted", me["user_name"])
        return json_response({"relation": "friends"})

    async def remove_friend(self, request):
        other = await self._other(request)
        self.db.remove_friend(self.uid(request), other)
        return web.Response(status=204)

    async def my_friend_code(self, request):
        code = self.db.friend_code(self.uid(request))
        return json_response({"code": code, "link": f"spinus://friend/{code}"})

    async def reset_friend_code(self, request):
        code = self.db.friend_code(self.uid(request), reset=True)
        return json_response({"code": code, "link": f"spinus://friend/{code}"})

    async def use_friend_code(self, request):
        """Scanned someone's QR code: you're friends straight away."""
        body = await request.json()
        raw = str(body.get("code", "")).strip()
        code = raw.rsplit("/", 1)[-1]  # accepts the code or the spinus://friend/<code> link
        other = self.db.user_by_code(code) if code else None
        me = request["auth"]
        if other is None:
            return json_response({"error": "that code isn't valid (it may have been reset)"}, status=404)
        if other == me["user_id"]:
            return json_response({"error": "that's your own code"}, status=400)
        self.db.befriend(me["user_id"], other)
        await self._notify_friends_change(other, "friend-accepted", me["user_name"])
        return json_response({"relation": "friends", "friend": {"id": other, "name": self.db.user_name(other)}})

    def rec_item(self, item_type: str, item_id: str) -> dict | None:
        idx = self.library.index
        if item_type == "track" and (t := idx.tracks.get(item_id)):
            alb = idx.albums.get(t.album_id) if t.album_id else None
            return {"title": t.title, "subtitle": ", ".join(t.artists) or t.album_artist,
                    "imageId": t.album_id or t.id, "imageTag": alb.image_tag if alb else t.image_tag,
                    "albumId": t.album_id, "artistId": t.album_artist_id}
        if item_type == "album" and (a := idx.albums.get(item_id)):
            return {"title": a.name, "subtitle": a.artist, "imageId": a.id, "imageTag": a.image_tag,
                    "albumId": a.id, "artistId": a.artist_id}
        if item_type == "artist" and (art := idx.artists.get(item_id)):
            return {"title": art.name, "subtitle": None, "imageId": art.id, "imageTag": art.image_tag,
                    "albumId": None, "artistId": art.id}
        return None

    async def recommend(self, request):
        body = await request.json()
        item_type, item_id = body.get("itemType"), body.get("itemId")
        if item_type not in ("track", "album", "artist") or self.rec_item(item_type, item_id) is None:
            return json_response({"error": "unknown item"}, status=404)
        me = request["auth"]
        friends = self.db.friend_ids(me["user_id"])
        to = [u for u in body.get("toUserIds", []) if u in friends]
        if not to:
            return json_response({"error": "pick at least one friend"}, status=400)
        message = (str(body.get("message") or "").strip() or None)
        if message:
            message = message[:300]
        for uid in to:
            rid = self.db.add_recommendation(me["user_id"], uid, item_type, item_id, message)
            item = self.rec_item(item_type, item_id)
            what = getattr(item, "title", None) or getattr(item, "name", None) or item_type
            notices.add(self.db, uid, "recommendation", f"{me['user_name']} sent you a{'n' if item_type in ('album', 'artist') else ''} {'song' if item_type == 'track' else item_type}",
                        what + (f" \u2014 \u201c{message}\u201d" if message else ""), {"itemType": item_type, "itemId": item_id})
            # Live badge update on any of their phones that are open.
            payload = {"type": "recommendation", "id": rid, "from": me["user_name"],
                       "unread": self.unread_total(uid)}
            for s in list(self.presence.sessions.values()):
                if s.user_id == uid:
                    await self.presence.send(s.id, payload)
        return json_response({"sent": len(to)}, status=201)

    async def recommendations(self, request):
        out = []
        for r in self.db.recommendations(self.uid(request)):
            item = self.rec_item(r["item_type"], r["item_id"])
            if item is None:
                continue  # no longer in the library
            out.append({"id": r["id"], "from": r["from_name"], "itemType": r["item_type"],
                        "itemId": r["item_id"], "message": r["message"], "read": r["read_at"] is not None,
                        "sentAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["created"])), **item})
        return json_response({"items": out, "unread": sum(1 for o in out if not o["read"])})

    async def unread_recommendations(self, request):
        """Badge count: unread recommendations + friend requests waiting for you."""
        uid = self.uid(request)
        recs, reqs = self.db.unread_recommendations(uid), self.db.incoming_request_count(uid)
        turn = self.games_my_turn(uid)
        return json_response({"count": recs + reqs + turn, "recommendations": recs, "friendRequests": reqs,
                              "games": turn})

    async def read_recommendations(self, request):
        body = await request.json() if request.can_read_body else {}
        ids = body.get("ids") if isinstance(body, dict) else None
        self.db.mark_recommendations_read(self.uid(request), ids if isinstance(ids, list) else None)
        return web.Response(status=204)

    async def delete_recommendation(self, request):
        if not self.db.delete_recommendation(self.uid(request), request.match_info["id"]):
            raise web.HTTPNotFound()
        return web.Response(status=204)

    # ---- library reads

    async def albums(self, request):
        idx = self.library.index
        items = list(idx.albums.values())
        q = request.query
        if ids := self.ids_param(request, "ids"):
            items = [idx.albums[i] for i in ids if i in idx.albums]
        if aid := q.get("artistId"):
            art = idx.artists.get(aid)
            wanted = set(art.album_ids) if art else set()
            # Also albums the artist only appears on as a track artist.
            if art:
                wanted |= {idx.tracks[t].album_id for t in art.track_ids if idx.tracks[t].album_id}
            items = [a for a in items if a.id in wanted]
        if gid := q.get("genreId"):
            g = idx.genres.get(gid)
            wanted = set(g.album_ids) if g else set()
            items = [a for a in items if a.id in wanted]
        if term := fold(q.get("q", "")):
            items = [a for a in items if term in a.folded or term in fold(a.artist)]
            items.sort(key=lambda a: (not a.folded.startswith(term), a.folded))
        if q.get("favorites") == "true":
            favs, _ = self.user_data(request)
            items = [a for a in items if a.id in favs]
        out = [self.album_json(request, a) for a in items]
        sort = q.get("sort")
        desc = q.get("order", "asc") == "desc"
        if sort == "added":
            out.sort(key=lambda a: a["dateAdded"] or "", reverse=desc)
        elif sort == "played":
            out = [a for a in out if a["userData"]["lastPlayed"]]
            out.sort(key=lambda a: a["userData"]["lastPlayed"], reverse=desc)
        elif sort == "year":
            out.sort(key=lambda a: (a["year"] or 0, a["date"] or "", fold(a["name"])), reverse=desc)
        elif sort == "random":
            random.shuffle(out)
        elif sort == "name" or not q.get("q"):
            out.sort(key=lambda a: fold(a["name"]), reverse=desc)
        if (n := self.limit(request)) is not None:
            out = out[:n]
        return json_response({"items": out, "total": len(out)})

    async def tracks(self, request):
        idx = self.library.index
        q = request.query
        items = None
        if ids := self.ids_param(request, "ids"):
            items = [idx.tracks[i] for i in ids if i in idx.tracks]
        elif aid := q.get("albumId"):
            alb = idx.albums.get(aid)
            items = [idx.tracks[t] for t in alb.track_ids] if alb else []
        else:
            items = list(idx.tracks.values())
        if artist_ids := self.ids_param(request, "artistIds"):
            wanted = set()
            for a in artist_ids:
                if a in idx.artists:
                    wanted |= set(idx.artists[a].track_ids)
            items = [t for t in items if t.id in wanted]
        if gid := q.get("genreId"):
            g = idx.genres.get(gid)
            wanted = set(g.track_ids) if g else set()
            items = [t for t in items if t.id in wanted]
        if term := fold(q.get("q", "")):
            items = [t for t in items if term in t.folded]
            items.sort(key=lambda t: (not fold(t.title).startswith(term), fold(t.title)))
        if q.get("favorites") == "true":
            favs, _ = self.user_data(request)
            items = [t for t in items if t.id in favs]
        sort = q.get("sort")
        desc = q.get("order", "asc") == "desc"
        if sort == "album":
            items.sort(key=lambda t: (fold(t.album or "￿"), t.disc or 1, t.track or 9999, fold(t.title)), reverse=desc)
        elif sort == "name":
            items.sort(key=lambda t: fold(t.title), reverse=desc)
        elif sort == "added":
            items.sort(key=lambda t: t.added, reverse=desc)
        elif sort == "playCount":
            _, plays = self.user_data(request)
            items.sort(key=lambda t: (plays.get(t.id, (0, None))[0], fold(t.title)), reverse=desc)
        elif sort == "played":
            _, plays = self.user_data(request)
            items = [t for t in items if plays.get(t.id, (0, None))[1]]
            items.sort(key=lambda t: plays[t.id][1], reverse=desc)
        elif sort == "random":
            random.shuffle(items)
        if (n := self.limit(request)) is not None:
            items = items[:n]
        return json_response({"items": [self.track_json(request, t) for t in items], "total": len(items)})

    async def artists(self, request):
        idx = self.library.index
        items = list(idx.artists.values())
        if term := fold(request.query.get("q", "")):
            items = [a for a in items if term in a.folded]
            items.sort(key=lambda a: (not a.folded.startswith(term), len(a.folded), a.folded))
        else:
            items.sort(key=lambda a: a.folded)
        out = [self.artist_json(request, a) for a in items]
        if request.query.get("withImage") == "true":
            out = [a for a in out if a["imageTag"]]
        if (n := self.limit(request)) is not None:
            out = out[:n]
        return json_response({"items": out, "total": len(out)})

    async def artist_by_name(self, request):
        idx = self.library.index
        aid = idx.artist_by_name.get(fold(request.query.get("name", "")))
        if not aid:
            raise web.HTTPNotFound()
        return json_response(self.details_json(request, aid))

    async def genres(self, request):
        idx = self.library.index
        items = sorted(idx.genres.values(), key=lambda g: fold(g.name))
        return json_response({"items": [
            {"id": g.id, "name": g.name, "imageTag": None, "trackCount": len(g.track_ids),
             "albumCount": len(g.album_ids)} for g in items]})

    def details_json(self, request, item_id: str) -> dict | None:
        idx = self.library.index
        favs, _ = self.user_data(request)
        if alb := idx.albums.get(item_id):
            art = idx.artists.get(alb.artist_id) if alb.artist_id else None
            overview = (self.library.edits.get(("album", alb.id), {}).get("review")
                        or self.library.nfo_text(alb.folder, "album.nfo", ("review", "plot", "outline", "biography")))
            parent_backdrops = [file_tag(p) for p in art.backdrop_files] if art else []
            return {
                "id": alb.id, "name": alb.name, "type": "MusicAlbum", "overview": overview,
                "genres": alb.genres, "studios": [alb.label] if alb.label else [], "year": alb.year,
                "durationMs": sum(idx.tracks[t].duration_ms for t in alb.track_ids),
                "childCount": len(alb.track_ids), "imageTag": alb.image_tag, "backdropTags": [],
                "parentBackdropItemId": art.id if art and parent_backdrops else None,
                "parentBackdropTags": parent_backdrops, "artistName": alb.artist, "artistId": alb.artist_id,
                "isFavorite": alb.id in favs,
            }
        if art := idx.artists.get(item_id):
            genres = collections.Counter(g for t in art.track_ids for g in idx.tracks[t].genres)
            overview = (self.library.edits.get(("artist", art.id), {}).get("bio")
                        or self.library.nfo_text(art.folder, "artist.nfo", ("biography", "plot", "outline")))
            return {
                "id": art.id, "name": art.name, "type": "MusicArtist", "overview": overview,
                "genres": [g for g, _ in genres.most_common(5)], "studios": [], "year": None,
                "durationMs": sum(idx.tracks[t].duration_ms for t in art.track_ids),
                "childCount": len(art.album_ids), "imageTag": self.artist_image_tag(art),
                "backdropTags": [file_tag(p) for p in art.backdrop_files],
                "parentBackdropItemId": None, "parentBackdropTags": [], "artistName": art.name,
                "artistId": art.id, "isFavorite": art.id in favs,
            }
        if t := idx.tracks.get(item_id):
            alb = idx.albums.get(t.album_id) if t.album_id else None
            return {
                "id": t.id, "name": t.title, "type": "Audio", "overview": None, "genres": t.genres,
                "studios": [], "year": t.year, "durationMs": t.duration_ms, "childCount": 0,
                "imageTag": alb.image_tag if alb else None, "backdropTags": [],
                "parentBackdropItemId": None, "parentBackdropTags": [], "artistName": t.album_artist,
                "artistId": t.album_artist_id, "isFavorite": t.id in favs,
            }
        return None

    async def item_details(self, request):
        d = self.details_json(request, request.match_info["id"])
        if d is None:
            raise web.HTTPNotFound()
        return json_response(d)

    async def similar_albums(self, request):
        idx = self.library.index
        alb = idx.albums.get(request.match_info["id"])
        if not alb:
            raise web.HTTPNotFound()
        seed_genres = {fold(g) for g in alb.genres}
        scored = []
        for other in idx.albums.values():
            if other.id == alb.id:
                continue
            og = {fold(g) for g in other.genres}
            score = 0.0
            if seed_genres and og:
                score += 3 * len(seed_genres & og) / len(seed_genres | og)
            if other.artist_id == alb.artist_id:
                score += 1.0
            if alb.year and other.year and abs(alb.year - other.year) <= 5:
                score += 0.3
            if score > 0.3:
                scored.append((score + random.random() * 0.25, other))
        scored.sort(key=lambda x: -x[0])
        n = self.limit(request, 8)
        return json_response({"items": [self.album_json(request, a) for _, a in scored[:n]]})

    async def instant_mix(self, request):
        idx = self.library.index
        item_id = request.match_info["id"]
        seed: list = []
        if t := idx.tracks.get(item_id):
            seed = [t]
        elif alb := idx.albums.get(item_id):
            seed = [idx.tracks[x] for x in alb.track_ids]
        elif art := idx.artists.get(item_id):
            seed = [idx.tracks[x] for x in art.track_ids]
        elif g := idx.genres.get(item_id):
            seed = [idx.tracks[x] for x in g.track_ids]
        elif self.db.playlist_owner(item_id) == self.uid(request):
            seed = [idx.tracks[x] for x in self.db.playlist_tracks(item_id) if x in idx.tracks]
        if not seed:
            raise web.HTTPNotFound()
        n = self.limit(request, 100)
        genres = collections.Counter(fold(g) for t in seed for g in t.genres)
        artists = set(a for t in seed for a in t.artist_ids)
        total = sum(genres.values()) or 1
        scored = []
        for t in idx.tracks.values():
            s = sum(genres.get(fold(g), 0) for g in t.genres) / total * 4
            if artists & set(t.artist_ids):
                s += 1.5
            if s > 0:
                scored.append((s + random.random() * 2, t))
        scored.sort(key=lambda x: -x[0])
        per_album = collections.Counter()
        out, taken = [], set()
        if len(seed) == 1:
            out.append(seed[0])
            taken.add(seed[0].id)
            per_album[seed[0].album_id] += 1
        for _, t in scored:
            if len(out) >= n:
                break
            if t.id in taken or (t.album_id and per_album[t.album_id] >= 4):
                continue
            per_album[t.album_id] += 1
            taken.add(t.id)
            out.append(t)
        head, rest = (out[:1], out[1:]) if len(seed) == 1 else ([], out)
        random.shuffle(rest)
        return json_response({"items": [self.track_json(request, t) for t in head + rest]})

    # ---- favorites / plays

    def known_item(self, item_id: str) -> bool:
        idx = self.library.index
        return item_id in idx.tracks or item_id in idx.albums or item_id in idx.artists

    async def favorite_on(self, request):
        item_id = request.match_info["id"]
        if not self.known_item(item_id):
            raise web.HTTPNotFound()
        self.db.set_favorite(self.uid(request), item_id, True)
        return web.Response(status=204)

    async def favorite_off(self, request):
        self.db.set_favorite(self.uid(request), request.match_info["id"], False)
        return web.Response(status=204)

    async def mark_played(self, request):
        tid = request.match_info["id"]
        if tid not in self.library.index.tracks:
            raise web.HTTPNotFound()
        when = None
        if request.can_read_body:
            try:
                when = (await request.json()).get("datePlayed")
            except Exception:
                when = None
        when = when or request.query.get("datePlayed") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.db.mark_played(self.uid(request), tid, when)
        return web.Response(status=204)

    # ---- playlists

    def own_playlist(self, request) -> str:
        pid = request.match_info["id"]
        if self.db.playlist_owner(pid) != self.uid(request):
            raise web.HTTPNotFound()
        return pid

    async def playlists(self, request):
        rows = self.db.playlists(self.uid(request))
        if term := fold(request.query.get("q", "")):
            rows = [r for r in rows if term in fold(r["name"])]
        if (n := self.limit(request)) is not None:
            rows = rows[:n]
        return json_response({"items": [{"id": r["id"], "name": r["name"], "trackCount": r["n"]} for r in rows]})

    async def create_playlist(self, request):
        body = await request.json()
        name = str(body.get("name", "")).strip()
        if not name:
            return json_response({"error": "name required"}, status=400)
        ids = [t for t in body.get("trackIds", []) if t in self.library.index.tracks]
        pid = self.db.create_playlist(self.uid(request), name, ids)
        return json_response({"id": pid}, status=201)

    async def playlist_tracks(self, request):
        pid = self.own_playlist(request)
        idx = self.library.index
        items = [idx.tracks[t] for t in self.db.playlist_tracks(pid) if t in idx.tracks]
        return json_response({"items": [self.track_json(request, t) for t in items]})

    async def add_playlist_tracks(self, request):
        pid = self.own_playlist(request)
        body = await request.json()
        ids = [t for t in body.get("trackIds", []) if t in self.library.index.tracks]
        self.db.add_to_playlist(pid, ids)
        return web.Response(status=204)

    async def rename_playlist(self, request):
        pid = self.own_playlist(request)
        body = await request.json()
        if name := str(body.get("name", "")).strip():
            self.db.rename_playlist(pid, name)
        if "removePositions" in body:
            self.db.remove_from_playlist(pid, [int(p) for p in body["removePositions"]])
        return web.Response(status=204)

    async def delete_playlist(self, request):
        self.db.delete_playlist(self.own_playlist(request))
        return web.Response(status=204)

    # ---- lyrics / prefs

    async def lyrics(self, request):
        t = self.library.index.tracks.get(request.match_info["id"])
        if not t:
            raise web.HTTPNotFound()
        lines = await asyncio.get_running_loop().run_in_executor(None, self.library.lyrics_for, t)
        if not lines:
            raise web.HTTPNotFound()
        return json_response({"synced": "startMs" in lines[0], "lines": lines})

    async def get_pref(self, request):
        value = self.db.get_pref(self.uid(request), request.match_info["key"])
        return json_response(value if value is not None else {})

    async def put_pref(self, request):
        body = await request.json()
        if not isinstance(body, dict):
            return json_response({"error": "expected a JSON object"}, status=400)
        self.db.put_pref(self.uid(request), request.match_info["key"], body)
        return web.Response(status=204)

    # ---- Guess the Song

    def games_my_turn(self, uid: str) -> int:
        return sum(1 for g in games.games_of(self.db, uid)
                   if not g.get("practice") and self._game_status(g, uid) == "your-turn")

    @staticmethod
    def _game_status(g: dict, uid: str) -> str:
        if g.get("finished"):
            return "done"
        mine = sum(1 for i in range(len(g["rounds"])) if (uid, i) in g["answers"])
        return "waiting" if mine == len(g["rounds"]) else "your-turn"

    def _game_summary(self, g: dict, uid: str) -> dict:
        other = g["player_b"] if g["player_a"] == uid else g["player_a"]
        sc = games.score(g)
        me, them = sc["players"][uid], sc["players"][other]
        # Only rounds I've answered count toward what I can see of their score.
        seen = [i for i in range(len(g["rounds"])) if (uid, i) in g["answers"]]
        their_won = sum(1 for i in seen if games.round_winner(g, i) == other)
        result = None
        if sc["winner"] is not None:
            result = "draw" if sc["winner"] == "" else "win" if sc["winner"] == uid else "loss"
        return {
            "id": g["id"],
            "opponent": {"id": other, "name": games.BOT_NAME if g.get("practice") else self.db.user_name(other) or "?"},
            "practice": bool(g.get("practice")),
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(g["created"])),
            "rounds": len(g["rounds"]), "status": self._game_status(g, uid), "iChallenged": g["player_a"] == uid,
            "kind": g.get("kind") or "song",
            "myAnswered": me["answered"], "theirAnswered": them["answered"],
            "myScore": me["won"], "theirScore": their_won, "result": result,
            "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(g["created"] + games.EXPIRE_S)),
            "expired": games.expired(g),
        }

    def _game_for(self, request) -> dict:
        g = games.get(self.db, request.match_info["id"])
        uid = self.uid(request)
        if not g or uid not in (g["player_a"], g["player_b"]):
            raise web.HTTPNotFound()
        return g

    async def _notify_game(self, user_id: str, kind: str, from_name: str, game_id: str):
        if user_id == games.BOT:
            return
        g = games.get(self.db, game_id)
        payload = {"type": kind, "from": from_name, "gameId": game_id, "unread": self.unread_total(user_id),
                   "game": (g or {}).get("kind") or "song"}
        for s in list(self.presence.sessions.values()):
            if s.user_id == user_id:
                await self.presence.send(s.id, payload)

    async def games_list(self, request):
        uid = self.uid(request)
        # Clips of games that ended (finished or expired) aren't needed any more.
        clips = self.cache / "clips"
        if clips.is_dir():
            cutoff = time.time() - games.EXPIRE_S - 3600
            for f in clips.glob("*.mp3"):
                if f.stat().st_mtime < cutoff:
                    f.unlink(missing_ok=True)
        items, records = [], {}
        since = time.time() - games.HISTORY_DAYS * 86400
        for g in games.games_of(self.db, uid):
            summary = self._game_summary(g, uid)
            if summary["practice"]:
                # Practice: only while it's being played, never in history or records.
                if summary["status"] != "done":
                    items.append(summary)
                continue
            if summary["status"] != "done" or (g.get("finished") or g["created"]) >= since:
                items.append(summary)
            opp = summary["opponent"]
            rec = records.setdefault(opp["id"], {"friendId": opp["id"], "name": opp["name"],
                                                 "wins": 0, "losses": 0, "draws": 0})
            if summary["result"] == "win":
                rec["wins"] += 1
            elif summary["result"] == "loss":
                rec["losses"] += 1
            elif summary["result"] == "draw":
                rec["draws"] += 1
        order = {"your-turn": 0, "waiting": 1, "done": 2}
        items.sort(key=lambda i: order[i["status"]])
        try:
            tz = int(request.query.get("tz", "0"))
        except ValueError:
            tz = 0
        left = {k: max(0, games.DAILY_LIMIT - games.started_today(self.db, uid, k, tz)) for k in ("song", "cover")}
        return json_response({"items": items[:200],
                              "records": sorted(records.values(), key=lambda r: r["name"].casefold()),
                              "myTurn": sum(1 for i in items if i["status"] == "your-turn" and not i["practice"]),
                              "left": left, "dailyLimit": games.DAILY_LIMIT})

    async def game_new(self, request):
        body = await request.json()
        me = request["auth"]
        practice = bool(body.get("practice"))
        other = me["user_id"] if practice else str(body.get("friendId", ""))
        if not practice and other not in self.db.friend_ids(me["user_id"]):
            return json_response({"error": "you can only challenge friends"}, status=400)
        kind = str(body.get("kind", "song"))
        if kind not in ("song", "cover"):
            return json_response({"error": "kind is song or cover"}, status=400)
        if not practice:
            try:
                tz = int(body.get("tzOffsetMinutes", 0))
            except (TypeError, ValueError):
                tz = 0
            if games.started_today(self.db, me["user_id"], kind, tz) >= games.DAILY_LIMIT:
                return json_response({"error": f"You can start {games.DAILY_LIMIT} of these a day. Practice is unlimited.",
                                      "limit": True}, status=429)
        avoid = games.recent_items(self.db, me["user_id"], other, kind)
        idx = self.library.index
        if kind == "song":
            rounds = await asyncio.get_running_loop().run_in_executor(
                None, lambda: games.pick_rounds(self.db, idx, me["user_id"], other, avoid=avoid,
                                                lyrics_for=self.library.lyrics_for))
        else:
            rounds = games.pick_cover_rounds(self.db, idx, me["user_id"], other, self._album_has_art, avoid=avoid)
        if not rounds:
            what = "songs" if kind == "song" else "albums with cover art"
            return json_response({"error": f"the library needs at least 4 {what}"}, status=409)
        if practice:
            gid = games.create_practice(self.db, me["user_id"], rounds, kind)
        else:
            gid = games.create(self.db, me["user_id"], other, rounds, kind)
            name = "Cover Reveal" if kind == "cover" else "Guess the Song"
            notices.add(self.db, other, "game-challenge", "New game",
                        f"{me['user_name']} challenged you to {name}", {"gameId": gid})
            await self._notify_game(other, "game-challenge", me["user_name"], gid)
        return json_response(self._game_summary(games.get(self.db, gid), me["user_id"]), status=201)

    def _album_has_art(self, alb) -> bool:
        if self.library.custom_file("album", alb.id) or alb.cover_file:
            return True
        if self.fetcher.path("album", alb.id).is_file():
            return True
        return bool(alb.cover_track and embedded_picture(alb.cover_track))

    def _round_options(self, g: dict, r: dict) -> list[dict]:
        if g.get("kind") == "cover":
            return r["ol"]
        return [self._option_json(o) for o in r["o"]]

    def _reveal(self, g: dict, r: dict) -> dict | None:
        """What the round was: shown once you've answered."""
        idx = self.library.index
        if g.get("kind") == "cover":
            al = idx.albums.get(r["al"])
            if al is None:
                return None
            return {"title": al.name, "subtitle": al.artist, "imageId": al.id, "imageTag": al.image_tag,
                    "albumId": al.id, "question": r["k"]}
        t = idx.tracks.get(r["t"])
        if t is None:
            return None
        return {"title": t.title, "subtitle": ", ".join(t.artists) or t.album_artist,
                "imageId": t.album_id or t.id, "imageTag": t.image_tag, "albumId": t.album_id}

    def _option_json(self, tid: str) -> dict:
        t = self.library.index.tracks.get(tid)
        if t is None:
            return {"title": "?", "artist": ""}
        return {"title": t.title, "artist": ", ".join(t.artists) or t.album_artist}

    async def game_detail(self, request):
        g = self._game_for(request)
        uid = self.uid(request)
        other = g["player_b"] if g["player_a"] == uid else g["player_a"]
        rounds = []
        for i, r in enumerate(g["rounds"]):
            mine = g["answers"].get((uid, i))
            item = {"index": i, "options": self._round_options(g, r), "answered": mine is not None,
                    "question": r.get("k", "song")}
            if mine is not None:
                # The answer, the song and their result only once you've answered.
                item["mine"] = mine
                item["answer"] = r["a"]
                item["reveal"] = self._reveal(g, r)
                t = self.library.index.tracks.get(r["t"]) if "t" in r else None
                if t is not None:
                    item["track"] = self.track_json(request, t)
                theirs = g["answers"].get((other, i))
                if theirs is not None:
                    item["theirs"] = theirs
                w = games.round_winner(g, i)
                item["winner"] = None if w is None else "tie" if w == "" else "me" if w == uid else "them"
            rounds.append(item)
        return json_response({**self._game_summary(g, uid), "clipMs": games.CLIP_MS, "maxMs": games.MAX_MS,
                              "items": rounds})

    async def game_cover(self, request):
        """Cover Reveal: the round's album cover (the album id never reaches the phone)."""
        g = self._game_for(request)
        try:
            r = g["rounds"][int(request.match_info["round"])]
        except (ValueError, IndexError):
            raise web.HTTPNotFound()
        if g.get("kind") != "cover":
            raise web.HTTPNotFound()
        loop = asyncio.get_running_loop()
        path = await loop.run_in_executor(None, self._image_file, r["al"], "primary", 0, 600)
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": "image/jpeg", "Cache-Control": "private, no-store"})

    async def game_clip(self, request):
        g = self._game_for(request)
        try:
            n = int(request.match_info["round"])
            r = g["rounds"][n]
        except (ValueError, IndexError):
            raise web.HTTPNotFound()
        t = self.library.index.tracks.get(r.get("t", ""))
        if t is None or not t.path.is_file():
            raise web.HTTPNotFound()
        if not self.config.ffmpeg:
            return json_response({"error": "games need ffmpeg on the server"}, status=415)
        clips = self.cache / "clips"
        clips.mkdir(parents=True, exist_ok=True)
        path = clips / f"{g['id']}-{n}-{games.CLIP_MS}.mp3"
        if not path.is_file():
            # Cut just the 8 seconds (the song id never reaches the phone).
            proc = await asyncio.create_subprocess_exec(
                self.config.ffmpeg, "-nostdin", "-loglevel", "error", "-ss", f"{r['s'] / 1000:.3f}",
                "-t", f"{games.CLIP_MS / 1000:.3f}", "-i", str(t.path), "-map", "0:a:0", "-vn",
                "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            data, _ = await proc.communicate()
            if proc.returncode != 0 or not data:
                return json_response({"error": "couldn't cut the clip"}, status=500)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        return web.FileResponse(path, headers={"Content-Type": "audio/mpeg", "Cache-Control": "private, no-store"})

    async def game_answer(self, request):
        g = self._game_for(request)
        me = request["auth"]
        uid = me["user_id"]
        body = await request.json()
        try:
            n = int(body.get("round"))
            choice = int(body.get("choice", -1))
            ms = int(body.get("ms", games.MAX_MS))
        except (TypeError, ValueError):
            return json_response({"error": "round, choice and ms are numbers"}, status=400)
        if not 0 <= n < len(g["rounds"]):
            raise web.HTTPNotFound()
        if g.get("finished") and (uid, n) not in g["answers"]:
            return json_response({"error": "this game has expired"}, status=410)
        was_done = bool(g.get("finished"))
        a = games.answer(self.db, g, uid, n, choice, ms)
        if a is None:
            return json_response({"error": "already answered"}, status=409)
        other = g["player_b"] if g["player_a"] == uid else g["player_a"]
        if g.get("finished") and not was_done:
            self._level_cache.pop(uid, None)
            self._level_cache.pop(other, None)
            for f in (self.cache / "clips").glob(f"{g['id']}-*.mp3"):
                f.unlink(missing_ok=True)
            self._game_result_notices(g["id"])
            await self._notify_game(other, "game-finished", me["user_name"], g["id"])
        theirs = g["answers"].get((other, n))
        w = games.round_winner(g, n)
        r = g["rounds"][n]
        t = self.library.index.tracks.get(r["t"]) if "t" in r else None
        return json_response({
            **a, "answer": r["a"], "track": self.track_json(request, t) if t else None,
            "reveal": self._reveal(g, r),
            "theirs": theirs, "winner": None if w is None else "tie" if w == "" else "me" if w == uid else "them",
            "finished": bool(g.get("finished")),
        })

    async def game_decline(self, request):
        """Decline a challenge you haven't started (finished games stay for the records)."""
        g = self._game_for(request)
        uid = self.uid(request)
        started = any(u == uid for (u, _) in g["answers"])
        if not g.get("practice") and (g.get("finished") or g["player_a"] == uid or started):
            return json_response({"error": "only a challenge you haven't started can be declined"}, status=409)
        games.delete(self.db, g["id"])
        for f in (self.cache / "clips").glob(f"{g['id']}-*.mp3"):
            f.unlink(missing_ok=True)
        return web.Response(status=204)

    async def friend_mixes(self, request):
        """Home: a mix inspired by each friend, plus a Friends Mix of everyone (new each day)."""
        uid = self.uid(request)
        idx = self.library.index
        day = time.strftime("%Y-%m-%d")

        def build():
            out = []
            friends = sorted(self.db.friend_ids(uid), key=lambda f: (self.db.user_name(f) or "").casefold())
            for f in friends:
                rng = random.Random(f"{uid}|{f}|{day}")
                mix = friendmix.friend_mix(self.db, idx, uid, f, rng)
                if len(mix) >= 8:
                    out.append(("friend", f, self.db.user_name(f) or "?", mix))
            if len(friends) >= 2:
                mix = friendmix.blend_mix(self.db, idx, uid, friends, random.Random(f"{uid}|all|{day}"))
                if len(mix) >= 8:
                    out.insert(0, ("blend", "", "", mix))
            return out
        built = await asyncio.get_running_loop().run_in_executor(None, build)
        return json_response({"items": [
            {"kind": kind, "friendId": fid or None, "name": name,
             "tracks": [self.track_json(request, t) for t in mix]}
            for kind, fid, name, mix in built]})

    # ---- phone notifications

    def _game_result_notices(self, game_id: str):
        g = games.get_raw(self.db, game_id)
        if not g or g.get("practice") or not g.get("finished"):
            return
        sc = games.score(g)
        name = "Cover Reveal" if g.get("kind") == "cover" else "Guess the Song"
        for me, other in ((g["player_a"], g["player_b"]), (g["player_b"], g["player_a"])):
            mine, theirs = sc["players"][me]["won"], sc["players"][other]["won"]
            them = self.db.user_name(other) or "your friend"
            if sc["winner"] == me:
                title, body = "You won! \U0001F3C6", f"{name} vs {them}: {mine}\u2013{theirs}"
            elif sc["winner"] == other:
                title, body = f"{them} won", f"{name}: {mine}\u2013{theirs}. Get them next time!"
            else:
                title, body = "It's a draw", f"{name} vs {them}: {mine}\u2013{theirs}"
            notices.add(self.db, me, "game-result", title, body, {"gameId": g["id"]})

    async def notifications(self, request):
        uid = self.uid(request)
        try:
            after = int(request.query.get("after", "-1"))
        except ValueError:
            after = -1
        if after < 0:
            # First call from a phone: start from now (no backlog of old notices).
            return json_response({"items": [], "latestId": notices.latest_id(self.db, uid)})
        items = notices.after(self.db, uid, after)
        return json_response({"items": items, "latestId": items[-1]["id"] if items else after})

    # ---- avatars

    def _avatar_path(self, user_id: str) -> Path:
        return self.avatars / f"{user_id}.jpg"

    async def avatar_tags(self, request):
        """Picture versions for you and your friends ({userId: {name, tag}}); no tag = no picture."""
        uid = self.uid(request)
        out = {}
        for u in [uid, *self.db.friend_ids(uid)]:
            p = self._avatar_path(u)
            out[u] = {"name": self.db.user_name(u) or "", "tag": str(int(p.stat().st_mtime)) if p.is_file() else None}
        return json_response(out)

    async def set_avatar(self, request):
        data = await request.read()
        if not data or len(data) > 8 * 1024 * 1024:
            return json_response({"error": "send an image up to 8 MB"}, status=400)

        def save():
            from PIL import Image, ImageOps
            import io
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
            im = ImageOps.fit(im, (512, 512), Image.LANCZOS)
            self.avatars.mkdir(parents=True, exist_ok=True)
            tmp = self._avatar_path(self.uid(request)).with_suffix(".tmp")
            im.save(tmp, "JPEG", quality=88)
            tmp.replace(self._avatar_path(self.uid(request)))
        try:
            await asyncio.get_running_loop().run_in_executor(None, save)
        except Exception:
            return json_response({"error": "that isn't an image"}, status=400)
        p = self._avatar_path(self.uid(request))
        return json_response({"tag": str(int(p.stat().st_mtime))})

    async def delete_avatar(self, request):
        self._avatar_path(self.uid(request)).unlink(missing_ok=True)
        return web.Response(status=204)

    async def get_avatar(self, request):
        p = self._avatar_path(request.match_info["id"])
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": "image/jpeg", "Cache-Control": "private, max-age=31536000"})


    # ---- streaming

    async def stream(self, request):
        t = self.library.index.tracks.get(request.match_info["id"])
        if not t or not t.path.is_file():
            raise web.HTTPNotFound()
        want_mp3 = request.query.get("format") == "mp3"
        if t.direct and not want_mp3:
            mime = MIME.get(t.path.suffix.lower()) or mimetypes.guess_type(t.path.name)[0] or "application/octet-stream"
            return web.FileResponse(t.path, headers={"Content-Type": mime, "Cache-Control": "private, max-age=86400"})
        if not self.config.ffmpeg:
            return json_response({"error": "this file needs ffmpeg to play, and ffmpeg isn't installed"}, status=415)
        try:
            kbps = max(64, min(320, int(request.query.get("bitrate", "320"))))
        except ValueError:
            kbps = 320
        proc = await asyncio.create_subprocess_exec(
            self.config.ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(t.path), "-map", "0:a:0",
            "-vn", "-c:a", "libmp3lame", "-b:a", f"{kbps}k", "-f", "mp3", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        resp = web.StreamResponse(headers={"Content-Type": "audio/mpeg", "Accept-Ranges": "none"})
        await resp.prepare(request)
        try:
            while chunk := await proc.stdout.read(64 * 1024):
                await resp.write(chunk)
            await resp.write_eof()
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
        return resp

    # ---- images

    async def image(self, request):
        item_id = request.match_info["id"]
        kind = request.query.get("type", "primary")
        try:
            width = max(32, min(2000, int(request.query.get("w", "600"))))
            index = int(request.query.get("index", "0"))
        except ValueError:
            raise web.HTTPBadRequest()
        loop = asyncio.get_running_loop()
        path = await loop.run_in_executor(None, self._image_file, item_id, kind, index, width)
        if path is None:
            raise web.HTTPNotFound()
        cache = "public, max-age=31536000, immutable" if request.query.get("tag") else "private, max-age=3600"
        return web.FileResponse(path, headers={"Content-Type": "image/jpeg", "Cache-Control": cache})

    def _fetched(self, kind: str, item_id: str):
        p = self.fetcher.path(kind, item_id)
        return (p, file_tag(p)) if p.is_file() else (None, None)

    def _image_source(self, item_id: str, kind: str, index: int):
        """(path to an image file | bytes from an embedded tag, tag) for an item.
        Files in the music folder win; downloaded artwork fills the gaps."""
        idx = self.library.index
        if t := idx.tracks.get(item_id):
            if t.album_id:
                item_id = t.album_id
            elif kind == "primary":
                if c := self.library.custom_file("track", t.id):
                    return c, file_tag(c)
                # A single (no album): the artist's picture, else the song's own cover.
                art_id = t.album_artist_id or (t.artist_ids[0] if t.artist_ids else None)
                if art_id and art_id in idx.artists:
                    src = self._image_source(art_id, "primary", 0)
                    if src[0]:
                        return src
                data = embedded_picture(t.path)
                return (data, file_tag(t.path)) if data else self._fetched("track", t.id)
            else:
                return None, None
        if alb := idx.albums.get(item_id):
            if kind == "backdrop":
                art = idx.artists.get(alb.artist_id) if alb.artist_id else None
                return self._image_source(art.id, kind, index) if art else (None, None)
            if c := self.library.custom_file("album", alb.id):
                return c, file_tag(c)
            if alb.cover_file:
                return alb.cover_file, file_tag(alb.cover_file)
            if alb.cover_track:
                data = embedded_picture(alb.cover_track)
                if data:
                    return data, file_tag(alb.cover_track)
            return self._fetched("album", alb.id)
        if art := idx.artists.get(item_id):
            if kind == "backdrop":
                if 0 <= index < len(art.backdrop_files):
                    p = art.backdrop_files[index]
                    return p, file_tag(p)
                return None, None
            if c := self.library.custom_file("artist", art.id):
                return c, file_tag(c)
            if art.image_file:
                return art.image_file, art.image_tag
            return self._fetched("artist", art.id)
        return None, None

    def _image_file(self, item_id, kind, index, width) -> Path | None:
        src, tag = self._image_source(item_id, kind, index)
        if src is None:
            return None
        out = self.cache / "img" / f"{item_id}-{kind}{index}-{width}-{tag}.jpg"
        if out.exists():
            return out
        from PIL import Image, ImageOps
        try:
            img = Image.open(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
            img = ImageOps.exif_transpose(img).convert("RGB")
            if img.width > width:
                img = img.resize((width, max(1, round(img.height * width / img.width))), Image.LANCZOS)
            tmp = out.with_suffix(".tmp")
            img.save(tmp, "JPEG", quality=85, optimize=True)
            tmp.replace(out)
        except Exception as e:
            log.info("bad image for %s: %s", item_id, e)
            return None
        return out

    # ---- metadata editor (web page, admins only)
    #
    # Edits live in the database and uploads in <data>/custom, layered over
    # the file tags at every scan. The music folder is never written to
    # (it's mounted read-only), and ids don't change, so favorites,
    # playlists and play counts stay attached.

    KINDS = {"song": "track", "album": "album", "artist": "artist"}

    def _meta_obj(self, request):
        self.require_admin(request)
        kind, item_id = request.match_info["kind"], request.match_info["id"]
        idx = self.library.index
        table = {"song": idx.tracks, "album": idx.albums, "artist": idx.artists}.get(kind)
        if table is None:
            raise web.HTTPBadRequest(text=json.dumps({"error": "unknown kind"}), content_type="application/json")
        obj = table.get(item_id)
        if obj is None:
            raise web.HTTPNotFound(text=json.dumps({"error": "not found"}), content_type="application/json")
        return kind, obj

    def _edited(self, kind: str, item_id: str) -> bool:
        lib = self.library
        if (self.KINDS[kind], item_id) in lib.edits:
            return True
        files = {"song": ("track", "lyrics"), "album": ("album",), "artist": ("artist", "backdrop")}[kind]
        return any(lib.custom_file(f, item_id) for f in files)

    def _meta_summary(self, kind: str, o) -> dict:
        idx = self.library.index
        if kind == "song":
            alb = idx.albums.get(o.album_id) if o.album_id else None
            return {"id": o.id, "name": o.title, "subtitle": " · ".join(x for x in [", ".join(o.artists), o.album] if x),
                    "imageId": o.album_id or o.id, "imageTag": alb.image_tag if alb else o.image_tag,
                    "edited": self._edited(kind, o.id)}
        if kind == "album":
            return {"id": o.id, "name": o.name, "subtitle": " · ".join(str(x) for x in [o.artist, o.year] if x),
                    "imageId": o.id, "imageTag": o.image_tag, "edited": self._edited(kind, o.id)}
        return {"id": o.id, "name": o.name,
                "subtitle": f"{len(o.album_ids)} albums · {len(o.track_ids)} songs",
                "imageId": o.id, "imageTag": o.image_tag, "edited": self._edited(kind, o.id)}

    async def meta_search(self, request):
        self.require_admin(request)
        kind = request.query.get("type", "song")
        idx = self.library.index
        table = {"song": idx.tracks, "album": idx.albums, "artist": idx.artists}.get(kind)
        if table is None:
            raise web.HTTPBadRequest()
        words = fold(request.query.get("q", "")).split()
        if kind == "album":
            hay = lambda o: o.folded + " " + fold(o.artist)
        else:
            hay = lambda o: o.folded
        if kind == "song":  # songs also match by their folder names
            hay = lambda o: o.folded + " " + fold(self._folder(o)[0])
        items = [o for o in table.values() if all(w in hay(o) for w in words)]
        if request.query.get("edited") == "1":
            items = [o for o in items if self._edited(kind, o.id)]
        if kind == "song":
            # Grouped by folder: Artist folder / Album folder, songs in disc/track order.
            items.sort(key=lambda o: (fold(self._folder(o)[0]), o.disc or 0, o.track or 0, fold(o.title)))
            limit = self.limit(request, 300)
            shown = items[:limit]
            groups: dict[str, dict] = {}
            for o in shown:
                folder, album, artist = self._folder(o)
                g = groups.setdefault(folder, {"folder": folder, "album": album, "albumArtist": artist,
                                               "ids": [], "matches": True})
                g["ids"].append(o.id)
                if (album and o.album != album) or (artist and o.album_artist != artist):
                    g["matches"] = False
            out = []
            for o in shown:
                d = self._meta_summary(kind, o)
                d["folder"] = self._folder(o)[0]
                out.append(d)
            return json_response({"total": len(items), "items": out, "groups": list(groups.values())})
        name = lambda o: o.name
        items.sort(key=lambda o: fold(name(o)))
        limit = self.limit(request, 80)
        return json_response({"total": len(items), "items": [self._meta_summary(kind, o) for o in items[:limit]]})

    _DISC_DIR = re.compile(r"^(cd|disc|disk|disco)\s*\d+$", re.I)
    _YEAR = re.compile(r"\s*[\(\[]\s*\d{4}\s*[\)\]]\s*$|^\s*\d{4}\s*-\s+")

    def _folder(self, t) -> tuple[str, str | None, str | None]:
        """(folder, album from folder name, album artist from the folder above).
        Music/Barak/Generación (2017)/CD1/01.mp3 -> ("Barak/Generación (2017)", "Generación", "Barak")."""
        dirs = list(t.path.relative_to(self.library.root).parts[:-1])
        if dirs and self._DISC_DIR.match(dirs[-1]):
            dirs = dirs[:-1]
        folder = "/".join(dirs)
        if len(dirs) >= 2:
            return folder, self._YEAR.sub("", dirs[-1]).strip() or dirs[-1], dirs[-2]
        if len(dirs) == 1:
            return folder, None, dirs[0]
        return folder, None, None

    async def meta_use_folders(self, request):
        """Album = album folder name, album artist = the artist folder above it.
        {"folders": [...]} or {"all": true}."""
        self.require_admin(request)
        body = await request.json()
        want = set(body.get("folders") or [])
        n = 0
        for t in list(self.library.index.tracks.values()):
            folder, album, artist = self._folder(t)
            if not (body.get("all") or folder in want) or not (album or artist):
                continue
            fields = {}
            if album and t.album != album:
                fields["album"] = album
            if artist and t.album_artist != artist:
                fields["albumArtist"] = artist
            if fields:
                self._apply_fields("song", t, fields)
                n += 1
        if n:
            await self._rebuild()
        return json_response({"updated": n})

    async def meta_suggest(self, request):
        """Names already in the library, for type-ahead in the editor."""
        self.require_admin(request)
        idx = self.library.index
        def uniq(names):
            seen = {}
            for n in names:
                if n and fold(n) not in seen:
                    seen[fold(n)] = n
            return sorted(seen.values(), key=fold)
        return json_response({
            "artists": uniq(a.name for a in idx.artists.values()),
            "albums": uniq(a.name for a in idx.albums.values()),
            "genres": uniq([*(g.name for g in idx.genres.values()),
                            *(g for alb in idx.albums.values() for g in alb.genres)]),
        })

    def _meta_detail(self, kind: str, o) -> dict:
        lib = self.library
        e = lib.edits.get((self.KINDS[kind], o.id), {})
        out = self._meta_summary(kind, o)
        if kind == "song":
            meta = self.db.cached_meta(o.path.relative_to(lib.root).as_posix()) or {}
            text, source = lib.lyrics_text_for(o)
            out.update({
                "fields": {"title": o.title, "artists": o.artists, "albumArtist": o.album_artist, "album": o.album,
                           "track": o.track, "disc": o.disc, "genres": o.genres, "year": o.year},
                "original": {k: meta.get(k) for k in TRACK_FIELDS},
                "editedFields": sorted(k for k in e if k != "_auto"), "autoFields": e.get("_auto", []),
                "file": o.path.relative_to(lib.root).as_posix(), "albumId": o.album_id,
                "lyrics": text, "lyricsSource": source,
                "customLyrics": lib.custom_file("lyrics", o.id) is not None,
                "customPicture": lib.custom_file("track", o.id) is not None,
                "canUploadPicture": o.album_id is None,
            })
        elif kind == "album":
            review = lib.nfo_text(o.folder, "album.nfo", ("review", "plot", "outline", "biography"))
            out.update({
                "fields": {"name": o.name, "year": o.year, "genres": o.genres, "label": o.label,
                           "review": e.get("review") or review},
                "original": {**o.original, "review": review}, "editedFields": sorted(k for k in e if k != "_auto"),
                "autoFields": e.get("_auto", []),
                "artist": o.artist, "artistId": o.artist_id, "trackCount": len(o.track_ids),
                "customPicture": lib.custom_file("album", o.id) is not None,
                "canUploadPicture": True,
            })
        else:
            bio = lib.nfo_text(o.folder, "artist.nfo", ("biography", "plot", "outline"))
            out.update({
                "fields": {"name": o.name, "bio": e.get("bio") or bio},
                "original": {**o.original, "bio": bio}, "editedFields": sorted(k for k in e if k != "_auto"),
                "autoFields": e.get("_auto", []),
                "customPicture": lib.custom_file("artist", o.id) is not None,
                "customBackdrop": lib.custom_file("backdrop", o.id) is not None,
                "backdropTag": file_tag(o.backdrop_files[0]) if o.backdrop_files else None,
                "canUploadPicture": True,
            })
        return out

    def _rebuild_sync(self):
        self.library.rebuild()
        self.fetcher.apply_existing()

    async def _rebuild(self):
        await asyncio.get_running_loop().run_in_executor(None, self._rebuild_sync)

    # ---- auto-fix (whole library, from the web page)

    def _autofix_json(self) -> dict:
        a = self.autotag
        return {"running": a.running, "progress": a.progress or None, "lastRun": a.last_run or None,
                "options": a.options, "stopping": a.running and a.stop}

    async def autofix_status(self, request):
        self.require_admin(request)
        return json_response(self._autofix_json())

    async def autofix_start(self, request):
        self.require_admin(request)
        if not self.autotag.running:
            try:
                options = await request.json()
            except Exception:
                options = {}
            self.autotag.running = True  # claimed before the thread starts
            self.autotag.progress = {"done": 0, "total": 0, "current": None, "starting": True}

            async def go():
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self.autotag.run, options, True)
                except Exception:
                    log.exception("auto-fix failed")
                    self.autotag.running = False
            asyncio.get_running_loop().create_task(go())
            await asyncio.sleep(0)
        return json_response(self._autofix_json(), status=202)

    async def autofix_stop(self, request):
        self.require_admin(request)
        self.autotag.stop = True
        return json_response(self._autofix_json())

    async def autofix_undo(self, request):
        self.require_admin(request)
        if self.autotag.running:
            return json_response({"error": "Wait for the auto-fix to finish or stop it first."}, status=409)
        n = await asyncio.get_running_loop().run_in_executor(None, self.autotag.undo)
        return json_response({"undone": n, **self._autofix_json()})

    def _reload(self, kind: str, item_id: str) -> dict:
        idx = self.library.index
        o = {"song": idx.tracks, "album": idx.albums, "artist": idx.artists}[kind].get(item_id)
        return self._meta_detail(kind, o) if o else {"id": item_id, "gone": True}

    async def meta_get(self, request):
        kind, o = self._meta_obj(request)
        return json_response(self._meta_detail(kind, o))

    @staticmethod
    def _clean(field: str, v):
        """Normalize one field from the web form. None / "" = not set."""
        if field in ("artists", "genres"):
            if isinstance(v, str):
                v = v.split(";")
            out = []
            for x in v or []:
                x = str(x).strip()
                if x and x not in out:
                    out.append(x)
            return out
        if field in ("track", "disc", "year"):
            if v in (None, ""):
                return None
            try:
                n = int(str(v).strip())
            except ValueError:
                raise web.HTTPBadRequest(text=json.dumps({"error": f"{field} must be a number"}),
                                         content_type="application/json")
            return n or None
        v = str(v).strip() if v is not None else ""
        return v or None

    async def meta_put(self, request):
        kind, o = self._meta_obj(request)
        body = await request.json()
        self._apply_fields(kind, o, body.get("fields", body))
        await self._rebuild()
        return json_response(self._reload(kind, o.id))

    async def meta_bulk(self, request):
        """Same fields on many songs at once: {"ids": [...], "fields": {...}}.
        Only the fields sent change; each song keeps the rest."""
        self.require_admin(request)
        body = await request.json()
        fields = {k: v for k, v in (body.get("fields") or {}).items()
                  if k in ("album", "albumArtist", "artists", "year", "genres", "disc")}
        idx = self.library.index
        songs = [idx.tracks[i] for i in body.get("ids") or [] if i in idx.tracks]
        if not songs or not fields:
            return json_response({"error": "Pick some songs and at least one field."}, status=400)
        for t in songs:
            self._apply_fields("song", t, fields)
        await self._rebuild()
        return json_response({"updated": len(songs)})

    def _apply_fields(self, kind: str, o, fields: dict):
        detail = self._meta_detail(kind, o)
        allowed = {"song": TRACK_FIELDS, "album": ("name", "year", "genres", "label", "review"),
                   "artist": ("name", "bio")}[kind]
        ekind = self.KINDS[kind]
        e = dict(self.db.get_edit(ekind, o.id))
        before = dict(e)
        for f in allowed:
            if f not in fields:
                continue
            v = self._clean(f, fields[f])
            orig = self._clean(f, detail["original"].get(f))
            required = f in ("title", "name") or (f == "artists")
            if v == orig or (required and not v):
                e.pop(f, None)  # back to what the file says
            else:
                e[f] = v
        # A field changed here becomes the person's own (no longer "auto").
        auto = [f for f in e.get("_auto", []) if f in e and e[f] == before.get(f)]
        if auto:
            e["_auto"] = auto
        else:
            e.pop("_auto", None)
        self.db.set_edit(ekind, o.id, e)

    async def meta_reset(self, request):
        kind, o = self._meta_obj(request)
        self.db.set_edit(self.KINDS[kind], o.id, {})
        files = {"song": ("track", "lyrics"), "album": ("album",), "artist": ("artist", "backdrop")}[kind]
        for f in files:
            if c := self.library.custom_file(f, o.id):
                c.unlink(missing_ok=True)
        await self._rebuild()
        return json_response(self._reload(kind, o.id))

    def _picture_kind(self, request, kind: str, o) -> str:
        slot = request.query.get("slot", "primary")
        if slot == "backdrop":
            if kind != "artist":
                raise web.HTTPBadRequest(text=json.dumps({"error": "only artists have a backdrop"}),
                                         content_type="application/json")
            return "backdrop"
        if kind == "song" and o.album_id:
            raise web.HTTPBadRequest(text=json.dumps({"error": "This song uses its album's cover. Change it on the album."}),
                                     content_type="application/json")
        return self.KINDS[kind]

    async def meta_picture_put(self, request):
        kind, o = self._meta_obj(request)
        pkind = self._picture_kind(request, kind, o)
        data = await request.read()
        out = self.library.custom_path(pkind, o.id)

        def save():
            from PIL import Image, ImageOps
            img = Image.open(io.BytesIO(data))
            img = ImageOps.exif_transpose(img).convert("RGB")
            limit = 2560 if pkind == "backdrop" else 2000
            if max(img.size) > limit:
                img.thumbnail((limit, limit), Image.LANCZOS)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            img.save(tmp, "JPEG", quality=90, optimize=True)
            tmp.replace(out)
        try:
            await asyncio.get_running_loop().run_in_executor(None, save)
        except Exception as ex:
            log.info("bad upload for %s: %s", o.id, ex)
            return json_response({"error": "That file isn't a picture SpinUs can read (use JPG, PNG or WebP)."}, status=400)
        await self._rebuild()
        return json_response(self._reload(kind, o.id))

    async def meta_picture_delete(self, request):
        kind, o = self._meta_obj(request)
        if c := self.library.custom_file(self._picture_kind(request, kind, o), o.id):
            c.unlink(missing_ok=True)
        await self._rebuild()
        return json_response(self._reload(kind, o.id))

    async def meta_lyrics_put(self, request):
        kind, o = self._meta_obj(request)
        if kind != "song":
            raise web.HTTPBadRequest()
        text = str((await request.json()).get("text") or "").replace("\r\n", "\n").strip()
        p = self.library.custom_path("lyrics", o.id)
        if text:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text + "\n", "utf-8")
        else:
            p.unlink(missing_ok=True)  # back to the file's / downloaded lyrics
        await self._rebuild()
        return json_response(self._reload(kind, o.id))

    # ---- presence

    async def socket(self, request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        session = self.presence.get(request["auth"])
        session.sockets.add(ws)
        await ws.send_str(json.dumps({"type": "hello", "sessionId": session.id}))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT and msg.data == '{"type":"ping"}':
                    await ws.send_str('{"type":"pong"}')
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            session.sockets.discard(ws)
        return ws

    async def own_session(self, request):
        return json_response({"sessionId": request["auth"]["session_id"]})

    async def report_playing(self, request):
        body = await request.json()
        tid = body.get("trackId")
        if tid not in self.library.index.tracks:
            raise web.HTTPNotFound()
        s = self.presence.get(request["auth"])
        s.now_playing = {"trackId": tid, "positionMs": int(body.get("positionMs", 0)),
                         "paused": bool(body.get("paused", False)), "at": time.time()}
        return web.Response(status=204)

    async def report_stopped(self, request):
        body = await request.json()
        s = self.presence.get(request["auth"])
        if s.now_playing and s.now_playing["trackId"] == body.get("trackId"):
            s.now_playing = None
        return web.Response(status=204)

    async def sessions(self, request):
        idx = self.library.index
        me = self.uid(request)
        friends = self.db.friend_ids(me)
        now = time.time()
        out = []
        for s in list(self.presence.sessions.values()):
            np = s.now_playing
            if not np or np["paused"]:
                continue
            t = idx.tracks.get(np["trackId"])
            if not t:
                continue
            pos = np["positionMs"] + int((now - np["at"]) * 1000)
            # A session that stopped reporting (app killed) drops out once
            # its song would have ended.
            if pos > t.duration_ms + 60_000:
                continue
            if s.user_id == me:
                if request.query.get("includeSelf") != "true":
                    continue
            elif s.user_id not in friends:
                continue  # only friends see what you're playing
            alb = idx.albums.get(t.album_id) if t.album_id else None
            out.append({
                "sessionId": s.id, "userId": s.user_id, "userName": s.user_name, "client": s.client,
                "deviceName": s.device_name, "online": bool(s.sockets),
                "positionMs": min(pos, t.duration_ms),
                "nowPlaying": {"trackId": t.id, "title": t.title, "artists": t.artists,
                               "albumId": t.album_id, "imageTag": alb.image_tag if alb else None,
                               "durationMs": t.duration_ms},
            })
        return json_response({"items": out})

    async def message(self, request):
        body = await request.json()
        a = request["auth"]
        payload = {"type": "message", "header": str(body.get("header", "SpinUs")),
                   "text": str(body.get("text", "")), "timeoutMs": int(body.get("timeoutMs", 5000)),
                   "from": {"sessionId": a["session_id"], "userId": a["user_id"], "userName": a["user_name"]}}
        target = self.presence.sessions.get(request.match_info["id"])
        if target is None or (target.user_id != a["user_id"] and target.user_id not in self.db.friend_ids(a["user_id"])):
            raise web.HTTPNotFound()
        if not await self.presence.send(request.match_info["id"], payload):
            raise web.HTTPNotFound()
        # Emoji reactions become phone notifications (app-internal messages don't).
        if target.user_id != a["user_id"] and ":" not in payload["header"]:
            notices.add(self.db, target.user_id, "reaction", f"{a['user_name']} reacted",
                        payload["text"] or payload["header"])
        return web.Response(status=204)

    # ---- admin web page

    async def admin_page(self, request):
        page = Path(__file__).with_name("admin.html")
        return web.FileResponse(page, headers={"Content-Type": "text/html; charset=utf-8"})
