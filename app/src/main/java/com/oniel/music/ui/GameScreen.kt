package com.oniel.music.ui

import android.media.MediaPlayer
import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.draw.shadow
import kotlinx.coroutines.withContext
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.oniel.music.data.GameAnswer
import com.oniel.music.data.GameDetail
import com.oniel.music.data.GameRound
import com.oniel.music.data.SpinUsClient
import com.oniel.music.data.Track
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File

private val Right = Color(0xFF2E7D32)
private val Wrong = Color(0xFFC62828)

/** Sends a "ran out of time" answer when the game is left mid-clip (survives leaving the screen). */
private val gameBackground = CoroutineScope(SupervisorJob() + Dispatchers.IO)

private enum class Phase { LOADING, COUNTDOWN, PLAYING, SENDING, RESULT, SUMMARY, ERROR }

/**
 * Guess the Song: 3-2-1, a 8-second clip from the middle of a song, then
 * pick the title out of 4 (15 seconds from the clip starting). After each
 * answer: the song, your time and your friend's (once they've played that
 * round). Finished rounds and games show as a review.
 */
@Composable
fun GameScreen(
    gameId: String,
    client: SpinUsClient,
    player: PlayerController,
    onBack: () -> Unit,
    onPlayTrack: (Track) -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var game by remember { mutableStateOf<GameDetail?>(null) }
    var phase by remember { mutableStateOf(Phase.LOADING) }
    var round by remember { mutableIntStateOf(0) }
    var countdown by remember { mutableIntStateOf(3) }
    var elapsed by remember { mutableFloatStateOf(0f) }
    var picked by remember { mutableIntStateOf(-2) }
    var result by remember { mutableStateOf<com.oniel.music.data.GameAnswerResult?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var myWins by remember { mutableIntStateOf(0) }
    var theirWins by remember { mutableIntStateOf(0) }
    // Round → was I right, for the dots along the top.
    val results = remember { androidx.compose.runtime.mutableStateMapOf<Int, Boolean>() }
    var media by remember { mutableStateOf<MediaPlayer?>(null) }
    var startedAt by remember { mutableStateOf(0L) }
    // Bumped to start a round (keys the round effect; the phase changes inside it).
    var roundStart by remember { mutableIntStateOf(0) }

    val dir = remember { File(context.cacheDir, "game").apply { mkdirs() } }
    // Cover Reveal rounds are a picture; Guess the Song rounds a 8-second clip.
    val isCover = game?.summary?.kind == "cover"
    var coverBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
    fun clipFile(n: Int) = File(dir, "$gameId-$n" + if (game?.summary?.kind == "cover") ".jpg" else "-${game?.clipMs}.mp3")

    fun stopClip() {
        media?.let { try { it.stop() } catch (e: Exception) { }; it.release() }
        media = null
    }

    fun firstUnanswered(g: GameDetail) = g.rounds.indexOfFirst { !it.answered }

    suspend fun fetchClip(n: Int) {
        val f = clipFile(n)
        if (!f.isFile) client.downloadGameClip(gameId, n, f, cover = game?.summary?.kind == "cover")
    }

    // Load (and reload after the last round, for the summary).
    suspend fun load() {
        val g = client.getGame(gameId)
        game = g
        myWins = g.rounds.count { it.winner == "me" }
        theirWins = g.rounds.count { it.winner == "them" }
        g.rounds.forEach { r -> r.mine?.let { results[r.index] = it.correct } }
        val next = firstUnanswered(g)
        if (next < 0) {
            phase = Phase.SUMMARY
        } else {
            round = next
            phase = Phase.LOADING
            roundStart++
        }
    }

    LaunchedEffect(gameId) {
        // The game has the speaker: pause the music.
        if (player.isPlaying) player.togglePlayPause()
        try { load() } catch (e: Exception) { error = e.message; phase = Phase.ERROR }
    }

    // Each round: clip ready → 3, 2, 1 → play and time the answer.
    LaunchedEffect(roundStart) {
        if (roundStart == 0 || game == null) return@LaunchedEffect
        try {
            fetchClip(round)
        } catch (e: Exception) {
            error = e.message; phase = Phase.ERROR; return@LaunchedEffect
        }
        // Next round's clip downloads while this one plays.
        val total = game!!.rounds.size
        if (round + 1 < total) scope.launch { try { fetchClip(round + 1) } catch (e: Exception) { } }
        picked = -2
        result = null
        elapsed = 0f
        phase = Phase.COUNTDOWN
        if (game?.summary?.kind == "cover") {
            val bmp = withContext(Dispatchers.IO) {
                android.graphics.BitmapFactory.decodeFile(clipFile(round).path)
            }
            if (bmp == null) { error = "Couldn't load the picture"; phase = Phase.ERROR; return@LaunchedEffect }
            coverBitmap = bmp
            for (n in 3 downTo 1) { countdown = n; delay(700) }
            startedAt = SystemClock.uptimeMillis()
            phase = Phase.PLAYING
            return@LaunchedEffect
        }
        for (n in 3 downTo 1) { countdown = n; delay(700) }
        val mp = MediaPlayer()
        try {
            mp.setDataSource(clipFile(round).path)
            mp.prepare()
        } catch (e: Exception) {
            mp.release(); error = "Couldn't play the clip"; phase = Phase.ERROR; return@LaunchedEffect
        }
        media = mp
        mp.start()
        startedAt = SystemClock.uptimeMillis()
        phase = Phase.PLAYING
    }

    fun submit(choice: Int) {
        if (phase != Phase.PLAYING) return
        val ms = SystemClock.uptimeMillis() - startedAt
        picked = choice
        phase = Phase.SENDING
        stopClip()
        val n = round
        scope.launch {
            try {
                val r = client.answerGame(gameId, n, choice, ms)
                result = r
                if (r.winner == "me") myWins++
                if (r.winner == "them") theirWins++
                results[n] = r.mine.correct
                phase = Phase.RESULT
                clipFile(n).delete()
            } catch (e: Exception) {
                error = e.message; phase = Phase.ERROR
            }
        }
    }

    // Answer clock; out of time = wrong.
    LaunchedEffect(phase) {
        if (phase != Phase.PLAYING) return@LaunchedEffect
        val max = game?.maxMs ?: 15_000
        while (isActive && phase == Phase.PLAYING) {
            val ms = SystemClock.uptimeMillis() - startedAt
            elapsed = ms / 1000f
            if (ms >= max) { submit(-1); break }
            delay(50)
        }
    }

    // Leaving while the clip plays counts as running out of time (no second listen).
    DisposableEffect(Unit) {
        onDispose {
            stopClip()
            if (phase == Phase.PLAYING) {
                val n = round
                gameBackground.launch { try { client.answerGame(gameId, n, -1, 15_000) } catch (e: Exception) { } }
            }
        }
    }

    val g = game
    val accent = if (isCover) GameColors.letters[1] else GameColors.letters[0]
    // Time running out: the screen shakes and the edges pulse red.
    val panic = if (phase == Phase.PLAYING && g != null) panicLevel(elapsed, g.maxMs / 1000f) else 0f
    val shakeDp = panicShake(panic)
    GameTheme { GameBackground(accent) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .graphicsLayer { translationX = shakeDp.dp.toPx() }
                .statusBarsPadding()
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(4.dp)) {
                IconButton(onClick = onBack) { Icon(Icons.Filled.ArrowBack, contentDescription = "Back") }
                Text(
                    if (isCover) "\uD83D\uDDBC\uFE0F Cover Reveal" else "\uD83C\uDFB5 Guess the Song",
                    fontSize = 22.sp,
                    fontWeight = FontWeight.Black,
                    color = Color(0xFFFFF1D6),
                    textAlign = TextAlign.Center,
                    modifier = Modifier.weight(1f)
                )
                if (g != null && phase != Phase.SUMMARY) {
                    Text(
                        "${(round + 1).coerceAtMost(g.rounds.size)}/${g.rounds.size}",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(end = 16.dp)
                    )
                }
            }
            if (g != null && phase != Phase.SUMMARY && phase != Phase.ERROR) {
                ScoreBoard(g.summary.opponentName, myWins, theirWins)
                Spacer(Modifier.height(8.dp))
                Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    RoundDots(g.rounds.size, round, results)
                }
            }

            when {
                phase == Phase.ERROR -> Message(error ?: "Something went wrong", onRetry = {
                    error = null; phase = Phase.LOADING
                    scope.launch { try { load() } catch (e: Exception) { error = e.message; phase = Phase.ERROR } }
                })
                g == null || phase == Phase.LOADING -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator()
                }
                phase == Phase.SUMMARY -> Summary(g, client, onPlayTrack, onBack)
                else -> RoundView(
                    round = g.rounds[round],
                    phase = phase,
                    countdown = countdown,
                    elapsed = elapsed,
                    clipSec = g.clipMs / 1000f,
                    maxSec = g.maxMs / 1000f,
                    picked = picked,
                    result = result,
                    opponent = g.summary.opponentName,
                    practice = g.summary.practice,
                    client = client,
                    cover = if (isCover) coverBitmap else null,
                    onPick = { submit(it) },
                    isLast = round == g.rounds.size - 1,
                    onNext = {
                        if (round + 1 < g.rounds.size) {
                            round += 1
                            phase = Phase.LOADING
                            roundStart++
                        } else {
                            scope.launch { try { load() } catch (e: Exception) { error = e.message; phase = Phase.ERROR } }
                        }
                    }
                )
            }
        }
        PanicEdges(panic)
    } }
}

@Composable
private fun Message(text: String, onRetry: () -> Unit) {
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center
    ) {
        Text(text, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Spacer(Modifier.height(12.dp))
        Button(onClick = onRetry) { Text("Try again") }
    }
}

private const val REVEAL_SEC = 12f

private fun revealArt(client: SpinUsClient, rv: com.oniel.music.data.GameReveal?, t: Track?, width: Int): String? =
    try {
        when {
            rv?.imageId != null -> client.imageUrl(rv.imageId, rv.imageTag, width)
            t != null -> client.trackArtUrl(t, width)
            else -> null
        }
    } catch (e: Exception) { null }

/**
 * The cover drawn from a tiny copy stretched back up (smooth = blurry),
 * getting sharper as [progress] goes 0 → 1. Stays very blurry early on.
 */
@Composable
internal fun BlurReveal(bitmap: android.graphics.Bitmap, progress: Float, size: androidx.compose.ui.unit.Dp) {
    val steps = 30
    val step = (progress.coerceIn(0f, 1f) * steps).toInt()
    val img = remember(bitmap, step) {
        if (step >= steps) bitmap.asImageBitmap() else {
            val f = step / steps.toFloat()
            val minW = 3.0
            val w = (minW * Math.pow(bitmap.width / minW, (f * f).toDouble())).toInt().coerceIn(3, bitmap.width)
            val h = (w.toLong() * bitmap.height / bitmap.width).toInt().coerceAtLeast(1)
            android.graphics.Bitmap.createScaledBitmap(bitmap, w, h, true).asImageBitmap()
        }
    }
    androidx.compose.foundation.Image(
        bitmap = img,
        contentDescription = null,
        contentScale = androidx.compose.ui.layout.ContentScale.Crop,
        filterQuality = androidx.compose.ui.graphics.FilterQuality.Low,
        modifier = Modifier.size(size).clip(RoundedCornerShape(12.dp))
    )
}

private fun secs(ms: Int) = String.format("%.1fs", ms / 1000f)

@Composable
private fun RoundView(
    round: GameRound,
    phase: Phase,
    countdown: Int,
    elapsed: Float,
    clipSec: Float,
    maxSec: Float,
    picked: Int,
    result: com.oniel.music.data.GameAnswerResult?,
    opponent: String,
    practice: Boolean,
    client: SpinUsClient,
    cover: android.graphics.Bitmap?,
    onPick: (Int) -> Unit,
    isLast: Boolean,
    onNext: () -> Unit
) {
    Box(Modifier.fillMaxSize()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp)
                .padding(bottom = bottomChromePadding() + 16.dp),
            horizontalAlignment = Alignment.CenterHorizontally
        ) {
            Spacer(Modifier.height(10.dp))
            // Big center: countdown, the spinning record / blurry cover, or the answer.
            Box(Modifier.fillMaxWidth().height(250.dp), contentAlignment = Alignment.Center) {
                when {
                    phase == Phase.COUNTDOWN -> CountdownNumber(countdown)
                    result != null -> {
                        val rv = result.reveal
                        val t = result.track
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Box(contentAlignment = Alignment.Center) {
                                Box(
                                    Modifier
                                        .shadow(18.dp, RoundedCornerShape(16.dp))
                                        .border(4.dp, if (result.mine.correct) GameColors.right else GameColors.wrong,
                                            RoundedCornerShape(16.dp))
                                        .padding(4.dp)
                                ) {
                                    if (cover != null) {
                                        BlurReveal(cover, 1f, 160.dp)
                                    } else {
                                        CoverImage(
                                            url = revealArt(client, rv, t, 400),
                                            modifier = Modifier.size(160.dp), cornerDp = 12.dp
                                        )
                                    }
                                }
                                if (result.winner == "me" && !practice) XpPop("+10 XP", round.index)
                            }
                            Spacer(Modifier.height(10.dp))
                            Text(rv?.title ?: t?.title ?: round.options.getOrNull(result.answer)?.title.orEmpty(),
                                fontWeight = FontWeight.Black, fontSize = 18.sp, maxLines = 1,
                                overflow = TextOverflow.Ellipsis)
                            Text(rv?.subtitle ?: t?.artists?.joinToString(", ").orEmpty(),
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                        }
                    }
                    cover != null -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        // Blurry at first, sharp by ~12 seconds.
                        Box(Modifier.shadow(16.dp, RoundedCornerShape(16.dp))) {
                            BlurReveal(cover, elapsed / REVEAL_SEC, 200.dp)
                        }
                        Spacer(Modifier.height(10.dp))
                        Box(Modifier.width(200.dp)) { TimerBar(elapsed, maxSec) }
                    }
                    else -> SpinningRecord(
                        playing = phase == Phase.PLAYING,
                        elapsed = elapsed,
                        clipSec = clipSec,
                        maxSec = maxSec,
                        label = GameColors.letters[round.index % 4]
                    )
                }
            }
            // What to do now.
            when {
                phase == Phase.COUNTDOWN -> Text("Get ready…", style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                result == null && cover != null -> Text(
                    if (round.question == "artist") "Which artist?" else "Which album?",
                    fontWeight = FontWeight.Black, fontSize = 22.sp
                )
                result == null -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    EqualizerBars(active = phase == Phase.PLAYING && elapsed < clipSec,
                        color = MaterialTheme.colorScheme.primary)
                    Spacer(Modifier.height(4.dp))
                    Text(
                        if (elapsed < clipSec) "Listen…" else "Name that song!",
                        fontWeight = FontWeight.Black, fontSize = 22.sp
                    )
                }
            }
            Spacer(Modifier.height(10.dp))
            // The choices only appear once the clip (or picture) has started.
            if (phase != Phase.COUNTDOWN) {
                // 2 × 2 grid of answers.
                for (row in 0 until (round.options.size + 1) / 2) {
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
                        for (i in row * 2 until minOf(row * 2 + 2, round.options.size)) {
                            val opt = round.options[i]
                            val answer = result?.answer
                            val state = when {
                                answer == null -> 0
                                i == answer -> 1
                                i == picked -> 2
                                else -> 3
                            }
                            androidx.compose.runtime.key(round.index, i) {
                                OptionCard(
                                    index = i,
                                    title = opt.title,
                                    subtitle = opt.artist,
                                    enabled = phase == Phase.PLAYING,
                                    state = state,
                                    appearDelayMs = i * 70,
                                    modifier = Modifier.weight(1f),
                                    onClick = { onPick(i) }
                                )
                            }
                        }
                    }
                }
            }
            // After answering, move on by itself once the answer has been seen.
            if (result != null) {
                var left by remember(round.index) { mutableIntStateOf(3) }
                var moved by remember(round.index) { mutableStateOf(false) }
                val go = { if (!moved) { moved = true; onNext() } }
                LaunchedEffect(round.index) {
                    while (left > 0) { delay(1000); left-- }
                    go()
                }
                Spacer(Modifier.height(12.dp))
                val me = result.mine
                Text(
                    when {
                        me.choice < 0 -> "\u23F0 Out of time"
                        me.correct -> "\uD83C\uDF89 Right! ${secs(me.ms)}"
                        else -> "\uD83D\uDE2C Not this time"
                    },
                    fontWeight = FontWeight.Black, fontSize = 24.sp,
                    color = if (me.correct) GameColors.right else GameColors.wrong
                )
                Text(theirLine(opponent, result.theirs, result.winner, practice), style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
                Spacer(Modifier.height(16.dp))
                Button(
                    onClick = go,
                    modifier = Modifier.fillMaxWidth().height(52.dp),
                    shape = RoundedCornerShape(26.dp)
                ) {
                    Text((if (isLast) "See results" else "Next round") + " in $left\u2026", fontWeight = FontWeight.Bold, fontSize = 16.sp)
                }
            }
        }
        if (result?.mine?.correct == true) Confetti(key = "r${round.index}")
    }
}

private fun theirLine(opponent: String, theirs: GameAnswer?, winner: String?, practice: Boolean = false): String {
    if (theirs == null) return "$opponent hasn't played this one yet"
    val them = when {
        theirs.choice < 0 -> "$opponent ran out of time"
        theirs.correct -> "$opponent: right in ${secs(theirs.ms)}"
        else -> "$opponent got it wrong"
    }
    val who = when (winner) {
        "me" -> if (practice) " · you win the round" else " · you win the round (+10 XP)"
        "them" -> " · $opponent wins the round"
        "tie" -> " · a tie"
        else -> ""
    }
    return them + who
}

@Composable
private fun Summary(g: GameDetail, client: SpinUsClient, onPlayTrack: (Track) -> Unit, onBack: () -> Unit) {
    val s = g.summary
    Box(Modifier.fillMaxSize()) {
        LazyColumn(
            Modifier.fillMaxSize(),
            contentPadding = PaddingValues(start = 20.dp, end = 20.dp, bottom = bottomChromePadding() + 16.dp)
        ) {
            item {
                Column(Modifier.fillMaxWidth().padding(vertical = 12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    BounceIn(when (s.result) { "win" -> "\uD83C\uDFC6"; "loss" -> "\uD83E\uDD48"; "draw" -> "\uD83E\uDD1D"; else -> "\u23F3" })
                    val (headline, color) = when (s.result) {
                        "win" -> "You won!" to GameColors.right
                        "loss" -> "${s.opponentName} won" to GameColors.wrong
                        "draw" -> "It's a draw" to MaterialTheme.colorScheme.primary
                        else -> "Waiting for ${s.opponentName}" to MaterialTheme.colorScheme.primary
                    }
                    Text(headline, fontSize = 28.sp, fontWeight = FontWeight.Black, color = color)
                    Spacer(Modifier.height(12.dp))
                    ScoreBoard(s.opponentName, s.myScore, s.theirScore, big = true)
                    Spacer(Modifier.height(10.dp))
                    if (s.expired) {
                        Text("Game expired after 48 hours: rounds not played count as wrong",
                            style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.Center,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (s.result == null) {
                        Text(
                            "${s.opponentName} has played ${s.theirAnswered} of ${s.rounds}. You'll get a note when they finish. Games end 48 hours after the challenge.",
                            style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.Center,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    val xp = if (s.practice) 0 else g.rounds.count { it.winner == "me" } * 10 + if (s.result == "win") 50 else 0
                    if (s.practice) {
                        Text("Practice game: no XP, not in your records",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (xp > 0) {
                        Spacer(Modifier.height(8.dp))
                        Box(
                            Modifier
                                .clip(RoundedCornerShape(20.dp))
                                .background(GameColors.gold.copy(alpha = 0.2f))
                                .padding(horizontal = 14.dp, vertical = 6.dp)
                        ) {
                            Text("+$xp XP", color = GameColors.gold, fontWeight = FontWeight.Black, fontSize = 18.sp)
                        }
                    }
                    Spacer(Modifier.height(8.dp))
                }
            }
            items(g.rounds) { r ->
                val t = r.track
                Row(
                    Modifier
                        .fillMaxWidth()
                        .padding(vertical = 4.dp)
                        .shadow(2.dp, RoundedCornerShape(14.dp))
                        .clip(RoundedCornerShape(14.dp))
                        .background(MaterialTheme.colorScheme.surface)
                        .padding(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Box(
                        Modifier
                            .size(26.dp)
                            .clip(CircleShape)
                            .background(GameColors.letters[r.index % 4]),
                        contentAlignment = Alignment.Center
                    ) { Text("${r.index + 1}", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 12.sp) }
                    Spacer(Modifier.width(8.dp))
                    CoverImage(
                        url = revealArt(client, r.reveal, t, 200),
                        modifier = Modifier.size(48.dp), cornerDp = 8.dp
                    )
                    Spacer(Modifier.width(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text(r.reveal?.let { if (r.question == "artist") it.subtitle else it.title }
                            ?: t?.title ?: r.answer?.let { r.options.getOrNull(it)?.title }.orEmpty(),
                            fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(
                            "You ${answerText(r.mine)} · ${s.opponentName} ${answerText(r.theirs)}",
                            style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    Text(
                        when (r.winner) { "me" -> "\u2705"; "them" -> "\u274C"; "tie" -> "\uD83E\uDD1D"; else -> "" },
                        modifier = Modifier.padding(horizontal = 4.dp)
                    )
                    if (t != null) {
                        androidx.compose.material3.TextButton(onClick = { onPlayTrack(t) }) { Text("Play") }
                    }
                }
            }
            item {
                Spacer(Modifier.height(14.dp))
                Button(onClick = onBack, modifier = Modifier.fillMaxWidth().height(52.dp),
                    shape = RoundedCornerShape(26.dp)) { Text("Done", fontWeight = FontWeight.Bold) }
            }
        }
        if (s.result == "win") Confetti(key = "win-${s.id}", pieces = 120)
    }
}

private fun answerText(a: GameAnswer?): String = when {
    a == null -> "—"
    a.choice == -2 -> "didn't play"
    a.choice < 0 -> "time"
    a.correct -> secs(a.ms)
    else -> "wrong"
}
