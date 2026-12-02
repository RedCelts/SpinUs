package com.oniel.music

import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import coil.Coil
import coil.ImageLoader
import com.oniel.music.net.NetClients
import com.oniel.music.net.Tailscale
import com.oniel.music.ui.OnielMusicApp
import com.oniel.music.ui.theme.OnielMusicTheme

class MainActivity : ComponentActivity() {
    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        com.oniel.music.ui.PendingLinks.take(intent)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Edge to edge with fully transparent status and navigation bars
        // (dark icons: the app is light-only). Must run before setContent.
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.light(Color.TRANSPARENT, Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.light(Color.TRANSPARENT, Color.TRANSPARENT)
        )
        if (android.os.Build.VERSION.SDK_INT >= 29) {
            // No grey scrim behind 3-button navigation either.
            window.isNavigationBarContrastEnforced = false
            window.isStatusBarContrastEnforced = false
        }
        CrashLog.install(this)
        com.oniel.music.ui.PendingLinks.take(intent)
        // The saved theme, read before the first frame (no flash).
        com.oniel.music.ui.theme.ThemeState.load(this)
        // Debug builds: `am start ... --ez ts_enable true` turns built-in
        // Tailscale on (used by the CI emulator smoke test).
        if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0 &&
            intent?.getBooleanExtra("ts_enable", false) == true
        ) {
            Tailscale.setEnabled(this, true)
        }
        // Built-in Tailscale (if the user turned it on), and one HTTP
        // client for images too, so artwork also loads over the tailnet.
        Tailscale.startIfEnabled(this)
        // Artwork is kept on the phone (memory + 512 MB on disk) and reused
        // regardless of the server's cache headers: image URLs carry a
        // content tag, so a changed picture gets a new URL anyway.
        Coil.setImageLoader(
            ImageLoader.Builder(this)
                .okHttpClient(NetClients.http)
                .memoryCache { coil.memory.MemoryCache.Builder(this).maxSizePercent(0.25).build() }
                .diskCache {
                    coil.disk.DiskCache.Builder()
                        .directory(cacheDir.resolve("artwork"))
                        .maxSizeBytes(512L * 1024 * 1024)
                        .build()
                }
                .respectCacheHeaders(false)
                .build()
        )
        // Debug builds: `--es demo song|cover|answered|panic|games` shows a design demo (CI screenshots).
        val demo = if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0)
            intent?.getStringExtra("demo") else null
        if (demo != null) {
            setContent { OnielMusicTheme { com.oniel.music.ui.DemoScreen(demo) } }
            return
        }
        try {
            setContent {
                OnielMusicTheme {
                    Surface(
                        modifier = Modifier.fillMaxSize(),
                        color = MaterialTheme.colorScheme.background
                    ) {
                        OnielMusicApp()
                        com.oniel.music.ui.CrashReportDialog()
                    }
                }
            }
        } catch (e: Throwable) {
            // Never let a startup failure kill the app with no explanation:
            // fall back to a plain (non-Compose) error screen.
            showStartupError(e)
        }
    }

    /** Plain Android Views only — works even when Compose itself is broken. */
    private fun showStartupError(e: Throwable) {
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            setBackgroundColor(Color.WHITE)
        }
        val title = TextView(this).apply {
            text = "SpinUs couldn't start"
            textSize = 20f
            setTextColor(Color.BLACK)
            gravity = Gravity.CENTER
        }
        val detail = TextView(this).apply {
            text = "Something went wrong while opening the app.\n\n" +
                "${e.javaClass.simpleName}: ${e.message ?: "no message"}\n\n" +
                "Try closing and reopening the app. If it keeps happening, " +
                "reinstalling usually fixes it."
            textSize = 15f
            setTextColor(Color.DKGRAY)
            gravity = Gravity.CENTER
            setPadding(0, 24, 0, 0)
        }
        layout.addView(title)
        layout.addView(detail)
        setContentView(layout)
    }
}
