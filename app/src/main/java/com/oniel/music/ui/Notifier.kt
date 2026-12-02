package com.oniel.music.ui

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.oniel.music.MainActivity
import com.oniel.music.R
import com.oniel.music.data.AuthStore
import com.oniel.music.data.PlayLog
import com.oniel.music.data.SpinUsClient
import com.oniel.music.net.NetClients
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.time.Instant
import java.time.YearMonth
import java.time.ZoneId
import java.time.format.TextStyle
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * Phone notifications. The server keeps a short feed per user (friend
 * requests, recommendations, game challenges and results, reactions); the
 * app asks for anything new right away when the live connection says
 * something happened, and in the background every ~15 minutes. The monthly
 * listening summary is worked out on the phone from the play log.
 */
object Notifier {
    private const val PREFS = "notices"
    private const val KEY_LAST = "last_id"
    private const val KEY_MONTH = "summary_month"
    private const val CH_SOCIAL = "social"
    private const val CH_GAMES = "games"
    private const val CH_STATS = "stats"
    private val lock = Mutex()

    /** Start the background check (safe to call on every app start). */
    fun schedule(context: Context) {
        val req = PeriodicWorkRequestBuilder<NoticeWorker>(15, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        WorkManager.getInstance(context.applicationContext)
            .enqueueUniquePeriodicWork("spinus-notices", ExistingPeriodicWorkPolicy.KEEP, req)
    }

    private fun channels(context: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_SOCIAL, "Friends", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "Friend requests, recommendations and reactions"
        })
        nm.createNotificationChannel(NotificationChannel(CH_GAMES, "Games", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "New games and who won"
        })
        nm.createNotificationChannel(NotificationChannel(CH_STATS, "Monthly summary", NotificationManager.IMPORTANCE_DEFAULT).apply {
            description = "Your listening stats at the end of each month"
        })
    }

    private fun canPost(context: Context): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun post(context: Context, id: Int, channel: String, title: String, body: String, open: String) {
        if (!canPost(context)) return
        val intent = Intent(context, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            .putExtra(PendingLinks.EXTRA_OPEN, open)
        val pi = PendingIntent.getActivity(context, id, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(context, channel)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setContentIntent(pi)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .build()
        try { NotificationManagerCompat.from(context).notify(id, n) } catch (e: SecurityException) { }
    }

    /** Fetch new notices and show them; also the monthly summary when a month has ended. */
    suspend fun check(context: Context, signedIn: SpinUsClient? = null) = lock.withLock {
        val app = context.applicationContext
        channels(app)
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        monthlySummary(app)
        val client = signedIn ?: run {
            val saved = try { AuthStore(app).load() } catch (e: Exception) { null } ?: return@withLock
            SpinUsClient(http = NetClients.http).also {
                it.restoreSession(saved.serverUrl, saved.token, saved.userId, saved.userName, saved.isAdmin)
            }
        }
        val last = prefs.getLong(KEY_LAST, -1L)
        val (items, latest) = try { client.getNotifications(last) } catch (e: Exception) { return@withLock }
        for (n in items) {
            val channel = if (n.kind.startsWith("game")) CH_GAMES else CH_SOCIAL
            val open = if (n.gameId != null) "game:${n.gameId}" else "friends"
            post(app, 1000 + (n.id % 100_000).toInt(), channel, n.title, n.body, open)
        }
        prefs.edit().putLong(KEY_LAST, latest).apply()
    }

    /** At the start of a month: last month's minutes, plays, top artist and top song. */
    private fun monthlySummary(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val zone = ZoneId.systemDefault()
        val now = YearMonth.now(zone)
        val seen = prefs.getString(KEY_MONTH, null)
        if (seen == null) {
            // First run: start counting from this month.
            prefs.edit().putString(KEY_MONTH, now.toString()).apply()
            return
        }
        if (seen == now.toString()) return
        prefs.edit().putString(KEY_MONTH, now.toString()).apply()
        val month = now.minusMonths(1)
        val entries = try { PlayLog(File(context.filesDir, "playlog")).getEntries() } catch (e: Exception) { return }
        val inMonth = entries.filter { YearMonth.from(Instant.ofEpochMilli(it.timeMs).atZone(zone)) == month }
        if (inMonth.isEmpty()) return
        val minutes = inMonth.sumOf { it.durationMs } / 60_000
        val topArtist = inMonth.groupingBy { it.artist }.eachCount().maxByOrNull { it.value }?.key
        val topSong = inMonth.groupBy { it.trackId }.maxByOrNull { it.value.size }?.value?.first()
        val name = month.month.getDisplayName(TextStyle.FULL, Locale.getDefault())
        val time = if (minutes >= 60) "${minutes / 60}h ${minutes % 60}m" else "${minutes}m"
        val body = buildString {
            append("$time · ${inMonth.size} plays")
            if (!topArtist.isNullOrBlank()) append("\nTop artist: $topArtist")
            if (topSong != null) append("\nTop song: ${topSong.title} · ${topSong.artist}")
        }
        post(context, 900, CH_STATS, "Your $name in music 🎧", body, "stats")
    }
}

/** The every-15-minutes background check. */
class NoticeWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        Notifier.check(applicationContext)
        return Result.success()
    }
}
