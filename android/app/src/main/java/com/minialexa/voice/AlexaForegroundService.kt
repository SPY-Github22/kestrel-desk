package com.minialexa.voice

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.os.IBinder
import android.os.Handler
import android.os.Looper
import androidx.core.app.NotificationCompat
import com.minialexa.bridge.AlexaRuntime
import com.minialexa.system.AndroidTelemetry
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class AlexaForegroundService : Service() {
    @Volatile private var running = false
    private val manualWake = AtomicBoolean()
    private val stopNotes = AtomicBoolean()
    private val inputChanged = AtomicBoolean()
    private var captureThread: Thread? = null
    private var recorder: AudioRecord? = null
    private lateinit var runtime: AlexaRuntime
    private var telemetry: AndroidTelemetry? = null
    private val decodeWorker = Executors.newSingleThreadExecutor()
    private var continuity = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, id: Int): Int {
        runtime = AlexaRuntime.get(this)
        if (intent?.action == STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.action == WAKE) manualWake.set(true)
        if (running) return START_NOT_STICKY
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("voice", "Voice capture", NotificationManager.IMPORTANCE_LOW))
        val stop = PendingIntent.getService(this, 1, Intent(this, javaClass).setAction(STOP), PendingIntent.FLAG_IMMUTABLE)
        val dashboard = PendingIntent.getActivity(this, 2, runtime.dashboardIntent(), PendingIntent.FLAG_IMMUTABLE)
        try {
            startForeground(1, NotificationCompat.Builder(this, "voice")
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("Kestrel Desk").setContentText("Microphone assistant is running")
                .setContentIntent(dashboard).addAction(0, "Stop listening", stop).setOngoing(true).build())
        } catch (_: RuntimeException) {
            if (intent?.action == TILE_START) tileNeedsActivity = true
            runtime.status("Android requires a visible screen to start microphone access here.")
            stopSelf()
            return START_NOT_STICKY
        }
        running = true
        activeService = this
        if (intent?.action != WAKE) runtime.wakeEnabled(true)
        AlexaTileService.refresh(this)
        runtime.status("Starting voice models...")
        telemetry = AndroidTelemetry(this).also { it.start() }
        captureThread = Thread(::capture, "Alexa microphone").also { it.start() }
        return START_NOT_STICKY
    }

    private fun capture() {
        val whisper = WhisperEngine(this)
        offlineReady = whisper.available
        val tone = runCatching { ToneGenerator(AudioManager.STREAM_MUSIC, 25) }.getOrNull()
        var model: Model? = null
        var wake: Recognizer? = null
        val audioManager = getSystemService(AudioManager::class.java)
        val devices = object : AudioDeviceCallback() {
            override fun onAudioDevicesAdded(devices: Array<out AudioDeviceInfo>) {
                if (devices.any { it.isSource }) inputChanged.set(true)
            }
            override fun onAudioDevicesRemoved(devices: Array<out AudioDeviceInfo>) {
                if (devices.any { it.isSource }) inputChanged.set(true)
            }
        }
        try {
            val activeWakeWord = runtime.state.value.wakeWord
            val wakePhrases = buildWakePhrases(activeWakeWord)
            val wakeLabel = formatWakeLabel(activeWakeWord)
            val modelDir = prepareVosk()
            if (modelDir != null) {
                model = Model(modelDir.absolutePath)
                wake = Recognizer(model, SAMPLE_RATE.toFloat(), buildWakeGrammarJson(wakePhrases))
            }
            if (!offlineReady) {
                val detail = whisper.errorDetail?.let { " ($it)" }.orEmpty()
                runtime.status("The Whisper model is unavailable$detail. Use on-device dictation or the command bar.")
                stopSelf()
                return
            }
            runtime.listening(true)
            runtime.status(if (wake == null) "Ready for push-to-talk" else "Listening for $wakeLabel")
            audioManager.registerAudioDeviceCallback(devices, Handler(Looper.getMainLooper()))
            val watchdog = ZeroPcmWatchdog()
            val meeting = AudioSegments(pauseSeconds = 1.1, limitSeconds = 12, includeSilence = false)
            val command = AudioSegments(pauseSeconds = 0.8, limitSeconds = 5, includeSilence = true)
            val buffer = ShortArray(4000)
            var recording = false
            var wasMeeting = false
            var notesGeneration = -1L
            var notesPaused = false
            var armedConfirmation = -1L
            var commandEpoch = -1L
            while (running) {
                if (inputChanged.getAndSet(false)) closeRecorder()
                val generation = runtime.notes.generation
                if (notesGeneration != generation) {
                    notesGeneration = generation
                    notesPaused = false
                }
                if (stopNotes.getAndSet(false)) {
                    decodeNotes(meeting.finish(), whisper, generation)
                    notesPaused = true
                    decodeWorker.execute { runtime.stopNotesAfterVoice(generation) }
                }
                if (recorder == null) recorder = openRecorder()
                val count = recorder?.read(buffer, 0, buffer.size) ?: -1
                if (count <= 0) {
                    closeRecorder()
                    if (running) Thread.sleep(300)
                    continue
                }
                val frame = buffer.copyOf(count)
                if (watchdog.shouldRebind(frame)) {
                    closeRecorder()
                    if (running) Thread.sleep(300)
                    continue
                }
                val inMeeting = runtime.notes.active
                if (inMeeting) {
                    if (!wasMeeting) {
                        recording = false
                        command.finish()
                        decodeWorker.execute { continuity = "" }
                        runtime.phase("LISTENING")
                    }
                    wasMeeting = true
                    if (!notesPaused) meeting.accept(frame)?.let { decodeNotes(it, whisper, generation) }
                    continue
                }
                if (wasMeeting) meeting.finish()
                wasMeeting = false
                val state = runtime.state.value
                if (!state.wakeEnabled) {
                    if (recording) {
                        recording = false
                        command.finish()
                    }
                    manualWake.set(false)
                    continue
                }
                if (!recording) {
                    if (runtime.speaking()) continue
                    val followUp = state.confirmation || state.clarification
                    val confirm = followUp && armedConfirmation != state.followUpId
                    if (confirm) armedConfirmation = state.followUpId
                    val manual = manualWake.getAndSet(false)
                    val detected = !manual && !confirm && detectWake(wake, frame, wakePhrases)
                    if (detected && !runtime.link.shouldAnswerWake(kotlin.math.sqrt(frame.sumOf {
                        it.toDouble() * it.toDouble()
                    } / frame.size))) {
                        wake?.reset()
                        continue
                    }
                    val awake = manual || confirm || detected
                    if (awake) {
                        recording = true
                        commandEpoch = runtime.currentVoiceEpoch()
                        command.finish()
                        wake?.reset()
                        runtime.phase("LISTENING")
                        if (!confirm) tone?.startTone(ToneGenerator.TONE_PROP_BEEP, 80)
                    }
                } else {
                    command.accept(frame)?.let { pcm ->
                        val epoch = commandEpoch
                        recording = false
                        decodeWorker.execute {
                            if (!running || !runtime.authorizeAudio(pcm, epoch)) {
                                runtime.phase("IDLE")
                                return@execute
                            }
                            runtime.phase("PROCESSING")
                            val raw = if (pcm.isEmpty()) "" else whisper.transcribe(pcm, "")
                            val text = raw.replace(Regex("\\[[^\\]]*\\]|\\([^)]*\\)"), "").trim()
                            if (text.isNotBlank()) {
                                runtime.submit(text, "voice", epoch)
                            } else {
                                runtime.phase("IDLE")
                                runtime.status(if (wake == null) "Ready for push-to-talk" else "Listening for $wakeLabel")
                            }
                        }
                    }
                }
            }
            if (wasMeeting) decodeNotes(meeting.finish(), whisper, notesGeneration)
        } catch (err: Throwable) {
            if (running) runtime.status("Voice failed: ${err.javaClass.simpleName}: ${err.message ?: "microphone error"}")
        } finally {
            closeRecorder()
            audioManager.unregisterAudioDeviceCallback(devices)
            wake?.close()
            model?.close()
            tone?.release()
            val generation = runtime.notes.generation
            decodeWorker.execute {
                whisper.close()
                runtime.stopNotesAfterVoice(generation)
            }
            decodeWorker.shutdown()
            if (activeService === this) {
                offlineReady = false
                activeService = null
            }
            runtime.listening(false)
            runtime.phase("IDLE")
            if (running) stopSelf()
        }
    }

    private fun decodeNotes(pcm: ShortArray, engine: WhisperEngine, generation: Long) {
        if (pcm.size < SAMPLE_RATE / 4) return
        val epoch = runtime.currentVoiceEpoch()
        decodeWorker.execute {
            val text = engine.transcribe(pcm, continuity)
            if (text.isNotBlank()) {
                val tail = if (pcm.size > 3 * SAMPLE_RATE) pcm.copyOfRange(pcm.size - 3 * SAMPLE_RATE, pcm.size) else pcm
                val allowed = runtime.authorizeAudio(tail, epoch)
                runtime.notesAudio(text, generation, if (allowed) epoch else null)
                continuity = (continuity + " " + text).split(Regex("\\s+")).takeLast(25).joinToString(" ")
            }
        }
    }

    private fun detectWake(wake: Recognizer?, pcm: ShortArray, wakePhrases: Set<String>): Boolean {
        if (wake == null) return false
        val final = wake.acceptWaveForm(pcm, pcm.size)
        val json = JSONObject(if (final) wake.result else wake.partialResult)
        return json.optString(if (final) "text" else "partial").trim() in wakePhrases
    }

    private fun prepareVosk(): File? = runCatching {
        val root = File(filesDir, "models/vosk")
        if (!File(root, ".ready").exists()) {
            fun copy(path: String, out: File) {
                val children = assets.list(path).orEmpty()
                if (children.isEmpty()) {
                    out.parentFile?.mkdirs()
                    assets.open(path).use { input -> out.outputStream().use { input.copyTo(it) } }
                } else children.forEach { copy("$path/$it", File(out, it)) }
            }
            copy("vosk", root)
            File(root, ".ready").writeText("1")
        }
        root
    }.getOrNull()

    private fun openRecorder(): AudioRecord {
        val min = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        return AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION, SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 16000),
        ).apply { startRecording() }
    }

    private fun closeRecorder() {
        val current = recorder
        recorder = null
        if (current != null) {
            runCatching { current.stop() }
            current.release()
        }
    }

    override fun onDestroy() {
        telemetry?.stop()
        running = false
        if (activeService === this) runtime.invalidateVoice()
        AlexaTileService.refresh(this)
        runCatching { recorder?.stop() }
        super.onDestroy()
    }

    companion object {
        const val STOP = "com.minialexa.STOP_VOICE"
        const val WAKE = "com.minialexa.WAKE"
        const val TILE_START = "com.minialexa.TILE_START"
        private const val SAMPLE_RATE = 16000
        @Volatile var offlineReady = false
            private set
        @Volatile private var activeService: AlexaForegroundService? = null

        internal fun buildWakePhrases(wakeWord: String): Set<String> {
            val cleaned = AlexaRuntime.normalizeWakeWord(wakeWord)
            val parts = cleaned.split(" ")
            return if (parts.size >= 2 && parts.first() in setOf("hey", "hi", "ok", "okay")) {
                linkedSetOf(cleaned, parts.drop(1).joinToString(" "))
            } else {
                linkedSetOf(cleaned, "hey $cleaned")
            }
        }

        internal fun buildWakeGrammarJson(phrases: Set<String>): String =
            (phrases.toList() + "[unk]").joinToString(prefix = "[", postfix = "]", separator = ",") { token ->
                val escaped = token.replace("\\", "\\\\").replace("\"", "\\\"")
                "\"$escaped\""
            }

        internal fun formatWakeLabel(wakeWord: String): String =
            AlexaRuntime.normalizeWakeWord(wakeWord).split(" ").joinToString(" ") { word ->
                word.replaceFirstChar { it.uppercase() }
            }
        @Volatile var tileNeedsActivity = false
            private set
        val isRunning: Boolean get() = activeService?.running == true

        fun drainNotes(): Boolean {
            val service = activeService ?: return false
            if (!service.running) return false
            service.stopNotes.set(true)
            return true
        }
    }
}
