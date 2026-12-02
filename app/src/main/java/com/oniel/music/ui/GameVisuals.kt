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
import androidx.compose.material3.darkColorScheme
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

object GameColors {
    val letters = listOf(Color(0xFFE5304F), Color(0xFF2F7BF5), Color(0xFF1FAF66), Color(0xFFE9A92C))
    val right = Color(0xFF22C27A)
    val wrong = Color(0xFFFF4D5E)
    val gold = Color(0xFFF7B940)
    val goldLight = Color(0xFFFFE08A)
    val night = Color(0xFF0D1633)
    val plum = Color(0xFF2B1546)
    val berry = Color(0xFF52204F)
    /** Frosted glass panels on the dark game background. */
    val glass = Color.White.copy(alpha = 0.08f)
    val glassEdge = Color.White.copy(alpha = 0.16f)
}

/** Games are always dark (night blue to plum), whatever the app theme. */
private val gameScheme = darkColorScheme(
    primary = GameColors.gold,
    onPrimary = Color(0xFF2A1A00),
    secondary = GameColors.gold,
    tertiary = GameColors.goldLight,
    background = GameColors.night,
    surface = Color(0xFF1E2246),
    surfaceVariant = Color(0xFF2A2F5A),
    onBackground = Color.White,
    onSurface = Color.White,
    onSurfaceVariant = Color.White.copy(alpha = 0.72f),
    outline = Color.White.copy(alpha = 0.25f),
    error = GameColors.wrong
)

@Composable
fun GameTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = gameScheme, typography = MaterialTheme.typography) {
        // White text and icons on the dark stage (there's no Surface to set it).
        androidx.compose.runtime.CompositionLocalProvider(
            androidx.compose.material3.LocalContentColor provides Color.White, content = content
        )
    }
}

/**
 * Night blue fading to plum, with soft bokeh lights drifting and faint
 * music notes, like a stage.
 */
@Composable
fun GameBackground(accent: Color, content: @Composable BoxScope.() -> Unit) {
    val t = rememberInfiniteTransition(label = "bg")
    val drift by t.animateFloat(0f, 1f, infiniteRepeatable(tween(14000, easing = LinearEasing), RepeatMode.Reverse), label = "drift")
    val glow by t.animateFloat(0.7f, 1f, infiniteRepeatable(tween(3000, easing = FastOutSlowInEasing), RepeatMode.Reverse), label = "glow")
    val bokeh = remember {
        val rnd = Random(7)
        List(14) {
            floatArrayOf(rnd.nextFloat(), rnd.nextFloat(), 24f + rnd.nextFloat() * 70f, rnd.nextInt(4).toFloat(),
                0.10f + rnd.nextFloat() * 0.22f, (rnd.nextFloat() - 0.5f) * 0.08f)
        }
    }
    val bokehColors = listOf(Color(0xFFFF5C8A), Color(0xFF5C8DFF), GameColors.gold, accent)
    Box(
        Modifier
            .fillMaxSize()
            .background(Brush.verticalGradient(listOf(GameColors.night, GameColors.plum, GameColors.berry)))
    ) {
        Canvas(Modifier.fillMaxSize()) {
            // Big soft color washes.
            drawCircle(Brush.radialGradient(listOf(Color(0xFFB0306E).copy(alpha = 0.35f * glow), Color.Transparent),
                center = Offset(size.width * (0.85f - 0.2f * drift), size.height * 0.45f), radius = size.width * 0.8f),
                radius = size.width * 0.8f, center = Offset(size.width * (0.85f - 0.2f * drift), size.height * 0.45f))
            drawCircle(Brush.radialGradient(listOf(Color(0xFF2E58C8).copy(alpha = 0.30f), Color.Transparent),
                center = Offset(size.width * (0.1f + 0.2f * drift), size.height * 0.2f), radius = size.width * 0.7f),
                radius = size.width * 0.7f, center = Offset(size.width * (0.1f + 0.2f * drift), size.height * 0.2f))
            // Bokeh lights.
            for (b in bokeh) {
                val c = Offset(size.width * (b[0] + b[5] * drift), size.height * b[1])
                val r = b[2].dp.toPx()
                drawCircle(Brush.radialGradient(listOf(bokehColors[b[3].toInt()].copy(alpha = b[4]), Color.Transparent),
                    center = c, radius = r), radius = r, center = c)
            }
        }
        // Faint staff of notes floating across.
        Text(
            "\u266A   \u266B      \u266A    \u266C",
            fontSize = 44.sp,
            color = Color.White.copy(alpha = 0.06f),
            modifier = Modifier
                .align(Alignment.CenterEnd)
                .graphicsLayer { translationX = -40f * drift; rotationZ = -8f }
        )
        content()
    }
}

/** One dot per round: glowing gold = now, green right, red wrong, faint = still to come. */
@Composable
fun RoundDots(total: Int, current: Int, results: Map<Int, Boolean>) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        for (i in 0 until total) {
            val r = results[i]
            val size by animateFloatAsState(if (i == current) 16f else 11f, label = "dot")
            val color = when (r) {
                true -> GameColors.right
                false -> GameColors.wrong
                null -> if (i == current) GameColors.gold else Color.White.copy(alpha = 0.25f)
            }
            Canvas(Modifier.size((size + 8).dp)) {
                if (i == current) {
                    drawCircle(Brush.radialGradient(listOf(GameColors.gold.copy(alpha = 0.6f), Color.Transparent)),
                        radius = this.size.minDimension / 2)
                }
                drawCircle(color, radius = size.dp.toPx() / 2)
                drawCircle(Color.White.copy(alpha = 0.35f), radius = size.dp.toPx() / 5,
                    center = Offset(center.x - size.dp.toPx() / 6, center.y - size.dp.toPx() / 6))
            }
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
 * A vinyl record that spins while the clip plays, inside a glowing gold
 * timer ring that fills over the answer time (turning red at the end).
 */
@Composable
fun SpinningRecord(playing: Boolean, elapsed: Float, clipSec: Float, maxSec: Float, label: Color) {
    val t = rememberInfiniteTransition(label = "record")
    val spin by t.animateFloat(0f, 360f, infiniteRepeatable(tween(1800, easing = LinearEasing)), label = "spin")
    val pulse by t.animateFloat(0f, 1f, infiniteRepeatable(tween(1400, easing = LinearEasing)), label = "pulse")
    val listening = playing && elapsed < clipSec
    val late = (elapsed - clipSec).coerceAtLeast(0f) / (maxSec - clipSec).coerceAtLeast(0.1f)
    val ring = if (elapsed < clipSec) GameColors.gold else gameLerp(GameColors.gold, GameColors.wrong, late)
    Box(contentAlignment = Alignment.Center, modifier = Modifier.size(250.dp)) {
        Canvas(Modifier.fillMaxSize()) {
            val r = size.minDimension / 2
            // Dark track and a thin inner gold ring.
            drawCircle(Color.Black.copy(alpha = 0.35f), r - 6.dp.toPx(), style = Stroke(12.dp.toPx()))
            drawCircle(GameColors.gold.copy(alpha = 0.45f), r - 20.dp.toPx(), style = Stroke(1.5.dp.toPx()))
            if (listening) {
                val p = pulse
                drawCircle(GameColors.gold.copy(alpha = 0.25f * (1f - p)), r * (0.70f + 0.30f * p), style = Stroke(2.dp.toPx()))
            }
            // Glowing timer arc: wide faint strokes under a bright one.
            val sweep = 360f * (elapsed / maxSec).coerceIn(0f, 1f)
            val inset = 6.dp.toPx()
            val box = Size(size.width - inset * 2, size.height - inset * 2)
            for ((w, a) in listOf(22f to 0.10f, 16f to 0.18f, 8f to 1f)) {
                drawArc(ring.copy(alpha = a), -90f, sweep, false, topLeft = Offset(inset, inset), size = box,
                    style = Stroke(w.dp.toPx() * if (w == 8f) 1f else 1f, cap = StrokeCap.Round))
            }
            if (sweep > 2f) {
                // A bright spark at the tip.
                val ang = Math.toRadians((sweep - 90f).toDouble())
                val tip = Offset(center.x + (box.width / 2) * kotlin.math.cos(ang).toFloat(),
                    center.y + (box.height / 2) * sin(ang).toFloat())
                drawCircle(Brush.radialGradient(listOf(Color.White, ring.copy(alpha = 0f)), center = tip, radius = 14.dp.toPx()),
                    radius = 14.dp.toPx(), center = tip)
            }
        }
        Canvas(
            Modifier
                .size(176.dp)
                .shadow(24.dp, CircleShape, ambientColor = Color.Black, spotColor = Color.Black)
                .rotate(if (listening) spin else 0f)
        ) {
            val r = size.minDimension / 2
            drawCircle(Brush.radialGradient(listOf(Color(0xFF2A2A2E), Color(0xFF0B0B0D)), radius = r), r)
            for (g in 1..14) {
                drawCircle(Color.White.copy(alpha = if (g % 3 == 0) 0.07f else 0.035f), r * (0.42f + g * 0.04f),
                    style = Stroke(0.8.dp.toPx()))
            }
            // Light catching the grooves.
            rotate(30f) {
                drawArc(Brush.sweepGradient(listOf(Color.Transparent, Color.White.copy(alpha = 0.16f), Color.Transparent)),
                    -20f, 60f, true, topLeft = Offset(r * 0.08f, r * 0.08f), size = Size(r * 1.84f, r * 1.84f))
                drawArc(Brush.sweepGradient(listOf(Color.Transparent, Color.White.copy(alpha = 0.10f), Color.Transparent)),
                    160f, 60f, true, topLeft = Offset(r * 0.08f, r * 0.08f), size = Size(r * 1.84f, r * 1.84f))
            }
            drawCircle(Brush.radialGradient(listOf(label.copy(alpha = 1f), gameLerp(label, Color.Black, 0.25f)),
                radius = r * 0.36f), r * 0.36f)
            drawCircle(Color.Black.copy(alpha = 0.25f), r * 0.36f, style = Stroke(1.dp.toPx()))
            drawCircle(Color(0xFF111111), r * 0.05f)
        }
    }
}

/** Glowing gold equalizer bars that bounce while [active]. */
@Composable
fun EqualizerBars(active: Boolean, color: Color, bars: Int = 9) {
    val t = rememberInfiniteTransition(label = "eq")
    val phase by t.animateFloat(0f, (2 * PI).toFloat(), infiniteRepeatable(tween(900, easing = LinearEasing)), label = "eqp")
    Canvas(Modifier.width((bars * 12).dp).height(34.dp)) {
        val w = size.width / (bars * 2 - 1)
        for (i in 0 until bars) {
            val h = if (active) (0.25f + 0.75f * ((sin(phase * (1 + i % 3) + i * 1.3f) + 1f) / 2f)) else 0.18f
            val bh = size.height * h
            val tl = Offset(i * 2 * w, size.height - bh)
            drawRoundRect(GameColors.gold.copy(alpha = 0.25f), topLeft = Offset(tl.x - w * 0.4f, tl.y - w * 0.4f),
                size = Size(w * 1.8f, bh + w * 0.4f), cornerRadius = androidx.compose.ui.geometry.CornerRadius(w, w))
            drawRoundRect(Brush.verticalGradient(listOf(GameColors.goldLight, GameColors.gold), startY = tl.y, endY = size.height),
                topLeft = tl, size = Size(w, bh), cornerRadius = androidx.compose.ui.geometry.CornerRadius(w / 2, w / 2))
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
 * One answer as a frosted glass tile: a glossy letter badge in its own
 * color, the title (2 lines) and artist. [state]: 0 open, 1 right answer,
 * 2 your wrong pick, 3 other (dimmed).
 */
@Composable
fun OptionCard(
    index: Int,
    title: String,
    subtitle: String,
    enabled: Boolean,
    state: Int,
    appearDelayMs: Int,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    val color = GameColors.letters[index % 4]
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val press by animateFloatAsState(if (pressed) 0.95f else 1f, spring(Spring.DampingRatioMediumBouncy), label = "press")
    val appear = remember { Animatable(0f) }
    LaunchedEffect(Unit) {
        kotlinx.coroutines.delay(appearDelayMs.toLong())
        appear.animateTo(1f, spring(Spring.DampingRatioMediumBouncy, Spring.StiffnessMediumLow))
    }
    val shake = remember { Animatable(0f) }
    LaunchedEffect(state) {
        if (state == 2) for (x in listOf(14f, -12f, 9f, -6f, 3f, 0f)) shake.animateTo(x, tween(45))
    }
    val fill = when (state) {
        1 -> GameColors.right.copy(alpha = 0.38f)
        2 -> GameColors.wrong.copy(alpha = 0.38f)
        else -> GameColors.glass
    }
    val edge = when (state) {
        1 -> GameColors.right
        2 -> GameColors.wrong
        else -> GameColors.glassEdge
    }
    val shape = RoundedCornerShape(18.dp)
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = modifier
            .height(92.dp)
            .graphicsLayer {
                translationX = shake.value.dp.toPx()
                translationY = (1f - appear.value) * 40.dp.toPx()
                alpha = appear.value * if (state == 3) 0.4f else 1f
                scaleX = press
                scaleY = press
            }
            .clip(shape)
            .background(Brush.verticalGradient(listOf(fill.copy(alpha = fill.alpha * 1.4f), fill)))
            .border(if (state == 1 || state == 2) 2.dp else 1.dp, edge, shape)
            .clickable(interactionSource = interaction, indication = null, enabled = enabled, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp)
    ) {
        Box(Modifier.size(42.dp), contentAlignment = Alignment.Center) {
            Canvas(Modifier.fillMaxSize()) {
                val c = when (state) { 1 -> GameColors.right; 2 -> GameColors.wrong; else -> color }
                drawCircle(Brush.radialGradient(listOf(gameLerp(c, Color.White, 0.25f), c, gameLerp(c, Color.Black, 0.3f)),
                    center = Offset(size.width * 0.4f, size.height * 0.35f), radius = size.minDimension * 0.7f))
                // Gloss.
                drawOval(Color.White.copy(alpha = 0.28f), topLeft = Offset(size.width * 0.2f, size.height * 0.08f),
                    size = Size(size.width * 0.6f, size.height * 0.35f))
            }
            Text(
                when (state) { 1 -> "\u2713"; 2 -> "\u2715"; else -> "ABCD"[index % 4].toString() },
                color = Color.White, fontWeight = FontWeight.Black, fontSize = 19.sp
            )
        }
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = Color.White, fontWeight = FontWeight.Bold, maxLines = 2,
                overflow = TextOverflow.Ellipsis, fontSize = 15.sp, lineHeight = 18.sp)
            if (subtitle.isNotBlank()) {
                Text(subtitle, color = Color.White.copy(alpha = 0.7f), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    fontSize = 12.sp)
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

/** Score on a frosted glass panel: your avatar, the score, theirs. */
@Composable
fun ScoreBoard(opponent: String, mine: Int, theirs: Int, big: Boolean = false) {
    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
            modifier = Modifier
                .clip(RoundedCornerShape(18.dp))
                .background(GameColors.glass)
                .border(1.dp, GameColors.glassEdge, RoundedCornerShape(18.dp))
                .padding(horizontal = 22.dp, vertical = 8.dp)
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.width(76.dp)) {
                UserAvatar(userName = Avatars.client?.userName ?: "You", sizeDp = if (big) 56.dp else 40.dp)
                Text("You", fontSize = 12.sp, color = Color.White.copy(alpha = 0.8f))
            }
            Text(
                "$mine  -  $theirs",
                fontSize = if (big) 42.sp else 32.sp,
                fontWeight = FontWeight.Black,
                color = Color.White,
                modifier = Modifier.padding(horizontal = 14.dp)
            )
            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.width(76.dp)) {
                UserAvatar(userName = opponent, sizeDp = if (big) 56.dp else 40.dp)
                Text(opponent, fontSize = 12.sp, color = Color.White.copy(alpha = 0.8f), maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
            }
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
