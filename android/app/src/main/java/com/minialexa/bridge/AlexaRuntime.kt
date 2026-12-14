package com.minialexa.bridge

import android.app.Activity
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.minialexa.MainActivity
import com.minialexa.notes.NoteStorage
import com.minialexa.ui.AlexaOverlay
import com.minialexa.voice.AndroidTts
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.lang.ref.WeakReference
import java.util.concurrent.Executors

class AlexaRuntime private constructor(val context: Context) {
    data class Turn(val command: String, val response: String)
    data class State(
        val status: String = "Voice is stopped",
        val listening: Boolean = false,
        val meeting: Boolean = false,
        val preview: String = "",
        val turns: List<Turn> = emptyList(),
        val confirmation: Boolean = false,
        val privateOutput: String = "",
        val wakeEnabled: Boolean = true,
    )

    private val _state = MutableStateFlow(State())
    val state = _state.asStateFlow()
    private val executor = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    val notes = NoteStorage(File(context.filesDir, "AlexaNotes"))
    val overlay = AlexaOverlay(context)
    var activity = WeakReference<Activity>(null)
    private val tts by lazy { AndroidTts(context) }

    init {
        main.post { tts }
    }
    private val platform = KotlinPlatformAdapter(this)
    private val python: PyObject by lazy {
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        Python.getInstance().getModule("src.core.android_bridge").also {
            val appNames = platform.appNames()
            it.callAttr("initialize", platform, context.filesDir.absolutePath, JSONArray(appNames).toString())
        }
    }

    fun submit(command: String, source: String = "typed") {
        if (command.isBlank()) return
        executor.execute {
            try {
                phase("PROCESSING")
                val result = JSONObject(python.callAttr("process_json", command, source).toString())
                val message = result.optString("message")
                val privateResult = result.optBoolean("speak", true).not()
                update {
                    it.copy(
                        turns = if (privateResult) it.turns else (it.turns + Turn(command, message)).takeLast(30),
                        status = if (privateResult) "Result ready" else message,
                        confirmation = result.optBoolean("confirmation_required"),
                        privateOutput = if (privateResult) message else "",
                    )
                }
                phase("RESPONDING")
                if (!privateResult && source in setOf("voice", "typed", "text")) main.post { tts.speak(message) }
            } catch (_: Exception) {
                status("Could not initialize or run the Android command.")
                phase("ERROR")
            }
        }
    }

    fun notesAudio(transcript: String, generation: Long) {
        executor.execute {
            if (!notes.active || notes.generation != generation) return@execute
            try {
                val formatted = JSONObject(python.callAttr("notes_json", "append", transcript).toString())
                val lines = formatted.getJSONArray("lines")
                notes.append(List(lines.length()) { lines.getString(it) })
                update { it.copy(preview = notes.snapshot()) }
                if (formatted.optBoolean("stop")) {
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
    fun wakeEnabled(enabled: Boolean) { update { it.copy(wakeEnabled = enabled) } }
    fun phase(phase: String) = main.post { overlay.phase(phase, state.value.status) }
    fun speaking(): Boolean = tts.speaking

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
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Mini Alexa")
                .setContentText(instruction).setContentIntent(tap).setAutoCancel(true).build(),
        )
        return true
    }

    fun dashboardIntent() = Intent(context, MainActivity::class.java)
    @Synchronized private fun update(transform: (State) -> State) {
        _state.value = transform(_state.value)
    }

    companion object {
        @Volatile private var instance: AlexaRuntime? = null
        fun get(context: Context): AlexaRuntime = instance ?: synchronized(this) {
            instance ?: AlexaRuntime(context.applicationContext).also { instance = it }
        }
    }
}
