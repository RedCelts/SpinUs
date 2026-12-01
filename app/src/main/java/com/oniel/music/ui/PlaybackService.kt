package com.oniel.music.ui

import android.content.Context
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.okhttp.OkHttpDataSource
import com.oniel.music.net.NetClients
import com.oniel.music.net.Tailscale
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.DefaultAudioSink
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.session.MediaSession
import androidx.media3.common.MediaMetadata
import androidx.media3.session.CommandButton
import androidx.media3.session.LibraryResult
import androidx.media3.session.MediaConstants
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaLibraryService.LibraryParams
import androidx.media3.session.MediaLibraryService.MediaLibrarySession
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.SettableFuture
import com.oniel.music.R
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.oniel.music.data.AuthStore
import com.oniel.music.data.Crossfade
import com.oniel.music.data.SettingsStore
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Foreground playback service. Declared explicitly in AndroidManifest.xml.
 * The UI talks to it through a MediaController (see PlayerController).
 *
 * 1. Auth on audio requests. The SpinUs server's stream endpoint takes
 *    the `Authorization: Bearer ...` header (the URL carries the token
 *    too). Both
 *    players share one [OkHttpDataSource.Factory] that carries it (built on
 *    NetClients.http, so built-in Tailscale routing applies to streams).
 *
 * 2. Crossfade — two players that take turns (v1.0.3 rewrite).
 *
 *    The session always points at the ACTIVE player. When the active
 *    player is N seconds from the end of its track (N = saved crossfade
 *    length, 0-12 s) and there is a next track, the SPARE player is given
 *    the same queue, positioned at the next track, and started at volume 0.
 *    Over N seconds the active player fades 1 -> 0 and the spare 0 -> 1.
 *    Then the players SWAP: the session is pointed at the spare (which is
 *    already playing the next track), and the old one is stopped and
 *    becomes the new spare.
 *
 *    Why the rewrite: v1.0.2 kept one main player and, at the end of the
 *    fade, SEEKED it to where the second player was. Seeking needs a
 *    seekable stream, and the old audio URL transcoded every non-MP3 file
 *    into an unseekable stream with no known duration — so the overlap
 *    never even started (duration unknown) and the hand-off could not
 *    have worked anyway. Swapping players needs no seek at all.
 *
 *    The track's length comes from the player when the stream reports
 *    one, and otherwise from the server's RunTimeTicks (sent in the
 *    MediaItem extras by PlayerController), so a transcoded stream still
 *    crossfades.
 *
 *    The user skipping, seeking or pausing during the fade cancels it: the
 *    spare stops and the active player goes back to full volume. Repeat-one
 *    never crossfades (it would fade a song into itself).
 *
 * 3. Smart crossfade (v1.0.4). Each player has a [LevelMeter] in its audio
 *    chain. In the last 15 s of a track, if the outgoing audio goes quiet
 *    (fade-out / trailing silence) the overlap starts right away instead
 *    of waiting for the timer. The incoming player skips leading silence
 *    for the length of the fade. The fade curve is equal-power. Two
 *    consecutive tracks from the same album are never crossfaded.
 */
@androidx.annotation.OptIn(UnstableApi::class)
class PlaybackService : MediaLibraryService() {

    companion object {
        /** args: [EXTRA_AUTH_HEADER] = full `Authorization` header value. */
        const val ACTION_SET_AUTH_HEADER = "com.oniel.music.SET_AUTH_HEADER"
        const val EXTRA_AUTH_HEADER = "auth_header"

        /** args: [EXTRA_CROSSFADE_SECONDS] = Int seconds, 0-12. */
        const val ACTION_SET_CROSSFADE_SECONDS = "com.oniel.music.SET_CROSSFADE_SECONDS"
        const val EXTRA_CROSSFADE_SECONDS = "crossfade_seconds"

        /** MediaMetadata extras key: track length from the server, in ms. */
        const val EXTRA_RUNTIME_MS = "runtime_ms"
        /** MediaMetadata extras key: the track's album id (same album = no crossfade). */
        const val EXTRA_ALBUM_ID = "album_id"

        /** Android Auto buttons (custom layout). */
        const val ACTION_LIKE = "com.oniel.music.LIKE"
        const val ACTION_SHUFFLE = "com.oniel.music.SHUFFLE"
        const val ACTION_REPEAT = "com.oniel.music.REPEAT"

        private const val CHECK_INTERVAL_MS = 200L
        private const val RAMP_TICK_MS = 50L
    }

    /** The player the session (and so the UI and notification) points at. */
    private var player: ExoPlayer? = null
    /** The other player: idle, or fading in the next track. */
    private var spare: ExoPlayer? = null
    private var mediaSession: MediaLibrarySession? = null
    /** Queue index the active player was on (to tell "next" from other jumps). */
    private var lastActiveIndex = C.INDEX_UNSET

    // ---- Android Auto (v1.6.0) ----
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val autoLibrary by lazy { AutoLibrary(this) }
    /** Last search results per query (Auto asks for them after onSearch). */
    private val searchResults = HashMap<String, List<MediaItem>>()
    /** Is the current song liked (for the heart button)? */
    private var currentLiked = false

    private fun <T> future(block: suspend () -> T): ListenableFuture<T> {
        val f = SettableFuture.create<T>()
        serviceScope.launch {
            try { f.set(block()) } catch (e: Throwable) { f.setException(e) }
        }
        return f
    }

    /** Heart / shuffle / repeat buttons for Android Auto and the notification. */
    private fun updateCustomLayout() {
        val session = mediaSession ?: return
        val p = player ?: return
        val like = CommandButton.Builder()
            .setDisplayName(if (currentLiked) "Remove from Liked" else "Add to Liked")
            .setIconResId(if (currentLiked) R.drawable.ic_auto_heart_filled else R.drawable.ic_auto_heart)
            .setSessionCommand(SessionCommand(ACTION_LIKE, Bundle.EMPTY))
            .build()
        val shuffle = CommandButton.Builder()
            .setDisplayName("Shuffle")
            .setIconResId(if (p.shuffleModeEnabled) R.drawable.ic_auto_shuffle_on else R.drawable.ic_auto_shuffle)
            .setSessionCommand(SessionCommand(ACTION_SHUFFLE, Bundle.EMPTY))
            .build()
        val repeat = CommandButton.Builder()
            .setDisplayName("Repeat")
            .setIconResId(
                when (p.repeatMode) {
                    Player.REPEAT_MODE_ONE -> R.drawable.ic_auto_repeat_one
                    Player.REPEAT_MODE_ALL -> R.drawable.ic_auto_repeat_on
                    else -> R.drawable.ic_auto_repeat
                }
            )
            .setSessionCommand(SessionCommand(ACTION_REPEAT, Bundle.EMPTY))
            .build()
        session.setCustomLayout(ImmutableList.of(like, shuffle, repeat))
    }

    /** Looks up whether the new song is liked, then refreshes the buttons. */
    private fun refreshLikeState() {
        val id = player?.currentMediaItem?.mediaId
        if (id.isNullOrBlank()) {
            currentLiked = false
            updateCustomLayout()
            return
        }
        serviceScope.launch {
            currentLiked = try {
                autoLibrary.client()?.isFavorite(id, TrackRegistry.get(id)?.isFavorite?.takeIf { it }) ?: false
            } catch (e: Exception) { false }
            updateCustomLayout()
        }
    }

    /** On both players: keep the Auto buttons in step. */
    private val layoutListener = object : Player.Listener {
        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) = refreshLikeState()
        override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) = updateCustomLayout()
        override fun onRepeatModeChanged(repeatMode: Int) = updateCustomLayout()
    }
    /** Each player's level meter (smart crossfade). */
    private val meters = HashMap<ExoPlayer, LevelMeter>()

    /** Shared by both players: every audio request carries the header. */
    private var httpFactory: OkHttpDataSource.Factory? = null

    private var crossfadeSeconds: Int = Crossfade.DEFAULT_SECONDS

    private val handler = Handler(Looper.getMainLooper())

    // ---- Audio focus (v2.6.3) ----
    // The players don't manage focus themselves (the incoming player would
    // steal it from the outgoing one mid-crossfade), so the service holds
    // one focus request for both. Android Auto only sends an app's sound to
    // the car while that app holds audio focus.
    private val audioManager by lazy { getSystemService(AUDIO_SERVICE) as android.media.AudioManager }
    private var hasFocus = false
    /** Paused for a call / voice prompt: play again when focus comes back. */
    private var resumeOnFocusGain = false
    private var pausingForFocus = false
    /** Another app (navigation) speaks over us: play quieter. */
    private var ducked = false
    private val fullVolume: Float get() = if (ducked) 0.25f else 1f
    private val focusRequest by lazy {
        android.media.AudioFocusRequest.Builder(android.media.AudioManager.AUDIOFOCUS_GAIN)
            .setAudioAttributes(
                android.media.AudioAttributes.Builder()
                    .setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                    .setContentType(android.media.AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build()
            )
            .setWillPauseWhenDucked(false)
            .setAcceptsDelayedFocusGain(true)
            .setOnAudioFocusChangeListener({ change -> onFocusChange(change) }, handler)
            .build()
    }

    private fun requestFocus() {
        if (hasFocus) return
        val result = try { audioManager.requestAudioFocus(focusRequest) } catch (e: Exception) {
            android.media.AudioManager.AUDIOFOCUS_REQUEST_FAILED
        }
        hasFocus = result == android.media.AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    private fun abandonFocus() {
        if (!hasFocus) return
        try { audioManager.abandonAudioFocusRequest(focusRequest) } catch (e: Exception) { }
        hasFocus = false
    }

    private fun applyVolume() {
        if (!fading) player?.volume = fullVolume
    }

    private fun onFocusChange(change: Int) {
        val p = player
        when (change) {
            android.media.AudioManager.AUDIOFOCUS_GAIN -> {
                hasFocus = true
                ducked = false
                applyVolume()
                if (resumeOnFocusGain) {
                    resumeOnFocusGain = false
                    p?.play()
                }
            }
            android.media.AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                ducked = true
                applyVolume()
            }
            android.media.AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> {
                if (p != null && p.playWhenReady) {
                    resumeOnFocusGain = true
                    pausingForFocus = true
                    p.pause()
                }
            }
            android.media.AudioManager.AUDIOFOCUS_LOSS -> {
                // Another app started playing: stop for good.
                hasFocus = false
                resumeOnFocusGain = false
                ducked = false
                pausingForFocus = true
                p?.pause()
                try { audioManager.abandonAudioFocusRequest(focusRequest) } catch (e: Exception) { }
            }
        }
    }

    // Fade state. fadeOut is the outgoing player until the swap, then null;
    // fadeIn is the incoming player for the whole fade.
    private var fading = false
    private var fadeOut: ExoPlayer? = null
    private var fadeIn: ExoPlayer? = null
    private var fadeStartMs = 0L
    private var fadeTotalMs = 0L

    private val sessionCallback = object : MediaLibrarySession.Callback {
        override fun onConnect(
            session: MediaSession,
            controller: MediaSession.ControllerInfo
        ): MediaSession.ConnectionResult {
            val base = super.onConnect(session, controller)
            val commands = base.availableSessionCommands.buildUpon()
                .add(SessionCommand(ACTION_SET_AUTH_HEADER, Bundle.EMPTY))
                .add(SessionCommand(ACTION_SET_CROSSFADE_SECONDS, Bundle.EMPTY))
                .add(SessionCommand(ACTION_LIKE, Bundle.EMPTY))
                .add(SessionCommand(ACTION_SHUFFLE, Bundle.EMPTY))
                .add(SessionCommand(ACTION_REPEAT, Bundle.EMPTY))
                .build()
            return MediaSession.ConnectionResult.accept(commands, base.availablePlayerCommands)
        }

        override fun onPostConnect(session: MediaSession, controller: MediaSession.ControllerInfo) {
            updateCustomLayout()
        }

        // ---- Browsing (Android Auto) ----

        override fun onGetLibraryRoot(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<MediaItem>> {
            val extras = Bundle().apply {
                putBoolean("android.media.browse.CONTENT_STYLE_SUPPORTED", true)
                putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_BROWSABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM)
                putInt(MediaConstants.EXTRAS_KEY_CONTENT_STYLE_PLAYABLE, MediaConstants.EXTRAS_VALUE_CONTENT_STYLE_LIST_ITEM)
                putBoolean("android.media.browse.SEARCH_SUPPORTED", true)
            }
            val rootParams = LibraryParams.Builder().setExtras(extras).build()
            return Futures.immediateFuture(LibraryResult.ofItem(autoLibrary.root(), rootParams))
        }

        override fun onGetChildren(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            parentId: String,
            page: Int,
            pageSize: Int,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> = future {
            val all = try { autoLibrary.children(parentId) } catch (e: Exception) { emptyList() }
            LibraryResult.ofItemList(ImmutableList.copyOf(pageOf(all, page, pageSize)), params)
        }

        override fun onGetItem(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            mediaId: String
        ): ListenableFuture<LibraryResult<MediaItem>> = Futures.immediateFuture(
            LibraryResult.ofItem(
                MediaItem.Builder().setMediaId(mediaId)
                    .setMediaMetadata(MediaMetadata.Builder().setIsPlayable(true).setIsBrowsable(false).build())
                    .build(),
                null
            )
        )

        override fun onSearch(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            query: String,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<Void>> = future {
            val results = try { autoLibrary.search(query) } catch (e: Exception) { emptyList() }
            searchResults[query] = results
            session.notifySearchResultChanged(browser, query, results.size, params)
            LibraryResult.ofVoid()
        }

        override fun onGetSearchResult(
            session: MediaLibrarySession,
            browser: MediaSession.ControllerInfo,
            query: String,
            page: Int,
            pageSize: Int,
            params: LibraryParams?
        ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> = future {
            val all = searchResults[query] ?: try { autoLibrary.search(query) } catch (e: Exception) { emptyList() }
            LibraryResult.ofItemList(ImmutableList.copyOf(pageOf(all, page, pageSize)), params)
        }

        // ---- Playing something picked in Auto (or by voice) ----

        override fun onAddMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>
        ): ListenableFuture<MutableList<MediaItem>> {
            // The app sends ready-to-play items (with a stream URL).
            if (mediaItems.all { it.localConfiguration != null }) return Futures.immediateFuture(mediaItems)
            return future {
                val out = mutableListOf<MediaItem>()
                for (item in mediaItems) {
                    if (item.localConfiguration != null) {
                        out += item
                    } else {
                        val query = item.requestMetadata.searchQuery
                        out += if (item.mediaId.isBlank()) {
                            autoLibrary.playFromSearch(query.orEmpty(), item.requestMetadata.extras)
                        } else {
                            val (items, start) = autoLibrary.resolve(item.mediaId)
                            items.drop(start)
                        }
                    }
                }
                out
            }
        }

        override fun onSetMediaItems(
            mediaSession: MediaSession,
            controller: MediaSession.ControllerInfo,
            mediaItems: MutableList<MediaItem>,
            startIndex: Int,
            startPositionMs: Long
        ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
            if (mediaItems.all { it.localConfiguration != null }) {
                return Futures.immediateFuture(
                    MediaSession.MediaItemsWithStartPosition(mediaItems, startIndex, startPositionMs)
                )
            }
            return future {
                val first = mediaItems.firstOrNull()
                val query = first?.requestMetadata?.searchQuery
                if (first == null) {
                    MediaSession.MediaItemsWithStartPosition(emptyList(), 0, 0L)
                } else if (first.mediaId.isBlank()) {
                    // Voice: "play X on SpinUs" (or just "play music on SpinUs").
                    MediaSession.MediaItemsWithStartPosition(
                        autoLibrary.playFromSearch(query.orEmpty(), first.requestMetadata.extras), 0, 0L
                    )
                } else {
                    // A tapped song: queue its whole list from that song.
                    val (items, start) = autoLibrary.resolve(first.mediaId)
                    MediaSession.MediaItemsWithStartPosition(items, start, C.TIME_UNSET)
                }
            }
        }

        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle
        ): ListenableFuture<SessionResult> {
            when (customCommand.customAction) {
                ACTION_SET_AUTH_HEADER -> {
                    val header = args.getString(EXTRA_AUTH_HEADER)
                    if (!header.isNullOrEmpty()) {
                        httpFactory?.setDefaultRequestProperties(
                            mapOf("Authorization" to header)
                        )
                    }
                }
                ACTION_SET_CROSSFADE_SECONDS -> {
                    crossfadeSeconds = Crossfade.clampSeconds(
                        args.getInt(EXTRA_CROSSFADE_SECONDS, Crossfade.DEFAULT_SECONDS)
                    )
                    if (crossfadeSeconds == 0) cancelCrossfade()
                }
                ACTION_LIKE -> {
                    val id = player?.currentMediaItem?.mediaId
                    if (!id.isNullOrBlank()) {
                        val want = !currentLiked
                        currentLiked = want
                        updateCustomLayout()
                        serviceScope.launch {
                            try {
                                autoLibrary.client()?.setFavorite(id, want)
                            } catch (e: Exception) {
                                currentLiked = !want
                                updateCustomLayout()
                            }
                        }
                    }
                }
                ACTION_SHUFFLE -> player?.let { it.shuffleModeEnabled = !it.shuffleModeEnabled }
                ACTION_REPEAT -> player?.let {
                    it.repeatMode = when (it.repeatMode) {
                        Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
                        Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
                        else -> Player.REPEAT_MODE_OFF
                    }
                }
            }
            return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
        }
    }

    // ---- Home-screen widget ----

    /** Keeps the widget in step with the active player's song and play state. */
    private val widgetListener = object : Player.Listener {
        override fun onEvents(p: Player, events: Player.Events) {
            if (p !== player) return
            if (events.containsAny(
                    Player.EVENT_MEDIA_ITEM_TRANSITION,
                    Player.EVENT_IS_PLAYING_CHANGED,
                    Player.EVENT_MEDIA_METADATA_CHANGED
                )
            ) pushWidget()
        }
    }

    private fun pushWidget() {
        val p = player ?: return
        val md = p.mediaMetadata
        try {
            SpinUsWidget.onPlayback(
                this,
                md.title?.toString(),
                md.artist?.toString(),
                p.isPlaying || p.playWhenReady,
                md.artworkUri
            )
        } catch (e: Exception) {
            // The widget is an extra; never let it disturb playback.
        }
    }

    /** Widget buttons (play/pause, next, previous). */
    override fun onStartCommand(intent: android.content.Intent?, flags: Int, startId: Int): Int {
        val p = player
        when (intent?.action) {
            SpinUsWidget.ACTION_TOGGLE -> {
                if (p != null && p.mediaItemCount > 0) { if (p.isPlaying) p.pause() else p.play() }
                return START_NOT_STICKY
            }
            SpinUsWidget.ACTION_NEXT -> {
                if (p != null && p.hasNextMediaItem()) p.seekToNextMediaItem()
                return START_NOT_STICKY
            }
            SpinUsWidget.ACTION_PREV -> {
                if (p != null && p.mediaItemCount > 0) p.seekToPrevious()
                return START_NOT_STICKY
            }
        }
        return super.onStartCommand(intent, flags, startId)
    }

    /** Attached to whichever player is active. */
    private val activeListener = object : Player.Listener {
        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            val p = player
            val newIndex = p?.currentMediaItemIndex ?: C.INDEX_UNSET
            val movedOn = reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO ||
                (reason == Player.MEDIA_ITEM_TRANSITION_REASON_SEEK && newIndex == lastActiveIndex + 1)
            lastActiveIndex = newIndex
            // "Start at vocals" without a crossfade (crossfade off, gapless
            // album, or the Next button): jump past the intro.
            if (!fading && movedOn && p != null &&
                com.oniel.music.data.VocalStart.isEnabled(this@PlaybackService)
            ) {
                com.oniel.music.data.VocalStart.startFor(mediaItem?.mediaId)?.let { start ->
                    if (p.currentPosition < start - 1_000L) p.seekTo(start)
                }
            }
            preloadUpcoming()
            // A new track on the active player: its loudness starts over.
            // (During a fade the active player is the outgoing one, whose
            // meter no longer matters.)
            if (!fading) player?.let { meters[it]?.requestTrackReset() }
            if (!fading) return
            if (fadeOut != null && reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) {
                // The outgoing track ended a little before our estimate:
                // swap now, and the incoming one keeps ramping up.
                swapPlayers()
            } else if (reason != Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) {
                // The user jumped to another track.
                cancelCrossfade()
            }
        }

        override fun onPositionDiscontinuity(
            oldPosition: Player.PositionInfo,
            newPosition: Player.PositionInfo,
            reason: Int
        ) {
            if (reason == Player.DISCONTINUITY_REASON_SEEK) cancelCrossfade()
        }

        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            if (playWhenReady) {
                requestFocus()
                resumeOnFocusGain = false
            } else {
                // Paused by the user (not by a call): don't resume later.
                if (!pausingForFocus) resumeOnFocusGain = false
                // A pause (not a buffering stall) during the fade cancels it.
                cancelCrossfade()
            }
            pausingForFocus = false
        }

        override fun onIsPlayingChanged(isPlaying: Boolean) {
            if (isPlaying) requestFocus()
        }

        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_ENDED && fading && fadeOut != null) swapPlayers()
        }
    }

    /** Attached to the spare: if the next track fails to load, drop the fade. */
    private val spareListener = object : Player.Listener {
        override fun onPlayerError(error: PlaybackException) {
            if (fading && fadeOut != null) cancelCrossfade()
        }
    }

    /** Polls for the moment a crossfade is due (last N seconds of a track). */
    private val checkRunnable = object : Runnable {
        override fun run() {
            maybeStartCrossfade()
            handler.postDelayed(this, CHECK_INTERVAL_MS)
        }
    }

    /** Steps the volume ramp while a fade runs. */
    private val rampRunnable = object : Runnable {
        override fun run() {
            if (!fading) return
            val elapsed = SystemClock.uptimeMillis() - fadeStartMs
            val (outVolume, inVolume) = Crossfade.volumes(elapsed, fadeTotalMs)
            fadeOut?.volume = outVolume * fullVolume
            fadeIn?.volume = inVolume * fullVolume
            if (elapsed >= fadeTotalMs) {
                if (fadeOut != null) swapPlayers()
                endFade()
            } else {
                handler.postDelayed(this, RAMP_TICK_MS)
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        com.oniel.music.CrashLog.install(this)
        // Start built-in Tailscale (if on) before any stream is opened.
        Tailscale.startIfEnabled(this)
        // Streams go through the app's shared OkHttp client, so tailnet
        // hosts use built-in Tailscale like every other request.
        val factory = OkHttpDataSource.Factory(NetClients.http)
        httpFactory = factory
        // Read the saved login and crossfade length in the background: the
        // service starts as the app opens, and blocking here (it used to
        // wait up to 4 s) froze the first screen. The app also sends the
        // auth header itself as soon as it connects.
        serviceScope.launch(Dispatchers.IO) {
            val token = withTimeoutOrNull(2000L) {
                try {
                    AuthStore(this@PlaybackService).load()?.token
                } catch (e: Exception) {
                    null
                }
            }
            val seconds = withTimeoutOrNull(2000L) {
                try {
                    SettingsStore(this@PlaybackService).loadCrossfadeSeconds()
                } catch (e: Exception) {
                    null
                }
            }
            kotlinx.coroutines.withContext(Dispatchers.Main) {
                if (!token.isNullOrEmpty()) {
                    factory.setDefaultRequestProperties(mapOf("Authorization" to "Bearer $token"))
                }
                if (seconds != null) crossfadeSeconds = seconds
            }
        }
        val first = buildPlayer()
        first.addListener(activeListener)
        player = first
        val second = buildPlayer()
        second.addListener(spareListener)
        spare = second
        first.addListener(layoutListener)
        second.addListener(layoutListener)
        first.addListener(widgetListener)
        second.addListener(widgetListener)
        pushWidget()
        // Friends listening (on the widget): refreshed every 2 minutes while playing.
        serviceScope.launch {
            while (true) {
                kotlinx.coroutines.delay(120_000)
                if (player?.isPlaying == true) SpinUsWidget.refreshFriendsAsync(this@PlaybackService)
            }
        }
        mediaSession = MediaLibrarySession.Builder(this, first, sessionCallback)
            .setSessionActivity(
                android.app.PendingIntent.getActivity(
                    this, 0,
                    android.content.Intent(this, com.oniel.music.MainActivity::class.java),
                    android.app.PendingIntent.FLAG_IMMUTABLE or android.app.PendingIntent.FLAG_UPDATE_CURRENT
                )
            )
            .build()
        updateCustomLayout()
        handler.post(checkRunnable)
    }

    /** Network + on-phone song cache, shared by both players and the pre-loader. */
    private val cacheFactory by lazy {
        com.oniel.music.net.MediaCache.dataSourceFactory(this, httpFactory ?: OkHttpDataSource.Factory(NetClients.http))
    }

    private fun buildPlayer(): ExoPlayer {
        val factory = cacheFactory
        val meter = LevelMeter()
        // Same audio sink as ExoPlayer's default, plus the level meter.
        val renderersFactory = object : DefaultRenderersFactory(this) {
            override fun buildAudioSink(
                context: Context,
                enableFloatOutput: Boolean,
                enableAudioTrackPlaybackParams: Boolean
            ): AudioSink = DefaultAudioSink.Builder(context)
                .setEnableFloatOutput(enableFloatOutput)
                .setEnableAudioTrackPlaybackParams(enableAudioTrackPlaybackParams)
                .setAudioProcessors(arrayOf(meter))
                .build()
        }
        val attributes = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA)
            .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
            .build()
        // Neither player takes audio focus: if the incoming player took it,
        // Android would tell the outgoing one to pause mid-fade.
        val built = ExoPlayer.Builder(this, renderersFactory)
            .setMediaSourceFactory(DefaultMediaSourceFactory(factory))
            .setAudioAttributes(attributes, false)
            .setHandleAudioBecomingNoisy(true)
            .build()
        meters[built] = meter
        return built
    }

    override fun onGetSession(
        controllerInfo: MediaSession.ControllerInfo
    ): MediaLibrarySession? = mediaSession

    // ---- Pre-loading upcoming songs into the cache (Wi-Fi only) ----

    @Volatile private var preloadGeneration = 0
    @Volatile private var preloadWriter: androidx.media3.datasource.cache.CacheWriter? = null
    private val preloadExecutor = java.util.concurrent.Executors.newSingleThreadExecutor()

    /** Fetch the next [MediaCache.PRELOAD_COUNT] songs of the queue in the background. */
    private fun preloadUpcoming() {
        // Pre-loading is an extra: it must never take playback down.
        try {
            preloadUpcomingUnsafe()
        } catch (e: Exception) {
            // Ignore; the song still streams normally.
        }
    }

    private fun preloadUpcomingUnsafe() {
        val p = player ?: return
        val generation = ++preloadGeneration
        preloadWriter?.cancel()
        if (!com.oniel.music.net.MediaCache.preloadEnabled(this) ||
            !com.oniel.music.net.MediaCache.onUnmeteredNetwork(this)
        ) return
        val timeline = p.currentTimeline
        if (timeline.isEmpty) return
        val uris = ArrayList<android.net.Uri>()
        val repeatMode = if (p.repeatMode == Player.REPEAT_MODE_ONE) Player.REPEAT_MODE_OFF else p.repeatMode
        var index = p.currentMediaItemIndex
        for (step in 0 until com.oniel.music.net.MediaCache.PRELOAD_COUNT) {
            if (index == C.INDEX_UNSET || index !in 0 until timeline.windowCount) break
            index = timeline.getNextWindowIndex(index, repeatMode, p.shuffleModeEnabled)
            // End of the queue (or looped back to the current song): stop.
            if (index == C.INDEX_UNSET || index == p.currentMediaItemIndex ||
                index !in 0 until p.mediaItemCount
            ) break
            p.getMediaItemAt(index).localConfiguration?.uri?.let { uris += it }
        }
        if (uris.isEmpty()) return
        val factory = cacheFactory
        preloadExecutor.execute {
            com.oniel.music.net.MediaCache.preload(
                this, factory, uris,
                onWriter = { preloadWriter = it },
                isCancelled = { generation != preloadGeneration }
            )
        }
    }

    override fun onDestroy() {
        preloadGeneration++
        preloadWriter?.cancel()
        preloadExecutor.shutdownNow()
        serviceScope.cancel()
        abandonFocus()
        handler.removeCallbacks(checkRunnable)
        handler.removeCallbacks(rampRunnable)
        mediaSession?.release()
        mediaSession = null
        player?.release()
        spare?.release()
        player = null
        spare = null
        meters.clear()
        super.onDestroy()
    }

    // --- Crossfade -----------------------------------------------------------

    /** Track length: from the stream when known, else the server's runtime. */
    private fun durationOf(p: ExoPlayer): Long {
        val fromMetadata = p.currentMediaItem?.mediaMetadata?.extras
            ?.getLong(EXTRA_RUNTIME_MS, 0L) ?: 0L
        return Crossfade.effectiveDurationMs(p.duration, fromMetadata)
    }

    private fun albumIdOf(item: MediaItem?): String? =
        item?.mediaMetadata?.extras?.getString(EXTRA_ALBUM_ID)

    private fun maybeStartCrossfade() {
        val main = player ?: return
        if (fading || !main.isPlaying) return
        if (crossfadeSeconds <= 0) return
        if (main.repeatMode == Player.REPEAT_MODE_ONE) return
        val nextIndex = main.nextMediaItemIndex
        if (nextIndex == C.INDEX_UNSET) return
        // Same album: play straight through (gapless), unless the
        // "Crossfade within albums" setting is on.
        val nextItem = try { main.getMediaItemAt(nextIndex) } catch (e: Exception) { return }
        if (!Crossfade.fadeWithinAlbums(this) &&
            Crossfade.sameAlbum(albumIdOf(main.currentMediaItem), albumIdOf(nextItem))
        ) return
        val duration = durationOf(main)
        // Never fade longer than half the track (short tracks, intros).
        val crossfadeMs = minOf(crossfadeSeconds * 1000L, duration / 2)
        val position = main.currentPosition
        val timed = Crossfade.shouldStart(position, duration, crossfadeMs, true)
        val meter = meters[main]
        val quietTail = meter != null && Crossfade.shouldStartOnQuietTail(
            position, duration, meter.quietForMs, true, meter.loudnessKnown
        )
        if (!timed && !quietTail) return
        val fadeMs = Crossfade.fadeLengthMs(crossfadeMs, position, duration)
        if (fadeMs <= 0L) return
        startCrossfade(main, nextIndex, fadeMs)
    }

    private fun startCrossfade(main: ExoPlayer, nextIndex: Int, crossfadeMs: Long) {
        val incoming = spare ?: return
        val items = (0 until main.mediaItemCount).map { main.getMediaItemAt(it) }
        if (nextIndex !in items.indices) return
        fading = true
        fadeOut = main
        fadeIn = incoming
        fadeTotalMs = crossfadeMs
        fadeStartMs = SystemClock.uptimeMillis()
        incoming.volume = 0f
        meters[incoming]?.requestTrackReset()
        // Skip the incoming track's leading silence while it fades in
        // (switched off again when the fade ends).
        incoming.repeatMode = main.repeatMode
        // "Start at vocals": begin the next song exactly one fade-length
        // before its first sung line, so the singing lands right as the
        // crossfade finishes (the full switch).
        val vocalMs = if (com.oniel.music.data.VocalStart.isEnabled(this)) {
            com.oniel.music.data.VocalStart.startFor(items[nextIndex].mediaId)
        } else null
        val startMs = if (vocalMs != null) (vocalMs - crossfadeMs).coerceAtLeast(0L) else 0L
        // Skipping silence would shift the timing, so only use it without a vocal start.
        incoming.skipSilenceEnabled = vocalMs == null
        incoming.setMediaItems(items, nextIndex, startMs)
        incoming.shuffleModeEnabled = main.shuffleModeEnabled
        incoming.prepare()
        incoming.playWhenReady = true
        handler.post(rampRunnable)
    }

    /**
     * The incoming player becomes the active one: the session (UI, lock
     * screen, notification) now follows it; the outgoing player stops and
     * becomes the spare.
     */
    private fun swapPlayers() {
        val outgoing = fadeOut ?: return
        val incoming = fadeIn ?: return
        fadeOut = null
        outgoing.removeListener(activeListener)
        incoming.removeListener(spareListener)
        incoming.addListener(activeListener)
        outgoing.addListener(spareListener)
        player = incoming
        spare = outgoing
        lastActiveIndex = incoming.currentMediaItemIndex
        mediaSession?.player = incoming
        outgoing.stop()
        outgoing.clearMediaItems()
        outgoing.volume = 1f
        // The ramp keeps running on the incoming player until fadeTotalMs.
        preloadUpcoming()
        pushWidget()
    }

    /** Fade finished: everything at full volume, nothing pending. */
    private fun endFade() {
        fading = false
        handler.removeCallbacks(rampRunnable)
        fadeIn?.volume = fullVolume
        fadeIn?.skipSilenceEnabled = false
        fadeOut = null
        fadeIn = null
    }

    /** User skipped/seeked/paused, or the next track failed to load. */
    private fun cancelCrossfade() {
        if (!fading) return
        handler.removeCallbacks(rampRunnable)
        val outgoing = fadeOut
        if (outgoing != null) {
            // Before the swap: drop the incoming track, restore the outgoing.
            spare?.stop()
            spare?.clearMediaItems()
            spare?.volume = 1f
            spare?.skipSilenceEnabled = false
            outgoing.volume = fullVolume
        } else {
            // After the swap: just finish the fade-in at full volume.
            player?.volume = fullVolume
            player?.skipSilenceEnabled = false
        }
        fading = false
        fadeOut = null
        fadeIn = null
    }
}

/** One page of a browse list (Android Auto pages long lists). */
private fun <T> pageOf(all: List<T>, page: Int, pageSize: Int): List<T> {
    if (pageSize <= 0 || pageSize == Int.MAX_VALUE) return all
    val from = (page.toLong() * pageSize).coerceAtMost(all.size.toLong()).toInt()
    val to = (from + pageSize).coerceAtMost(all.size)
    return all.subList(from, to)
}
