package com.oniel.music.ui

import android.content.Context
import com.oniel.music.data.Album
import com.oniel.music.data.ArtistHit
import com.oniel.music.data.Track
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Home's last load saved on the phone, so a fresh app start shows the
 * shelves immediately (then refreshes from the server in the background).
 * One JSON file in the app's private storage; deleted on log out.
 */
object HomeDiskCache {
    private const val FILE = "home_cache.json"
    private const val VERSION = 2

    private fun file(context: Context) = File(context.filesDir, FILE)

    /** Home's finished shelves (small: drawn on the first frame). */
    class Shelves(
        val data: HomeCache.Data,
        val picks: List<com.oniel.music.data.Pick>,
        val stations: List<ArtistStation>,
        val mixes: List<com.oniel.music.data.Mix>
    )

    suspend fun load(context: Context): Shelves? = withContext(Dispatchers.IO) {
        try {
            val f = file(context)
            if (!f.exists()) return@withContext null
            val text = f.readText()
            withContext(Dispatchers.Default) {
                val o = JSONObject(text)
                if (o.optInt("v") != VERSION) return@withContext null
                Shelves(
                    data = HomeCache.Data(
                        tiles = o.tracks("tiles"),
                        newReleases = o.albums("newReleases"),
                        rediscover = o.albums("rediscover"),
                        recentlyPlayed = o.albums("recentlyPlayed"),
                        recentlyAdded = o.albums("recentlyAdded"),
                        topArtists = o.stations("topArtists"),
                        // The library itself lives in LibrarySync's file.
                        allTracks = emptyList(),
                        libraryAlbums = emptyList()
                    ),
                    picks = o.optJSONArray("picks")?.let { a ->
                        (0 until a.length()).mapNotNull { a.getJSONObject(it).toPick() }
                    }.orEmpty(),
                    stations = o.stations("stations"),
                    mixes = o.optJSONArray("mixes")?.let { a ->
                        (0 until a.length()).map { i ->
                            val m = a.getJSONObject(i)
                            com.oniel.music.data.Mix(
                                m.optString("id"), m.optString("t"), m.optString("s"), m.tracks("tr")
                            )
                        }
                    }.orEmpty()
                )
            }
        } catch (e: Exception) {
            null // Corrupt or old file: just load from the server.
        }
    }

    suspend fun save(
        context: Context,
        d: HomeCache.Data,
        picks: List<com.oniel.music.data.Pick> = HomeCache.picks,
        stations: List<ArtistStation> = HomeCache.stations,
        mixes: List<com.oniel.music.data.Mix> = HomeCache.mixes
    ) = withContext(Dispatchers.Default) {
        try {
            val o = JSONObject().apply {
                put("v", VERSION)
                put("tiles", d.tiles.toJsonTracks())
                put("newReleases", d.newReleases.toJsonAlbums())
                put("rediscover", d.rediscover.toJsonAlbums())
                put("recentlyPlayed", d.recentlyPlayed.toJsonAlbums())
                put("recentlyAdded", d.recentlyAdded.toJsonAlbums())
                put("topArtists", d.topArtists.toJsonStations())
                put("stations", stations.toJsonStations())
                put("picks", JSONArray().apply { picks.forEach { put(it.toJson()) } })
                put("mixes", JSONArray().apply {
                    mixes.forEach { m ->
                        put(JSONObject().apply {
                            put("id", m.id); put("t", m.title); put("s", m.subtitle)
                            put("tr", m.tracks.toJsonTracks())
                        })
                    }
                })
            }
            val text = o.toString()
            withContext(Dispatchers.IO) {
                // Write then rename, so a crash mid-write never leaves half a file.
                val tmp = File(context.filesDir, "$FILE.tmp")
                tmp.writeText(text)
                tmp.renameTo(file(context))
            }
        } catch (e: Exception) {
            // Not saved: next start just loads from the server.
        }
    }

    private fun List<ArtistStation>.toJsonStations() = JSONArray().apply {
        forEach { s ->
            put(JSONObject().apply {
                put("name", s.name)
                put("plays", s.plays)
                s.coverAlbum?.let { put("cover", it.toJson()) }
            })
        }
    }

    private fun JSONObject.stations(key: String) = optJSONArray(key)?.let { arr ->
        (0 until arr.length()).map { i ->
            val s = arr.getJSONObject(i)
            ArtistStation(
                name = s.optString("name"),
                plays = s.optInt("plays"),
                coverAlbum = s.optJSONObject("cover")?.toAlbum()
            )
        }
    }.orEmpty()

    private fun com.oniel.music.data.Pick.toJson() = JSONObject().apply {
        put("why", reason)
        when (val p = this@toJson) {
            is com.oniel.music.data.Pick.AlbumPick -> { put("k", "a"); put("al", p.album.toJson()) }
            is com.oniel.music.data.Pick.ArtistPick -> {
                put("k", "r"); put("n", p.name); p.coverAlbum?.let { put("al", it.toJson()) }
            }
            is com.oniel.music.data.Pick.TrackPick -> { put("k", "t"); put("tr", p.track.toJson()) }
        }
    }

    private fun JSONObject.toPick(): com.oniel.music.data.Pick? {
        val why = optString("why")
        return when (optString("k")) {
            "a" -> com.oniel.music.data.Pick.AlbumPick(getJSONObject("al").toAlbum(), why)
            "r" -> com.oniel.music.data.Pick.ArtistPick(optString("n"), optJSONObject("al")?.toAlbum(), why)
            "t" -> com.oniel.music.data.Pick.TrackPick(getJSONObject("tr").toTrack(), why)
            else -> null
        }
    }

    // ---- The whole library (LibrarySync's file) ----

    internal fun libraryToJson(tracks: List<Track>, albums: List<Album>, syncedAt: Long, fullAt: Long, scanKey: String): String =
        JSONObject().apply {
            put("v", VERSION)
            put("syncedAt", syncedAt)
            put("fullAt", fullAt)
            put("scanKey", scanKey)
            put("tracks", tracks.toJsonTracks())
            put("albums", albums.toJsonAlbums())
        }.toString()

    internal fun libraryFromJson(text: String): LibrarySync.Snapshot? {
        val o = JSONObject(text)
        if (o.optInt("v") != VERSION) return null
        return LibrarySync.Snapshot(
            tracks = o.tracks("tracks"),
            albums = o.albums("albums"),
            syncedAt = o.optLong("syncedAt"),
            fullAt = o.optLong("fullAt"),
            scanKey = o.optString("scanKey")
        )
    }

    fun delete(context: Context) {
        try { file(context).delete() } catch (e: Exception) { }
        LibrarySync.delete(context)
        try { File(context.filesDir, PICS_FILE).delete() } catch (e: Exception) { }
    }

    // ---- Artist photos for the Library list (name → id + image tag) ----

    private const val PICS_FILE = "artist_pics.json"

    suspend fun loadArtistPictures(context: Context): Map<String, ArtistHit> = withContext(Dispatchers.IO) {
        try {
            val f = File(context.filesDir, PICS_FILE)
            if (!f.exists()) return@withContext emptyMap()
            val o = JSONObject(f.readText())
            o.keys().asSequence().associateWith { key ->
                val a = o.getJSONArray(key)
                ArtistHit(a.getString(0), a.getString(1), a.getString(2))
            }
        } catch (e: Exception) {
            emptyMap()
        }
    }

    suspend fun saveArtistPictures(context: Context, pics: Map<String, ArtistHit>) = withContext(Dispatchers.IO) {
        try {
            val o = JSONObject()
            pics.forEach { (key, hit) -> o.put(key, JSONArray(listOf(hit.id, hit.name, hit.imageTag))) }
            val tmp = File(context.filesDir, "$PICS_FILE.tmp")
            tmp.writeText(o.toString())
            tmp.renameTo(File(context.filesDir, PICS_FILE))
        } catch (e: Exception) {
        }
    }

    // ---- JSON <-> models ----

    private fun JSONObject.str(key: String): String? =
        if (isNull(key) || !has(key)) null else optString(key).ifBlank { null }

    private fun JSONObject.int(key: String): Int? = if (isNull(key) || !has(key)) null else optInt(key)

    private fun Track.toJson() = JSONObject().apply {
        put("id", id); put("t", title); put("ar", JSONArray(artists)); put("al", album)
        put("alId", albumId ?: JSONObject.NULL); put("aa", albumArtist); put("rt", runTimeTicks)
        put("img", imageTag ?: JSONObject.NULL); put("pc", playCount)
        put("lp", lastPlayedDate ?: JSONObject.NULL); put("fav", isFavorite)
        put("arId", artistId ?: JSONObject.NULL); put("n", indexNumber ?: JSONObject.NULL)
        put("d", discNumber ?: JSONObject.NULL)
        if (genres.isNotEmpty()) put("g", JSONArray(genres))
        put("yr", year ?: JSONObject.NULL)
    }

    private fun JSONObject.toTrack() = Track(
        id = getString("id"),
        title = optString("t"),
        artists = optJSONArray("ar")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty(),
        album = optString("al"),
        albumId = str("alId"),
        albumArtist = optString("aa"),
        runTimeTicks = optLong("rt"),
        imageTag = str("img"),
        playCount = optInt("pc"),
        lastPlayedDate = str("lp"),
        isFavorite = optBoolean("fav"),
        artistId = str("arId"),
        indexNumber = int("n"),
        discNumber = int("d"),
        genres = optJSONArray("g")?.let { a -> (0 until a.length()).map { a.optString(it) } }.orEmpty(),
        year = int("yr")
    )

    private fun Album.toJson() = JSONObject().apply {
        put("id", id); put("n", name); put("ar", artist); put("y", year ?: JSONObject.NULL)
        put("pd", premiereDate ?: JSONObject.NULL); put("dc", dateCreated ?: JSONObject.NULL)
        put("img", imageTag ?: JSONObject.NULL); put("cc", childCount)
        put("lp", lastPlayedDate ?: JSONObject.NULL); put("pc", playCount)
        put("arId", artistId ?: JSONObject.NULL)
    }

    private fun JSONObject.toAlbum() = Album(
        id = getString("id"),
        name = optString("n"),
        artist = optString("ar"),
        year = int("y"),
        premiereDate = str("pd"),
        dateCreated = str("dc"),
        imageTag = str("img"),
        childCount = optInt("cc"),
        lastPlayedDate = str("lp"),
        playCount = optInt("pc"),
        artistId = str("arId")
    )

    private fun List<Track>.toJsonTracks() = JSONArray().apply { forEach { put(it.toJson()) } }
    private fun List<Album>.toJsonAlbums() = JSONArray().apply { forEach { put(it.toJson()) } }

    private fun JSONObject.tracks(key: String) =
        optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getJSONObject(it).toTrack() } }.orEmpty()

    private fun JSONObject.albums(key: String) =
        optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getJSONObject(it).toAlbum() } }.orEmpty()
}
