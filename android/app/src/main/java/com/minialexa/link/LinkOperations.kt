package com.minialexa.link

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

internal class LinkOperations(
    private val context: Context,
    private val client: KestrelLinkClient,
    private val hash: (JSONArray) -> String,
    private val execute: (JSONObject, String, String) -> JSONObject,
) {
    private data class Confirmation(val peer: String, val opId: String, val hash: String, val expires: Long)
    private val confirmations = mutableMapOf<String, Confirmation>()

    @Synchronized fun invalidate() { confirmations.clear() }

    @Synchronized fun receive(peer: String, opId: String, payload: JSONObject): JSONObject {
        if (!client.allowed(peer)) return linkReply(false, "Kestrel Link is paused or unpaired.")
        require(payload.keys().asSequence().all { it in setOf("actions", "confirm_id", "deadline") })
        val actions = payload.getJSONArray("actions")
        val fingerprint = hash(actions)
        val steps = (0 until actions.length()).map(actions::getJSONObject)
        val names = steps.map { it.getString("name") }
        if (names.any { it !in client.enabledCapabilities() }) {
            client.database.audit(peer, "REQUEST", "blocked")
            return linkReply(false, "A step is unavailable on this phone.")
        }
        client.database.receipt(peer, opId, fingerprint)?.let { return it }
        if (payload.has("deadline")) {
            val deadline = payload.optLong("deadline", 0)
            val now = System.currentTimeMillis() / 1000
            if (deadline <= now || deadline > now + 604_800) return linkReply(false, "The linked task has expired.")
        }
        val token = payload.optString("confirm_id")
        if ("LOCK_SCREEN" in names) {
            val now = SystemClock.elapsedRealtime()
            confirmations.entries.removeAll { it.value.expires <= now }
            if (token.isEmpty()) {
                if (confirmations.size >= 64) return linkReply(false, "Too many pending confirmation requests.")
                val id = linkOpId()
                confirmations[id] = Confirmation(peer, opId, fingerprint, now + 15_000)
                val requested = names.joinToString(", then ") { it.lowercase().replace('_', ' ') }
                client.database.audit(peer, "LOCK_SCREEN", "confirmation_required")
                return linkReply(false, "So you want me to $requested?").put("confirm_id", id)
            }
            val pending = confirmations[token]
            if (pending == null || pending.peer != peer || pending.opId != opId || pending.hash != fingerprint) {
                return linkReply(false, "That confirmation expired or belongs to a different action.")
            }
            confirmations.remove(token)
        } else if (token.isNotEmpty()) {
            return linkReply(false, "There is no confirmation pending for that action.")
        }

        if (names != listOf("REMINDER_SET")) {
            client.database.saveReceipt(peer, opId, fingerprint, linkReply(false, "The prior operation's outcome is unknown."))
        }
        val results = JSONArray()
        val messages = mutableListOf<String>()
        var allOk = true
        for ((index, action) in steps.withIndex()) {
            val name = action.getString("name")
            val outcome = if (!client.allowed(peer) || name !in client.enabledCapabilities()) {
                linkReply(false, "This linked action is no longer authorized.")
            } else runCatching {
                val query = action.optString("query")
                when (name) {
                    "CLIPBOARD_PUSH", "LINK_PUSH" -> {
                        context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Kestrel Link", query))
                        linkReply(true, if (name == "LINK_PUSH") "Link copied." else "Clipboard received.")
                    }
                    "RING_DEVICE" -> ring()
                    "NOTE_PUSH" -> {
                        val directory = File(context.filesDir, "AlexaNotes").apply { mkdirs() }
                        File(directory, "Kestrel-$peer-${opId.replace(':', '-')}-${index}.md").writeText(query)
                        linkReply(true, "Note saved in AlexaNotes.")
                    }
                    else -> execute(action, peer, if (steps.size == 1) opId else "$opId:$index")
                }
            }.getOrElse { linkReply(false, "Could not complete the linked action.") }
            allOk = outcome.optBoolean("ok")
            messages.add(outcome.optString("message"))
            results.put(outcome.put("action", name))
            client.database.audit(peer, name, if (allOk) "success" else "failure")
            if (!allOk) break
        }
        val response = linkReply(allOk, messages.joinToString(" ")).put("steps", results)
        client.database.saveReceipt(peer, opId, fingerprint, response)
        return response
    }

    private fun ring(): JSONObject {
        val alarm = RingtoneManager.getActualDefaultRingtoneUri(context, RingtoneManager.TYPE_ALARM)
            ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
        val tone = RingtoneManager.getRingtone(context, alarm) ?: return linkReply(false, "This phone has no ring tone available.")
        tone.audioAttributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build()
        tone.play()
        Handler(Looper.getMainLooper()).postDelayed({ tone.stop() }, 8_000)
        return linkReply(true, "Rang your phone.")
    }

    companion object {
        val capabilities = setOf(
            "BATTERY_STATUS", "SYSTEM_TIME", "SYSTEM_STATUS", "SYSTEM_VOLUME", "OPEN_APP", "LOCK_SCREEN",
            "PLAY", "PAUSE", "PLAY_PAUSE", "NEXT", "PREVIOUS", "VOLUME_UP", "VOLUME_DOWN", "SET_VOLUME",
            "MUTE", "UNMUTE", "WHAT_IS_PLAYING", "RING_DEVICE", "FLASHLIGHT", "CLIPBOARD_PUSH", "LINK_PUSH",
            "REMINDER_SET", "TIMER_SET", "NOTE_PUSH",
        )
    }
}
