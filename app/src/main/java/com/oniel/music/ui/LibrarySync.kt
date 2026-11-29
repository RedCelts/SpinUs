package com.oniel.music.ui

import android.content.Context
import com.oniel.music.data.Album
import com.oniel.music.data.SpinUsClient
import com.oniel.music.data.Track
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File

/**
 * The whole library (songs + albums) kept on the phone, so the app never
 * downloads everything on every start (like Spotify).
 *
 * Each sync first asks the server what its last scan found:
 *  - the songs/albums changed (counts differ, or a newer scan read files),
 *    or a day has passed → one full download;
 *  - otherwise only your play data is refreshed: recently played songs and
 *    albums plus your likes (three small requests), merged into the copy.
 *
 * One file: files/library.json. Reading, parsing and merging all happen
 * off the main thread.
 */
object LibrarySync {
    private const val FILE = "library.json"
    private const val FULL_EVERY_MS = 24 * 60 * 60_000L

    data class Snapshot(
        val tracks: List<Track>,
        val albums: List<Album>,
        val syncedAt: Long,
        val fullAt: Long,
        /** "<tracks>|<albums>|<artists>" from the scan this copy matches. */
        val scanKey: String = ""
    )

    private val mutex = Mutex()
    @Volatile private var memory: Snapshot? = null

    private fun file(context: Context) = File(context.filesDir, FILE)

    /** The copy on the phone (memory first), or null. */
    suspend fun loadLocal(context: Context): Snapshot? {
        memory?.let { return it }
        return withContext(Dispatchers.IO) {
            try {
                val f = file(context)
                if (!f.exists()) return@withContext null
                val text = f.readText()
                withContext(Dispatchers.Default) { HomeDiskCache.libraryFromJson(text) }
            } catch (e: Exception) {
                null
            }
        }?.also { memory = it }
    }

    /**
     * Bring the copy up to date and save it. One sync at a time; a sync
     * finished in the last [minAgeMs] is reused (Home + Library + Auto).
     */
    suspend fun sync(client: SpinUsClient, context: Context, minAgeMs: Long = 60_000L): Snapshot =
        mutex.withLock {
            val now = System.currentTimeMillis()
            val local = loadLocal(context)
            if (local != null && now - local.syncedAt < minAgeMs) return@withLock local
            val scan = try { client.libraryScanInfo() } catch (e: Exception) { null }
            val scanKey = scan?.let { "${it.tracks}|${it.albums}|${it.artists}" }.orEmpty()
            val scannedSince = scan != null && scan.read > 0 &&
                (parseIsoMs(scan.finishedAt) ?: 0L) > (local?.syncedAt ?: 0L)
            val needFull = local == null || local.tracks.isEmpty() ||
                now - local.fullAt > FULL_EVERY_MS ||
                scan == null || scanKey != local.scanKey || scannedSince
            val result = if (needFull) {
                full(client, now, scanKey)
            } else {
                playDataOnly(client, local!!, now)
            }
            memory = result
            save(context, result)
            result
        }

    private suspend fun full(client: SpinUsClient, now: Long, scanKey: String): Snapshot = coroutineScope {
        val t = async { client.getTracks() }
        val a = async { client.getAlbums() }
        Snapshot(t.await(), a.await(), syncedAt = now, fullAt = now, scanKey = scanKey)
    }

    /** Same songs and albums: refresh only plays, last played and likes. */
    private suspend fun playDataOnly(client: SpinUsClient, local: Snapshot, now: Long): Snapshot = coroutineScope {
        val recentTracks = async { client.recentlyPlayedTracks() }
        val likes = async { client.favoriteTracks() }
        val recentAlbums = async { client.recentlyPlayedAlbumsForSync() }
        val rt = recentTracks.await()
        val fav = likes.await()
        val ra = recentAlbums.await()
        withContext(Dispatchers.Default) {
            val played = rt.associateBy { it.id }
            val liked = fav.mapTo(HashSet()) { it.id }
            val tracks = local.tracks.map { t ->
                val fresh = played[t.id]
                val p = if (fresh != null) t.copy(playCount = fresh.playCount, lastPlayedDate = fresh.lastPlayedDate) else t
                val isLiked = t.id in liked
                if (p.isFavorite != isLiked) p.copy(isFavorite = isLiked) else p
            }
            val albumPlays = ra.associateBy { it.id }
            val albums = local.albums.map { a ->
                albumPlays[a.id]?.let { f -> a.copy(playCount = f.playCount, lastPlayedDate = f.lastPlayedDate) } ?: a
            }
            Snapshot(tracks, albums, syncedAt = now, fullAt = local.fullAt, scanKey = local.scanKey)
        }
    }

    private fun parseIsoMs(iso: String?): Long? = try {
        if (iso.isNullOrBlank()) null else java.time.Instant.parse(iso).toEpochMilli()
    } catch (e: Exception) {
        try { java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli() } catch (e2: Exception) { null }
    }

    private suspend fun save(context: Context, snap: Snapshot) {
        try {
            val text = withContext(Dispatchers.Default) {
                HomeDiskCache.libraryToJson(snap.tracks, snap.albums, snap.syncedAt, snap.fullAt, snap.scanKey)
            }
            withContext(Dispatchers.IO) {
                val tmp = File(context.filesDir, "$FILE.tmp")
                tmp.writeText(text)
                tmp.renameTo(file(context))
            }
        } catch (e: Exception) {
            // Not saved: next start does a full download.
        }
    }

    fun delete(context: Context) {
        memory = null
        try { file(context).delete() } catch (e: Exception) { }
    }
}
