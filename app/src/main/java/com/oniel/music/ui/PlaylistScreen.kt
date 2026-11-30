package com.oniel.music.ui

import androidx.compose.foundation.background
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.oniel.music.R
import com.oniel.music.data.SpinUsClient
import com.oniel.music.data.Track

/**
 * One playlist: cover (first song's art), name, song count and length,
 * Play / Shuffle, then its songs in playlist order. Tapping a song plays
 * the playlist from there.
 */
@Composable
fun PlaylistScreen(
    playlistId: String,
    playlistName: String,
    client: SpinUsClient,
    player: PlayerController,
    onBack: () -> Unit,
    onTrackPlayed: () -> Unit
) {
    var tracks by remember { mutableStateOf<List<Track>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }

    LaunchedEffect(playlistId) {
        tracks = try { client.getPlaylistTracks(playlistId) } catch (e: Exception) { emptyList() }
        loading = false
    }

    val coverUrl = tracks.firstOrNull()?.let {
        try { client.trackArtUrl(it, 600) } catch (e: Exception) { null }
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = bottomChromePadding())
    ) {
        item {
            Box(modifier = Modifier.fillMaxWidth().statusBarsPadding()) {
                IconButton(
                    onClick = onBack,
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .padding(4.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.surface.copy(alpha = 0.6f))
                ) {
                    Icon(Icons.Filled.ArrowBack, contentDescription = stringResource(R.string.back))
                }
                CoverImage(
                    url = coverUrl,
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = 48.dp)
                        .size(200.dp),
                    cornerDp = 12.dp,
                    contentDescription = playlistName
                )
            }
        }
        item {
            Column(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 24.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Spacer(modifier = Modifier.height(12.dp))
                Text(
                    text = playlistName,
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Bold,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
                if (tracks.isNotEmpty()) {
                    val totalMs = tracks.sumOf { ticksToMs(it.runTimeTicks) }
                    DetailLine(
                        listOf(
                            stringResource(R.string.playlist_count, tracks.size),
                            if (totalMs > 0) formatLongDuration(totalMs) else null
                        ),
                        modifier = Modifier.padding(top = 4.dp)
                    )
                    Spacer(modifier = Modifier.height(12.dp))
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Button(onClick = { player.play(tracks, 0); onTrackPlayed() }) {
                            Text(stringResource(R.string.play))
                        }
                        OutlinedButton(onClick = { player.play(tracks.shuffled(), 0); onTrackPlayed() }) {
                            Text(stringResource(R.string.shuffle))
                        }
                    }
                }
                Spacer(modifier = Modifier.height(12.dp))
            }
        }
        if (loading) {
            item {
                Box(
                    modifier = Modifier.fillMaxWidth().padding(top = 48.dp),
                    contentAlignment = Alignment.Center
                ) { CircularProgressIndicator() }
            }
        } else if (tracks.isEmpty()) {
            item {
                Text(
                    text = "No songs in this playlist yet.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth().padding(24.dp)
                )
            }
        } else {
            itemsIndexed(tracks, key = { i, t -> "$i-${t.id}" }) { index, track ->
                TrackRow(
                    number = index + 1,
                    track = track,
                    isCurrent = player.currentTrack?.id == track.id,
                    onClick = { player.play(tracks, index); onTrackPlayed() }
                )
            }
        }
    }
}
