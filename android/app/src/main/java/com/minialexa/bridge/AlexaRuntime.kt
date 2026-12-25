package com.minialexa.bridge

import android.app.Activity
import android.app.KeyguardManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.ClipboardManager
import android.content.Intent
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Base64
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.minialexa.MainActivity
import com.minialexa.link.KestrelLinkClient
import com.minialexa.link.LinkForegroundService
import com.minialexa.link.LinkOperations
import com.minialexa.link.LinkedDesktop
import com.minialexa.link.linkOpId
import com.minialexa.link.linkReply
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
    internal val link by lazy { KestrelLinkClient(context, this) }
    private val linkOperations by lazy {
        LinkOperations(context, link, { actions -> python.callAttr("link_action_hash_json", actions.toString()).toString() }, ::executeLinkAction)
    }
    private data class LinkStep(val peer: LinkedDesktop?, val actions: JSONArray)
    private data class LinkApproval(val peer: LinkedDesktop?, val actions: JSONArray, val opId: String, val token: String,
        val expires: Long, val deadline: Long? = null, val remaining: List<LinkStep> = emptyList(), val outcomes: List<String> = emptyList())
    private var linkApproval: LinkApproval? = null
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
                val linked = linkCommand(command, source)
                if (linked?.optBoolean("confirmation_required") == true) python.callAttr("clear_follow_up")
                val result = linked ?: JSONObject(python.callAttr("process_json", command, source).toString())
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

    internal fun receiveLinkedOperation(peer: String, operation: String, payload: JSONObject, done: (JSONObject) -> Unit) {
        executor.execute {
            val reply = runCatching { linkOperations.receive(peer, operation, payload) }
                .getOrElse { linkReply(false, "The phone rejected an invalid linked action.") }
            done(reply)
        }
    }

    private fun executeLinkAction(action: JSONObject, peer: String, operation: String): JSONObject {
        val name = action.getString("name")
        if (name == "REMINDER_SET") {
            return JSONObject(python.callAttr("link_reminder_json", action.getString("query"), peer, operation).toString())
        }
        val args = JSONObject().put("query", action.opt("query")).put("value", action.opt("value"))
            .put("confirmed", name == "LOCK_SCREEN").put("enabled", action.optString("query") == "on")
        return JSONObject(platform.invoke(name, args.toString(), false))
    }

    private fun runLocalLinkSteps(actions: JSONArray, operation: String): JSONObject {
        val steps = (0 until actions.length()).map(actions::getJSONObject)
        if (steps.any { it.getString("name") !in LinkOperations.capabilities }) {
            return linkReply(false, "A routine step is unavailable on the phone.")
        }
        val messages = mutableListOf<String>()
        for ((index, action) in steps.withIndex()) {
            val reply = executeLinkAction(action, "local", "$operation:$index")
            messages.add(reply.optString("message"))
            if (!reply.optBoolean("ok")) return linkReply(false, messages.joinToString(" "))
        }
        return linkReply(true, messages.joinToString(" "))
    }

    private fun runLinkRoutine(steps: List<LinkStep>, priorOutcomes: List<String> = emptyList()): JSONObject {
        if (link.state.value.paused && steps.any { it.peer != null }) return linkReply(false, "Kestrel Link is paused.")
        val outcomes = priorOutcomes.toMutableList()
        for ((index, step) in steps.withIndex()) {
            val operation = linkOpId()
            val name = step.peer?.name ?: "Phone"
            val reply = if (step.peer != null) link.send(step.peer, step.actions, operation) else {
                val names = (0 until step.actions.length()).map { step.actions.getJSONObject(it).getString("name") }
                if (names.any { it in setOf("LOCK_SCREEN", "WINDOW_ACTION", "CLICK_ON_SCREEN", "RADIO_CONTROL", "DIAL") }) {
                    linkReply(false, "So you want me to ${names.joinToString(", then ") { it.lowercase().replace('_', ' ') }} on the phone?")
                        .put("confirm_id", linkOpId())
                } else runLocalLinkSteps(step.actions, operation)
            }
            if (reply == null) return linkReply(false, (outcomes + "$name is offline. The routine stopped there.").joinToString(" "))
            val token = reply.optString("confirm_id")
            if (token.isNotEmpty()) {
                linkApproval = LinkApproval(step.peer, step.actions, operation, token, SystemClock.elapsedRealtime() + 15_000,
                    remaining = steps.drop(index + 1), outcomes = outcomes.toList())
                return linkReply(true, (outcomes + reply.getString("message")).joinToString(" ")).put("confirmation_required", true)
            }
            outcomes.add("$name: ${reply.getString("message")}")
            if (!reply.optBoolean("ok")) return linkReply(false, outcomes.joinToString(" "))
        }
        return linkReply(true, outcomes.joinToString(" "))
    }

    internal fun pauseDeviceLink(paused: Boolean) {
        link.setPaused(paused)
        executor.execute { linkApproval = null; linkOperations.invalidate() }
        if (!paused) LinkForegroundService.ensureRunning(context)
        else context.stopService(Intent(context, LinkForegroundService::class.java))
    }

    internal fun forgetLinkedDevice(peer: LinkedDesktop) {
        link.unpair(peer)
        executor.execute { linkApproval = null; linkOperations.invalidate() }
    }

    internal fun linkTaskCompleted(number: Long, peer: String, succeeded: Boolean) {
        val message = "Task $number on $peer " + if (succeeded) "completed." else "needs attention."
        main.post {
            status(message)
            val manager = context.getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(NotificationChannel("kestrel-link-tasks", "Kestrel Link tasks", NotificationManager.IMPORTANCE_DEFAULT))
            val target = PendingIntent.getActivity(context, 0, dashboardIntent(), PendingIntent.FLAG_IMMUTABLE)
            runCatching {
                manager.notify(number.toInt(), NotificationCompat.Builder(context, "kestrel-link-tasks")
                    .setSmallIcon(android.R.drawable.stat_notify_sync).setContentTitle("Kestrel Link")
                    .setContentText(message).setContentIntent(target).setAutoCancel(true).build())
            }
            announceReminder(message)
        }
    }

    private fun linkCommand(raw: String, source: String): JSONObject? {
        val clean = raw.trim().lowercase().trimEnd('.', '?', '!')
        if (clean in setOf("lock down link", "kestrel, lock down link", "kestrel lock down link")) {
            pauseDeviceLink(true)
            return linkReply(true, "Kestrel Link is paused.")
        }
        val pending = linkApproval
        linkApproval = null
        if (pending != null) {
            if (clean in setOf("no", "cancel", "no cancel", "no, cancel")) return linkReply(true, "Cancelled.")
            if (clean in setOf("yes", "confirm", "go ahead", "yes go ahead", "yes, go ahead")) {
                if (pending.expires <= SystemClock.elapsedRealtime() || pending.peer != null && !link.allowed(pending.peer.id)) {
                    return linkReply(false, "That linked confirmation expired.")
                }
                if (pending.deadline != null && !link.database.sent(pending.opId, approved = true)) {
                    return linkReply(false, "That linked task was cancelled or expired.")
                }
                val answer = if (pending.peer == null) runLocalLinkSteps(pending.actions, pending.opId)
                    else link.send(pending.peer, pending.actions, pending.opId, pending.token, pending.deadline)
                        ?: return linkReply(false, "${pending.peer.name} did not confirm the outcome.")
                if (pending.deadline != null) link.database.done(pending.opId, answer)
                if (pending.remaining.isNotEmpty() || pending.outcomes.isNotEmpty()) {
                    val outcomes = pending.outcomes + "${pending.peer?.name ?: "Phone"}: ${answer.getString("message")}"
                    return if (answer.optBoolean("ok")) runLinkRoutine(pending.remaining, outcomes)
                        else linkReply(false, outcomes.joinToString(" "))
                }
                return answer
            }
        }
        val aliases = JSONArray(link.state.value.devices.map { it.name })
        val route = try {
            JSONObject(python.callAttr("link_route_json", raw, aliases.toString()).toString())
        } catch (_: Exception) { return linkReply(false, "That linked task deadline could not be read.") }
        val cancelled = Regex("cancel queued task ([0-9]{1,10})").matchEntire(clean)
        if (cancelled != null) {
            val ok = link.database.cancel(cancelled.groupValues[1].toLong())
            return linkReply(ok, if (ok) "Queued task cancelled." else "That task is already sending, finished, or missing.")
        }
        val approve = Regex("approve queued task ([0-9]{1,10})").matchEntire(clean)
        if (approve != null) {
            val task = link.database.tasks().firstOrNull {
                it.number == approve.groupValues[1].toLong() && it.state == "awaiting_confirmation"
            } ?: return linkReply(false, "That linked task is not waiting for approval.")
            val peer = link.state.value.devices.firstOrNull { it.id == task.target }
                ?: return linkReply(false, "That device has been unpaired.")
            val reply = link.send(peer, task.actions, task.opId, deadline = task.deadline)
                ?: return linkReply(false, "${peer.name} is offline.")
            val token = reply.optString("confirm_id")
            if (token.isNotEmpty()) {
                linkApproval = LinkApproval(peer, task.actions, task.opId, token, SystemClock.elapsedRealtime() + 15_000, task.deadline)
                return reply.put("confirmation_required", true)
            }
            if (link.database.sent(task.opId, approved = true)) link.database.done(task.opId, reply)
            return reply
        }
        val listing = Regex("(?:what(?:'s| is) queued|(?:show|list)(?: my)? queued tasks)(?: for (?:my )?(.+))?").matchEntire(clean)
        if (listing != null) {
            val target = listing.groupValues[1].ifBlank { null }
            val peerId = target?.let {
                runCatching { link.resolve(it).id }.getOrElse { return linkReply(false, it.message ?: "Which paired device?") }
            }
            val summary = link.database.tasks(peerId).take(20).joinToString("\n") { task ->
                val names = (0 until task.actions.length()).joinToString { task.actions.getJSONObject(it).getString("name").lowercase().replace('_', ' ') }
                "Task ${task.number}: $names (${task.state})."
            }
            return linkReply(true, summary.ifEmpty { "There are no link tasks." })
        }
        val routine = runCatching { JSONArray(python.callAttr("link_routine_json", raw, aliases.toString()).toString()) }
            .getOrElse { return linkReply(false, "Give every step in the linked routine a supported action and a device name.") }
        if (routine.length() > 0) {
            val steps = runCatching {
                List(routine.length()) { index ->
                    val step = routine.getJSONObject(index)
                    val name = step.getString("target")
                    LinkStep(if (name == "phone") null else link.resolve(name), step.getJSONArray("actions"))
                }
            }.getOrElse { return linkReply(false, it.message ?: "Choose a device for the routine.") }
            return runLinkRoutine(steps)
        }
        if (route.isNull("target")) return null
        val alias = route.getString("target")
        val command = route.getString("command")
        if (alias == "phone" && command != raw.trim() && !route.has("deadline")) {
            return JSONObject(python.callAttr("process_json", command, source).toString())
        }
        val peer = runCatching { link.resolve(alias) }.getOrElse { return linkReply(false, it.message ?: "Which paired device?") }
        if (Regex("^is\\b").containsMatchIn(clean) && command == raw.trim()) {
            val path = link.state.value.paths[peer.id]
            return linkReply(true, if (path == null) "${peer.name} is offline." else "${peer.name} is connected over $path.")
        }
        val actions = try {
            when {
                command.lowercase().trimEnd('.', '?', '!') == "continue this" || clean.startsWith("send this tab to ") ->
                    JSONArray(python.callAttr("link_handoff_json").toString())
                clean.startsWith("send my live notes to ") || clean.startsWith("send these live notes to ") -> {
                    if (!notes.active) return linkReply(false, "There is no active live notes session to share.")
                    JSONArray().put(JSONObject().put("name", "NOTE_PUSH").put("query", notes.snapshot()).put("value", JSONObject.NULL))
                }
                clean.startsWith("send ") && command == raw.trim() -> {
                    if (activity.get()?.hasWindowFocus() != true) return linkReply(false, "Open Kestrel Desk to send the phone clipboard.")
                    val clipboard = context.getSystemService(ClipboardManager::class.java).primaryClip
                    val copied = if (clipboard != null && clipboard.itemCount > 0) clipboard.getItemAt(0).text?.toString() else null
                    if (copied.isNullOrBlank()) return linkReply(false, "No clipboard text is available.")
                    JSONArray(python.callAttr("link_clipboard_json", copied, clean.startsWith("send this link")).toString())
                }
                clean.startsWith("find ") && command == raw.trim() ->
                    JSONArray().put(JSONObject().put("name", "RING_DEVICE").put("query", JSONObject.NULL).put("value", JSONObject.NULL))
                else -> JSONArray(python.callAttr("link_compile_json", command).toString())
            }
        } catch (_: Exception) { return linkReply(false, "That command is unavailable over Kestrel Link.") }
        val operation = linkOpId()
        fun queue(deadline: Long): JSONObject = runCatching {
            val number = link.enqueue(peer, actions, deadline, operation)
            linkReply(true, "Queued link task $number for ${peer.name}.")
        }.getOrElse { linkReply(false, "Could not queue that linked task.") }
        if (route.has("deadline")) return queue(route.getDouble("deadline").toLong())
        val reply = link.send(peer, actions, operation)
        if (reply == null) {
            if ((0 until actions.length()).all { actions.getJSONObject(it).getString("name") in setOf("REMINDER_SET", "LINK_PUSH", "NOTE_PUSH") }) {
                return queue(System.currentTimeMillis() / 1000 + 86_400)
            }
            return linkReply(false, "${peer.name} is offline, or the outcome could not be confirmed.")
        }
        val token = reply.optString("confirm_id")
        if (token.isNotEmpty()) {
            linkApproval = LinkApproval(peer, actions, operation, token, SystemClock.elapsedRealtime() + 15_000)
            reply.put("confirmation_required", true)
        }
        return reply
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
