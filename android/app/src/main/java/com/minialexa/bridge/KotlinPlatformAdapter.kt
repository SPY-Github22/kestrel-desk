package com.minialexa.bridge

import android.accessibilityservice.AccessibilityService
import android.app.KeyguardManager
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.ResolveInfo
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.view.accessibility.AccessibilityNodeInfo
import com.minialexa.media.AndroidMediaController
import com.minialexa.system.AndroidSystemController
import com.minialexa.system.AndroidReminders
import com.minialexa.system.AndroidTimers
import com.minialexa.system.ShizukuBridge
import com.minialexa.vision.AlexaAccessibilityService
import com.minialexa.vision.AndroidChromeTabs
import com.minialexa.vision.AndroidMeet
import com.minialexa.voice.AlexaForegroundService
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.TimeZone

/** Stable Chaquopy callback. Commands receive slot values, never executable program fragments. */
class KotlinPlatformAdapter(private val runtime: AlexaRuntime) {
    private val context = runtime.context
    private val system = AndroidSystemController(runtime)
    private val media = AndroidMediaController(runtime)
    private val timers = AndroidTimers(context)
    private val reminders = AndroidReminders(context)

    fun invoke(action: String, raw: String, prepare: Boolean): String = try {
        val args = JSONObject(raw)
        (if (prepare) prepare(action, args) else execute(action, args)).toString()
    } catch (_: SecurityException) {
        result(false, "Android permission is required for that action. Check Mini Alexa setup.").toString()
    } catch (_: Exception) {
        result(false, "Android could not complete that action.").toString()
    }

    private fun result(ok: Boolean, message: String, target: JSONObject? = null, speak: Boolean = true) =
        JSONObject().put("ok", ok).put("message", message).put("speak", speak).apply {
            if (target != null) put("action_payload", target)
        }
    private fun result(outcome: Pair<Boolean, String>) = result(outcome.first, outcome.second)
    private fun slot(args: JSONObject, name: String) = if (args.isNull(name)) "" else args.optString(name)
    private fun query(args: JSONObject) = slot(args, "query")

    private fun prepare(action: String, args: JSONObject): JSONObject {
        val query = query(args)
        return when (action) {
            "RADIO_CONTROL" -> {
                val current = system.radioState(query) ?: return result(false, "That radio is unavailable.")
                val enable = if (args.isNull("value")) !current else args.optInt("value") == 1
                val radio = if (query == "wifi") "Wi-Fi" else "Bluetooth"
                result(true, "Confirm turning $radio ${if (enable) "on" else "off"}?", JSONObject().put("enable", enable))
            }
            "WIFI_CONNECT" -> result(query.isNotBlank(), if (query.isBlank()) "Specify the Wi-Fi network." else "Open Wi-Fi settings to connect to $query?")
            "BLUETOOTH_CONNECT" -> {
                val address = system.pairedDevice(query) ?: return result(false, "Specify one already paired Bluetooth device.")
                result(true, "Open Bluetooth settings to connect to $query?", JSONObject().put("address", address))
            }
            "CLICK_ON_SCREEN" -> {
                val match = AlexaAccessibilityService.instance?.exactTarget(query, clickable = true)
                    ?: return result(false, "I couldn't identify one clickable control.")
                result(true, "Confirm clicking ${match.label.take(90)}?", match.payload())
            }
            "BROWSER_TAB" -> browser(args, true)
            "LOCK_SCREEN" -> result(true, "Confirm locking the screen?")
            "RUN_IN_TERMINAL" -> result(query.isNotBlank(), if (query.isBlank()) "Specify a command." else "Confirm running the requested command in Termux?")
            "DIAL" -> result(true, "Confirm opening the dialer for ${args.optString("number")}?")
            "WINDOW_ACTION" -> {
                val appName = slot(args, "app").ifBlank { query }
                val pkg = resolvePackage(appName)
                when {
                    pkg != null && ShizukuBridge.isAuthorized() -> result(true, "Confirm closing $appName?", JSONObject().put("package", pkg))
                    ShizukuBridge.isAuthorized() -> result(false, "Specify an installed app to close.")
                    else -> result(false, "Enable Shizuku in Setup to close other apps' windows.")
                }
            }
            else -> result(false, "This action is unavailable on this device.")
        }
    }

    private fun execute(action: String, args: JSONObject): JSONObject {
        val query = query(args)
        val value = if (args.isNull("value")) null else args.optInt("value")
        val a11y = AlexaAccessibilityService.instance
        val confirmed = args.optBoolean("confirmed")
        if (action in setOf("RADIO_CONTROL", "WIFI_CONNECT", "BLUETOOTH_CONNECT", "DIAL", "RUN_IN_TERMINAL",
                "LOCK_SCREEN", "CLICK_ON_SCREEN", "WINDOW_ACTION") && !confirmed
        ) return result(false, "Confirm this action first.")

        return when (action) {
            "DEVICE_ZONE" -> result(true, "", JSONObject().put("zone", TimeZone.getDefault().id))
            "REMINDER_ALARM_SET" -> result(reminders.schedule(args.getLong("id"), args.getLong("due_ms")))
            "REMINDER_ALARM_CANCEL" -> {
                reminders.cancel(args.getLong("id"))
                result(true, "")
            }
            "HELP" -> result(true,
                "I can open apps and websites, read screens and QR codes, check links, set reminders, prepare a Google Meet, adjust settings, and take notes. Open Setup to enroll an owner voiceprint.")
            "START_NOTES" -> when {
                runtime.notes.active -> result(false, "A live notes session is already active.")
                !AlexaForegroundService.offlineReady -> result(false, "Start voice with an installed Whisper model before taking notes.")
                else -> result(true, runtime.startNotes(), speak = false)
            }
            "STOP_NOTES" -> when {
                !runtime.notes.active -> result(false, "No live notes session is active.")
                AlexaForegroundService.drainNotes() -> result(true, "Finishing the recorded audio.")
                else -> result(true, runtime.finishNotes())
            }
            "OPEN_APP" -> openApp(query, value ?: 1)
            "OPEN_NOTEPAD" -> observed(runtime.open(runtime.dashboardIntent(), "Open Mini Alexa notes"), "Requested the Mini Alexa note viewer.")
            "STOP_LISTENING" -> result(true, runtime.pauseVoice())
            "START_LISTENING" -> {
                runtime.wakeEnabled(true)
                result(true, "Wake word listening enabled.")
            }
            "SPEAKER_LOCK_ON" -> result(runtime.changeSpeakerLock(true))
            "SPEAKER_LOCK_OFF" -> result(runtime.changeSpeakerLock(false))
            "OPEN_IN_CHROME" -> openChrome(query)
            "BROWSER_TAB" -> browser(args, false)
            "SYSTEM_VOLUME", "VOLUME_UP", "VOLUME_DOWN", "SET_VOLUME", "MUTE", "UNMUTE", "TOGGLE_MUTE" -> result(system.volume(action, query, value))
            "MICROPHONE" -> result(system.microphone(query))
            "BRIGHTNESS_SET", "BRIGHTNESS_UP", "BRIGHTNESS_DOWN" -> result(system.brightness(action, value))
            "NIGHT_LIGHT_TOGGLE" -> result(system.nightLight())
            "RADIO_STATUS" -> {
                val enabled = system.radioState(query) ?: return result(false, "That radio is unavailable.")
                result(true, "${if (query == "wifi") "Wi-Fi" else "Bluetooth"} is ${if (enabled) "on" else "off"}.")
            }
            "RADIO_CONTROL" -> result(system.changeRadio(query, args.getJSONObject("target").getBoolean("enable")))
            "WIFI_CONNECT" -> result(system.radioPanel("wifi", "Select $query in Wi-Fi settings."))
            "BLUETOOTH_CONNECT" -> {
                val selected = args.getJSONObject("target").getString("address")
                if (system.pairedDevice(query) != selected) result(false, "The paired device changed.")
                else result(system.radioPanel("bluetooth", "Select $query in Bluetooth settings."))
            }
            "BATTERY_STATUS" -> result(system.battery())
            "SYSTEM_STATUS" -> result(true, system.telemetry())
            "SYSTEM_TIME" -> result(true, LocalDateTime.now().format(DateTimeFormatter.ofPattern("'It is' h:mm a 'on' EEEE, MMMM d.")))
            "POWER_PROFILE" -> result(system.powerProfile(query))
            "WINDOW_ACTION" -> result(system.closeApp(args.getJSONObject("target").optString("package")))
            "LOCK_SCREEN" -> observed(Build.VERSION.SDK_INT >= 28 && a11y?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_LOCK_SCREEN) == true, "Lock requested.")
            "SCREENSHOT" -> observed(Build.VERSION.SDK_INT >= 28 && a11y?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_TAKE_SCREENSHOT) == true, "Screenshot requested.")
            "SCREEN_UNLOCKED" -> result(!context.getSystemService(KeyguardManager::class.java).isDeviceLocked, "")
            "SCREEN_HISTORY" -> {
                val previous = a11y?.describeHistory()
                if (previous != null) result(true, previous)
                else result(false, "I don't have a previous app in screen history. Check accessibility and unlock the phone.")
            }
            "SCREEN_SNAPSHOT" -> {
                val snapshot = a11y?.readScreenSnapshot(args.optBoolean("qr"))
                if (snapshot != null) result(true, "", snapshot)
                else result(false, "Unlock the phone and enable Mini Alexa accessibility to read the active app.")
            }
            "CLIPBOARD_READ" -> clipboard(args.optBoolean("screen_fallback"))
            "PASTE_COPIED" -> observed(a11y?.pasteCopied() == true, "Pasted the clipboard into the editable field.")
            "MEET_PASTE" -> {
                val lobby = a11y?.let {
                    AndroidMeet(it).paste(args.optString("code")) { url -> openChrome(url).getBoolean("ok") }
                }
                if (lobby == null) result(false, "I couldn't submit the code and verify its Google Meet lobby in Chrome.")
                else result(true, "The Google Meet lobby is ready.", lobby)
            }
            "MEET_MEDIA" -> {
                val lobby = a11y?.let { AndroidMeet(it).turnOff(query, args.optJSONObject("target") ?: JSONObject()) }
                if (lobby == null) result(false, "I couldn't verify or turn off the requested media in Google Meet.")
                else result(true, if (query == "both_off") "The microphone and camera are off." else "The camera is off.", lobby)
            }
            "MEET_PREVIEW" -> {
                val lobby = a11y?.let { AndroidMeet(it).preview(args.optJSONObject("target") ?: JSONObject()) }
                if (lobby == null) result(false, "Open a Google Meet lobby with visible microphone and camera controls in Chrome.")
                else result(true, "", lobby)
            }
            "MEET_JOIN" -> {
                if (a11y?.let { AndroidMeet(it).join(args.getJSONObject("target")) } == true)
                    result(true, "Requested to join the Google Meet.")
                else result(false, "The lobby or media state changed. Ask me to join again.")
            }
            "TYPE_TEXT" -> observed(a11y?.type(query) == true, "Text inserted.")
            "SCROLL" -> observed(a11y?.scroll(query == "up") == true, "Scrolled.")
            "FIND_ON_SCREEN" -> {
                val match = a11y?.exactTarget(query, clickable = false)
                val point = match?.bounds?.let { it.centerX() to it.centerY() } ?: a11y?.ocrPoint(query)
                if (point == null) result(false, "I couldn't verify that screen control.")
                else observed(runtime.overlay.point(point.first, point.second, match?.label ?: query), "Pointing to the matched screen element.")
            }
            "CLICK_ON_SCREEN" -> {
                val match = a11y?.recheck(args.getJSONObject("target"))
                observed(match?.node?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true, "Clicked the confirmed control.")
            }
            "SPLIT_WINDOWS" -> {
                val app = query.substringAfter(':', "")
                val launch = resolveApp(app) ?: return result(false, "Specify an installed app for split screen.")
                val toggled = a11y?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_TOGGLE_SPLIT_SCREEN) == true
                if (!toggled) result(false, "Android did not accept the split-screen request.")
                else observed(runtime.open(launch.addFlags(Intent.FLAG_ACTIVITY_LAUNCH_ADJACENT), "Open the selected app beside the current one."), "Requested adjacent launch.")
            }
            "TIMER_SET" -> result(timers.set(value ?: 0, query))
            "TIMER_STATUS" -> result(timers.status())
            "TIMER_CANCEL" -> result(timers.cancelAll())
            "RUN_IN_TERMINAL" -> result(system.terminal(query))
            "DIAL" -> result(system.dial(args.optString("number")))
            "FLASHLIGHT" -> result(system.torch(args.optBoolean("enabled")))
            "RING_PHONE" -> result(system.ring())
            "DND_SETTINGS" -> result(system.dnd(query))
            in mediaActions -> result(media.handle(action, query))
            else -> result(false, "${action.lowercase().replace('_', ' ').replaceFirstChar(Char::uppercase)} is unavailable on Android.")
        }
    }

    private fun observed(ok: Boolean, message: String) =
        result(ok, if (ok) message else "The requested control is unavailable or permission is missing.")

    private fun apps(): List<ResolveInfo> =
        context.packageManager.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)

    fun appNames(): List<String> = apps().map { it.loadLabel(context.packageManager).toString() }.distinct()

    private fun resolvePackage(name: String): String? {
        if (name.isBlank()) return null
        val candidates = apps()
        val exact = candidates.filter {
            it.activityInfo.packageName.equals(name, true) || it.loadLabel(context.packageManager).toString().equals(name, true)
        }
        val best = exact.ifEmpty { candidates.filter { it.loadLabel(context.packageManager).toString().contains(name, true) } }.singleOrNull()
        return best?.activityInfo?.packageName
    }

    private fun resolveApp(name: String): Intent? =
        resolvePackage(name)?.let { context.packageManager.getLaunchIntentForPackage(it) }

    private fun openApp(name: String, count: Int): JSONObject {
        if (count > 1) return result(false, "Android apps control whether they can create multiple windows.")
        val intent = resolveApp(name) ?: return result(false, "I couldn't identify one installed app named $name.")
        return observed(runtime.open(intent, "Open $name"), "Requested $name.")
    }

    private fun openChrome(input: String): JSONObject {
        val target = input
        if (target.isBlank() || target.length > 2048 || target.any { it.isISOControl() || it.isWhitespace() || it == '\\' }) {
            return result(false, "Specify a valid website.")
        }
        val uri = Uri.parse(if ("://" in target) target else "https://$target")
        val host = uri.host ?: return result(false, "Specify a valid website.")
        if (uri.scheme !in setOf("http", "https") || uri.userInfo != null || ('.' !in host && host != "localhost" && ':' !in host)) {
            return result(false, "Specify an HTTP or HTTPS website.")
        }
        val intent = Intent(Intent.ACTION_VIEW, uri).setPackage("com.android.chrome")
        val a11y = AlexaAccessibilityService.instance
        val launched = a11y != null && a11y.unlocked() && intent.resolveActivity(context.packageManager) != null &&
            runCatching { a11y.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess
        return observed(launched || runtime.open(intent, "Open $host in Chrome"), "Requested $host in Chrome.")
    }

    private fun clipboard(screenFallback: Boolean = false): JSONObject {
        if (context.getSystemService(KeyguardManager::class.java).isDeviceLocked) {
            return result(false, "Unlock the phone to read the clipboard.")
        }
        if (runtime.activity.get()?.hasWindowFocus() != true) {
            if (screenFallback) {
                val lines = AlexaAccessibilityService.instance?.readScreenSnapshot(false)?.optJSONArray("lines")
                val text = lines?.let { array -> List(array.length()) { array.getString(it) }.joinToString("\n") }.orEmpty()
                if (text.isNotBlank()) return result(true, "Visible screen text ready.",
                    JSONObject().put("text", text.take(8192)).put("origin", "screen"), speak = false)
            }
            return result(false, "Bring Mini Alexa to the foreground to read the clipboard.")
        }
        val clipboard = context.getSystemService(ClipboardManager::class.java)
        val clip = clipboard.primaryClip
        val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.text?.toString()?.take(8192)
        return if (text.isNullOrBlank()) result(false, "The clipboard has no plain text.")
        else result(true, "Clipboard text ready.", JSONObject().put("text", text), speak = false)
    }

    private fun browser(args: JSONObject, prepare: Boolean): JSONObject {
        val reply = AndroidChromeTabs.perform(args, prepare)
        val point = reply.point
        if (point != null && !runtime.overlay.point(point.first, point.second, reply.message)) {
            return result(false, "Enable display over other apps to see the tab pointer.")
        }
        return result(reply.ok, reply.message, reply.target, speak = prepare || !reply.message.startsWith("Visible tabs"))
    }

    companion object {
        private val mediaActions = setOf("PLAY", "PAUSE", "PLAY_PAUSE", "NEXT", "PREVIOUS", "NEXT_VIDEO", "PREVIOUS_VIDEO",
            "PLAY_SOMETHING_ELSE", "WHAT_IS_PLAYING", "SEARCH_AND_PLAY", "PLAY_ARTIST", "PLAY_PLAYLIST", "PLAY_RANDOM_MUSIC")
    }
}
