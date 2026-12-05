package com.oniel.music.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.oniel.music.R
import com.oniel.music.data.AuthStore
import com.oniel.music.data.SpinUsClient
import com.oniel.music.data.SavedAuth
import kotlinx.coroutines.launch

/**
 * First-run sign in. Server address is the SpinUs server:
 * <server-IP> (port 8484 is assumed) on the home network, or its
 * Tailscale address when away. The first sign-in on a new server creates
 * the admin account. On success the credentials are saved in AuthStore
 * and the app moves to Home.
 */
@Composable
fun LoginScreen(
    client: SpinUsClient,
    authStore: AuthStore,
    onLoggedIn: (SavedAuth) -> Unit,
    initialServer: String? = null
) {
    var serverUrl by remember { mutableStateOf(initialServer ?: "") }
    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    // Signed in with a temporary password: (address, result) until a new one is set.
    var mustChange by remember { mutableStateOf<Pair<String, com.oniel.music.data.AuthResult>?>(null) }

    suspend fun finish(address: String, result: com.oniel.music.data.AuthResult) {
        // Open the presence socket now, so friends see this user.
        try {
            client.connectPresence()
        } catch (e: Exception) {
            // Presence is best-effort; sign-in still counts.
        }
        authStore.save(
            serverUrl = address,
            token = result.token,
            userId = result.userId,
            userName = result.userName,
            isAdmin = result.isAdmin
        )
        onLoggedIn(SavedAuth(address, result.token, result.userId, result.userName, result.isAdmin))
    }

    mustChange?.let { (address, result) ->
        ChangePasswordDialog(
            client = client,
            knownCurrent = password,
            forced = true,
            onDone = {
                mustChange = null
                scope.launch { finish(address, result.copy(mustChangePassword = false)) }
            },
            onDismiss = {}
        )
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 24.dp, vertical = 32.dp)
    ) {
        Image(
            painter = painterResource(R.drawable.spinus_logo),
            contentDescription = null,
            modifier = Modifier.size(88.dp)
        )
        Spacer(modifier = Modifier.height(16.dp))
        Text(
            text = stringResource(R.string.app_name),
            style = MaterialTheme.typography.headlineLarge,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.secondary
        )
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = stringResource(R.string.login_intro),
            style = MaterialTheme.typography.bodyLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        Spacer(modifier = Modifier.height(32.dp))

        OutlinedTextField(
            value = serverUrl,
            onValueChange = { serverUrl = it; error = null },
            label = { Text(stringResource(R.string.login_server_label)) },
            placeholder = { Text(stringResource(R.string.login_server_hint)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(
                keyboardType = KeyboardType.Uri,
                imeAction = ImeAction.Next
            ),
            modifier = Modifier.fillMaxWidth()
        )
        Spacer(modifier = Modifier.height(16.dp))

        OutlinedTextField(
            value = username,
            onValueChange = { username = it; error = null },
            label = { Text(stringResource(R.string.login_username_label)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
            modifier = Modifier.fillMaxWidth()
        )
        Spacer(modifier = Modifier.height(16.dp))

        OutlinedTextField(
            value = password,
            onValueChange = { password = it; error = null },
            label = { Text(stringResource(R.string.login_password_label)) },
            singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(
                keyboardType = KeyboardType.Password,
                imeAction = ImeAction.Done
            ),
            modifier = Modifier.fillMaxWidth()
        )

        if (error != null) {
            Spacer(modifier = Modifier.height(16.dp))
            Text(
                text = error!!,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error
            )
        }

        Spacer(modifier = Modifier.height(28.dp))
        Button(
            onClick = {
                val address = serverUrl.trim().trimEnd('/')
                if (address.isBlank() || username.isBlank() || password.isBlank()) {
                    error = "Fill in the server address, username and password."
                    return@Button
                }
                busy = true
                error = null
                scope.launch {
                    try {
                        val result = client.login(address, username.trim(), password)
                        if (result.mustChangePassword) {
                            mustChange = address to result
                        } else {
                            finish(address, result)
                        }
                    } catch (e: Exception) {
                        val msg = e.message.orEmpty()
                        val code = Regex("HTTP (\\d{3})").find(msg)?.groupValues?.get(1)?.toIntOrNull()
                        error = when {
                            code == 401 -> "Wrong username or password."
                            "not a SpinUs server" in msg ->
                                "That address answered, but not as a SpinUs server (a login page or another site?). Use the SpinUs server's address."
                            code == 403 ->
                                "Blocked before it reached SpinUs (HTTP 403). If you use Cloudflare: turn off Bot Fight Mode / Browser Integrity Check for this address, and don't put Cloudflare Access in front of it."
                            code != null && code in 520..530 || code in listOf(502, 503, 504) ->
                                "The address works but can't reach SpinUs behind it (HTTP $code). Check the tunnel / nginx points to the SpinUs server (port 8484)."
                            code != null -> "The server answered with an error (HTTP $code)."
                            e is java.net.UnknownHostException -> "Can't find that address (no such name). Check the spelling."
                            e is javax.net.ssl.SSLException -> "The secure (https) connection failed: ${e.message}"
                            e is java.net.SocketTimeoutException -> "No answer from the server (timed out)."
                            else -> "Could not reach the server. Check the address and that the SpinUs server is running." +
                                (if (msg.isNotBlank()) "\n($msg)" else "")
                        }
                    } finally {
                        busy = false
                    }
                }
            },
            enabled = !busy,
            colors = ButtonDefaults.buttonColors(
                containerColor = MaterialTheme.colorScheme.primary,
                contentColor = MaterialTheme.colorScheme.onPrimary
            ),
            modifier = Modifier.fillMaxWidth()
        ) {
            if (busy) {
                CircularProgressIndicator(
                    modifier = Modifier
                        .padding(end = 8.dp)
                        .size(18.dp),
                    strokeWidth = 2.dp
                )
            }
            Text(stringResource(R.string.login_button))
        }

        Spacer(modifier = Modifier.height(24.dp))
        TailscaleCard()

        Spacer(modifier = Modifier.height(16.dp))
        Text(
            text = stringResource(R.string.login_note),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
}
