package com.minialexa.voice

import android.Manifest
import android.app.Activity
import android.app.KeyguardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.biometrics.BiometricManager
import android.hardware.biometrics.BiometricPrompt
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.CancellationSignal
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.minialexa.bridge.AlexaRuntime
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

internal class SpeakerSetup(private val activity: ComponentActivity, private val runtime: AlexaRuntime) {
    private val worker = Executors.newSingleThreadExecutor()
    private val generation = AtomicInteger()
    private val samples = mutableListOf<FloatArray>()
    private var phrase by mutableIntStateOf(-1)
    private var busy by mutableStateOf(false)
    private var biometric: CancellationSignal? = null
    private var credentialAction: (() -> Unit)? = null
    private var canImport = false
    private val credentials = activity.registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        val allowed = credentialAction
        credentialAction = null
        if (it.resultCode == Activity.RESULT_OK) allowed?.invoke()
    }
    private val chooseFile = activity.registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val allowed = canImport
        canImport = false
        if (allowed && uri != null && !runtime.speaker.enrolled) runtime.importVoiceprint(uri, runtime::status)
    }

    private fun authenticate(action: () -> Unit) {
        if (runtime.speaker.enrolled || busy) return
        if (!runtime.speaker.modelAvailable) {
            runtime.status("This APK needs the local speaker model before enrollment or import.")
            return
        }
        val keyguard = activity.getSystemService(KeyguardManager::class.java)
        if (!keyguard.isDeviceSecure) {
            runtime.status("Set a device PIN, pattern, or password before owner setup.")
            return
        }
        if (Build.VERSION.SDK_INT >= 30) {
            biometric?.cancel()
            val signal = CancellationSignal()
            biometric = signal
            try {
                BiometricPrompt.Builder(activity)
                    .setTitle("Verify the device owner")
                    .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG or
                        BiometricManager.Authenticators.DEVICE_CREDENTIAL)
                    .build().authenticate(signal, activity.mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
                        override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult?) {
                            if (!activity.isFinishing && !activity.isDestroyed && !runtime.speaker.enrolled) action()
                        }
                    })
            } catch (_: RuntimeException) {
                runtime.status("Android couldn't start owner authentication.")
            }
        } else {
            @Suppress("DEPRECATION")
            val prompt = keyguard.createConfirmDeviceCredentialIntent("Verify the device owner", null)
            if (prompt != null) {
                credentialAction = action
                credentials.launch(prompt)
            }
        }
    }

    private fun record() {
        if (phrase !in PHRASES.indices || busy) return
        busy = true
        val epoch = generation.get()
        worker.execute {
            val outcome = runCatching {
                val pcm = capture(epoch)
                SpeakerFeatures.requireEnrollmentQuality(pcm)
                runtime.speaker.embed(pcm)
            }
            activity.runOnUiThread {
                if (epoch != generation.get()) return@runOnUiThread
                outcome.onSuccess { embedding ->
                    samples.add(embedding)
                    phrase++
                    if (samples.size == PHRASES.size) {
                        val batch = samples.toList()
                        worker.execute {
                            val result = runCatching {
                                check(epoch == generation.get())
                                runtime.speaker.enroll(batch)
                            }
                            activity.runOnUiThread {
                                if (epoch != generation.get()) return@runOnUiThread
                                reset()
                                runtime.publishVoiceprint()
                                runtime.status(if (result.isSuccess) "Voiceprint locked. Say only listen to me to enable speaker lock."
                                    else "Enrollment couldn't be saved. Check that your phrases sounded consistent.")
                            }
                        }
                        return@runOnUiThread
                    }
                    runtime.status("Voice sample accepted.")
                }.onFailure { runtime.status(it.message?.take(160) ?: "Couldn't record this sample. Try again.") }
                busy = false
            }
        }
    }

    private fun capture(epoch: Int): ShortArray {
        val rate = SpeakerFeatures.RATE
        val buffer = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        require(buffer > 0) { "The microphone could not be configured." }
        val record = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, rate,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(buffer, rate))
        try {
            require(record.state == AudioRecord.STATE_INITIALIZED) { "The microphone is unavailable." }
            record.startRecording()
            val samples = ShortArray(rate * 7 / 2)
            val deadline = SystemClock.elapsedRealtime() + 4500
            var used = 0
            while (used < samples.size && SystemClock.elapsedRealtime() < deadline) {
                val keyguard = activity.getSystemService(KeyguardManager::class.java)
                require(epoch == generation.get() && runtime.activity.get() === activity && !keyguard.isDeviceLocked) {
                    "Keep Mini Alexa visible while recording."
                }
                val count = record.read(samples, used, samples.size - used, AudioRecord.READ_NON_BLOCKING)
                require(count >= 0) { "The microphone stopped responding." }
                used += count
                if (count == 0) Thread.sleep(25)
            }
            require(used == samples.size) { "The recording was incomplete." }
            return samples
        } finally {
            runCatching { record.stop() }
            record.release()
        }
    }

    private fun reset() {
        generation.incrementAndGet()
        phrase = -1
        busy = false
        samples.clear()
    }

    fun close() {
        biometric?.cancel()
        credentialAction = null
        canImport = false
        reset()
        worker.shutdownNow()
    }

    @Composable
    fun Content(enrolled: Boolean, locked: Boolean) {
        if (enrolled) {
            Text("✓ Voiceprint locked")
            if (locked) OutlinedButton(onClick = { runtime.submit("listen to everyone again") }) { Text("Unlock voices") }
            return
        }
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Owner voiceprint")
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    if (ContextCompat.checkSelfPermission(activity, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                        runtime.status("Grant microphone permission before recording your voice.")
                    } else authenticate {
                        activity.stopService(Intent(activity, AlexaForegroundService::class.java))
                        reset()
                        phrase = 0
                    }
                }) { Text("Enroll my voice") }
                OutlinedButton(onClick = { authenticate {
                    canImport = true
                    chooseFile.launch(arrayOf("*/*"))
                } }) { Text("Import voiceprint") }
            }
        }
        if (phrase >= 0) {
            val prompt = PHRASES.getOrNull(phrase)
            AlertDialog(
                onDismissRequest = { if (phrase < PHRASES.size) reset() },
                title = { Text(if (prompt != null) "Voice sample ${phrase + 1} of 5" else "Saving the voiceprint") },
                text = { Text(if (busy && prompt != null) "Speak now\n$prompt" else prompt ?: "Checking the five samples.") },
                confirmButton = { TextButton(onClick = ::record, enabled = !busy && prompt != null) { Text("Record") } },
                dismissButton = { TextButton(onClick = ::reset, enabled = phrase < PHRASES.size) { Text("Cancel") } },
            )
        }
    }

    companion object {
        private val PHRASES = listOf("Remind me to check the build", "The quick brown fox jumped over the fence",
            "Today I am working at my desk", "Please open the notes I edited this morning", "What time is it right now")
    }
}
