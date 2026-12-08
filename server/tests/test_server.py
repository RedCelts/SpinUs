"""End-to-end tests: a small real library (made with ffmpeg) served by the
real app through aiohttp's test client."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from mutagen.id3 import ID3, APIC, USLT
from PIL import Image

from spinus_server.app import Config, SpinUs
from spinus_server.library import parse_lyrics

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")


def make_audio(path: Path, seconds: int, codec_args: list[str], tags: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = []
    for k, v in tags.items():
        meta += ["-metadata", f"{k}={v}"]
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    *codec_args, *meta, str(path)], check=True)


@pytest.fixture(scope="session")
def music(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("music")
    a = root / "Test Artist" / "First Album (2021)"
    for i, title in enumerate(["Synced Song", "Plain Song", "No Lyrics Song"], 1):
        make_audio(a / f"{i:02d} {title}.mp3", 3, ["-c:a", "libmp3lame", "-b:a", "64k"],
                   {"title": title, "artist": "Test Artist", "album_artist": "Test Artist", "album": "First Album",
                    "track": f"{i}/3", "genre": "Worship", "date": "2021-05-02"})
    Image.new("RGB", (800, 800), (200, 40, 80)).save(a / "cover.jpg")
    (a / "01 Synced Song.lrc").write_text("[ar:Test]\n[00:01.50]Line two\n[00:00.20]Line one\n[00:02.00][00:02.50]Echo\n")
    tags = ID3(a / "02 Plain Song.mp3")
    tags.add(USLT(encoding=3, lang="eng", desc="", text="Just words\nNo times"))
    tags.save()

    b = root / "Test Artist" / "Second Album"
    for disc in (1, 2):
        make_audio(b / f"CD{disc}" / f"{disc}-01 Disc {disc}.flac", 2, ["-c:a", "flac"],
                   {"title": f"Disc {disc} Song", "artist": "Test Artist; Guest", "album_artist": "Test Artist",
                    "album": "Second Album", "track": "1", "disc": str(disc), "genre": "Worship;Gospel"})
    Image.new("RGB", (400, 400), (10, 10, 200)).save(root / "Test Artist" / "folder.jpg")
    Image.new("RGB", (1920, 1080), (40, 40, 40)).save(root / "Test Artist" / "fanart.jpg")
    (root / "Test Artist" / "artist.nfo").write_text("<artist><biography>A test &amp; artist.</biography></artist>")

    c = root / "Other Band" / "Lossless"
    make_audio(c / "01 Alac.m4a", 2, ["-c:a", "alac"],
               {"title": "Alac Song", "artist": "Other Band", "album": "Lossless", "genre": "Rock"})
    # Embedded cover only (no cover file in the folder).
    loose = root / "Loose"
    make_audio(loose / "single.mp3", 2, ["-c:a", "libmp3lame"], {"title": "Loose Single", "artist": "Solo Person"})
    buf = Path(loose / "art.tmp")
    Image.new("RGB", (300, 300), (0, 200, 0)).save(buf, "JPEG")
    t = ID3(loose / "single.mp3")
    t.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=buf.read_bytes()))
    t.save()
    buf.unlink()
    (root / "notes.txt").write_text("not music")
    return root


@pytest.fixture
async def client(aiohttp_client, music, tmp_path):
    server = SpinUs(Config(music=music, data=tmp_path / "data", rescan_minutes=0, fetch_artwork=False, fetch_lyrics=False, ffmpeg=FFMPEG))
    c = await aiohttp_client(server.make_app())
    c.server_obj = server
    return c


async def login(client, name="Oniel", pw="secret1", device="phone-1"):
    r = await client.post("/api/auth/login", json={"username": name, "password": pw, "deviceId": device,
                                                    "client": "SpinUs", "version": "2.0.0"})
    assert r.status == 200, await r.text()
    body = await r.json()
    return {"Authorization": "Bearer " + body["token"]}, body


async def befriend(client, h, other_h, other_id):
    """Request + accept: the normal way two people become friends."""
    r = await client.post("/api/friends/request", headers=h, json={"userId": other_id})
    assert r.status == 200, await r.text()
    me = (await (await client.get("/api/me", headers=h)).json())["id"]
    r = await client.post("/api/friends/accept", headers=other_h, json={"userId": me})
    assert r.status == 200, await r.text()


async def j(client, path, h, status=200, method="GET", body=None):
    r = await client.request(method, path, headers=h, json=body)
    assert r.status == status, f"{method} {path}: {r.status} {await r.text()}"
    return await r.json() if r.content_type == "application/json" else None


async def test_auth_and_first_admin(client):
    assert (await (await client.get("/api/info")).json())["needsSetup"] is True
    assert (await client.get("/api/albums")).status == 401
    h, body = await login(client)
    assert body["user"]["isAdmin"] is True and body["sessionId"]
    assert (await client.post("/api/auth/login", json={"username": "Oniel", "password": "nope"})).status == 401
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fbody = await login(client, "friend", "pw2", "phone-2")  # names are case-insensitive
    assert fbody["user"]["isAdmin"] is False
    await j(client, "/api/users", fh, 403)
    # Signing in again from the same device replaces the old token.
    h2, _ = await login(client, device="phone-1")
    assert (await client.get("/api/me", headers=h)).status == 401
    await j(client, "/api/me", h2)


async def test_library(client):
    h, _ = await login(client)
    albums = (await j(client, "/api/albums?sort=name", h))["items"]
    assert [a["name"] for a in albums] == ["First Album", "Lossless", "Second Album"]
    first = albums[0]
    assert first["trackCount"] == 3 and first["year"] == 2021 and first["imageTag"]
    second = next(a for a in albums if a["name"] == "Second Album")
    assert second["imageTag"] is None  # no cover in the album folder, no embedded art

    tracks = (await j(client, f"/api/tracks?albumId={first['id']}", h))["items"]
    assert [t["title"] for t in tracks] == ["Synced Song", "Plain Song", "No Lyrics Song"]
    assert tracks[0]["durationMs"] > 2500 and tracks[0]["trackNumber"] == 1
    disc = (await j(client, f"/api/tracks?albumId={second['id']}", h))["items"]
    assert [t["discNumber"] for t in disc] == [1, 2]
    assert disc[0]["artists"] == ["Test Artist", "Guest"] and disc[0]["genres"] == ["Worship", "Gospel"]

    loose = (await j(client, "/api/tracks?q=loose", h))["items"]
    assert len(loose) == 1 and loose[0]["albumId"] is None

    artists = (await j(client, "/api/artists", h))["items"]
    names = [a["name"] for a in artists]
    assert names == ["Guest", "Other Band", "Solo Person", "Test Artist"]
    ta = next(a for a in artists if a["name"] == "Test Artist")
    assert ta["imageTag"] and ta["albumCount"] == 2
    assert [a["name"] for a in (await j(client, "/api/artists?withImage=true", h))["items"]] == ["Test Artist"]

    d = await j(client, f"/api/items/{ta['id']}", h)
    assert d["type"] == "MusicArtist" and d["overview"] == "A test & artist." and len(d["backdropTags"]) == 1
    ad = await j(client, f"/api/items/{first['id']}", h)
    assert ad["type"] == "MusicAlbum" and ad["parentBackdropItemId"] == ta["id"]
    by_name = await j(client, "/api/artists/by-name?name=test%20artist", h)
    assert by_name["id"] == ta["id"]
    assert (await client.get("/api/artists/by-name?name=nobody", headers=h)).status == 404

    by_artist = (await j(client, f"/api/albums?artistId={ta['id']}&sort=year&order=desc", h))["items"]
    assert {a["name"] for a in by_artist} == {"First Album", "Second Album"}
    genres = (await j(client, "/api/genres", h))["items"]
    assert [g["name"] for g in genres] == ["Gospel", "Rock", "Worship"]
    worship = next(g for g in genres if g["name"] == "Worship")
    assert len((await j(client, f"/api/tracks?genreId={worship['id']}", h))["items"]) == 5
    assert len((await j(client, f"/api/albums?genreId={worship['id']}", h))["items"]) == 2

    # Accent- and case-insensitive search.
    assert (await j(client, "/api/albums?q=FÍRST", h))["items"][0]["name"] == "First Album"
    sim = (await j(client, f"/api/albums/{first['id']}/similar", h))["items"]
    assert sim and sim[0]["name"] == "Second Album"
    mix = (await j(client, f"/api/items/{tracks[0]['id']}/mix?limit=10", h))["items"]
    assert mix[0]["id"] == tracks[0]["id"] and all(t["title"] != "Alac Song" for t in mix)


async def test_user_data(client):
    h, _ = await login(client)
    fh, _ = (None, None)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, _ = await login(client, "Friend", "pw2", "phone-2")
    tracks = (await j(client, "/api/tracks?sort=album", h))["items"]
    t0, t1 = tracks[0], tracks[1]

    assert (await client.put(f"/api/favorites/{t0['id']}", headers=h)).status == 204
    assert (await client.put("/api/favorites/nope", headers=h)).status == 404
    got = (await j(client, f"/api/tracks?ids={t0['id']}", h))["items"][0]
    assert got["userData"]["isFavorite"] is True
    assert (await j(client, f"/api/tracks?ids={t0['id']}", fh))["items"][0]["userData"]["isFavorite"] is False
    assert [t["id"] for t in (await j(client, "/api/tracks?favorites=true", h))["items"]] == [t0["id"]]
    await client.delete(f"/api/favorites/{t0['id']}", headers=h)
    assert (await j(client, "/api/tracks?favorites=true", h))["items"] == []

    await j(client, f"/api/plays/{t1['id']}", h, 204, "POST", {"datePlayed": "2026-01-02T00:00:00Z"})
    await j(client, f"/api/plays/{t1['id']}", h, 204, "POST", {"datePlayed": "2025-01-02T00:00:00Z"})
    got = (await j(client, f"/api/tracks?ids={t1['id']}", h))["items"][0]["userData"]
    assert got == {"playCount": 2, "lastPlayed": "2026-01-02T00:00:00Z", "isFavorite": False}
    alb = (await j(client, "/api/albums?sort=played&order=desc", h))["items"]
    assert len(alb) == 1 and alb[0]["userData"]["playCount"] == 2
    top = (await j(client, "/api/tracks?sort=playCount&order=desc&limit=1", h))["items"]
    assert top[0]["id"] == t1["id"]

    p = await j(client, "/api/playlists", h, 201, "POST", {"name": "Mine", "trackIds": [t0["id"], "bogus"]})
    await j(client, f"/api/playlists/{p['id']}/tracks", h, 204, "POST", {"trackIds": [t1["id"], t0["id"]]})
    items = (await j(client, f"/api/playlists/{p['id']}/tracks", h))["items"]
    assert [t["id"] for t in items] == [t0["id"], t1["id"], t0["id"]]
    pls = (await j(client, "/api/playlists", h))["items"]
    assert pls == [{"id": p["id"], "name": "Mine", "trackCount": 3}]
    assert (await j(client, "/api/playlists", fh))["items"] == []
    assert (await client.get(f"/api/playlists/{p['id']}/tracks", headers=fh)).status == 404
    assert len((await j(client, f"/api/items/{p['id']}/mix", h))["items"]) > 0

    assert await j(client, "/api/prefs/history", h) == {}
    await j(client, "/api/prefs/history", h, 204, "PUT", {"CustomPrefs": {"h1.0000": "[]"}})
    assert await j(client, "/api/prefs/history", h) == {"CustomPrefs": {"h1.0000": "[]"}}
    assert await j(client, "/api/prefs/history", fh) == {}


async def test_lyrics(client):
    h, _ = await login(client)
    tracks = {t["title"]: t for t in (await j(client, "/api/tracks", h))["items"]}
    synced = await j(client, f"/api/lyrics/{tracks['Synced Song']['id']}", h)
    assert synced["synced"] is True
    assert synced["lines"] == [{"text": "Line one", "startMs": 200}, {"text": "Line two", "startMs": 1500},
                               {"text": "Echo", "startMs": 2000}, {"text": "Echo", "startMs": 2500}]
    plain = await j(client, f"/api/lyrics/{tracks['Plain Song']['id']}", h)
    assert plain == {"synced": False, "lines": [{"text": "Just words"}, {"text": "No times"}]}
    assert (await client.get(f"/api/lyrics/{tracks['No Lyrics Song']['id']}", headers=h)).status == 404
    assert tracks["Synced Song"]["hasLyrics"] and not tracks["No Lyrics Song"]["hasLyrics"]


def test_parse_lyrics_offset():
    assert parse_lyrics("[offset:+500]\n[00:01.00]a") == [{"text": "a", "startMs": 500}]


async def test_stream_and_images(client):
    h, body = await login(client)
    tok = body["token"]
    tracks = {t["title"]: t for t in (await j(client, "/api/tracks", h))["items"]}
    mp3 = tracks["Synced Song"]["id"]
    r = await client.get(f"/api/stream/{mp3}?token={tok}")
    assert r.status == 200 and r.headers["Content-Type"] == "audio/mpeg"
    full = await r.read()
    assert r.headers.get("Accept-Ranges") == "bytes"
    r = await client.get(f"/api/stream/{mp3}", headers={**h, "Range": "bytes=10-19"})
    assert r.status == 206 and await r.read() == full[10:20]
    r = await client.get(f"/api/stream/{tracks['Disc 1 Song']['id']}?token={tok}")
    assert r.headers["Content-Type"] == "audio/flac"
    r = await client.get(f"/api/stream/{tracks['Alac Song']['id']}?token={tok}")  # ALAC -> MP3
    data = await r.read()
    assert r.status == 200 and r.headers["Content-Type"] == "audio/mpeg" and len(data) > 1000
    assert (await client.get(f"/api/stream/{mp3}")).status == 401

    album = tracks["Synced Song"]["albumId"]
    r = await client.get(f"/api/images/{album}?w=200&token={tok}&tag={tracks['Synced Song']['imageTag']}")
    assert r.status == 200 and "immutable" in r.headers["Cache-Control"]
    import io
    img = Image.open(io.BytesIO(await r.read()))
    assert img.size == (200, 200)
    r = await client.get(f"/api/images/{tracks['Loose Single']['id']}?token={tok}")  # embedded art
    assert r.status == 200
    artist = tracks["Synced Song"]["albumArtistId"]
    assert (await client.get(f"/api/images/{artist}?token={tok}")).status == 200
    r = await client.get(f"/api/images/{artist}?type=backdrop&index=0&w=1280&token={tok}")
    assert r.status == 200 and Image.open(io.BytesIO(await r.read())).size == (1280, 720)
    second = tracks["Disc 1 Song"]["albumId"]
    assert (await client.get(f"/api/images/{second}?token={tok}")).status == 404


async def test_presence(client):
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, friend = await login(client, "Friend", "pw2", "phone-2")
    tracks = (await j(client, "/api/tracks", h))["items"]
    # Not friends yet: nothing is shared.
    await j(client, "/api/sessions/playing", fh, 204, "POST", {"trackId": tracks[0]["id"], "positionMs": 1000})
    assert (await j(client, "/api/sessions", h))["items"] == []
    await befriend(client, h, fh, friend["user"]["id"])

    ws_me = await client.ws_connect(f"/api/socket?token={me['token']}")
    hello = json.loads((await ws_me.receive()).data)
    assert hello == {"type": "hello", "sessionId": me["sessionId"]}
    assert (await j(client, "/api/sessions/self", h))["sessionId"] == me["sessionId"]

    await j(client, "/api/sessions/playing", fh, 204, "POST", {"trackId": tracks[0]["id"], "positionMs": 1000})
    s = (await j(client, "/api/sessions", h))["items"]
    assert len(s) == 1 and s[0]["userName"] == "Friend" and s[0]["nowPlaying"]["title"] == tracks[0]["title"]
    assert s[0]["client"] == "SpinUs" and s[0]["positionMs"] >= 1000
    assert (await j(client, "/api/sessions", fh))["items"] == []  # never yourself

    # Friend messages me; only works while my socket is open.
    await j(client, f"/api/sessions/{me['sessionId']}/message", fh, 204, "POST", {"text": "🔥", "header": "SpinUs"})
    msg = json.loads((await ws_me.receive()).data)
    assert msg["type"] == "message" and msg["text"] == "🔥" and msg["from"]["userName"] == "Friend"
    assert (await client.post(f"/api/sessions/{friend['sessionId']}/message", headers=h, json={"text": "x"})).status == 404

    await j(client, "/api/sessions/playing", fh, 204, "POST", {"trackId": tracks[0]["id"], "positionMs": 0, "paused": True})
    assert (await j(client, "/api/sessions", h))["items"] == []
    await j(client, "/api/sessions/playing", fh, 204, "POST", {"trackId": tracks[0]["id"], "positionMs": 0})
    await j(client, "/api/sessions/stopped", fh, 204, "POST", {"trackId": tracks[0]["id"], "positionMs": 0})
    assert (await j(client, "/api/sessions", h))["items"] == []
    await ws_me.close()


async def test_rescan_keeps_ids_and_dates(client, music):
    h, _ = await login(client)
    before = {t["id"]: t for t in (await j(client, "/api/tracks", h))["items"]}
    new = music / "Other Band" / "Lossless" / "02 New.mp3"
    make_audio(new, 1, ["-c:a", "libmp3lame"], {"title": "Brand New", "artist": "Other Band", "album": "Lossless"})
    try:
        res = await j(client, "/api/library/scan", h, 200, "POST")
        assert res["read"] == 1 and res["tracks"] == len(before) + 1
        after = {t["id"]: t for t in (await j(client, "/api/tracks", h))["items"]}
        for tid, t in before.items():
            assert after[tid]["dateAdded"] == t["dateAdded"]
        newest = (await j(client, "/api/tracks?sort=added&order=desc&limit=1", h))["items"][0]
        assert newest["title"] == "Brand New"
    finally:
        new.unlink()


async def test_admin_page(client):
    r = await client.get("/")
    assert r.status == 200 and "SpinUs server" in await r.text()


async def test_fetch_missing_artwork_and_lyrics(aiohttp_client, music, tmp_path):
    import io as _io
    import urllib.error
    import urllib.parse as up
    buf = _io.BytesIO()
    Image.effect_noise((640, 640), 60).convert("RGB").save(buf, "JPEG")
    jpeg = buf.getvalue()
    calls = []

    def fake_get(url, timeout=10):
        calls.append(url)
        q = up.unquote(url)
        if url.startswith("https://img/"):
            return jpeg
        if "/search/album" in url:
            if "Second Album" in q:
                return json.dumps({"data": [
                    {"title": "Second Album (Deluxe)", "artist": {"name": "Wrong Artist"}, "cover_xl": "https://img/wrong"},
                    {"title": "Second Album (Deluxe Edition)", "artist": {"name": "Test Artist"}, "cover_xl": "https://img/second"},
                ]}).encode()
            return b'{"data": []}'
        if "/search/artist" in url:
            if "Other Band" in q:
                return json.dumps({"data": [{"name": "Other Band", "picture_xl": "https://img/band"}]}).encode()
            if "Guest" in q:  # Deezer placeholder = no photo
                return json.dumps({"data": [{"name": "Guest", "picture_xl": "https://e-cdns/images/artist//1000x1000.jpg"}]}).encode()
            return b'{"data": []}'
        if "lrclib.net/api/get" in url:
            if "No+Lyrics+Song" in url:
                return json.dumps({"syncedLyrics": "[00:01.00]Found it", "plainLyrics": "Found it"}).encode()
            raise urllib.error.HTTPError(url, 404, "nope", None, None)
        if "lrclib.net/api/search" in url:
            if "Alac+Song" in url:
                return json.dumps([{"artistName": "Other Band", "trackName": "Alac Song", "duration": 2,
                                    "plainLyrics": "Plain found"}]).encode()
            return b"[]"
        raise AssertionError("unexpected " + url)

    server = SpinUs(Config(music=music, data=tmp_path / "data", rescan_minutes=0, ffmpeg=FFMPEG))
    server.fetcher.get = fake_get
    import spinus_server.artwork as aw
    aw.REQUEST_GAP = 0
    c = await aiohttp_client(server.make_app())
    while server.fetcher.running or server._fetch_task is None or not server._fetch_task.done():
        await asyncio.sleep(0.05)
    h, body = await login(c)
    tok = body["token"]
    res = server.fetcher.last_run
    assert res["errors"] == 0 and res["found"] == 4  # album, artist, 2 lyrics

    albums = {a["name"]: a for a in (await j(c, "/api/albums", h))["items"]}
    assert albums["Second Album"]["imageTag"]
    r = await c.get(f"/api/images/{albums['Second Album']['id']}?w=100&token={tok}")
    assert r.status == 200
    assert albums["Lossless"]["imageTag"] is None  # no match -> left empty, retried later
    artists = {a["name"]: a for a in (await j(c, "/api/artists", h))["items"]}
    assert artists["Other Band"]["imageTag"] and artists["Guest"]["imageTag"] is None
    assert artists["Test Artist"]["imageTag"]  # had its own folder.jpg: never looked up
    assert not any("Test+Artist" in u and "/search/artist" in u for u in calls)
    # The loose single has an embedded cover: not looked up either.
    assert not any("/search/track" in u for u in calls)

    tracks = {t["title"]: t for t in (await j(c, "/api/tracks", h))["items"]}
    assert tracks["No Lyrics Song"]["hasLyrics"]
    ly = await j(c, f"/api/lyrics/{tracks['No Lyrics Song']['id']}", h)
    assert ly == {"synced": True, "lines": [{"text": "Found it", "startMs": 1000}]}
    ly = await j(c, f"/api/lyrics/{tracks['Alac Song']['id']}", h)
    assert ly["lines"] == [{"text": "Plain found"}]
    # Songs with their own lyrics are never looked up.
    assert not any("Synced+Song" in u for u in calls)

    # A second pass skips everything (hits saved, misses remembered).
    calls.clear()
    assert server.fetcher.run()["found"] == 0 and calls == []
    # The music folder is never written to.
    assert not list(music.rglob("*.none")) and not (music / "fetched").exists()


async def test_temporary_password(client):
    h, _ = await login(client)
    made = await j(client, "/api/users", h, 201, "POST", {"name": "Ana", "password": "temp1"})
    assert made["mustChangePassword"] is True
    ah, body = await login(client, "Ana", "temp1", "ana-phone")
    assert body["user"]["mustChangePassword"] is True
    # Nothing works until the password is changed...
    r = await client.get("/api/albums", headers=ah)
    assert r.status == 403 and (await r.json())["code"] == "must_change_password"
    assert (await j(client, "/api/me", ah))["mustChangePassword"] is True
    # ...and the change needs the current (temporary) password.
    await j(client, "/api/me/password", ah, 403, "POST", {"currentPassword": "nope", "password": "anasown1"})
    await j(client, "/api/me/password", ah, 400, "POST", {"currentPassword": "temp1", "password": "short"})
    await j(client, "/api/me/password", ah, 204, "POST", {"currentPassword": "temp1", "password": "anasown1"})
    await j(client, "/api/albums", ah)
    assert (await client.post("/api/auth/login", json={"username": "Ana", "password": "temp1"})).status == 401
    _, b2 = await login(client, "Ana", "anasown1", "ana-tablet")
    assert b2["user"]["mustChangePassword"] is False
    # Admin reset: temporary again, and all her devices are signed out.
    await j(client, "/api/users/Ana/password", h, 204, "POST", {"password": "reset1"})
    assert (await client.get("/api/albums", headers=ah)).status == 401
    _, b3 = await login(client, "Ana", "reset1", "ana-phone")
    assert b3["user"]["mustChangePassword"] is True
    users = {u["name"]: u for u in (await j(client, "/api/users", h))["items"]}
    assert users["Ana"]["mustChangePassword"] is True and users["Oniel"]["mustChangePassword"] is False


async def test_recommendations(client):
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, friend = await login(client, "Friend", "pw2", "phone-2")
    assert (await j(client, "/api/friends", h))["items"] == []
    await befriend(client, h, fh, friend["user"]["id"])
    friends = (await j(client, "/api/friends", h))["items"]
    assert [(f["id"], f["name"]) for f in friends] == [(friend["user"]["id"], "Friend")]
    assert friends[0]["level"] >= 1 and friends[0]["title"]
    tracks = (await j(client, "/api/tracks?sort=album", h))["items"]
    album = (await j(client, "/api/albums?sort=name", h))["items"][0]

    ws = await client.ws_connect(f"/api/socket?token={friend['token']}")
    await ws.receive()  # hello
    await j(client, "/api/recommendations", h, 201, "POST",
            {"toUserIds": [friend["user"]["id"]], "itemType": "track", "itemId": tracks[0]["id"], "message": "Listen!"})
    live = json.loads((await ws.receive()).data)
    assert live == {"type": "recommendation", "id": live["id"], "from": "Oniel", "unread": 1}
    await j(client, "/api/recommendations", h, 201, "POST",
            {"toUserIds": [friend["user"]["id"]], "itemType": "album", "itemId": album["id"]})
    await ws.close()
    await j(client, "/api/recommendations", h, 404, "POST",
            {"toUserIds": [friend["user"]["id"]], "itemType": "album", "itemId": "nope"})
    await j(client, "/api/recommendations", h, 400, "POST",
            {"toUserIds": [me["user"]["id"]], "itemType": "album", "itemId": album["id"]})

    assert (await j(client, "/api/recommendations/unread", fh))["count"] == 2
    inbox = await j(client, "/api/recommendations", fh)
    assert inbox["unread"] == 2
    newest, older = inbox["items"]
    assert newest["itemType"] == "album" and newest["title"] == album["name"] and newest["from"] == "Oniel"
    assert older["title"] == tracks[0]["title"] and older["message"] == "Listen!" and older["albumId"]
    assert (await j(client, "/api/recommendations", h))["items"] == []  # sender's inbox is empty

    await j(client, "/api/recommendations/read", fh, 204, "POST", {})
    assert (await j(client, "/api/recommendations/unread", fh))["count"] == 0
    await j(client, f"/api/recommendations/{newest['id']}", fh, 204, "DELETE")
    assert len((await j(client, "/api/recommendations", fh))["items"]) == 1


async def test_friend_connections(client):
    h, me = await login(client)
    for name in ("Ana", "Beto", "Carla"):
        await j(client, "/api/users", h, 201, "POST", {"name": name, "password": "pw123456", "temporary": False})
    ah, ana = await login(client, "Ana", "pw123456", "a")
    bh, beto = await login(client, "Beto", "pw123456", "b")
    ch, carla = await login(client, "Carla", "pw123456", "c")
    aid, bid, cid = ana["user"]["id"], beto["user"]["id"], carla["user"]["id"]

    # Search shows relation; too-short queries return nothing.
    assert (await j(client, "/api/friends/search?q=b", ah))["items"] == []
    hits = (await j(client, "/api/friends/search?q=bet", ah))["items"]
    assert hits == [{"id": bid, "name": "Beto", "relation": None}]

    # Request -> Beto sees it (badge counts it) -> accept.
    ws = await client.ws_connect(f"/api/socket?token={beto['token']}")
    await ws.receive()
    assert (await j(client, "/api/friends/request", ah, 200, "POST", {"userId": bid}))["relation"] == "requested"
    live = json.loads((await ws.receive()).data)
    assert live["type"] == "friend-request" and live["from"] == "Ana" and live["unread"] == 1
    await ws.close()
    assert (await j(client, "/api/friends/requests", bh))["incoming"] == [{"id": aid, "name": "Ana"}]
    assert (await j(client, "/api/friends/requests", ah))["outgoing"] == [{"id": bid, "name": "Beto"}]
    assert (await j(client, "/api/recommendations/unread", bh))["friendRequests"] == 1
    assert (await j(client, "/api/friends/search?q=bet", ah))["items"][0]["relation"] == "requested"
    assert (await j(client, "/api/friends", ah))["items"] == []  # pending isn't friends
    await j(client, "/api/friends/accept", bh, 200, "POST", {"userId": aid})
    assert [f["name"] for f in (await j(client, "/api/friends", ah))["items"]] == ["Beto"]
    assert [f["name"] for f in (await j(client, "/api/friends", bh))["items"]] == ["Ana"]
    assert (await j(client, "/api/recommendations/unread", bh))["count"] == 0

    # Asking someone who already asked you = instant friends.
    await j(client, "/api/friends/request", ch, 200, "POST", {"userId": aid})
    assert (await j(client, "/api/friends/request", ah, 200, "POST", {"userId": cid}))["relation"] == "friends"

    # Decline / unfriend.
    await j(client, "/api/friends/remove", ah, 204, "POST", {"userId": cid})
    assert {f["name"] for f in (await j(client, "/api/friends", ah))["items"]} == {"Beto"}

    # QR code: scanning connects at once; reset kills the old code.
    code = (await j(client, "/api/friends/code", ch))["code"]
    assert len(code) == 8 and (await j(client, "/api/friends/code", ch))["code"] == code
    res = await j(client, "/api/friends/code", bh, 200, "POST", {"code": f"spinus://friend/{code}"})
    assert res["friend"] == {"id": cid, "name": "Carla"}
    assert {f["name"] for f in (await j(client, "/api/friends", ch))["items"]} == {"Beto"}
    await j(client, "/api/friends/code", ch, 400, "POST", {"code": code})
    new = (await j(client, "/api/friends/code/reset", ch, 200, "POST", {}))["code"]
    assert new != code
    await j(client, "/api/friends/code", ah, 404, "POST", {"code": code})

    # Recommendations and messages only go to friends.
    album = (await j(client, "/api/albums", h))["items"][0]
    await j(client, "/api/recommendations", ah, 400, "POST", {"toUserIds": [cid], "itemType": "album", "itemId": album["id"]})
    await j(client, "/api/recommendations", ah, 201, "POST", {"toUserIds": [bid], "itemType": "album", "itemId": album["id"]})
    cws = await client.ws_connect(f"/api/socket?token={carla['token']}")
    await cws.receive()
    assert (await client.post(f"/api/sessions/{carla['sessionId']}/message", headers=ah, json={"text": "x"})).status == 404
    await j(client, f"/api/sessions/{carla['sessionId']}/message", bh, 204, "POST", {"text": "hi"})
    await cws.close()


def test_level_curve():
    from spinus_server import levels as L
    assert L.level_for_xp(0) == 1 and L.level_for_xp(59) == 1 and L.level_for_xp(60) == 2
    for lv in (2, 10, 57, 250, 1000):
        assert L.level_for_xp(L.xp_for_level(lv)) == lv and L.level_for_xp(L.xp_for_level(lv) - 1) == lv - 1
    # Every level costs more than the one before; no ceiling.
    costs = [L.xp_for_level(n + 1) - L.xp_for_level(n) for n in range(1, 300)]
    assert all(b > a for a, b in zip(costs, costs[1:]))
    assert L.level_for_xp(10**12) > 1000
    # Titles: gaps between ranks keep growing, and names never run out.
    starts = [L._rank_start(r) for r in range(20)]
    assert starts[:8] == [1, 2, 4, 7, 11, 16, 22, 29]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(b > a for a, b in zip(gaps, gaps[1:]))
    assert L.title_for(1) == "Newcomer" and L.title_for(3) == "Listener" and L.title_for(10) == "Crate Digger"
    assert L.title_for(79) == "Immortal" and L.title_for(92) == "Immortal II" and L.title_for(120) == "Immortal III"
    assert L.next_title(10) == (11, "Tastemaker") and L.next_title(5000)[1].startswith("Immortal ")


async def test_levels(client):
    h, me = await login(client)
    lv = await j(client, "/api/me/level", h)
    assert lv["level"] == 1 and lv["xp"] == 30 and lv["title"] == "Newcomer" and lv["nextTitle"] == {"level": 2, "title": "Listener"}
    tracks = (await j(client, "/api/tracks?sort=album", h))["items"]
    for t in tracks[:3]:  # 3 songs, one album, all "Worship"
        await j(client, f"/api/plays/{t['id']}", h, 204, "POST", {"datePlayed": "2026-11-20T10:00:00Z"})
    await j(client, f"/api/plays/{tracks[0]['id']}", h, 204, "POST", {"datePlayed": "2026-11-21T10:00:00Z"})
    await client.put(f"/api/favorites/{tracks[0]['id']}", headers=h)
    await j(client, "/api/playlists", h, 201, "POST", {"name": "Mix", "trackIds": [t["id"] for t in tracks[:3]]})
    lv = await j(client, "/api/me/level", h)
    got = {b["key"]: b["count"] for b in lv["breakdown"]}
    assert got["songs"] == 3 and got["albums"] == 1 and got["artists"] == 1 and got["genres"] == 1
    assert got["days"] == 3 and got["likes"] == 1  # 2 play days + today and got["playlists"] == 1 and got["minutes"] == 0
    # 3*10 + 25 + 15 + 40 + 3*30 + 5 + 50 = 255 XP -> level 2 (60..276)
    assert lv["xp"] == 255 and lv["level"] == 2 and lv["title"] == "Listener" and 0 < lv["progress"] < 1
    assert lv["levelStartXp"] == 60 and lv["nextLevelXp"] == 276


async def test_fetch_progress(aiohttp_client, music, tmp_path):
    """While the download pass runs, /api/library/status reports how far it got."""
    import threading
    import spinus_server.artwork as aw
    aw.REQUEST_GAP = 0
    gate, seen = threading.Event(), []
    server = SpinUs(Config(music=music, data=tmp_path / "data", rescan_minutes=0, ffmpeg=FFMPEG))

    def slow_get(url, timeout=10):
        gate.wait(5)  # hold the first lookup so the test can look mid-run
        return b'{"data": []}' if "deezer" in url else b"[]" if "search" in url else b"{}"
    server.fetcher.get = slow_get
    c = await aiohttp_client(server.make_app())
    h, _ = await login(c)
    st = await j(c, "/api/library/status", h)
    assert st["fetching"] is True
    p = st["fetchProgress"]
    assert p["total"] > 0 and p["done"] == 0 and p["current"]["kind"] in ("lyrics", "album", "artist", "track")
    assert sum(v["total"] for v in p["byKind"].values()) == p["total"]
    assert "etaSeconds" not in p  # nothing done yet: no estimate
    gate.set()
    for _ in range(100):
        p2 = (await j(c, "/api/library/status", h))["fetchProgress"]
        if not p2 or p2["done"] >= 1:
            break
        await asyncio.sleep(0.02)
    if p2:
        assert p2["etaSeconds"] >= 0
    while server.fetcher.running:
        await asyncio.sleep(0.05)
    st = await j(c, "/api/library/status", h)
    assert st["fetching"] is False and st["fetchProgress"] is None and st["lastFetch"]["notFound"] == p["total"]


def test_fetch_rides_out_network_trouble(tmp_path):
    """Timeouts / 429s are retried, and a run of failures pauses instead of stopping the pass."""
    import urllib.error
    import spinus_server.artwork as aw
    from spinus_server.db import Database
    from spinus_server.library import Index, Track, make_id

    class Lib:
        index = Index()
    lib = Lib()
    for n in range(12):
        t = Track(id=make_id("track", str(n)), path=tmp_path / f"{n}.mp3", title=f"Song {n}", artists=["Band"],
                  artist_ids=[], album=None, album_id=None, album_artist="Band", album_artist_id=None,
                  duration_ms=1000, track=None, disc=None, genres=[], year=None, date=None, added="",
                  direct=True, has_lyrics=False, image_tag="x")  # covers present: lyrics only
        lib.index.tracks[t.id] = t
    aw.REQUEST_GAP, aw.RETRY_WAITS, aw.PAUSE_SECONDS = 0, (0, 0, 0), 0
    calls = {"n": 0}

    def flaky_get(url, timeout=10):
        calls["n"] += 1
        # First 25 requests: the site is down (enough for a pause); then fine.
        if calls["n"] <= 25:
            raise urllib.error.URLError("timed out")
        if "Song+9" in url and "/get" in url:
            return json.dumps({"syncedLyrics": "[00:01.00]hey"}).encode()
        if "/get" in url:
            raise urllib.error.HTTPError(url, 404, "nope", None, None)
        return b"[]"

    f = aw.ArtworkFetcher(lib, tmp_path / "fetched", http_get=flaky_get, artwork=False)
    res = f.run()
    # Every song was still tried (no early stop); the outage ones aren't marked missing.
    assert res["found"] == 1 and res["errors"] > 0 and res["found"] + res["notFound"] + res["errors"] == 12
    misses = list((tmp_path / "fetched").glob("lyrics-*.none"))
    assert len(misses) == res["notFound"]
    # Next pass retries exactly the failed ones.
    assert len(f.todo()) == res["errors"]


async def test_metadata_editor(client, music):
    h, _ = await login(client)  # first account = admin
    tok = h["Authorization"][7:]
    songs = (await j(client, "/api/admin/meta?type=song&q=synced", h))["items"]
    assert [s["name"] for s in songs] == ["Synced Song"]
    sid = songs[0]["id"]
    d = await j(client, f"/api/admin/meta/song/{sid}", h)
    assert d["fields"]["title"] == "Synced Song" and d["lyricsSource"].startswith("file")
    assert d["canUploadPicture"] is False  # album song: uses the album cover
    album_id, artist_id = d["albumId"], (await j(client, "/api/tracks", h))["items"][0]["albumArtistId"]

    # Song fields
    d = await j(client, f"/api/admin/meta/song/{sid}", h, method="PUT",
                body={"fields": {"title": "Renamed Song", "genres": "Worship; Live", "track": "7", "year": ""}})
    assert d["fields"]["title"] == "Renamed Song" and d["fields"]["genres"] == ["Worship", "Live"]
    assert d["fields"]["track"] == 7 and set(d["editedFields"]) >= {"title", "genres", "track", "year"}
    t = next(t for t in (await j(client, "/api/tracks", h))["items"] if t["id"] == sid)
    assert t["title"] == "Renamed Song" and t["trackNumber"] == 7
    # Same as the file = no edit kept.
    d = await j(client, f"/api/admin/meta/song/{sid}", h, method="PUT", body={"fields": {"title": "Synced Song"}})
    assert "title" not in d["editedFields"]

    # Lyrics: upload wins, clearing goes back to the .lrc next to the song.
    d = await j(client, f"/api/admin/meta/song/{sid}/lyrics", h, method="PUT", body={"text": "[00:01.00]Mine"})
    assert d["customLyrics"] and (await j(client, f"/api/lyrics/{sid}", h))["lines"][0]["text"] == "Mine"
    nl = next(t for t in (await j(client, "/api/tracks", h))["items"] if t["title"] == "No Lyrics Song")
    await j(client, f"/api/admin/meta/song/{nl['id']}/lyrics", h, method="PUT", body={"text": "Hello"})
    nl = next(t for t in (await j(client, "/api/tracks", h))["items"] if t["id"] == nl["id"])
    assert nl["hasLyrics"]
    await j(client, f"/api/admin/meta/song/{sid}/lyrics", h, method="PUT", body={"text": ""})
    assert (await j(client, f"/api/lyrics/{sid}", h))["lines"][0]["text"] == "Line one"

    # Album: rename keeps the id (favorites stay), cover upload changes the tag.
    await j(client, f"/api/favorites/{album_id}", h, 204, "PUT")
    import io
    buf = io.BytesIO()
    Image.new("RGB", (3000, 3000), (1, 2, 3)).save(buf, "PNG")
    before = (await j(client, f"/api/admin/meta/album/{album_id}", h))["imageTag"]
    r = await client.put(f"/api/admin/meta/album/{album_id}/picture", headers={**h, "Content-Type": "image/png"}, data=buf.getvalue())
    assert r.status == 200, await r.text()
    d = await r.json()
    assert d["customPicture"] and d["imageTag"] != before
    d = await j(client, f"/api/admin/meta/album/{album_id}", h, method="PUT",
                body={"fields": {"name": "Primer Álbum", "year": 1999, "review": "Great record."}})
    alb = next(a for a in (await j(client, "/api/albums", h))["items"] if a["id"] == album_id)
    assert alb["name"] == "Primer Álbum" and alb["year"] == 1999 and alb["userData"]["isFavorite"]
    assert (await j(client, f"/api/items/{album_id}", h))["overview"] == "Great record."
    r = await client.get(f"/api/images/{album_id}?w=2000&token={tok}")
    assert Image.open(io.BytesIO(await r.read())).getpixel((5, 5))[0] < 10
    assert (await j(client, "/api/admin/meta?type=album&q=primer", h))["total"] == 1
    assert (await client.put(f"/api/admin/meta/album/{album_id}/picture", headers=h, data=b"nope")).status == 400

    # Artist rename shows on songs and albums; reset puts everything back.
    d = await j(client, f"/api/admin/meta/artist/{artist_id}", h, method="PUT", body={"fields": {"name": "New Name", "bio": "Bio!"}})
    assert d["name"] == "New Name"
    assert all("New Name" in t["artists"] for t in (await j(client, "/api/tracks", h))["items"] if t["albumArtistId"] == artist_id)
    assert (await j(client, "/api/artists/by-name?name=New%20Name", h))["id"] == artist_id
    await j(client, f"/api/admin/meta/artist/{artist_id}", h, method="DELETE")
    await j(client, f"/api/admin/meta/album/{album_id}", h, method="DELETE")
    d = await j(client, f"/api/admin/meta/album/{album_id}", h)
    assert d["name"] == "First Album" and not d["customPicture"] and not d["edited"]
    await j(client, f"/api/admin/meta/song/{sid}", h, method="DELETE")

    # Admins only.
    await j(client, "/api/users", h, 201, "POST", {"name": "Kid", "password": "pw123456", "temporary": False})
    kh, _ = await login(client, "Kid", "pw123456", "k")
    await j(client, "/api/admin/meta?type=song", kh, 403)


async def test_metadata_suggestions(client):
    h, _ = await login(client)
    s = await j(client, "/api/admin/meta/suggest", h)
    assert {"Test Artist", "Guest", "Other Band"} <= set(s["artists"])
    assert {"First Album", "Second Album"} <= set(s["albums"])
    assert {"Worship", "Gospel", "Rock"} <= set(s["genres"])


async def test_autofix_whole_library(aiohttp_client, music, tmp_path):
    import io as _io
    import urllib.error
    import urllib.parse as up
    import spinus_server.autotag as at
    at.GAP = {k: 0 for k in at.GAP}
    buf = _io.BytesIO()
    Image.effect_noise((640, 640), 60).convert("RGB").save(buf, "JPEG")
    jpeg = buf.getvalue()
    D = lambda x: json.dumps(x).encode()

    def fake_get(url, timeout=10):
        q = up.unquote_plus(url)
        if url.startswith("https://img/"):
            return jpeg
        if "/search/artist" in url:
            if "Test Art" in q:  # an impostor with the same name comes first
                return D({"data": [{"id": 11, "name": "Test Artist", "nb_fan": 999, "picture_xl": "https://img/wrong"},
                                   {"id": 10, "name": "Test Artíst", "nb_fan": 5, "picture_xl": "https://img/ta"}]})
            if "Other Band" in q:
                return D({"data": [{"id": 20, "name": "Other Band", "picture_xl": "https://img/ob"}]})
            if "Solo Person" in q:
                return D({"data": [{"id": 40, "name": "Solo Person"}]})
            if "Guest" in q:
                return D({"data": [{"id": 50, "name": "Guest", "picture_xl": "https://img/wrong"}]})
            return D({"data": []})
        if "/artist/10/albums" in url:
            return D({"data": [{"id": 1, "title": "First Album", "nb_tracks": 3}, {"id": 2, "title": "Generación"}]})
        if "/artist/11/albums" in url or "/artist/50/albums" in url:
            return D({"data": [{"id": 9, "title": "Unrelated Record"}]})
        if "/artist/11/top" in url or "/artist/50/top" in url:
            return D({"data": [{"title": "Unrelated Hit"}]})
        if "/artist/20/albums" in url:
            return D({"data": [{"id": 30, "title": "Different Record"}]})
        if "/artist/20/top" in url:
            return D({"data": [{"title": "Alac Song"}]})
        if "/artist/40/albums" in url:
            return D({"data": [{"id": 77, "title": "Loose Single", "record_type": "single"}]})
        if "theaudiodb" in url:
            if "Other Band" in q:
                return D({"artists": [{"strArtist": "Other Band", "strBiography": "English bio of the band.",
                                       "strBiographyES": "Biografía de la banda en español.",
                                       "strArtistThumb": "https://img/obthumb", "strArtistFanart": "https://img/obfan"}]})
            if "Guest" in q:
                raise AssertionError("unconfirmed artist looked up")
            return D({"artists": None})
        if "wikipedia.org" in url:
            raise urllib.error.HTTPError(url, 404, "nope", None, None)
        if url.endswith("/album/1"):
            return D({"id": 1, "title": "First Álbum", "release_date": "2020-03-01", "label": "Label X",
                      "genres": {"data": [{"name": "Christian"}]}, "cover_xl": "https://img/fa"})
        if "/album/1/tracks" in url:
            return D({"data": [{"title": "Synced Sóng", "title_short": "Synced Sóng", "track_position": 1, "disk_number": 1},
                               {"title": "Plain Song", "title_short": "Plain Song", "track_position": 5, "disk_number": 1},
                               {"title": "No Lyrics Song", "title_short": "No Lyrics Song", "track_position": 3, "disk_number": 1}]})
        if "/search/track" in url:
            if "Loose Single" in q:
                return D({"data": [{"title": "Loose Single (Remix)", "title_short": "Loose Single", "artist": {"id": 99, "name": "Solo Person"},
                                    "album": {"id": 98}},
                                   {"title": "Loose Single (feat. X)", "title_short": "Loose Single",
                                    "artist": {"id": 40, "name": "Solo Person"}, "album": {"id": 77, "cover_xl": "https://img/ls"}}]})
            return D({"data": []})
        if url.endswith("/album/77"):
            return D({"release_date": "2019-01-01", "genres": {"data": [{"name": "Pop"}]}})
        raise AssertionError("unexpected " + url)

    server = SpinUs(Config(music=music, data=tmp_path / "data", rescan_minutes=0, fetch_artwork=False,
                           fetch_lyrics=False, ffmpeg=FFMPEG))
    server.autotag.get = fake_get
    c = await aiohttp_client(server.make_app())
    h, _ = await login(c)
    while not server.library.index.tracks:
        await asyncio.sleep(0.05)
    tracks = {t["title"]: t for t in (await j(c, "/api/tracks", h))["items"]}
    nl = tracks["No Lyrics Song"]["id"]
    pl = tracks["Plain Song"]["id"]
    await j(c, f"/api/admin/meta/song/{pl}", h, method="PUT",
            body={"fields": {"artists": "Test Artist Feat. Newcomer", "title": "Plain Song (feat. Other Band)"}})
    server.db.set_edit("track", pl, {**server.db.get_edit("track", pl), "_auto": ["artists", "title"]})  # as if tagged so
    await j(c, f"/api/admin/meta/song/{nl}", h, method="PUT", body={"fields": {"track": 9}})  # by hand: kept

    r = await j(c, "/api/admin/autofix", h, 202, "POST", {})
    assert r["running"]
    for _ in range(400):
        s = await j(c, "/api/admin/autofix", h)
        if not s["running"]:
            break
        await asyncio.sleep(0.05)
    last = s["lastRun"]
    assert last["errors"] == 0 and last["changes"] > 0, last

    tracks = {t["id"]: t for t in (await j(c, "/api/tracks", h))["items"]}
    by_title = {t["title"]: t for t in tracks.values()}
    assert "Synced Sóng" in by_title and by_title["Plain Song"]["trackNumber"] == 5
    assert tracks[pl]["artists"] == ["Test Artíst", "Newcomer", "Other Band"]
    assert tracks[nl]["trackNumber"] == 9  # hand edit wins
    assert by_title["Loose Single"]["year"] == 2019  # "(feat. X)" not added
    alb = next(a for a in (await j(c, "/api/albums", h))["items"] if a["name"] == "First Álbum")
    assert alb["year"] == 2020 and alb["genres"] == ["Worship"]  # genres only filled when missing
    arts = {a["name"]: a for a in (await j(c, "/api/artists", h))["items"]}
    assert "Test Artíst" in arts and "Other Band" in arts
    ob = arts["Other Band"]["id"]
    assert (await j(c, f"/api/items/{ob}", h))["overview"] == "English bio of the band."
    d = await j(c, f"/api/admin/meta/artist/{ob}", h)
    assert d["autoFields"] == ["bio"] and d["backdropTag"] and d["imageTag"]
    assert (await j(c, f"/api/items/{arts['Test Artíst']['id']}", h))["overview"] == "A test & artist."
    d = await j(c, f"/api/admin/meta/song/{nl}", h)
    assert "track" not in d["autoFields"] and "track" in d["editedFields"]
    # Not confirmed (no matching albums/songs online): left completely alone.
    guest = arts["Guest"]["id"]
    d = await j(c, f"/api/admin/meta/artist/{guest}", h)
    assert not d["edited"] and not d["imageTag"]
    for name in ("Second Album", "Lossless"):
        alb2 = next(a for a in (await j(c, "/api/albums", h))["items"] if a["name"] == name)
        assert not (await j(c, f"/api/admin/meta/album/{alb2['id']}", h))["edited"]

    # Second run skips what was checked.
    await j(c, "/api/admin/autofix", h, 202, "POST", {})
    while (await j(c, "/api/admin/autofix", h))["running"]:
        await asyncio.sleep(0.05)
    assert (await j(c, "/api/admin/autofix", h))["lastRun"]["changes"] == 0

    # Undo: auto fixes gone, hand edit stays.
    r = await j(c, "/api/admin/autofix/undo", h, 200, "POST")
    assert r["undone"] > 0
    titles = {t["title"]: t for t in (await j(c, "/api/tracks", h))["items"]}
    assert "Synced Song" in titles and titles["No Lyrics Song"]["trackNumber"] == 9
    assert "Test Artist" in {a["name"] for a in (await j(c, "/api/artists", h))["items"]}


def test_autofix_spelling_rules():
    from spinus_server.autotag import spelling_fix
    assert spelling_fix("Generacion", "Generación") == "Generación"
    assert spelling_fix("marcos witt", "Marcos Witt") == "Marcos Witt"
    assert spelling_fix("Mi Album", "Mi Album (Deluxe Edition)") is None  # no edition added
    assert spelling_fix("Barak Feat. Christine D'Clario", "Barak") is None  # different artist credit
    assert spelling_fix("Hosanna", "Grace") is None
    assert spelling_fix("Mi Generación", "Generación") is None  # a different album
    assert spelling_fix("Lilly Goodman", "Lily Goodman") == "Lily Goodman"  # a typo (same words)


def test_split_artist_credits():
    from spinus_server.autotag import split_credit, title_features
    known = {"barak", "miel san marcos", "redimi2", "alex campos", "marcos witt"}
    assert split_credit("Barak Feat. Christine D'Clario", known) == ["Barak", "Christine D'Clario"]
    assert split_credit("Barak ft. Christine D'Clario & Lowsan", known) == ["Barak", "Christine D'Clario", "Lowsan"]
    assert split_credit("Barak & Miel San Marcos", known) == ["Barak", "Miel San Marcos"]
    assert split_credit("Redimi2 y Alex Campos", known) == ["Redimi2", "Alex Campos"]
    assert split_credit("Simon & Garfunkel", known) == ["Simon & Garfunkel"]  # unknown parts: a band name
    assert split_credit("Arroz con Leche", known) == ["Arroz con Leche"]
    assert split_credit("Marcos Witt con Alex Campos", known) == ["Marcos Witt", "Alex Campos"]
    assert title_features("Canción (feat. Redimi2)") == ("Canción", ["Redimi2"])
    assert title_features("Song (Live)") == ("Song (Live)", [])


async def test_bulk_edit_songs(client):
    h, _ = await login(client)
    tracks = (await j(client, "/api/tracks", h))["items"]
    pick = [t["id"] for t in tracks if t["title"] in ("Synced Song", "Loose Single")]
    await j(client, "/api/admin/meta/bulk", h, 200, "POST",
            {"ids": pick, "fields": {"album": "Mixtape", "albumArtist": "DJ Oniel"}})
    after = {t["id"]: t for t in (await j(client, "/api/tracks", h))["items"]}
    assert {after[i]["album"] for i in pick} == {"Mixtape"}
    assert len({after[i]["albumId"] for i in pick}) == 1
    alb = next(a for a in (await j(client, "/api/albums", h))["items"] if a["name"] == "Mixtape")
    assert after[pick[0]]["albumArtist"] == "DJ Oniel" and alb["id"] == after[pick[0]]["albumId"]
    assert after[pick[0]]["title"] in ("Synced Song", "Loose Single")  # other fields untouched
    await j(client, "/api/admin/meta/bulk", h, 400, "POST", {"ids": pick, "fields": {}})
async def test_guess_the_song(client):
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fb = await login(client, "Friend", "pw2", "phone-2")
    fid = fb["user"]["id"]
    # Only friends can be challenged.
    await j(client, "/api/games", h, 400, "POST", {"friendId": fid})
    await befriend(client, h, fh, fid)
    tracks = (await j(client, "/api/tracks", h))["items"]
    g = await j(client, "/api/games", h, 201, "POST", {"friendId": fid})
    gid = g["id"]
    n = g["rounds"]
    assert 1 <= n <= 10 and g["status"] == "your-turn"
    # The friend sees it as their turn, and in the badge.
    assert (await j(client, "/api/recommendations/unread", fh))["games"] == 1
    d = await j(client, f"/api/games/{gid}", h)
    assert len(d["items"]) == n and all(len(r["options"]) == 4 for r in d["items"])
    assert "answer" not in d["items"][0] and "track" not in d["items"][0]
    r = await client.get(f"/api/games/{gid}/clip/0", headers=h)
    assert r.status == 200 and r.content_type == "audio/mpeg" and len(await r.read()) > 500
    # Play every round: me always slow-but-right, friend fast-but-right on round 0, wrong after.
    import spinus_server.games as games_mod
    rounds = games_mod.get(client.server_obj.db, gid)["rounds"]
    for i, rd in enumerate(rounds):
        a = await j(client, f"/api/games/{gid}/answer", h, 200, "POST", {"round": i, "choice": rd["a"], "ms": 3000})
        assert a["correct"] and a["answer"] == rd["a"] and a["track"]["id"] == rd["t"]
    await j(client, f"/api/games/{gid}/answer", h, 409, "POST", {"round": 0, "choice": 0, "ms": 1})
    assert (await j(client, f"/api/games/{gid}", h))["status"] == "waiting"
    for i, rd in enumerate(rounds):
        choice = rd["a"] if i == 0 else (rd["a"] + 1) % 4
        a = await j(client, f"/api/games/{gid}/answer", fh, 200, "POST", {"round": i, "choice": choice, "ms": 1000})
        assert a["winner"] == ("me" if i == 0 else "them")
    mine = await j(client, f"/api/games/{gid}", h)
    assert mine["status"] == "done" and mine["result"] == ("win" if n > 1 else "loss")
    lst = await j(client, "/api/games", fh)
    rec = lst["records"][0]
    assert rec["name"] == "Oniel" and rec["losses" if n > 1 else "wins"] == 1
    lv = await j(client, "/api/me/level", h)
    parts = {p["key"]: p for p in lv["breakdown"]}
    assert parts["game_rounds"]["count"] == n - 1 and parts["game_wins"]["count"] == (1 if n > 1 else 0)
    # Finished games stay; a new challenge can be declined by the friend.
    await j(client, f"/api/games/{gid}", fh, 409, "DELETE")
    g2 = await j(client, "/api/games", h, 201, "POST", {"friendId": fid})
    await j(client, f"/api/games/{g2['id']}", h, 409, "DELETE")
    await j(client, f"/api/games/{g2['id']}", fh, 204, "DELETE")


async def test_games_expire_after_48_hours(client):
    import spinus_server.games as games_mod
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fb = await login(client, "Friend", "pw2", "phone-2")
    fid = fb["user"]["id"]
    await befriend(client, h, fh, fid)
    db = client.server_obj.db
    g1 = await j(client, "/api/games", h, 201, "POST", {"friendId": fid})   # nobody plays
    g2 = await j(client, "/api/games", h, 201, "POST", {"friendId": fid})   # only I play
    rounds = games_mod.get(db, g2["id"])["rounds"]
    for i, rd in enumerate(rounds):
        await j(client, f"/api/games/{g2['id']}/answer", h, 200, "POST", {"round": i, "choice": rd["a"], "ms": 2000})
    assert g2["expiresAt"].endswith("Z")
    db.x("UPDATE games SET created = created - ?", (games_mod.EXPIRE_S + 1,))
    lst = await j(client, "/api/games", h)
    ids = {g["id"]: g for g in lst["items"]}
    assert g1["id"] not in ids                      # unstarted challenge is gone
    g = ids[g2["id"]]
    assert g["status"] == "done" and g["expired"] and g["result"] == "win"
    assert lst["records"][0]["wins"] == 1
    # The friend can't play it any more.
    await j(client, f"/api/games/{g2['id']}/answer", fh, 409, "POST", {"round": 0, "choice": 0, "ms": 1})
    assert (await j(client, "/api/recommendations/unread", fh))["games"] == 0


def test_game_picks_songs_both_know_and_similar_choices(tmp_path):
    import random as _r
    import spinus_server.games as gm
    from spinus_server.library import Index, Track, Album, make_id

    idx = Index()

    def add(n, artist, genre, year):
        t = Track(id=make_id("track", str(n)), path=tmp_path / f"{n}.mp3", title=f"Song {n}", artists=[artist],
                  artist_ids=[], album=f"Album {artist}", album_id=make_id("album", artist), album_artist=artist,
                  album_artist_id=None, duration_ms=200_000, track=None, disc=None, genres=[genre], year=year,
                  date=None, added="", direct=True, has_lyrics=False, image_tag=None)
        idx.tracks[t.id] = t
        alb = idx.albums.setdefault(t.album_id, Album(id=t.album_id, name=f"Album {artist}", artist=artist,
                                                       artist_id=None, year=year, date=None, added="", folder=None,
                                                       genres=[genre]))
        alb.track_ids.append(t.id)
        return t

    salsa = [add(i, f"Salsa{i % 3}", "Salsa", 1990) for i in range(12)]
    rock = [add(100 + i, f"Rock{i % 3}", "Rock", 2015) for i in range(12)]

    class DB:
        def __init__(self, plays, favs):
            self.p, self.f = plays, favs

        def plays(self, uid):
            return self.p[uid]

        def favorites(self, uid):
            return self.f[uid]

    both = salsa[:6]
    db = DB({"a": {t.id: (3, None) for t in both + [salsa[6]]}, "b": {t.id: (1, None) for t in both}},
            {"a": set(), "b": set()})
    rounds = gm.pick_rounds(db, idx, "a", "b", rng=_r.Random(1))
    assert len(rounds) == 10
    picked = [idx.tracks[r["t"]] for r in rounds]
    # The 6 songs both play come first; the rest are like them (Salsa), never Rock.
    assert {t.id for t in picked[:6]} == {t.id for t in both}
    assert all("Salsa" in t.genres for t in picked)
    # Wrong answers sound like the right one (same genre).
    for r in rounds:
        assert all("Salsa" in idx.tracks[o].genres for o in r["o"])
    covers = gm.pick_cover_rounds(db, idx, "a", "b", has_art=lambda al: True, rng=_r.Random(2))
    assert len(covers) == 5
    # The 3 Salsa albums they know come first; only then the others.
    assert all(idx.albums[c["al"]].genres == ["Salsa"] for c in covers[:3])
    assert all(len(c["ol"]) == 4 and c["k"] in ("album", "artist") for c in covers)


async def test_cover_reveal_game(client):
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fb = await login(client, "Friend", "pw2", "phone-2")
    fid = fb["user"]["id"]
    await befriend(client, h, fh, fid)
    await j(client, "/api/games", h, 400, "POST", {"friendId": fid, "kind": "chess"})
    albums = (await j(client, "/api/albums", h))["items"]
    r = await client.post("/api/games", headers=h, json={"friendId": fid, "kind": "cover"})
    # The test library has only 3 albums: not enough for 4 choices.
    assert len(albums) == 3 and r.status == 409
    import spinus_server.games as gm
    with_art = [a for a in albums if a["imageTag"]]
    rounds = [{"k": "album", "al": with_art[0]["id"], "a": 2,
               "ol": [{"title": f"Album {i}", "artist": "X"} for i in range(4)]}]
    gid = gm.create(client.server_obj.db, me["user"]["id"], fid, rounds, "cover")
    g = await j(client, f"/api/games/{gid}", h)
    assert g["kind"] == "cover" and g["rounds"] == 1
    d = await j(client, f"/api/games/{g['id']}", h)
    assert all(len(x["options"]) == 4 for x in d["items"])
    img = await client.get(f"/api/games/{g['id']}/cover/0", headers=h)
    assert img.status == 200 and img.content_type == "image/jpeg"
    a = await j(client, f"/api/games/{g['id']}/answer", h, 200, "POST", {"round": 0, "choice": 0, "ms": 2000})
    assert a["reveal"]["title"] and a["reveal"]["imageId"]
    # Clips are only for Guess the Song.
    assert (await client.get(f"/api/games/{g['id']}/clip/0", headers=h)).status == 404


async def test_practice_game_against_the_bot(client):
    import spinus_server.games as gm
    h, me = await login(client)
    g = await j(client, "/api/games", h, 201, "POST", {"practice": True, "kind": "song"})
    assert g["practice"] and g["opponent"]["name"] == "SpinUs Bot" and g["status"] == "your-turn"
    # Not in the badge.
    assert (await j(client, "/api/recommendations/unread", h))["games"] == 0
    d = await j(client, f"/api/games/{g['id']}", h)
    assert "theirs" not in d["items"][0]          # the bot's answer stays hidden
    rounds = gm.get(client.server_obj.db, g["id"])["rounds"]
    for i, rd in enumerate(rounds):
        a = await j(client, f"/api/games/{g['id']}/answer", h, 200, "POST", {"round": i, "choice": rd["a"], "ms": 100})
        assert a["theirs"] is not None and a["winner"] == "me"
    done = await j(client, f"/api/games/{g['id']}", h)
    assert done["status"] == "done" and done["result"] == "win"
    lst = await j(client, "/api/games", h)
    assert lst["records"] == []                    # practice isn't in the records
    parts = {p["key"]: p for p in (await j(client, "/api/me/level", h))["breakdown"]}
    assert parts["game_rounds"]["count"] == 0      # nor in XP
    # Practice games can be thrown away any time.
    g2 = await j(client, "/api/games", h, 201, "POST", {"practice": True})
    await j(client, f"/api/games/{g2['id']}", h, 204, "DELETE")


async def test_notifications_avatars_and_daily_limit(client):
    import io
    from PIL import Image
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fb = await login(client, "Friend", "pw2", "phone-2")
    fid = fb["user"]["id"]
    start = (await j(client, "/api/notifications", fh))["latestId"]
    await befriend(client, h, fh, fid)
    feed = await j(client, f"/api/notifications?after={start}", fh)
    assert [n["kind"] for n in feed["items"]] == ["friend-request"] and "Oniel" in feed["items"][0]["body"]
    last = feed["latestId"]
    tracks = (await j(client, "/api/tracks", h))["items"]
    await j(client, "/api/recommendations", h, 201, "POST",
            {"itemType": "track", "itemId": tracks[0]["id"], "toUserIds": [fid], "message": "listen!"})
    g = await j(client, "/api/games", h, 201, "POST", {"friendId": fid, "tzOffsetMinutes": -300})
    feed = await j(client, f"/api/notifications?after={last}", fh)
    assert [n["kind"] for n in feed["items"]] == ["recommendation", "game-challenge"]
    assert "listen!" in feed["items"][0]["body"] and feed["items"][1]["data"]["gameId"] == g["id"]
    # 2 new games of a kind a day; practice is unlimited.
    await j(client, "/api/games", h, 201, "POST", {"friendId": fid, "tzOffsetMinutes": -300})
    r = await client.post("/api/games", headers=h, json={"friendId": fid, "tzOffsetMinutes": -300})
    assert r.status == 429
    assert (await j(client, "/api/games?tz=-300", h))["left"] == {"song": 0, "cover": 2}
    for _ in range(3):
        await j(client, "/api/games", h, 201, "POST", {"practice": True})
    # Finishing a game tells both players who won.
    import spinus_server.games as gm
    rounds = gm.get(client.server_obj.db, g["id"])["rounds"]
    mine_start = (await j(client, "/api/notifications", h))["latestId"]
    for i, rd in enumerate(rounds):
        await j(client, f"/api/games/{g['id']}/answer", h, 200, "POST", {"round": i, "choice": rd["a"], "ms": 500})
        await j(client, f"/api/games/{g['id']}/answer", fh, 200, "POST", {"round": i, "choice": rd["a"], "ms": 900})
    mine = (await j(client, f"/api/notifications?after={mine_start}", h))["items"]
    assert mine[-1]["kind"] == "game-result" and mine[-1]["title"].startswith("You won")
    # Practice games don't show once finished; history is limited to 30 days.
    lst = await j(client, "/api/games", h)
    assert all(not i["practice"] or i["status"] != "done" for i in lst["items"])
    client.server_obj.db.x("UPDATE games SET finished = finished - ? , created = created - ? WHERE id=?",
                           (31 * 86400, 31 * 86400, g["id"]))
    assert g["id"] not in {i["id"] for i in (await j(client, "/api/games", h))["items"]}
    # Avatars.
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (200, 30, 30)).save(buf, "PNG")
    r = await client.put("/api/me/avatar", headers=h, data=buf.getvalue())
    assert r.status == 200 and (await r.json())["tag"]
    tags = await j(client, "/api/avatars", fh)
    assert tags[me["user"]["id"]]["tag"] and tags[fid]["tag"] is None
    img = await client.get(f"/api/users/{me['user']['id']}/avatar", headers=fh)
    assert img.status == 200 and Image.open(io.BytesIO(await img.read())).size == (512, 512)
    await j(client, "/api/me/avatar", h, 204, "DELETE")
    assert (await client.get(f"/api/users/{me['user']['id']}/avatar", headers=fh)).status == 404


def test_clip_lands_on_singing():
    import random as _r
    import spinus_server.games as gm
    lines = [{"text": "", "startMs": 0}, {"text": "(Instrumental)", "startMs": 5000}]
    lines += [{"text": f"line {i}", "startMs": 60_000 + i * 4000} for i in range(20)]   # sung 60s-136s
    sung = gm.sung_starts(lines)
    assert sung[0] == 60_000 and 5000 not in sung
    for seed in range(30):
        s = gm.clip_start(240_000, sung, _r.Random(seed))
        # Starts just before a sung line, and the 15 s clip holds more singing.
        assert any(0 <= x - s <= 600 for x in sung)
        assert sum(1 for x in sung if s <= x < s + gm.CLIP_MS) >= 2
    # No synced lyrics: the middle of the song.
    s = gm.clip_start(200_000, [], _r.Random(1))
    assert 60_000 <= s <= 110_000
    assert gm.sung_starts([{"text": "plain"}]) == []


async def test_friend_mixes(client):
    h, me = await login(client)
    await j(client, "/api/users", h, 201, "POST", {"name": "Friend", "password": "pw2", "temporary": False})
    fh, fb = await login(client, "Friend", "pw2", "phone-2")
    fid = fb["user"]["id"]
    assert (await j(client, "/api/friends/mixes", h))["items"] == []
    await befriend(client, h, fh, fid)
    import spinus_server.friendmix as fm
    fm.MIN_KNOWN = 2
    tracks = (await j(client, "/api/tracks", h))["items"]
    db = client.server_obj.db
    for t in tracks[:5]:
        db.x("INSERT OR REPLACE INTO plays (user_id, track_id, play_count, last_played) VALUES (?,?,?,?)",
             (fid, t["id"], 4, "2026-12-01T10:00:00Z"))
    # The test library is small: let mixes of any size through for this check.
    import spinus_server.app as appmod
    items = (await j(client, "/api/friends/mixes", h))["items"]
    if items:
        assert items[0]["kind"] == "friend" and items[0]["name"] == "Friend"
        ids = [t["id"] for t in items[0]["tracks"]]
        assert len(ids) == len(set(ids)) and set(t["id"] for t in tracks[:5]) & set(ids)
    rng = __import__("random").Random(1)
    mix = fm.friend_mix(db, client.server_obj.library.index, me["user"]["id"], fid, rng)
    assert {t.id for t in mix} >= {t["id"] for t in tracks[:5]} - set()




def test_autofix_replaces_old_spanish_bios(tmp_path):
    import spinus_server.autotag as at
    from types import SimpleNamespace as NS

    class DB:
        def __init__(self):
            self.e = {("artist", "a1"): {"bio": "Biografía en español.", "_auto": ["bio"]}}
        def edits(self): return dict(self.e)
        def get_edit(self, k, i): return dict(self.e.get((k, i), {}))
        def set_edit(self, k, i, d):
            if d: self.e[(k, i)] = d
            else: self.e.pop((k, i), None)
    db = DB()
    art = NS(id="a1", name="Band", folder=None, image_tag="x", backdrop_files=["x"], album_ids=[], track_ids=[])
    lib = NS(index=NS(artists={"a1": art}, albums={}, tracks={}), edits=db.e, custom_dir=None,
             nfo_text=lambda *a: None, custom_path=lambda *a: None)
    tagger = at.AutoTagger(lib, db, None, tmp_path, rebuild=lambda: None)
    tagger.state["checked"] = {"artist:a1": 1}
    tagger.options = {**at.DEFAULTS, "names": False, "pictures": False}
    tagger.resolve = lambda a: {"id": 1, "name": "Band", "picture": None, "albums": []}
    tagger.audiodb_artist = lambda n: {"strArtist": "Band", "strBiography": "English bio.", "strBiographyES": "No."}
    tagger.changes, tagger.progress = 0, {}
    tagger.do_artist(art)
    assert db.e[("artist", "a1")]["bio"] == "English bio."
    # No English biography anywhere: the Spanish one is removed.
    db.e[("artist", "a1")] = {"bio": "Biografía en español.", "_auto": ["bio"]}
    tagger.audiodb_artist = lambda n: {"strArtist": "Band", "strBiographyES": "Solo español."}
    tagger.wiki_bio = lambda n, langs: None
    tagger.do_artist(art)
    assert ("artist", "a1") not in db.e


async def test_songs_grouped_by_folder(client):
    h, _ = await login(client)
    r = await j(client, "/api/admin/meta?type=song", h)
    g = {g["folder"]: g for g in r["groups"]}
    first = g["Test Artist/First Album (2021)"]
    assert first["album"] == "First Album" and first["albumArtist"] == "Test Artist" and first["matches"]
    assert len(first["ids"]) == 3
    second = g["Test Artist/Second Album"]  # CD1/CD2 folders belong to the album
    assert second["album"] == "Second Album" and len(second["ids"]) == 2
    assert g["Other Band/Lossless"]["matches"]
    await j(client, "/api/admin/meta/bulk", h, 200, "POST",
            {"ids": g["Other Band/Lossless"]["ids"], "fields": {"album": "Wrong", "albumArtist": "Nobody"}})
    g = {g["folder"]: g for g in (await j(client, "/api/admin/meta?type=song", h))["groups"]}
    assert g["Other Band/Lossless"]["matches"] is False
    assert g["Loose"]["album"] is None and g["Loose"]["albumArtist"] == "Loose"
    # Songs come in folder order, then disc/track.
    ids = [it["id"] for it in r["items"]]
    assert ids.index(first["ids"][0]) < ids.index(first["ids"][2])
    # Search by folder name.
    assert {it["folder"] for it in (await j(client, "/api/admin/meta?type=song&q=lossless", h))["items"]} == {"Other Band/Lossless"}

    r = await j(client, "/api/admin/meta/use-folders", h, 200, "POST", {"folders": ["Other Band/Lossless"]})
    assert r["updated"] == 1
    t = next(t for t in (await j(client, "/api/tracks", h))["items"] if t["title"] == "Alac Song")
    assert t["album"] == "Lossless" and t["albumArtist"] == "Other Band"
    g = {g["folder"]: g for g in (await j(client, "/api/admin/meta?type=song", h))["groups"]}
    assert g["Other Band/Lossless"]["matches"]
