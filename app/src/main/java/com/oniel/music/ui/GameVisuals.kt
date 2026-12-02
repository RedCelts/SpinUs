package com.oniel.music.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.scale
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.sin
import kotlin.random.Random

/** Game colors: one per answer letter, plus right / wrong. */
object GameColors {
    val letters = listOf(Color(0xFFE53970), Color(0xFF3D7BFF), Color(0xFF22B573), Color(0xFFFFA726))
    val right = Color(0xFF22B573)
    val wrong = Color(0xFFE5484D)
    val gold = Color(0xFFFFC53D)
}

/** Slowly drifting two-color glow behind the game. */
@Composable
fun GameBackground(accent: Color, content: @Composable BoxScope.() -> Unit) {
    val t = rememberInfiniteTransition(label = "bg")
    val shift by t.animateFloat(0f, 1f, infiniteRepeatable(tween(9000, easing = LinearEasing), RepeatMode.Reverse), label = "shift")
    val base = MaterialTheme.colorScheme.background
    val second = MaterialTheme.colorScheme.tertiary
    Box(
        Modifier
            .fillMaxSize()
            .background(base)
            .background(
                Brush.radialGradient(
                    listOf(accent.copy(alpha = 0.28f), Color.Transparent),
                    center = Offset(200f + 600f * shift, 300f),
                    radius = 1100f
                )
            )
            .background(
                Brush.radialGradient(
                    listOf(second.copy(alpha = 0.22f), Color.Transparent),
                    center = Offset(900f - 600f * shift, 1700f),
                    radius = 1200f
                )
            ),
        content = content
    )
}

/** One dot per round: green right, red wrong, ringed = now, faint = still to come. */
@Composable
fun RoundDots(total: Int, current: Int, results: Map<Int, Boolean>) {
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
        for (i in 0 until total) {
            val r = results[i]
            val size by animateFloatAsState(if (i == current) 14f else 10f, label = "dot")
            Box(
                Modifier
                    .size(size.dp)
                    .clip(CircleShape)
                    .background(
                        when (r) {
                            true -> GameColors.right
                            false -> GameColors.wrong
                            null -> if (i == current) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.15f)
                        }
                    )
            )
        }
    }
}

/** Big 3 · 2 · 1 that pops in and fades. */
@Composable
fun CountdownNumber(n: Int) {
    val anim = remember(n) { Animatable(0f) }
    LaunchedEffect(n) { anim.animateTo(1f, tween(650, easing = FastOutSlowInEasing)) }
    val p = anim.value
    Box(contentAlignment = Alignment.Center, modifier = Modifier.size(220.dp)) {
        Canvas(Modifier.fillMaxSize()) {
            drawCircle(
                color = GameColors.letters[(3 - n).coerceIn(0, 3)].copy(alpha = 0.35f * (1f - p)),
                radius = size.minDimension / 2 * (0.5f + p * 0.5f)
            )
        }
        Text(
            "$n",
            fontSize = 120.sp,
            fontWeight = FontWeight.Black,
            color = MaterialTheme.colorScheme.primary,
            modifier = Modifier
                .scale(1.8f - 0.8f * p)
                .alpha((1.4f - p).coerceIn(0f, 1f))
        )
    }
}

/**
 * A vinyl record that spins while the clip plays, with sound rings pulsing
 * out of it and a timer ring around it (fills over [maxSec]; the first
 * [clipSec] in the main color, the rest warming to red).
 */
@Composable
fun SpinningRecord(playing: Boolean, elapsed: Float, clipSec: Float, maxSec: Float, label: Color) {
    val t = rememberInfiniteTransition(label = "record")
    val spin by t.animateFloat(0f, 360f, infiniteRepeatable(tween(1800, easing = LinearEasing)), label = "spin")
    val pulse by t.animateFloat(0f, 1f, infiniteRepeatable(tween(1200, easing = LinearEasing)), label = "pulse")
    val listening = playing && elapsed < clipSec
    val ringColor = MaterialTheme.colorScheme.primary
    val track = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.10f)
    val late = (elapsed - clipSec).coerceAtLeast(0f) / (maxSec - clipSec).coerceAtLeast(0.1f)
    val timerColor = if (elapsed < clipSec) ringColor else gameLerp(GameColors.gold, GameColors.wrong, late)
    Box(contentAlignment = Alignment.Center, modifier = Modifier.size(230.dp)) {
        Canvas(Modifier.fillMaxSize()) {
            val c = center
            val r = size.minDimension / 2
            if (listening) {
                for (k in 0 until 3) {
                    val p = (pulse + k / 3f) % 1f
                    drawCircle(ringColor.copy(alpha = 0.35f * (1f - p)), radius = r * (0.62f + 0.38f * p), center = c,
                        style = Stroke(width = 3.dp.toPx()))
                }
            }
            // Timer ring.
            val stroke = 8.dp.toPx()
            val inset = stroke / 2
            drawArc(track, -90f, 360f, false, topLeft = Offset(inset, inset),
                size = Size(size.width - stroke, size.height - stroke), style = Stroke(stroke))
            drawArc(timerColor, -90f, 360f * (elapsed / maxSec).coerceIn(0f, 1f), false, topLeft = Offset(inset, inset),
                size = Size(size.width - stroke, size.height - stroke), style = Stroke(stroke, cap = StrokeCap.Round))
        }
        Canvas(
            Modifier
                .size(170.dp)
                .rotate(if (listening) spin else 0f)
        ) {
            val r = size.minDimension / 2
            drawCircle(Color(0xFF151515), r)
            for (g in 1..7) {
                drawCircle(Color.White.copy(alpha = 0.06f), r * (0.45f + g * 0.075f), style = Stroke(1.dp.toPx()))
            }
            // A shine that turns with the record.
            rotate(35f) {
                drawArc(Color.White.copy(alpha = 0.10f), 0f, 40f, true, topLeft = Offset(r * 0.1f, r * 0.1f),
                    size = Size(r * 1.8f, r * 1.8f))
            }
            drawCircle(label, r * 0.36f)
            drawCircle(Color.White.copy(alpha = 0.25f), r * 0.36f, style = Stroke(2.dp.toPx()))
            drawCircle(Color(0xFF151515), r * 0.06f)
        }
    }
}

/** Equalizer bars that bounce while [active]. */
@Composable
fun EqualizerBars(active: Boolean, color: Color, bars: Int = 9) {
    val t = rememberInfiniteTransition(label = "eq")
    val phase by t.animateFloat(0f, (2 * PI).toFloat(), infiniteRepeatable(tween(900, easing = LinearEasing)), label = "eqp")
    Canvas(Modifier.width((bars * 10).dp).height(28.dp)) {
        val w = size.width / (bars * 2 - 1)
        for (i in 0 until bars) {
            val h = if (active) (0.25f + 0.75f * ((sin(phase * (1 + i % 3) + i * 1.3f) + 1f) / 2f)) else 0.15f
            val bh = size.height * h
            drawRoundRect(color, topLeft = Offset(i * 2 * w, size.height - bh), size = Size(w, bh),
                cornerRadius = androidx.compose.ui.geometry.CornerRadius(w / 2, w / 2))
        }
    }
}

/** A thin bar that fills over the answer time, for Cover Reveal. */
@Composable
fun TimerBar(elapsed: Float, maxSec: Float) {
    val f = (elapsed / maxSec).coerceIn(0f, 1f)
    val color = gameLerp(GameColors.right, GameColors.wrong, f)
    Box(
        Modifier
            .fillMaxWidth()
            .height(8.dp)
            .clip(RoundedCornerShape(4.dp))
            .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.10f))
    ) {
        Box(
            Modifier
                .fillMaxWidth(f)
                .height(8.dp)
                .clip(RoundedCornerShape(4.dp))
                .background(Brush.horizontalGradient(listOf(color.copy(alpha = 0.7f), color)))
        )
    }
}

/**
 * One answer: a letter badge in its own color, the title and artist.
 * [state]: 0 open, 1 right answer, 2 your wrong pick, 3 other (dimmed).
 */
@Composable
fun OptionCard(
    index: Int,
    title: String,
    subtitle: String,
    enabled: Boolean,
    state: Int,
    appearDelayMs: Int,
    onClick: () -> Unit
) {
    val color = GameColors.letters[index % 4]
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val press by animateFloatAsState(if (pressed) 0.96f else 1f, spring(Spring.DampingRatioMediumBouncy), label = "press")
    // Slide in one after another.
    val appear = remember { Animatable(0f) }
    LaunchedEffect(Unit) {
        kotlinx.coroutines.delay(appearDelayMs.toLong())
        appear.animateTo(1f, spring(Spring.DampingRatioMediumBouncy, Spring.StiffnessMediumLow))
    }
    // Wrong pick: a quick shake.
    val shake = remember { Animatable(0f) }
    LaunchedEffect(state) {
        if (state == 2) {
            for (x in listOf(14f, -12f, 9f, -6f, 3f, 0f)) shake.animateTo(x, tween(45))
        }
    }
    val bg = when (state) {
        1 -> GameColors.right
        2 -> GameColors.wrong
        else -> MaterialTheme.colorScheme.surface
    }
    val fg = if (state == 1 || state == 2) Color.White else MaterialTheme.colorScheme.onSurface
    val sub = if (state == 1 || state == 2) Color.White.copy(alpha = 0.85f) else MaterialTheme.colorScheme.onSurfaceVariant
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 5.dp)
            .graphicsLayer {
                translationX = shake.value.dp.toPx() + (1f - appear.value) * 60.dp.toPx()
                alpha = appear.value * if (state == 3) 0.45f else 1f
                scaleX = press
                scaleY = press
            }
            .shadow(if (state == 1) 10.dp else 3.dp, RoundedCornerShape(18.dp))
            .clip(RoundedCornerShape(18.dp))
            .background(bg)
            .border(2.dp, if (state == 0) color.copy(alpha = 0.55f) else Color.Transparent, RoundedCornerShape(18.dp))
            .clickable(interactionSource = interaction, indication = null, enabled = enabled, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp)
    ) {
        Box(
            Modifier
                .size(36.dp)
                .clip(CircleShape)
                .background(if (state == 1 || state == 2) Color.White.copy(alpha = 0.25f) else color),
            contentAlignment = Alignment.Center
        ) {
            Text(
                when (state) { 1 -> "✓"; 2 -> "✕"; else -> "ABCD"[index % 4].toString() },
                color = Color.White, fontWeight = FontWeight.Black, fontSize = 17.sp
            )
        }
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = fg, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis,
                fontSize = 16.sp)
            if (subtitle.isNotBlank()) {
                Text(subtitle, color = sub, maxLines = 1, overflow = TextOverflow.Ellipsis, fontSize = 13.sp)
            }
        }
    }
}

/** A burst of confetti from the top, once per [key]. */
@Composable
fun Confetti(key: Any, modifier: Modifier = Modifier, pieces: Int = 70) {
    val progress = remember(key) { Animatable(0f) }
    LaunchedEffect(key) { progress.animateTo(1f, tween(2600, easing = LinearEasing)) }
    val parts = remember(key) {
        val rnd = Random(key.hashCode())
        List(pieces) {
            floatArrayOf(
                rnd.nextFloat(),                        // x start (0..1)
                (rnd.nextFloat() - 0.5f) * 0.6f,        // x drift
                0.6f + rnd.nextFloat() * 0.9f,          // fall speed
                rnd.nextFloat() * 360f,                 // spin
                rnd.nextInt(5).toFloat(),               // color
                rnd.nextFloat() * 0.25f                 // delay
            )
        }
    }
    val colors = GameColors.letters + GameColors.gold
    val p = progress.value
    if (p >= 1f) return
    Canvas(modifier.fillMaxSize()) {
        for (q in parts) {
            val t = ((p - q[5]) / (1f - q[5])).coerceIn(0f, 1f)
            if (t <= 0f) continue
            val x = size.width * (q[0] + q[1] * t)
            val y = -20f + size.height * q[2] * t + 0.5f * size.height * t * t
            val a = (1f - t).coerceIn(0f, 1f)
            rotate(q[3] + t * 720f, Offset(x, y)) {
                drawRect(colors[q[4].toInt()].copy(alpha = a), topLeft = Offset(x - 6f, y - 10f), size = Size(12f, 20f))
            }
        }
    }
}

/** "+10 XP" that floats up and fades. */
@Composable
fun XpPop(text: String, key: Any) {
    val a = remember(key) { Animatable(0f) }
    LaunchedEffect(key) { a.animateTo(1f, tween(1600, easing = FastOutSlowInEasing)) }
    val p = a.value
    Text(
        text,
        color = GameColors.gold,
        fontWeight = FontWeight.Black,
        fontSize = 26.sp,
        modifier = Modifier
            .graphicsLayer {
                translationY = -60.dp.toPx() * p
                alpha = if (p < 0.7f) 1f else (1f - p) / 0.3f
                scaleX = 0.8f + 0.4f * p.coerceAtMost(0.5f)
                scaleY = scaleX
            }
    )
}

/** A trophy (or other emoji) that bounces in. */
@Composable
fun BounceIn(emoji: String, sizeSp: Int = 72) {
    val a = remember { Animatable(0f) }
    LaunchedEffect(Unit) { a.animateTo(1f, spring(Spring.DampingRatioHighBouncy, Spring.StiffnessLow)) }
    Text(emoji, fontSize = sizeSp.sp, modifier = Modifier.scale(a.value))
}

/** Score header: two avatars with the score between them. */
@Composable
fun ScoreBoard(opponent: String, mine: Int, theirs: Int, big: Boolean = false) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center,
        modifier = Modifier.fillMaxWidth()) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            UserAvatar(userName = Avatars.client?.userName ?: "You", sizeDp = if (big) 56.dp else 36.dp)
            Text("You", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Text(
            "$mine  –  $theirs",
            fontSize = if (big) 40.sp else 24.sp,
            fontWeight = FontWeight.Black,
            modifier = Modifier.padding(horizontal = 20.dp)
        )
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            UserAvatar(userName = opponent, sizeDp = if (big) 56.dp else 36.dp)
            Text(opponent, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
        }
    }
}

private fun gameLerp(a: Color, b: Color, t: Float): Color {
    val f = t.coerceIn(0f, 1f)
    return Color(
        red = a.red + (b.red - a.red) * f,
        green = a.green + (b.green - a.green) * f,
        blue = a.blue + (b.blue - a.blue) * f,
        alpha = a.alpha + (b.alpha - a.alpha) * f
    )
}

/** How panicked to be: 0 until the last 4 seconds, rising to 1 at time-up. */
fun panicLevel(elapsed: Float, maxSec: Float): Float = ((elapsed - (maxSec - 4f)) / 4f).coerceIn(0f, 1f)

/** A side-to-side shake (in dp) that gets stronger with [level]. */
@Composable
fun panicShake(level: Float): Float {
    if (level <= 0f) return 0f
    val t = rememberInfiniteTransition(label = "panic")
    val x by t.animateFloat(-1f, 1f, infiniteRepeatable(tween(55, easing = LinearEasing), RepeatMode.Reverse), label = "shake")
    return x * (2f + 6f * level)
}

/** Red glow pulsing in from the screen edges while time runs out. */
@Composable
fun PanicEdges(level: Float) {
    if (level <= 0f) return
    val t = rememberInfiniteTransition(label = "edges")
    val pulse by t.animateFloat(0.35f, 1f, infiniteRepeatable(tween(420 - (200 * level).toInt(), easing = FastOutSlowInEasing),
        RepeatMode.Reverse), label = "pulse")
    val red = GameColors.wrong
    val a = (0.35f + 0.5f * level) * pulse
    Canvas(Modifier.fillMaxSize()) {
        val e = size.minDimension * (0.18f + 0.10f * level)
        drawRect(Brush.verticalGradient(listOf(red.copy(alpha = a), Color.Transparent), startY = 0f, endY = e),
            size = Size(size.width, e))
        drawRect(Brush.verticalGradient(listOf(Color.Transparent, red.copy(alpha = a)), startY = size.height - e, endY = size.height),
            topLeft = Offset(0f, size.height - e), size = Size(size.width, e))
        drawRect(Brush.horizontalGradient(listOf(red.copy(alpha = a), Color.Transparent), startX = 0f, endX = e),
            size = Size(e, size.height))
        drawRect(Brush.horizontalGradient(listOf(Color.Transparent, red.copy(alpha = a)), startX = size.width - e, endX = size.width),
            topLeft = Offset(size.width - e, 0f), size = Size(e, size.height))
    }
}
