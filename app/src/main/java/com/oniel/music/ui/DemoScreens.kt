package com.oniel.music.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.oniel.music.data.GameSummary

/**
 * Debug builds only: the game screens with made-up data, no server needed
 * (`am start ... --es demo song|cover|answered|panic|games`). Used by CI to take
 * screenshots of the design.
 */
@Composable
fun DemoScreen(which: String) {
    when (which) {
        "games" -> DemoGamesTab()
        else -> DemoRound(which)
    }
}

private val demoOptions = listOf(
    "Himno a los hijos perdidos" to "Emanuel Deliser",
    "Maranatha (versión piano)" to "Emanuel Deliser",
    "Mi mayor adoración" to "Emanuel Deliser",
    "Me rindo" to "Emanuel Deliser"
)

@Composable
private fun DemoRound(which: String) {
    val cover = which == "cover"
    var elapsed by remember { mutableFloatStateOf(when (which) { "panic" -> 12.6f; "cover" -> 5.5f; else -> 2.4f }) }
    LaunchedEffect(Unit) { } // static scene
    val answered = which == "answered"
    val panic = if (which == "panic") panicLevel(elapsed, 15f) else 0f
    val shake = panicShake(panic)
    val bmp = remember {
        // A made-up album cover: diagonal gradient with a circle.
        val b = android.graphics.Bitmap.createBitmap(400, 400, android.graphics.Bitmap.Config.ARGB_8888)
        val c = android.graphics.Canvas(b)
        val p = android.graphics.Paint()
        p.shader = android.graphics.LinearGradient(0f, 0f, 400f, 400f,
            intArrayOf(0xFFFFB347.toInt(), 0xFFFF4F8B.toInt(), 0xFF3D5AFE.toInt()), null,
            android.graphics.Shader.TileMode.CLAMP)
        c.drawRect(0f, 0f, 400f, 400f, p)
        p.shader = null
        p.color = 0xFFFFFFFF.toInt()
        c.drawCircle(200f, 170f, 80f, p)
        p.color = 0xFF1A1A40.toInt()
        p.textSize = 54f
        p.isFakeBoldText = true
        c.drawText("ALMA", 135f, 330f, p)
        b
    }
    GameTheme {
        GameBackground(if (cover) GameColors.letters[1] else GameColors.letters[0]) {
            Column(
                Modifier
                    .fillMaxSize()
                    .androidx_graphics(shake)
                    .statusBarsPadding()
                    .verticalScroll(rememberScrollState())
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(4.dp).padding(horizontal = 8.dp)) {
                    Icon(Icons.Filled.ArrowBack, contentDescription = null, modifier = Modifier.padding(8.dp))
                    Text(
                        if (cover) "🖼️ Cover Reveal" else "🎵 Guess the Song",
                        fontSize = 22.sp, fontWeight = FontWeight.Black, color = Color(0xFFFFF1D6),
                        textAlign = TextAlign.Center, modifier = Modifier.weight(1f)
                    )
                    Text(if (cover) "2/5" else "1/10", fontSize = 16.sp, fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(end = 8.dp))
                }
                ScoreBoard("SpinUs Bot", if (answered) 1 else 0, 0)
                Spacer(Modifier.height(8.dp))
                Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    RoundDots(if (cover) 5 else 10, if (cover) 1 else 0, if (cover) mapOf(0 to true) else emptyMap())
                }
                Spacer(Modifier.height(8.dp))
                Box(Modifier.fillMaxWidth().height(260.dp), contentAlignment = Alignment.Center) {
                    if (cover) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            BlurReveal(bmp, elapsed / 12f, 210.dp)
                            Spacer(Modifier.height(10.dp))
                            Box(Modifier.padding(horizontal = 90.dp)) { TimerBar(elapsed, 15f) }
                        }
                    } else {
                        SpinningRecord(playing = true, elapsed = elapsed, clipSec = 8f, maxSec = 15f, label = GameColors.letters[0])
                    }
                }
                Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                    if (cover) {
                        Text("Which album?", fontWeight = FontWeight.Black, fontSize = 24.sp)
                    } else {
                        EqualizerBars(active = !answered, color = GameColors.gold)
                        Text(if (which == "panic") "Name that song!" else "Listen…", fontWeight = FontWeight.Black, fontSize = 24.sp)
                    }
                }
                Spacer(Modifier.height(10.dp))
                Column(Modifier.padding(horizontal = 16.dp)) {
                    for (row in 0 until 2) {
                        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
                            for (i in row * 2 until row * 2 + 2) {
                                val (t, a) = if (cover) listOf("Alma" to "Marcos Witt", "Sin reservas" to "Marcos Witt",
                                    "Tu fidelidad" to "Marcos Witt", "Dios de pactos" to "Marcos Witt")[i] else demoOptions[i]
                                OptionCard(
                                    index = i, title = t, subtitle = a, enabled = true,
                                    state = if (!answered) 0 else when (i) { 2 -> 1; 1 -> 3; 0 -> 3; else -> 3 },
                                    appearDelayMs = 0, modifier = Modifier.weight(1f), onClick = {}
                                )
                            }
                        }
                    }
                    if (answered) {
                        Spacer(Modifier.height(12.dp))
                        Text("🎉 Right! 2.4s", fontWeight = FontWeight.Black, fontSize = 24.sp, color = GameColors.right,
                            modifier = Modifier.align(Alignment.CenterHorizontally))
                        Text("SpinUs Bot: right in 4.8s · you win the round",
                            color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.align(Alignment.CenterHorizontally))
                    }
                }
            }
            if (answered) Confetti(key = "demo", pieces = 90)
            PanicEdges(panic)
        }
    }
}

private fun Modifier.androidx_graphics(shakeDp: Float): Modifier =
    this.then(androidx.compose.ui.graphics.graphicsLayer { translationX = shakeDp * density })

@Composable
private fun DemoGamesTab() {
    Column(
        Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .statusBarsPadding()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
    ) {
        Spacer(Modifier.height(12.dp))
        Text("Friends", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        GameCard(kind = "song", title = "Guess the Song", chip = "10 ROUNDS · 8S",
            about = "Songs you both know, from the middle. Fastest right answer wins the round.",
            enabled = true, left = 2, onNew = {}, onPractice = {})
        GameCard(kind = "cover", title = "Cover Reveal", chip = "5 ROUNDS · BLUR",
            about = "Covers start blurry and come into focus. Name the album or artist first.",
            enabled = true, left = 1, onNew = {}, onPractice = {})
        Spacer(Modifier.height(8.dp))
        GameRow(
            GameSummary(id = "x", opponentId = "m", opponentName = "Mfrivera", rounds = 10, status = "waiting",
                iChallenged = true, myAnswered = 10, theirAnswered = 6, myScore = 0, theirScore = 0, result = null,
                expiresAt = java.time.Instant.now().plusSeconds(5 * 3600).toString()),
            onOpen = {}
        )
    }
}
