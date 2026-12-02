package com.oniel.music.ui

import androidx.compose.animation.core.animateFloat
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.border
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.oniel.music.R
import com.oniel.music.data.FriendSession
import com.oniel.music.data.SpinUsClient
import com.oniel.music.data.Playlist
import com.oniel.music.data.Track
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** The six reactions that can be sent to a listener. */
val FriendEmojis = listOf("\u2764\uFE0F", "\uD83D\uDC4D", "\uD83D\uDE0A", "\uD83D\uDD25", "\uD83C\uDFB5", "\uD83D\uDC4F")

/**
 * Bottom sheet of other users on the server listening to music right now.
 * Refreshed every 10 seconds. Tapping a row opens the emoji picker, which
 * sends one reaction to that user's session(s).
 */
@Composable
fun FriendsScreen(
    client: SpinUsClient,
    myUserId: String,
    onOpenAlbum: (String) -> Unit = {},
    onOpenArtist: (String?, String) -> Unit = { _, _ -> },
    onPlayTrack: (com.oniel.music.data.Track) -> Unit = {},
    onOpenGame: (String) -> Unit = {}
) {
    val context = androidx.compose.ui.platform.LocalContext.current
    var sessions by remember { mutableStateOf<List<FriendSession>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var emojiTarget by remember { mutableStateOf<FriendSession?>(null) }
    var statsTarget by remember { mutableStateOf<FriendSession?>(null) }
    var sentNote by remember { mutableStateOf<String?>(null) }
    // Start from the last lists seen (kept while the app runs), then refresh.
    var recs by remember { mutableStateOf(FriendsCache.recs) }
    var requests by remember { mutableStateOf(FriendsCache.requests) }
    var friends by remember { mutableStateOf(FriendsCache.friends) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var showAdd by remember { mutableStateOf(false) }
    var showQr by remember { mutableStateOf(false) }
    var removeTarget by remember { mutableStateOf<com.oniel.music.data.Friend?>(null) }
    var reload by remember { mutableStateOf(0) }
    var gamesData by remember { mutableStateOf(FriendsCache.games) }
    // Which game the friend picker is for ("song" / "cover"), or null when closed.
    var pickOpponent by remember { mutableStateOf<String?>(null) }
    // Friend whose Play button was tapped: choose which game.
    var pickGameFor by remember { mutableStateOf<com.oniel.music.data.Friend?>(null) }
    // Friend whose game history is open.
    var historyFor by remember { mutableStateOf<com.oniel.music.data.GameRecord?>(null) }
    var tab by rememberSaveable { mutableStateOf(0) }
    var starting by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    fun practice(kind: String) {
        if (starting) return
        starting = true
        scope.launch {
            try {
                val g = client.newGame(null, kind, practice = true)
                onOpenGame(g.id)
            } catch (e: Exception) {
                android.widget.Toast.makeText(context, "Couldn't start practice", android.widget.Toast.LENGTH_SHORT).show()
            }
            starting = false
        }
    }

    fun challenge(friend: com.oniel.music.data.Friend, kind: String) {
        if (starting) return
        starting = true
        scope.launch {
            try {
                val g = client.newGame(friend.id, kind)
                onOpenGame(g.id)
            } catch (e: Exception) {
                android.widget.Toast.makeText(context, e.message ?: "Couldn't start a game", android.widget.Toast.LENGTH_LONG).show()
            }
            starting = false
        }
    }

    // Friends, requests and recommendations; reloaded when something arrives.
    LaunchedEffect(reload, Inbox.version) {
        // Each list loads on its own (one failing doesn't blank the others), and
        // a failed load keeps retrying: right after the app starts the server
        // (or Tailscale) may not be reachable yet.
        var wait = 2_000L
        while (true) {
            var failed: String? = null
            try { requests = client.getFriendRequests(); FriendsCache.requests = requests } catch (e: Exception) { failed = e.message }
            try { friends = client.getFriends(); FriendsCache.friends = friends } catch (e: Exception) { failed = e.message }
            try {
                recs = client.getRecommendations(); FriendsCache.recs = recs
                // Opening Friends counts as seeing the recommendations.
                if (recs.any { !it.read }) client.markRecommendationsRead()
            } catch (e: Exception) { failed = e.message }
            try { gamesData = client.getGames(); FriendsCache.games = gamesData } catch (e: Exception) { failed = e.message }
            try { Inbox.unread = client.unreadRecommendations() } catch (e: Exception) { }
            loadError = failed?.let { it.ifBlank { "connection problem" } }
            if (failed == null) break
            delay(wait)
            wait = (wait * 2).coerceAtMost(15_000L)
        }
    }
    LaunchedEffect(Unit) {
        while (true) {
            try {
                sessions = client.getSessions().filter { it.userId != myUserId }
            } catch (e: Exception) {
                // Presence is best-effort; keep the last list.
            }
            loading = false
            delay(10_000)
        }
    }

    fun openRec(rec: com.oniel.music.data.Recommendation) {
        when (rec.itemType) {
            "album" -> onOpenAlbum(rec.itemId)
            "artist" -> onOpenArtist(rec.itemId, rec.title)
            else -> scope.launch {
                try {
                    client.getTracksByIds(listOf(rec.itemId)).firstOrNull()?.let(onPlayTrack)
                } catch (e: Exception) {
                    android.widget.Toast.makeText(context, R.string.action_failed, android.widget.Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    fun friendAction(block: suspend () -> Unit) {
        scope.launch {
            try { block() } catch (e: Exception) {
                android.widget.Toast.makeText(context, R.string.action_failed, android.widget.Toast.LENGTH_SHORT).show()
            }
            reload++
        }
    }

    val scanner = rememberFriendScanner(client) { reload++ }

    run {
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .statusBarsPadding()
                .padding(horizontal = 16.dp),
            contentPadding = PaddingValues(bottom = bottomChromePadding()),
            verticalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            item {
                Spacer(modifier = Modifier.height(16.dp))
                Text(
                    text = stringResource(R.string.friends_title),
                    style = MaterialTheme.typography.headlineLarge,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(8.dp))
                val myTurn = gamesData?.myTurn ?: 0
                androidx.compose.material3.TabRow(
                    selectedTabIndex = tab,
                    containerColor = androidx.compose.ui.graphics.Color.Transparent
                ) {
                    androidx.compose.material3.Tab(selected = tab == 0, onClick = { tab = 0 },
                        text = { Text(stringResource(R.string.friends_title)) })
                    androidx.compose.material3.Tab(selected = tab == 1, onClick = { tab = 1 },
                        text = { Text(if (myTurn > 0) "Games ($myTurn)" else "Games") })
                }
            }

            if (loadError != null) item {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        "Can't reach the server right now. Retrying…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.weight(1f)
                    )
                    TextButton(onClick = { reload++ }) { Text("Retry") }
                }
            }

            if (tab == 0) item {
                Spacer(modifier = Modifier.height(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    androidx.compose.material3.FilledTonalButton(onClick = { showAdd = true }) {
                        Text(stringResource(R.string.friend_add))
                    }
                    androidx.compose.material3.OutlinedButton(onClick = { showQr = true }) {
                        Text(stringResource(R.string.friend_my_qr))
                    }
                    androidx.compose.material3.OutlinedButton(onClick = scanner) {
                        Text(stringResource(R.string.friend_scan))
                    }
                }
            }

            if (tab == 1) {
                // ---- The two games
                item {
                    GameCard(
                        kind = "song",
                        title = "Guess the Song",
                        chip = "10 ROUNDS \u00B7 15S",
                        about = "Songs you both know, from the middle. Fastest right answer wins the round.",
                        enabled = friends.isNotEmpty() && !starting && (gamesData?.left?.get("song") ?: 2) > 0,
                        left = gamesData?.left?.get("song"),
                        onNew = { pickOpponent = "song" },
                        onPractice = { practice("song") }
                    )
                    GameCard(
                        kind = "cover",
                        title = "Cover Reveal",
                        chip = "5 ROUNDS \u00B7 BLUR",
                        about = "Covers start blurry and come into focus. Name the album or artist first.",
                        enabled = friends.isNotEmpty() && !starting && (gamesData?.left?.get("cover") ?: 2) > 0,
                        left = gamesData?.left?.get("cover"),
                        onNew = { pickOpponent = "cover" },
                        onPractice = { practice("cover") }
                    )
                }
                val gameList = gamesData?.games.orEmpty()
                // Games being played; finished ones are in each friend's history.
                val active = gameList.filter { it.status != "done" }
                items(active, key = { "g-" + it.id }) { g ->
                    GameRow(
                        g = g,
                        onOpen = { onOpenGame(g.id) },
                        onDecline = if (g.practice || (g.status == "your-turn" && !g.iChallenged && g.myAnswered == 0)) {
                            { friendAction { client.declineGame(g.id) } }
                        } else null
                    )
                }
                val records = gamesData?.records.orEmpty()
                if (records.isNotEmpty()) {
                    item {
                        Text(
                            "Your record · tap a friend for the last 30 days",
                            style = MaterialTheme.typography.labelLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 12.dp, bottom = 6.dp)
                        )
                        androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                            items(records, key = { "r-" + it.friendId }) { r ->
                                Column(
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    modifier = Modifier
                                        .clip(androidx.compose.foundation.shape.RoundedCornerShape(12.dp))
                                        .clickable { historyFor = r }
                                        .padding(6.dp)
                                ) {
                                    UserAvatar(userName = r.name, sizeDp = 56.dp)
                                    Text(r.name, style = MaterialTheme.typography.bodySmall, maxLines = 1)
                                    Text(
                                        "${r.wins}W ${r.losses}L" + if (r.draws > 0) " ${r.draws}D" else "",
                                        style = MaterialTheme.typography.labelMedium,
                                        fontWeight = FontWeight.Bold,
                                        color = when {
                                            r.wins > r.losses -> androidx.compose.ui.graphics.Color(0xFF22B573)
                                            r.wins < r.losses -> androidx.compose.ui.graphics.Color(0xFFE5484D)
                                            else -> MaterialTheme.colorScheme.onSurface
                                        }
                                    )
                                }
                            }
                        }
                    }
                }
            } else {
            if (requests.incoming.isNotEmpty()) {
                item { FriendsSectionTitle(stringResource(R.string.friend_requests)) }
                items(requests.incoming, key = { "in-" + it.id }) { f ->
                    PersonRow(f.name) {
                        TextButton(onClick = { friendAction { client.removeFriend(f.id) } }) {
                            Text(stringResource(R.string.friend_decline))
                        }
                        androidx.compose.material3.Button(onClick = { friendAction { client.acceptFriend(f.id) } }) {
                            Text(stringResource(R.string.friend_accept))
                        }
                    }
                }
            }

            if (recs.isNotEmpty()) {
                item { FriendsSectionTitle(stringResource(R.string.rec_inbox_title)) }
                items(recs, key = { "rec-" + it.id }) { rec ->
                    RecommendationRow(
                        rec = rec,
                        imageUrl = try { client.imageUrl(rec.imageId, rec.imageTag, 200) } catch (e: Exception) { null },
                        onOpen = { openRec(rec) },
                        onDelete = {
                            recs = recs - rec
                            scope.launch { try { client.deleteRecommendation(rec.id) } catch (e: Exception) { } }
                        }
                    )
                }
            }

            item {
                FriendsSectionTitle(stringResource(R.string.friends_listening))
                Text(
                    text = stringResource(R.string.friends_subtitle),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            when {
                loading -> item {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 16.dp),
                        contentAlignment = Alignment.Center
                    ) { CircularProgressIndicator() }
                }
                sessions.isEmpty() -> item {
                    Text(
                        text = stringResource(R.string.friends_none),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(vertical = 8.dp)
                    )
                }
                else -> items(sessions, key = { "s-" + it.userId }) { session ->
                    FriendRow(
                        session = session,
                        imageUrl = session.albumId?.let { client.imageUrl(it, session.imageTag, 200) },
                        onClick = { emojiTarget = session },
                        onStats = if (session.onielSessionIds.isNotEmpty()) {
                            { statsTarget = session }
                        } else null
                    )
                }
            }

            item { FriendsSectionTitle(stringResource(R.string.friends_yours, friends.size)) }
            if (friends.isEmpty()) {
                item {
                    Text(
                        stringResource(R.string.friends_empty),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            items(friends, key = { "f-" + it.id }) { f ->
                PersonRow(
                    f.name,
                    subtitle = f.level?.let { stringResource(R.string.level_short, it, f.title.orEmpty()) }
                ) {
                    androidx.compose.material3.FilledTonalButton(onClick = { pickGameFor = f }, enabled = !starting) {
                        Text("Play")
                    }
                    TextButton(onClick = { removeTarget = f }) { Text(stringResource(R.string.friend_remove)) }
                }
            }
            if (requests.outgoing.isNotEmpty()) {
                item { FriendsSectionTitle(stringResource(R.string.friend_requested)) }
                items(requests.outgoing, key = { "out-" + it.id }) { f ->
                    PersonRow(f.name) {
                        TextButton(onClick = { friendAction { client.removeFriend(f.id) } }) {
                            Text(stringResource(R.string.friend_cancel_request))
                        }
                    }
                }
            }

            item {
                if (sentNote != null) {
                    Spacer(modifier = Modifier.height(8.dp))
                    Text(
                        text = sentNote!!,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.tertiary
                    )
                }
                Spacer(modifier = Modifier.height(24.dp))
            }
            }
        }
    }

    historyFor?.let { r ->
        val played = gamesData?.games.orEmpty().filter { it.opponentId == r.friendId && it.status == "done" && !it.practice }
        AlertDialog(
            onDismissRequest = { historyFor = null },
            title = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    UserAvatar(userName = r.name, sizeDp = 36.dp)
                    Spacer(modifier = Modifier.width(10.dp))
                    Text("vs ${r.name}")
                }
            },
            text = {
                Column(Modifier.verticalScroll(androidx.compose.foundation.rememberScrollState())) {
                    Text("Last 30 days", style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (played.isEmpty()) {
                        Text("No finished games in the last 30 days.", modifier = Modifier.padding(top = 8.dp))
                    }
                    played.forEach { g ->
                        GameRow(g = g, onOpen = { historyFor = null; onOpenGame(g.id) })
                    }
                }
            },
            confirmButton = { TextButton(onClick = { historyFor = null }) { Text("Close") } }
        )
    }

    pickGameFor?.let { f ->
        AlertDialog(
            onDismissRequest = { pickGameFor = null },
            title = { Text("Play with ${f.name}") },
            text = {
                Column {
                    listOf("song" to "\uD83C\uDFB5 Guess the Song", "cover" to "\uD83D\uDDBC\uFE0F Cover Reveal").forEach { (kind, label) ->
                        val left = gamesData?.left?.get(kind) ?: 2
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable(enabled = left > 0) { pickGameFor = null; challenge(f, kind) }
                                .padding(vertical = 12.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(label, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f),
                                color = if (left > 0) MaterialTheme.colorScheme.onSurface
                                    else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.4f))
                            Text(if (left > 0) "$left left today" else "none left today",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = { TextButton(onClick = { pickGameFor = null }) { Text(stringResource(R.string.cancel)) } }
        )
    }

    pickOpponent?.let { kind ->
        AlertDialog(
            onDismissRequest = { pickOpponent = null },
            title = { Text(if (kind == "cover") "Cover Reveal: pick a friend" else "Guess the Song: pick a friend") },
            text = {
                Column {
                    friends.forEach { f ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { pickOpponent = null; challenge(f, kind) }
                                .padding(vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            UserAvatar(userName = f.name, sizeDp = 32.dp)
                            Spacer(modifier = Modifier.width(12.dp))
                            Text(f.name, style = MaterialTheme.typography.bodyLarge)
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = { TextButton(onClick = { pickOpponent = null }) { Text(stringResource(R.string.cancel)) } }
        )
    }

    if (showAdd) AddFriendDialog(client = client, onDismiss = { showAdd = false; reload++ })
    if (showQr) MyQrDialog(client = client, onDismiss = { showQr = false })
    removeTarget?.let { f ->
        AlertDialog(
            onDismissRequest = { removeTarget = null },
            title = { Text(stringResource(R.string.friend_remove_title, f.name)) },
            text = { Text(stringResource(R.string.friend_remove_note)) },
            confirmButton = {
                TextButton(onClick = { removeTarget = null; friendAction { client.removeFriend(f.id) } }) {
                    Text(stringResource(R.string.friend_remove))
                }
            },
            dismissButton = { TextButton(onClick = { removeTarget = null }) { Text(stringResource(R.string.cancel)) } }
        )
    }

    statsTarget?.let { friend ->
        FriendStatsDialog(
            friend = friend,
            client = client,
            onDismiss = { statsTarget = null }
        )
    }

    val target = emojiTarget
    if (target != null) {
        EmojiPickerDialog(
            userName = target.userName,
            onEmojiPicked = { emoji ->
                scope.launch {
                    try {
                        for (sessionId in target.sessionIds) {
                            client.sendMessage(sessionId, emoji)
                        }
                        sentNote = "Sent $emoji"
                    } catch (e: Exception) {
                        sentNote = "Could not send that reaction."
                    }
                }
                emojiTarget = null
            },
            onDismiss = { emojiTarget = null }
        )
    }
}

@Composable
internal fun GameCard(
    kind: String,
    title: String,
    chip: String,
    about: String,
    enabled: Boolean,
    left: Int?,
    onNew: () -> Unit,
    onPractice: () -> Unit
) {
    val shape = androidx.compose.foundation.shape.RoundedCornerShape(24.dp)
    Column(
        Modifier
            .fillMaxWidth()
            .padding(top = 14.dp, bottom = 6.dp)
            .shadow(14.dp, shape, ambientColor = androidx.compose.ui.graphics.Color(0x33000000))
            .clip(shape)
            .background(MaterialTheme.colorScheme.surface)
    ) {
        GameBanner(kind, Modifier.fillMaxWidth().height(150.dp))
        Column(Modifier.padding(horizontal = 18.dp, vertical = 14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(title, fontSize = 26.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
                Text(
                    chip,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.5.sp,
                    modifier = Modifier
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.06f))
                        .border(1.dp, MaterialTheme.colorScheme.onSurface.copy(alpha = 0.12f), CircleShape)
                        .padding(horizontal = 12.dp, vertical = 6.dp)
                )
            }
            Text(about, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
            if (left != null) {
                Text(
                    if (left > 0) "$left new game${if (left == 1) "" else "s"} left today \u00B7 practice is unlimited"
                    else "No new games left today \u00B7 practice is unlimited",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                    modifier = Modifier.padding(top = 6.dp)
                )
            }
            Spacer(Modifier.height(12.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                // Gold pill.
                val gold = listOf(androidx.compose.ui.graphics.Color(0xFFF3C14B), androidx.compose.ui.graphics.Color(0xFFD99A1E))
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .weight(1f)
                        .height(50.dp)
                        .shadow(if (enabled) 8.dp else 0.dp, CircleShape,
                            spotColor = androidx.compose.ui.graphics.Color(0xFFD99A1E))
                        .clip(CircleShape)
                        .background(
                            if (enabled) androidx.compose.ui.graphics.Brush.verticalGradient(gold)
                            else androidx.compose.ui.graphics.Brush.verticalGradient(
                                listOf(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.10f),
                                    MaterialTheme.colorScheme.onSurface.copy(alpha = 0.10f)))
                        )
                        .clickable(enabled = enabled, onClick = onNew)
                ) {
                    Text("Play a friend", fontWeight = FontWeight.Bold, fontSize = 16.sp,
                        color = if (enabled) androidx.compose.ui.graphics.Color(0xFF2A1A00)
                            else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.4f))
                }
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .weight(1f)
                        .height(50.dp)
                        .clip(CircleShape)
                        .border(1.5.dp, MaterialTheme.colorScheme.onSurface.copy(alpha = 0.15f), CircleShape)
                        .clickable(onClick = onPractice)
                ) {
                    Text("\uD83E\uDD16  Practice", fontWeight = FontWeight.Bold, fontSize = 16.sp,
                        color = MaterialTheme.colorScheme.primary)
                }
            }
        }
    }
}

/**
 * The picture at the top of a game card, drawn in code: neon waveform,
 * headphones and notes on violet→orange for Guess the Song; tilted album
 * covers going from blurry to sharp on blue→pink for Cover Reveal.
 */
@Composable
private fun GameBanner(kind: String, modifier: Modifier) {
    val inf = androidx.compose.animation.core.rememberInfiniteTransition(label = "banner")
    val phase by inf.animateFloat(0f, (2 * Math.PI).toFloat(),
        androidx.compose.animation.core.infiniteRepeatable(androidx.compose.animation.core.tween(4000,
            easing = androidx.compose.animation.core.LinearEasing)), label = "wave")
    val song = kind == "song"
    val bg = if (song) listOf(androidx.compose.ui.graphics.Color(0xFF2A1268), androidx.compose.ui.graphics.Color(0xFF7B2FBF), androidx.compose.ui.graphics.Color(0xFFF2892B)) else listOf(androidx.compose.ui.graphics.Color(0xFF0D3A86), androidx.compose.ui.graphics.Color(0xFF6A2FE0), androidx.compose.ui.graphics.Color(0xFFFF5E8A))
    Box(modifier.background(androidx.compose.ui.graphics.Brush.linearGradient(bg))) {
        androidx.compose.foundation.Canvas(Modifier.fillMaxSize()) {
            val w = size.width
            val h = size.height
            // Glow behind the center.
            drawCircle(androidx.compose.ui.graphics.Brush.radialGradient(listOf(androidx.compose.ui.graphics.Color.White.copy(alpha = 0.25f), androidx.compose.ui.graphics.Color.Transparent),
                center = androidx.compose.ui.geometry.Offset(w * 0.4f, h * 0.5f), radius = h),
                radius = h, center = androidx.compose.ui.geometry.Offset(w * 0.4f, h * 0.5f))
            if (song) {
                // Neon waveform across the banner.
                val path = androidx.compose.ui.graphics.Path()
                val steps = 90
                for (i in 0..steps) {
                    val x = w * i / steps
                    val env = kotlin.math.sin(Math.PI * i / steps).toFloat()
                    val y = h * 0.5f + h * 0.32f * env * kotlin.math.sin(i * 0.55f + phase) *
                        kotlin.math.cos(i * 0.13f - phase * 0.5f)
                    if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                }
                val neon = androidx.compose.ui.graphics.Brush.horizontalGradient(listOf(androidx.compose.ui.graphics.Color(0xFF5CE1FF), androidx.compose.ui.graphics.Color(0xFFFF6BD5), androidx.compose.ui.graphics.Color(0xFFFFC24B)))
                drawPath(path, neon, alpha = 0.35f, style = androidx.compose.ui.graphics.drawscope.Stroke(9.dp.toPx()))
                drawPath(path, neon, style = androidx.compose.ui.graphics.drawscope.Stroke(2.5.dp.toPx()))
                // Equalizer on the right.
                for (i in 0 until 6) {
                    val bh = h * (0.2f + 0.45f * ((kotlin.math.sin(phase * 2 + i * 1.1f) + 1f) / 2f))
                    drawRoundRect(androidx.compose.ui.graphics.Brush.verticalGradient(listOf(androidx.compose.ui.graphics.Color(0xFFFFE08A), androidx.compose.ui.graphics.Color(0xFFFF7A3D))),
                        topLeft = androidx.compose.ui.geometry.Offset(w * 0.78f + i * 9.dp.toPx(), h * 0.78f - bh),
                        size = androidx.compose.ui.geometry.Size(6.dp.toPx(), bh),
                        cornerRadius = androidx.compose.ui.geometry.CornerRadius(3.dp.toPx()))
                }
            } else {
                // Three album covers fanned out: blurry → clear.
                val cs = h * 0.62f
                val covers = listOf(
                    Triple(w * 0.30f, -14f, 0.35f), Triple(w * 0.70f, 12f, 0.55f), Triple(w * 0.50f, 0f, 1f)
                )
                for ((cx, rot, clarity) in covers) {
                    rotate(rot + kotlin.math.sin(phase) * 2f, androidx.compose.ui.geometry.Offset(cx, h / 2)) {
                        val tl = androidx.compose.ui.geometry.Offset(cx - cs / 2, h / 2 - cs / 2)
                        if (clarity < 1f) {
                            // Soft halo = blur.
                            drawRoundRect(androidx.compose.ui.graphics.Color.White.copy(alpha = 0.10f),
                                topLeft = androidx.compose.ui.geometry.Offset(tl.x - 10f, tl.y - 10f),
                                size = androidx.compose.ui.geometry.Size(cs + 20f, cs + 20f),
                                cornerRadius = androidx.compose.ui.geometry.CornerRadius(18.dp.toPx()))
                        }
                        drawRoundRect(androidx.compose.ui.graphics.Brush.linearGradient(
                            listOf(androidx.compose.ui.graphics.Color(0xFFFFC24B).copy(alpha = clarity), androidx.compose.ui.graphics.Color(0xFFFF4F8B).copy(alpha = clarity), androidx.compose.ui.graphics.Color(0xFF5C6BFF).copy(alpha = clarity)),
                            start = tl, end = androidx.compose.ui.geometry.Offset(tl.x + cs, tl.y + cs)),
                            topLeft = tl, size = androidx.compose.ui.geometry.Size(cs, cs),
                            cornerRadius = androidx.compose.ui.geometry.CornerRadius(12.dp.toPx()))
                        drawCircle(androidx.compose.ui.graphics.Color.Black.copy(alpha = 0.25f * clarity), cs * 0.22f,
                            center = androidx.compose.ui.geometry.Offset(cx, h / 2))
                        drawCircle(androidx.compose.ui.graphics.Color.White.copy(alpha = 0.7f * clarity), cs * 0.05f,
                            center = androidx.compose.ui.geometry.Offset(cx, h / 2))
                    }
                }
            }
        }
        // Emoji art on top.
        if (song) {
            Text("\uD83C\uDFA7", fontSize = 64.sp, modifier = Modifier.align(Alignment.Center))
            Text("\u266B", fontSize = 26.sp, color = androidx.compose.ui.graphics.Color(0xFFFFC24B), modifier = Modifier.align(Alignment.TopStart).padding(18.dp))
            Text("\u266A", fontSize = 22.sp, color = androidx.compose.ui.graphics.Color(0xFFB78CFF), modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 14.dp, start = 120.dp))
            Text("\u266A", fontSize = 24.sp, color = androidx.compose.ui.graphics.Color(0xFFFFE08A), modifier = Modifier.align(Alignment.TopEnd).padding(top = 14.dp, end = 70.dp))
        } else {
            Text("\uD83D\uDD0D", fontSize = 40.sp, modifier = Modifier.align(Alignment.BottomEnd).padding(14.dp))
            Text("\u2728", fontSize = 22.sp, modifier = Modifier.align(Alignment.TopStart).padding(16.dp))
        }
    }
}

/** " · ends in 5h" from the game's ISO expiry time. */
private fun expiresIn(iso: String?): String {
    val at = try { java.time.Instant.parse(iso ?: return "").toEpochMilli() } catch (e: Exception) { return "" }
    val left = at - System.currentTimeMillis()
    if (left <= 0) return " · ending"
    val h = left / 3_600_000
    return if (h >= 1) " · ends in ${h}h" else " · ends in ${left / 60_000 + 1}m"
}

@Composable
internal fun GameRow(g: com.oniel.music.data.GameSummary, onOpen: () -> Unit, onDecline: (() -> Unit)? = null) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onOpen)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        UserAvatar(userName = g.opponentName, sizeDp = 40.dp)
        Spacer(modifier = Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(
                (if (g.kind == "cover") "\uD83D\uDDBC\uFE0F " else "\uD83C\uDFB5 ") + "vs ${g.opponentName}",
                style = MaterialTheme.typography.bodyLarge
            )
            val line = when (g.status) {
                "your-turn" -> (if (g.myAnswered == 0) {
                    if (g.iChallenged) "Ready to play" else "${g.opponentName} challenged you"
                } else "Your turn · ${g.myAnswered}/${g.rounds}") + expiresIn(g.expiresAt)
                "waiting" -> "Waiting for ${g.opponentName} · ${g.theirAnswered}/${g.rounds}" + expiresIn(g.expiresAt)
                else -> (if (g.expired) "Expired · " else "") + when (g.result) {
                    "win" -> "You won ${g.myScore}–${g.theirScore}"
                    "loss" -> "You lost ${g.myScore}–${g.theirScore}"
                    else -> "Draw ${g.myScore}–${g.theirScore}"
                }
            }
            Text(
                line,
                style = MaterialTheme.typography.bodySmall,
                color = if (g.status == "your-turn") MaterialTheme.colorScheme.primary
                    else MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        if (onDecline != null) {
            TextButton(onClick = onDecline) {
                Text(if (g.practice) "Discard" else stringResource(R.string.friend_decline))
            }
        }
        when (g.status) {
            "your-turn" -> androidx.compose.material3.Button(onClick = onOpen) { Text("Play") }
            "done" -> Text(
                when (g.result) { "win" -> "\uD83C\uDFC6"; "loss" -> "\uD83D\uDE14"; else -> "\uD83E\uDD1D" },
                fontSize = 22.sp
            )
            else -> {}
        }
    }
}

@Composable
private fun FriendsSectionTitle(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.Bold,
        modifier = Modifier.padding(top = 16.dp, bottom = 4.dp)
    )
}

@Composable
private fun PersonRow(name: String, subtitle: String? = null, actions: @Composable () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        UserAvatar(userName = name, sizeDp = 40.dp)
        Spacer(modifier = Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(name, style = MaterialTheme.typography.bodyLarge)
            subtitle?.let {
                Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.tertiary)
            }
        }
        actions()
    }
}

@Composable
private fun FriendRow(
    session: FriendSession,
    imageUrl: String?,
    onClick: () -> Unit,
    onStats: (() -> Unit)? = null
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        CoverImage(
            url = imageUrl,
            modifier = Modifier.size(56.dp),
            cornerDp = 8.dp,
            contentDescription = session.trackTitle
        )
        Spacer(modifier = Modifier.width(12.dp))
        Column(modifier = Modifier.weight(1f)) {
            MarqueeText(
                text = session.trackTitle,
                fontWeight = FontWeight.SemiBold
            )
            Text(
                text = session.artist,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Spacer(modifier = Modifier.height(6.dp))
            val total = ticksToMs(session.runTimeTicks).coerceAtLeast(1L)
            val progress = (ticksToMs(session.positionTicks).toFloat() / total).coerceIn(0f, 1f)
            LinearProgressIndicator(
                progress = progress,
                modifier = Modifier.fillMaxWidth(),
                color = MaterialTheme.colorScheme.primary,
                trackColor = MaterialTheme.colorScheme.surfaceVariant
            )
        }
        if (onStats != null) {
            Spacer(modifier = Modifier.width(8.dp))
            TextButton(onClick = onStats) {
                Text(stringResource(R.string.friend_stats_button))
            }
        }
    }
}

/** Six-emoji picker used by both the Friends sheet and the player. */
@Composable
fun EmojiPickerDialog(
    userName: String,
    onEmojiPicked: (String) -> Unit,
    onDismiss: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(stringResource(R.string.emoji_title, userName)) },
        text = {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceEvenly
            ) {
                FriendEmojis.forEach { emoji ->
                    Text(
                        text = emoji,
                        fontSize = 30.sp,
                        modifier = Modifier.clickable { onEmojiPicked(emoji) }
                    )
                }
            }
        },
        confirmButton = {},
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text(stringResource(R.string.cancel))
            }
        }
    )
}



/** Last friends / games lists seen while the app runs, shown at once on the next visit. */
private object FriendsCache {
    var recs: List<com.oniel.music.data.Recommendation> = emptyList()
    var requests = com.oniel.music.data.FriendRequests(emptyList(), emptyList())
    var friends: List<com.oniel.music.data.Friend> = emptyList()
    var games: com.oniel.music.data.GamesOverview? = null
}
