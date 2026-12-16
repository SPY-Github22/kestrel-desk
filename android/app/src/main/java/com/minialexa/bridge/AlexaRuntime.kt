package com.minialexa.bridge

import android.app.Activity
import android.app.KeyguardManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.util.Base64
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.minialexa.MainActivity
import com.minialexa.notes.NoteStorage
import com.minialexa.system.AndroidReminders
import com.minialexa.ui.AlexaOverlay
import com.minialexa.voice.AlexaForegroundService
import com.minialexa.voice.AndroidTts
import com.minialexa.voice.AndroidSpeakerVerifier
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.lang.ref.WeakReference
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicLong

class AlexaRuntime private constructor(val context: Context) {
    data class Turn(val command: String, val response: String)
    data class State(
        val status: String = "Voice is stopped",
        val listening: Boolean = false,
        val meeting: Boolean = false,
        val preview: String = "",
        val turns: List<Turn> = emptyList(),
        val confirmation: Boolean = false,
        val clarification: Boolean = false,
        val followUpId: Long = 0,
        val privateOutput: String = "",
        val wakeEnabled: Boolean = true,
        val speakerLocked: Boolean = false,
        val voiceprintPresent: Boolean = false,
        val wakeWord: String = DEFAULT_WAKE_WORD,
    )

    private val prefs = context.getSharedPreferences("kestrel_prefs", Context.MODE_PRIVATE)
    internal val speaker = AndroidSpeakerVerifier(context)
    private val voiceEpoch = AtomicLong()
    private val _state = MutableStateFlow(
        State(
            speakerLocked = speaker.locked,
            voiceprintPresent = speaker.enrolled,
            wakeWord = normalizeWakeWord(prefs.getString("wake_word", DEFAULT_WAKE_WORD)),
        )
    )
    val state = _state.asStateFlow()
    private val executor = Executors.newSingleThreadExecutor()
    private val reminderExecutor = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    val notes = NoteStorage(File(context.filesDir, "AlexaNotes"))
    val overlay = AlexaOverlay(context)
    @Volatile var activity = WeakReference<Activity>(null)
    private val tts by lazy { AndroidTts(context) }

    init {
        main.post { tts }
    }
    private val platform = KotlinPlatformAdapter(this)
    private val python: PyObject by lazy {
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        Python.getInstance().getModule("src.core.android_bridge").also {
            val appNames = platform.appNames()
            it.callAttr("initialize", platform, context.filesDir.absolutePath, JSONArray(appNames).toString(), state.value.wakeWord)
        }
    }

    fun submit(command: String, source: String = "typed", verifiedEpoch: Long? = null) {
        if (command.isBlank() || source == "voice" && !voiceAllowed(verifiedEpoch)) return
        executor.execute {
            if (source == "voice" && !voiceAllowed(verifiedEpoch)) return@execute
            try {
                phase("PROCESSING")
                val result = JSONObject(python.callAttr("process_json", command, source).toString())
                val confirmation = result.optBoolean("confirmation_required")
                val message = result.optString("message") +
                    if (confirmation && speaker.locked) " Say yes, go ahead, or no, cancel." else ""
                val privateResult = result.optBoolean("speak", true).not()
                main.post {
                    if (!privateResult && source in setOf("voice", "typed", "text")) tts.speak(message)
                    update {
                        it.copy(
                            turns = if (privateResult) it.turns else (it.turns + Turn(command, message)).takeLast(30),
                            status = if (privateResult) "Result ready" else message,
                            confirmation = confirmation,
                            clarification = result.optBoolean("clarification_required"),
                            followUpId = it.followUpId + 1,
                            privateOutput = if (privateResult) message else "",
                        )
                    }
                    overlay.phase("RESPONDING", state.value.status)
                }
            } catch (_: Exception) {
                status("Could not initialize or run the Android command.")
                phase("ERROR")
            }
        }
    }

    fun notesAudio(transcript: String, generation: Long, verifiedEpoch: Long?) {
        executor.execute {
            if (!notes.active || notes.generation != generation) return@execute
            try {
                val operation = if (verifiedEpoch != null && voiceAllowed(verifiedEpoch)) "append" else "append_untrusted"
                val formatted = JSONObject(python.callAttr("notes_json", operation, transcript).toString())
                val lines = formatted.getJSONArray("lines")
                notes.append(List(lines.length()) { lines.getString(it) })
                update { it.copy(preview = notes.snapshot()) }
                if (formatted.optBoolean("pause_voice")) {
                    val saved = finishNotes()
                    status("$saved ${pauseVoice()}")
                    phase("RESPONDING")
                } else if (formatted.optBoolean("stop")) {
                    status(finishNotes())
                    phase("RESPONDING")
                }
            } catch (_: Exception) {
                status("Could not write the latest notes. The recovery file is still available.")
            }
        }
    }

    fun startNotes(): String {
        if (notes.active) return "A live notes session is already active."
        val header = JSONObject(python.callAttr("notes_json", "start").toString()).getString("header")
        notes.start(header)
        update { it.copy(meeting = true, preview = notes.snapshot()) }
        return "Taking live discussion notes."
    }

    fun finishNotes(): String {
        if (!notes.active) return "No live notes session is active."
        val result = JSONObject(python.callAttr("notes_json", "finish", "", notes.elapsedSeconds()).toString())
        val file = notes.finish(result.getString("footer"))
        update { it.copy(meeting = false, preview = file?.readText().orEmpty()) }
        return "Saved ${result.getJSONObject("stats").getInt("pointers")} pointers to your notes."
    }

    fun stopNotesAfterVoice(generation: Long) {
        executor.execute {
            if (notes.active && notes.generation == generation) {
                runCatching { status(finishNotes()); phase("RESPONDING") }
                    .onFailure { status("Live notes kept their recovery copy.") }
            }
        }
    }

    fun status(text: String) {
        update { it.copy(status = text) }
    }
    fun listening(enabled: Boolean) { update { it.copy(listening = enabled) } }
    fun wakeEnabled(enabled: Boolean) {
        invalidateVoice()
        update { it.copy(wakeEnabled = enabled) }
    }
    fun pauseVoice(): String {
        wakeEnabled(false)
        context.stopService(Intent(context, AlexaForegroundService::class.java))
        return "Voice is paused for everyone. Use the Quick Settings tile or Start voice to resume."
    }
    fun changeSpeakerLock(locked: Boolean): Pair<Boolean, String> {
        val result = speaker.setLocked(locked)
        if (result.first) {
            voiceEpoch.incrementAndGet()
            update { it.copy(speakerLocked = locked, voiceprintPresent = speaker.enrolled) }
        }
        return result
    }
    fun invalidateVoice() { voiceEpoch.incrementAndGet() }
    fun currentVoiceEpoch(): Long = voiceEpoch.get()
    private fun voiceAllowed(epoch: Long?): Boolean =
        state.value.wakeEnabled && (epoch == voiceEpoch.get() || epoch == null && !speaker.locked)

    fun authorizeAudio(pcm: ShortArray, epoch: Long): Boolean =
        voiceAllowed(epoch) && (!speaker.locked || speaker.verify(pcm)) && voiceAllowed(epoch)

    fun importVoiceprint(uri: android.net.Uri, finished: (String) -> Unit) {
        executor.execute {
            val message = runCatching {
                check(!speaker.enrolled) { "An owner voiceprint already exists." }
                val contents = context.contentResolver.openInputStream(uri)?.use {
                    val buffer = java.io.ByteArrayOutputStream()
                    val chunk = ByteArray(8192)
                    while (true) {
                        val count = it.read(chunk)
                        if (count < 0) break
                        require(buffer.size() + count <= AndroidSpeakerVerifier.MAX_PROFILE_BYTES) { "The voiceprint is too large." }
                        buffer.write(chunk, 0, count)
                    }
                    buffer.toByteArray()
                } ?: error("Could not open the selected voiceprint.")
                val data = python.callAttr("decode_voiceprint", Base64.encodeToString(contents, Base64.NO_WRAP)).toString()
                speaker.save(JSONObject(data))
                update { it.copy(voiceprintPresent = true) }
                "Owner voiceprint imported."
            }.getOrElse { "The voiceprint could not be imported. Check the file and installed speaker model." }
            main.post { finished(message) }
        }
    }

    internal fun publishVoiceprint() { update { it.copy(voiceprintPresent = speaker.enrolled) } }
    fun phase(phase: String) = main.post { overlay.phase(phase, state.value.status) }
    fun speaking(): Boolean = tts.speaking

    fun reminderEvent(event: String, finished: () -> Unit = {}) {
        reminderExecutor.execute {
            try {
                val outcome = JSONObject(python.callAttr("reminder_event_json", event).toString())
                val reminders = AndroidReminders(context)
                reminders.restore(outcome.getJSONArray("pending"))
                reminders.notifyDue(this, outcome.getJSONArray("due"), event == "boot")
            } catch (_: Exception) {
                status("Could not restore or deliver local reminders.")
            } finally {
                finished()
            }
        }
    }

    fun announceReminder(message: String) {
        main.post {
            val current = state.value
            if (current.listening && current.wakeEnabled && !current.meeting &&
                !current.confirmation && !current.clarification &&
                context.getSystemService(PowerManager::class.java).isInteractive &&
                !context.getSystemService(KeyguardManager::class.java).isDeviceLocked &&
                context.getSystemService(AudioManager::class.java).mode == AudioManager.MODE_NORMAL && !tts.speaking
            ) tts.speak(message)
        }
    }

    fun open(intent: Intent, instruction: String): Boolean {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val displayed = activity.get()?.takeUnless { it.isFinishing || it.isDestroyed }
        if (displayed != null) {
            val resolves = intent.resolveActivity(context.packageManager) != null || intent.component != null
            if (!resolves) return false
            main.post { runCatching { displayed.startActivity(intent) }.onFailure { status(instruction) } }
            return true
        }
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("actions", "Requested actions", NotificationManager.IMPORTANCE_DEFAULT))
        val tap = PendingIntent.getActivity(context, intent.hashCode(), intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        if (!NotificationManagerCompat.from(context).areNotificationsEnabled()) return false
        manager.notify(
            intent.hashCode(),
            NotificationCompat.Builder(context, "actions")
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Kestrel Desk")
                .setContentText(instruction).setContentIntent(tap).setAutoCancel(true).build(),
        )
        return true
    }

    fun setWakeWord(raw: String): String {
        val normalized = normalizeWakeWord(raw)
        prefs.edit().putString("wake_word", normalized).apply()
        val wasListening = state.value.listening
        update { it.copy(wakeWord = normalized) }
        executor.execute {
            if (Python.isStarted()) {
                runCatching { python.callAttr("set_wake_word", normalized) }
            }
        }
        if (wasListening) {
            val intent = Intent(context, AlexaForegroundService::class.java)
            context.stopService(intent)
            runCatching { context.startForegroundService(intent) }
                .onFailure { context.startService(intent) }
        }
        return normalized
    }

    fun dashboardIntent() = Intent(context, MainActivity::class.java)
    @Synchronized private fun update(transform: (State) -> State) {
        _state.value = transform(_state.value)
    }

    companion object {
        const val DEFAULT_WAKE_WORD = "hey kestrel"
        internal fun normalizeWakeWord(raw: String?): String {
            val cleaned = raw.orEmpty().trim().lowercase().split(Regex("\\s+")).filter { it.isNotBlank() }.joinToString(" ")
            return cleaned.ifBlank { DEFAULT_WAKE_WORD }
        }
        @Volatile private var instance: AlexaRuntime? = null
        fun get(context: Context): AlexaRuntime = instance ?: synchronized(this) {
            instance ?: AlexaRuntime(context.applicationContext).also { instance = it }
        }
    }
}
