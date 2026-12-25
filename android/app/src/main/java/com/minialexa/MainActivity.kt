package com.minialexa

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.minialexa.bridge.AlexaRuntime
import com.minialexa.link.LinkForegroundService
import com.minialexa.media.SessionListener
import com.minialexa.notes.LiveNotesScreen
import com.minialexa.system.ShizukuBridge
import com.minialexa.vision.AlexaAccessibilityService
import com.minialexa.voice.AlexaForegroundService
import com.minialexa.voice.SpeakerSetup
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.common.InputImage
import java.lang.ref.WeakReference

class MainActivity : ComponentActivity() {
    companion object { const val OPEN_SETUP = "com.minialexa.OPEN_SETUP" }

    private lateinit var runtime: AlexaRuntime
    private lateinit var speakerSetup: SpeakerSetup
    private var speech: SpeechRecognizer? = null
    private var resumeTick by mutableIntStateOf(0)
    private var setupRequests by mutableIntStateOf(0)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (intent.getBooleanExtra(OPEN_SETUP, false)) setupRequests++
        runtime = AlexaRuntime.get(this)
        speakerSetup = SpeakerSetup(this, runtime)
        runtime.reminderEvent("restore")
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(
                primary = Color(0xFF7DE0F4), background = Color(0xFF111820),
                surface = Color(0xFF16202B), onSurface = Color(0xFFE2EEF4),
            )) { Surface(modifier = Modifier.fillMaxSize()) { Dashboard(runtime, resumeTick) } }
        }
    }

    override fun onResume() {
        super.onResume()
        runtime.activity = WeakReference(this)
        LinkForegroundService.ensureRunning(this)
        resumeTick++
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        runtime.link.userActive()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.getBooleanExtra(OPEN_SETUP, false)) setupRequests++
    }

    override fun onPause() {
        if (runtime.activity.get() === this) runtime.activity.clear()
        super.onPause()
    }

    override fun onDestroy() {
        speech?.destroy()
        speakerSetup.close()
        super.onDestroy()
    }

    private fun settings(action: String, appSpecific: Boolean = false) {
        val intent = Intent(action)
        if (appSpecific) intent.data = Uri.parse("package:$packageName")
        runCatching { startActivity(intent) }.onFailure { runtime.status("That settings screen is unavailable.") }
    }

    private fun voice(wake: Boolean = false) {
        val service = Intent(this, AlexaForegroundService::class.java).apply {
            if (wake) action = AlexaForegroundService.WAKE
        }
        runCatching { ContextCompat.startForegroundService(this, service) }
            .onFailure { runtime.status("Grant microphone permission and start voice while Kestrel Desk is visible.") }
    }

    private fun offlineDictation() {
        if (runtime.state.value.speakerLocked || !runtime.state.value.wakeEnabled) {
            runtime.status("Use the continuous microphone for owner verification or type the command.")
            return
        }
        if (Build.VERSION.SDK_INT < 31 || !SpeechRecognizer.isOnDeviceRecognitionAvailable(this)) {
            runtime.status("This device has no available offline Android speech recognizer.")
            return
        }
        stopService(Intent(this, AlexaForegroundService::class.java))
        speech?.destroy()
        val recognizer = SpeechRecognizer.createOnDeviceSpeechRecognizer(this)
        speech = recognizer
        recognizer.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) { runtime.status("Listening for one command") }
            override fun onResults(results: Bundle?) {
                val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
                if (!text.isNullOrBlank()) runtime.submit(text, "voice") else runtime.status("No command heard.")
            }
            override fun onError(error: Int) { runtime.status("Offline recognition could not capture a command ($error).") }
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        recognizer.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true))
    }

    private fun hasPermission(permission: String) =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    private fun hasAccessibility(): Boolean {
        if (AlexaAccessibilityService.instance != null) return true
        val enabled = Settings.Secure.getString(contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        return enabled.contains(ComponentName(this, AlexaAccessibilityService::class.java).flattenToString())
    }

    private fun hasMediaAccess(): Boolean {
        val enabled = Settings.Secure.getString(contentResolver, "enabled_notification_listeners").orEmpty()
        return enabled.contains(ComponentName(this, SessionListener::class.java).flattenToString())
    }

    private fun hasExactAlarms(): Boolean =
        Build.VERSION.SDK_INT < 31 || getSystemService(AlarmManager::class.java)?.canScheduleExactAlarms() == true

    @Composable
    private fun SetupStep(title: String, detail: String, granted: Boolean, onAction: () -> Unit) {
        Card(
            colors = CardDefaults.cardColors(containerColor = Color(0xFF1B2734)),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f).padding(end = 8.dp)) {
                    Text(if (granted) "✓ $title" else "• $title", style = MaterialTheme.typography.titleSmall,
                        color = if (granted) Color(0xFF1EF0AC) else MaterialTheme.colorScheme.onSurface)
                    Text(detail, style = MaterialTheme.typography.bodySmall, color = Color(0xFF9DB4C4))
                }
                if (granted) {
                    Text("Ready", color = Color(0xFF1EF0AC), style = MaterialTheme.typography.labelMedium)
                } else {
                    OutlinedButton(onClick = onAction, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)) {
                        Text("Enable", maxLines = 1)
                    }
                }
            }
        }
    }

    @Composable
    private fun LinkSetup(runtime: AlexaRuntime) {
        val state by runtime.link.state.collectAsState()
        var invitation by remember { mutableStateOf("") }
        fun pair(text: String) {
            runtime.link.pair(text) { runOnUiThread { LinkForegroundService.ensureRunning(this) } }
        }
        val scan = rememberLauncherForActivityResult(ActivityResultContracts.TakePicturePreview()) { photo ->
            if (photo != null) {
                val scanner = BarcodeScanning.getClient()
                scanner.process(InputImage.fromBitmap(photo, 0)).addOnCompleteListener { task ->
                    scanner.close()
                    val uri = if (task.isSuccessful) task.result.firstNotNullOfOrNull {
                        it.rawValue?.takeIf { value -> value.startsWith("kestrel://pair?") }
                    } else null
                    if (uri == null) runtime.status("No Kestrel pairing QR found. Try a closer photo or paste the invitation.")
                    else pair(uri)
                }
            }
        }
        val cameraPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { allowed ->
            if (allowed) runCatching { scan.launch(null) }.onFailure { runtime.status("The camera is unavailable.") }
        }
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Kestrel Link", style = MaterialTheme.typography.titleMedium)
                if (Build.VERSION.SDK_INT < 29) {
                    Text("Device linking requires Android 10 or later.")
                    return@Column
                }
                if (state.detail.isNotEmpty()) Text(state.detail, style = MaterialTheme.typography.bodySmall)
                for (peer in state.devices) {
                    var mesh by remember(peer.id, peer.mesh) { mutableStateOf(peer.mesh.orEmpty()) }
                    var alias by remember(peer.id, peer.name) { mutableStateOf(peer.name) }
                    var confirmUnpair by remember(peer.id) { mutableStateOf(false) }
                    val path = state.paths[peer.id]
                    Text("${peer.name} · " + when {
                        state.paused -> "Paused"
                        path != null -> "Connected ($path)"
                        else -> "Offline"
                    })
                    OutlinedTextField(value = mesh, onValueChange = { mesh = it }, label = { Text("Mesh host or IP") },
                        modifier = Modifier.fillMaxWidth(), singleLine = true)
                    OutlinedTextField(value = alias, onValueChange = { alias = it.take(64) }, label = { Text("Device name") },
                        modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = {
                            runtime.link.setMesh(peer, mesh)
                            runtime.link.rename(peer, alias)
                        }) { Text("Save device") }
                        OutlinedButton(onClick = {
                            if (confirmUnpair) runtime.forgetLinkedDevice(peer) else confirmUnpair = true
                        }) { Text(if (confirmUnpair) "Confirm unpair" else "Unpair") }
                    }
                }
                if (state.devices.isNotEmpty() || state.paused) {
                    OutlinedButton(onClick = { runtime.pauseDeviceLink(!state.paused) }) {
                        Text(if (state.paused) "Resume link" else "Pause link")
                    }
                    if (!state.paused && state.devices.size == 1) {
                        OutlinedButton(onClick = { runtime.submit("Send what I copied to my laptop") }) { Text("Send clipboard") }
                    }
                }
                if (state.devices.isNotEmpty()) {
                    val controls = mapOf("app opening" to setOf("OPEN_APP"), "screen locking" to setOf("LOCK_SCREEN"),
                        "clipboard, links and notes" to setOf("CLIPBOARD_PUSH", "LINK_PUSH", "NOTE_PUSH"))
                    for ((label, group) in controls) {
                        val enabled = state.capabilities.containsAll(group)
                        OutlinedButton(onClick = { runtime.link.toggleCapabilities(group) }) {
                            Text(if (enabled) "Block remote $label" else "Allow remote $label")
                        }
                    }
                    OutlinedButton(onClick = { settings(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS) }) {
                        Text("Battery optimization settings")
                    }
                }
                if (!state.paused) {
                    OutlinedTextField(value = invitation, onValueChange = { invitation = it.take(2048) },
                        label = { Text("Pairing invitation") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(enabled = invitation.isNotBlank() && !state.pairing, onClick = {
                            pair(invitation)
                            invitation = ""
                        }) { Text("Pair laptop") }
                        OutlinedButton(enabled = !state.pairing, onClick = {
                            if (hasPermission(Manifest.permission.CAMERA)) {
                                runCatching { scan.launch(null) }.onFailure { runtime.status("The camera is unavailable.") }
                            } else cameraPermission.launch(Manifest.permission.CAMERA)
                        }) { Text("Scan QR") }
                    }
                }
            }
        }
    }

    @Composable
    private fun Dashboard(runtime: AlexaRuntime, refreshKey: Int) {
        val state by runtime.state.collectAsState()
        var command by remember { mutableStateOf("") }
        val voicePermissions = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            resumeTick++
            if (hasPermission(Manifest.permission.RECORD_AUDIO)) voice()
        }
        val extrasPermissions = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            resumeTick++
        }
        val micOk = remember(refreshKey) { hasPermission(Manifest.permission.RECORD_AUDIO) }
        val overlayOk = remember(refreshKey) { Settings.canDrawOverlays(this) }
        val a11yOk = remember(refreshKey) { hasAccessibility() }
        val writeOk = remember(refreshKey) { Settings.System.canWrite(this) }
        val alarmOk = remember(refreshKey) { hasExactAlarms() }
        val notificationsOk = remember(refreshKey) {
            getSystemService(NotificationManager::class.java).areNotificationsEnabled()
        }
        val mediaOk = remember(refreshKey) { hasMediaAccess() }
        val extrasOk = remember(refreshKey) {
            hasPermission(Manifest.permission.CAMERA) &&
                hasPermission(Manifest.permission.CALL_PHONE) &&
                (Build.VERSION.SDK_INT < 31 || hasPermission(Manifest.permission.BLUETOOTH_CONNECT))
        }
        val dndOk = remember(refreshKey) {
            getSystemService(NotificationManager::class.java)?.isNotificationPolicyAccessGranted == true
        }
        val shizukuRunning = remember(refreshKey) { ShizukuBridge.isRunning() }
        val shizukuOk = remember(refreshKey) { ShizukuBridge.isAuthorized() }
        val coreReady = micOk && overlayOk && a11yOk
        var setup by remember { mutableStateOf(!coreReady) }
        var wakeDraft by remember(state.wakeWord) { mutableStateOf(state.wakeWord) }
        var wakeSavedNote by remember { mutableStateOf("") }
        LaunchedEffect(setupRequests) { if (setupRequests > 0) setup = true }
        val readyCount = listOf(micOk, overlayOk, a11yOk, writeOk, alarmOk, mediaOk, dndOk, extrasOk, shizukuOk).count { it }

        Column(
            modifier = Modifier.fillMaxSize().safeDrawingPadding().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text("Kestrel Desk", style = MaterialTheme.typography.headlineLarge)
            Text("Version 1.02", color = MaterialTheme.colorScheme.primary)
            Text(state.status)
            if (state.privateOutput.isNotBlank()) Text(state.privateOutput)
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        if (state.listening) stopService(Intent(this@MainActivity, AlexaForegroundService::class.java))
                        else voicePermissions.launch(buildList {
                            add(Manifest.permission.RECORD_AUDIO)
                            if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
                        }.toTypedArray())
                    },
                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
                ) { Text(if (state.listening) "Stop voice" else "Start voice", maxLines = 1, overflow = TextOverflow.Ellipsis) }
                OutlinedButton(
                    onClick = { if (state.listening) voice(wake = true) else offlineDictation() },
                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
                ) { Text(if (state.listening) "Talk" else "One-shot mic", maxLines = 1, overflow = TextOverflow.Ellipsis) }
                OutlinedButton(
                    onClick = { setup = !setup },
                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
                ) { Text("Setup $readyCount/9", maxLines = 1, overflow = TextOverflow.Ellipsis) }
            }
            if (setup) {
                Text(
                    if (coreReady) "Core permissions are ready. Optional permissions below:"
                    else "Complete the 3 core steps below for wake ring, voice, and screen pointing:",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary,
                )
                SetupStep("1. Microphone", "Required for continuous wake word, voice commands, and live notes.", micOk) {
                    voicePermissions.launch(buildList {
                        add(Manifest.permission.RECORD_AUDIO)
                        if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
                    }.toTypedArray())
                }
                SetupStep("2. Floating Wake Ring & Pointer", "Lets Kestrel pop up over other apps and point at buttons on screen.", overlayOk) {
                    settings(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, true)
                }
                SetupStep("3. Screen Control (Accessibility)", "Enables finding/clicking screen items, scrolling, typing, and lock/screenshot.", a11yOk) {
                    settings(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                }
                Card(modifier = Modifier.fillMaxWidth()) {
                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Wake Word", style = MaterialTheme.typography.titleMedium)
                        Text(
                            "Use a correctly spelled English word or phrase (default: hey kestrel).",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            OutlinedTextField(
                                value = wakeDraft,
                                onValueChange = { wakeDraft = it; wakeSavedNote = "" },
                                label = { Text("Wake word") },
                                placeholder = { Text("hey kestrel") },
                                modifier = Modifier.weight(1f),
                                singleLine = true,
                            )
                            Button(
                                onClick = {
                                    val saved = runtime.setWakeWord(wakeDraft)
                                    wakeDraft = saved
                                    wakeSavedNote = "Saved wake word: $saved"
                                },
                                enabled = wakeDraft.isNotBlank(),
                            ) { Text("Save") }
                        }
                        if (wakeSavedNote.isNotBlank()) {
                            Text(wakeSavedNote, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.primary)
                        }
                    }
                }
                speakerSetup.Content(state.voiceprintPresent, state.speakerLocked)
                LinkSetup(runtime)
                SetupStep("Notifications", "Shows reminders and timer alerts when Kestrel Desk is in the background.", notificationsOk) {
                    startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
                }
                SetupStep("Brightness Control (Optional)", "Allows voice commands to raise or lower screen brightness.", writeOk) {
                    settings(Settings.ACTION_MANAGE_WRITE_SETTINGS, true)
                }
                if (Build.VERSION.SDK_INT >= 31) {
                    SetupStep("Exact Alarms (Optional)", "Helps reminders and timers fire on time when the screen is off.", alarmOk) {
                        settings(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM, true)
                    }
                }
                SetupStep("Media Control (Optional)", "Allows play, pause, next, and previous track across media apps.", mediaOk) {
                    settings(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
                }
                SetupStep("Do Not Disturb (Optional)", "Allows toggling Do Not Disturb directly without opening Settings.", dndOk) {
                    settings(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)
                }
                SetupStep("Phone, Bluetooth, Torch & Termux", "Lets Kestrel place confirmed calls, toggle flashlight, check Bluetooth, and run Termux.", extrasOk) {
                    extrasPermissions.launch(buildList {
                        add(Manifest.permission.CAMERA)
                        add(Manifest.permission.CALL_PHONE)
                        if (Build.VERSION.SDK_INT >= 31) add(Manifest.permission.BLUETOOTH_CONNECT)
                        add("com.termux.permission.RUN_COMMAND")
                    }.toTypedArray())
                }
                SetupStep(
                    "Shizuku Power Control (No Root)",
                    if (shizukuRunning) "Shizuku service detected. Grant access for silent Wi-Fi/BT, closing apps, Night Light & Battery Saver."
                    else "Install & start Shizuku (via Wireless Debugging) for silent Wi-Fi/BT, closing apps, Night Light & Battery Saver.",
                    shizukuOk,
                ) {
                    if (shizukuRunning) {
                        ShizukuBridge.requestPermission()
                        resumeTick++
                    } else {
                        val launch = packageManager.getLaunchIntentForPackage("moe.shizuku.privileged.api")
                        if (launch != null) startActivity(launch)
                        else startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://shizuku.rikka.app/")))
                    }
                }
            }
            OutlinedTextField(
                value = command,
                onValueChange = { command = it },
                label = { Text("Type a command") },
                placeholder = { Text("Try: what time is it, battery status, open chrome") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
            Button(onClick = { runtime.submit(command); command = "" }, enabled = command.isNotBlank()) { Text("Run command") }
            if (state.confirmation) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { runtime.submit("yes") }) { Text("Confirm") }
                OutlinedButton(onClick = { runtime.submit("cancel") }) { Text("Cancel") }
            }
            state.turns.asReversed().take(12).forEach { turn ->
                Text(turn.command, style = MaterialTheme.typography.titleSmall)
                Text(turn.response)
            }
            LiveNotesScreen(runtime, state.meeting, state.preview)
        }
    }
}
