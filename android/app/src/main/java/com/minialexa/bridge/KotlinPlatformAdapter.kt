package com.minialexa.bridge

import android.accessibilityservice.AccessibilityService
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.ResolveInfo
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.view.accessibility.AccessibilityNodeInfo
import com.minialexa.media.AndroidMediaController
import com.minialexa.system.AndroidSystemController
import com.minialexa.system.AndroidTimers
import com.minialexa.system.ShizukuBridge
import com.minialexa.vision.AlexaAccessibilityService
import com.minialexa.vision.AndroidChromeTabs
import com.minialexa.voice.AlexaForegroundService
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/** Stable Chaquopy callback. Commands receive slot values, never executable program fragments. */
class KotlinPlatformAdapter(private val runtime: AlexaRuntime) {
    private val context = runtime.context
    private val system = AndroidSystemController(runtime)
    private val media = AndroidMediaController(runtime)
    private val timers = AndroidTimers(context)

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
            "HELP" -> result(true,
                "I can open apps and Chrome, find screen controls, adjust audio and brightness, check Android status, take live notes and run saved routines. I can bring up Wi-Fi and Bluetooth settings after confirmation.")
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
            "STOP_LISTENING" -> {
                runtime.wakeEnabled(false)
                result(true, "Wake word paused. Use Talk or ask to resume listening.")
            }
            "START_LISTENING" -> {
                runtime.wakeEnabled(true)
                result(true, "Wake word listening enabled.")
            }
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
            "CLIPBOARD_READ" -> clipboard()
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
        return observed(runtime.open(Intent(Intent.ACTION_VIEW, uri).setPackage("com.android.chrome"), "Open $host in Chrome"), "Requested $host in Chrome.")
    }

    private fun clipboard(): JSONObject {
        if (runtime.activity.get()?.hasWindowFocus() != true) {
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
