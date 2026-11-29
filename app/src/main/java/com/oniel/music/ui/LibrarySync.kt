package com.oniel.music.ui

import android.content.Context
import com.oniel.music.data.Album
import com.oniel.music.data.JellyfinClient
import com.oniel.music.data.Track
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import java.time.Instant

/**
 * The whole library (songs + albums) kept on the phone and brought up to
 * date by asking the server only for what changed since the last sync —
 * like Spotify, instead of downloading everything on every start.
 *
 *  - Changed = new or re-tagged items (MinDateLastSaved) plus new plays /
 *    favorites (MinDateLastSavedForUser), merged by id.
 *  - Deletions: if the merged count doesn't match the server's count, or
 *    once a day, a full download replaces the copy.
 *
 * One file: files/library.json. All reading, parsing and merging happens
 * off the main thread.
 */
object LibrarySync {
    private const val FILE = "library.json"
    private const val FULL_EVERY_MS = 24 * 60 * 60_000L
    /** Overlap so nothing saved around the last sync is missed (clock skew). */
    private const val OVERLAP_MS = 10 * 60_000L

    data class Snapshot(
        val tracks: List<Track>,
        val albums: List<Album>,
        val syncedAt: Long,
        val fullAt: Long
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
     * Bring the library up to date (incremental when possible) and save it.
     * Safe to call from Home and Library at once: one sync at a time, and a
     * sync finished in the last [minAgeMs] is reused.
     */
    suspend fun sync(client: JellyfinClient, context: Context, minAgeMs: Long = 60_000L): Snapshot =
        mutex.withLock {
            val now = System.currentTimeMillis()
            val local = loadLocal(context)
            if (local != null && now - local.syncedAt < minAgeMs) return@withLock local

            val result = if (local == null || local.tracks.isEmpty() || now - local.fullAt > FULL_EVERY_MS) {
                full(client, now)
            } else {
                incremental(client, local, now) ?: full(client, now)
            }
            memory = result
            save(context, result)
            result
        }

    private suspend fun full(client: JellyfinClient, now: Long): Snapshot = coroutineScope {
        val t = async { client.getTracks() }
        val a = async { client.getAlbums() }
        Snapshot(t.await(), a.await(), syncedAt = now, fullAt = now)
    }

    /** Null when the copy can't be trusted (count mismatch) → full download. */
    private suspend fun incremental(client: JellyfinClient, local: Snapshot, now: Long): Snapshot? =
        coroutineScope {
            val since = Instant.ofEpochMilli(local.syncedAt - OVERLAP_MS).toString()
            val changedTracks = async { client.getTracksChangedSince(since) }
            val changedAlbums = async { client.getAlbumsChangedSince(since) }
            val trackCount = async { client.countItems("Audio") }
            val albumCount = async { client.countItems("MusicAlbum") }
            val ct = changedTracks.await()
            val ca = changedAlbums.await()
            val tc = trackCount.await()
            val ac = albumCount.await()
            withContext(Dispatchers.Default) {
                val tracks = merge(local.tracks, ct) { it.id }
                val albums = merge(local.albums, ca) { it.id }
                // Something was deleted (or missed): start over.
                if ((tc >= 0 && tracks.size != tc) || (ac >= 0 && albums.size != ac)) null
                else Snapshot(tracks, albums, syncedAt = now, fullAt = local.fullAt)
            }
        }

    /** Replace changed items in place, add new ones at the end. */
    private fun <T> merge(old: List<T>, changed: List<T>, id: (T) -> String): List<T> {
        if (changed.isEmpty()) return old
        val byId = changed.associateBy(id)
        val seen = HashSet<String>()
        val out = ArrayList<T>(old.size + changed.size)
        old.forEach { item ->
            val key = id(item)
            seen += key
            out += byId[key] ?: item
        }
        changed.forEach { if (id(it) !in seen) out += it }
        return out
    }

    private suspend fun save(context: Context, snap: Snapshot) {
        try {
            val text = withContext(Dispatchers.Default) {
                HomeDiskCache.libraryToJson(snap.tracks, snap.albums, snap.syncedAt, snap.fullAt)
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
