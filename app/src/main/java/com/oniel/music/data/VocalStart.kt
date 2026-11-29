package com.oniel.music.data

import android.content.Context
import java.util.concurrent.ConcurrentHashMap

/**
 * "Start at vocals": when the queue moves on to the next song, start it
 * where the singing begins instead of at the intro.
 *
 * The singing start comes from the song's synced lyrics (the first sung
 * line's timestamp, a moment early). Songs without synced lyrics, or with
 * a short intro, start from the beginning as usual. Crossfade stays on:
 * the next song fades in already at the vocals.
 *
 * The app and PlaybackService run in the same process, so both read the
 * setting and the found start times from here.
 */
object VocalStart {
    private const val PREFS = "playback"
    private const val KEY = "start_at_vocals"

    /** Begin this long before the first sung line. */
    private const val LEAD_MS = 400L
    /** Intros shorter than this aren't worth skipping. */
    private const val MIN_INTRO_MS = 5_000L

    /** Track id → where to start (ms), or -1 = start from the beginning. */
    private val starts = ConcurrentHashMap<String, Long>()

    fun isEnabled(ctx: Context): Boolean =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY, false)

    fun setEnabled(ctx: Context, on: Boolean) =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY, on).apply()

    /** Where to start [trackId] when the queue reaches it, or null for the beginning. */
    fun startFor(trackId: String?): Long? =
        trackId?.let { starts[it] }?.takeIf { it > 0L }

    fun isKnown(trackId: String): Boolean = starts.containsKey(trackId)

    fun remember(trackId: String, startMs: Long) {
        starts[trackId] = startMs
    }

    private val notSung = Regex(
        """^\W*(instrumental|intro|interlude|outro|music|musica|música|coro|chorus|solo)?\W*$""",
        RegexOption.IGNORE_CASE
    )

    /** The singing start from synced [lines], or -1 if there's nothing to skip. */
    fun fromLyrics(lines: List<LyricLine>?, durationMs: Long): Long {
        val first = lines?.firstOrNull { it.startMs > 0L && it.text.isNotBlank() && !notSung.matches(it.text.trim()) }
            ?: return -1L
        val start = first.startMs - LEAD_MS
        if (start < MIN_INTRO_MS) return -1L
        // A "first line" past 60% of the song is almost certainly wrong.
        if (durationMs > 0L && start > durationMs * 6 / 10) return -1L
        return start
    }
}
