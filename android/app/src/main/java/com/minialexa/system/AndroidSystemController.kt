package com.minialexa.system

import android.app.ActivityManager
import android.app.NotificationManager
import android.bluetooth.BluetoothManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.media.RingtoneManager
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import android.provider.Settings
import com.minialexa.bridge.AlexaRuntime
import kotlin.math.roundToInt

class AndroidSystemController(private val runtime: AlexaRuntime) {
    private val context = runtime.context
    private val audio = context.getSystemService(AudioManager::class.java)
    private val wifi get() = context.getSystemService(WifiManager::class.java)
    private val bluetooth get() = context.getSystemService(BluetoothManager::class.java)?.adapter

    fun volume(action: String, query: String, value: Int?): Pair<Boolean, String> {
        val stream = AudioManager.STREAM_MUSIC
        val max = audio.getStreamMaxVolume(stream).coerceAtLeast(1)
        val current = audio.getStreamVolume(stream)
        val op = when (action) {
            "SET_VOLUME" -> "set"
            "VOLUME_UP" -> "up"
            "VOLUME_DOWN" -> "down"
            "MUTE" -> "mute"
            "UNMUTE" -> "unmute"
            "TOGGLE_MUTE" -> "toggle"
            else -> query
        }
        when (op) {
            "set", "up", "down" -> {
                if (op == "set" && value == null) return false to "Specify a volume percentage."
                val level = ((value ?: 10).coerceIn(0, 100) * max / 100.0).roundToInt()
                val next = when (op) { "up" -> current + level; "down" -> current - level; else -> level }
                audio.setStreamVolume(stream, next.coerceIn(0, max), 0)
            }
            "mute" -> audio.adjustStreamVolume(stream, AudioManager.ADJUST_MUTE, 0)
            "unmute" -> audio.adjustStreamVolume(stream, AudioManager.ADJUST_UNMUTE, 0)
            "toggle" -> audio.adjustStreamVolume(stream, AudioManager.ADJUST_TOGGLE_MUTE, 0)
        }
        val percent = (100.0 * audio.getStreamVolume(stream) / max).roundToInt()
        return true to "System media volume is $percent percent${if (audio.isStreamMute(stream)) " and muted" else ""}."
    }

    fun microphone(op: String): Pair<Boolean, String> {
        when (op) {
            "mute" -> audio.isMicrophoneMute = true
            "unmute" -> audio.isMicrophoneMute = false
            "toggle" -> audio.isMicrophoneMute = !audio.isMicrophoneMute
        }
        return true to "The microphone is ${if (audio.isMicrophoneMute) "muted" else "unmuted"}."
    }

    fun brightness(action: String, value: Int?): Pair<Boolean, String> {
        if (!Settings.System.canWrite(context)) return false to "Enable Modify system settings for Mini Alexa."
        val resolver = context.contentResolver
        val current = Settings.System.getInt(resolver, Settings.System.SCREEN_BRIGHTNESS, 128)
        val step = ((value ?: 10).coerceIn(0, 100) * 2.55).roundToInt()
        val next = when (action) { "BRIGHTNESS_UP" -> current + step; "BRIGHTNESS_DOWN" -> current - step; else -> step }.coerceIn(1, 255)
        Settings.System.putInt(resolver, Settings.System.SCREEN_BRIGHTNESS_MODE, Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL)
        val ok = Settings.System.putInt(resolver, Settings.System.SCREEN_BRIGHTNESS, next)
        return ok to if (ok) "Brightness set to ${(next / 2.55).roundToInt()} percent." else "Could not change brightness."
    }

    fun radioState(kind: String): Boolean? = when (kind) {
        "wifi" -> wifi?.isWifiEnabled
        "bluetooth" -> bluetooth?.isEnabled
        else -> null
    }

    @Suppress("DEPRECATION")
    fun changeRadio(kind: String, enabled: Boolean): Pair<Boolean, String> {
        val label = if (kind == "wifi") "Wi-Fi" else "Bluetooth"
        if (radioState(kind) == enabled) return true to "$label is already ${if (enabled) "on" else "off"}."
        if (ShizukuBridge.isAuthorized()) {
            val svc = if (kind == "wifi") "wifi" else "bluetooth"
            val op = if (enabled) "enable" else "disable"
            if (ShizukuBridge.run("svc", svc, op).ok) {
                return true to "Turned $label ${if (enabled) "on" else "off"}."
            }
        }
        val direct = when {
            kind == "wifi" && Build.VERSION.SDK_INT < 29 -> wifi?.setWifiEnabled(enabled)
            kind == "bluetooth" && Build.VERSION.SDK_INT < 33 -> if (enabled) bluetooth?.enable() else bluetooth?.disable()
            else -> null
        }
        if (direct == true) return true to "Requested the $label power change."
        return radioPanel(kind, "Change $label to ${if (enabled) "on" else "off"} in Android settings.")
    }

    fun pairedDevice(name: String): String? = bluetooth?.bondedDevices
        ?.filter { it.name?.equals(name, true) == true || it.address.equals(name, true) }
        ?.singleOrNull()?.address

    fun radioPanel(kind: String, instruction: String): Pair<Boolean, String> {
        val action = when {
            kind == "bluetooth" -> Settings.ACTION_BLUETOOTH_SETTINGS
            Build.VERSION.SDK_INT >= 29 -> Settings.Panel.ACTION_WIFI
            else -> Settings.ACTION_WIFI_SETTINGS
        }
        val ok = runtime.open(Intent(action), instruction)
        return ok to if (ok) instruction else "Open Android settings to make the requested change."
    }

    fun battery(): Pair<Boolean, String> {
        val data = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = data?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = data?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        if (level < 0 || scale <= 0) return false to "Battery status is unavailable."
        val charging = data?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0
        return true to "Battery is at ${100 * level / scale} percent${if (charging) " and plugged in" else ""}."
    }

    fun telemetry(): String {
        val memory = ActivityManager.MemoryInfo()
        context.getSystemService(ActivityManager::class.java).getMemoryInfo(memory)
        val disk = StatFs(context.filesDir.absolutePath)
        val freeMemory = if (memory.totalMem > 0) memory.availMem * 100 / memory.totalMem else 0
        val freeStorage = disk.availableBytes / (1024 * 1024)
        return "Memory is $freeMemory percent available. Storage has $freeStorage megabytes free."
    }

    fun torch(enabled: Boolean): Pair<Boolean, String> {
        val cameras = context.getSystemService(CameraManager::class.java)
        val camera = cameras.cameraIdList.firstOrNull {
            cameras.getCameraCharacteristics(it)[CameraCharacteristics.FLASH_INFO_AVAILABLE] == true
        } ?: return false to "This device has no flashlight."
        cameras.setTorchMode(camera, enabled)
        return true to if (enabled) "Flashlight on." else "Flashlight off."
    }

    fun dial(number: String): Pair<Boolean, String> {
        if (!number.matches(Regex("\\+?[0-9]{3,22}"))) return false to "Specify a valid phone number."
        val hasCall = context.checkSelfPermission(android.Manifest.permission.CALL_PHONE) == android.content.pm.PackageManager.PERMISSION_GRANTED
        val action = if (hasCall) Intent.ACTION_CALL else Intent.ACTION_DIAL
        val ok = runtime.open(Intent(action, Uri.fromParts("tel", number, null)), "Open the dialer for the confirmed number")
        return ok to when {
            !ok -> "A dialer is unavailable."
            hasCall -> "Calling $number."
            else -> "Requested the dialer."
        }
    }

    fun nightLight(): Pair<Boolean, String> {
        if (ShizukuBridge.isAuthorized()) {
            val current = ShizukuBridge.run("settings", "get", "secure", "night_display_activated").stdout
            val next = if (current == "1") "0" else "1"
            if (ShizukuBridge.run("settings", "put", "secure", "night_display_activated", next).ok) {
                return true to "Night Light ${if (next == "1") "enabled" else "disabled"}."
            }
        }
        return settings(Settings.ACTION_DISPLAY_SETTINGS, "Use Display settings to change Night Light.")
    }

    fun powerProfile(query: String): Pair<Boolean, String> {
        if (ShizukuBridge.isAuthorized()) {
            val saver = query.contains("saver", true) || query.contains("low", true) || query.contains("battery", true)
            val mode = if (saver) "1" else "0"
            if (ShizukuBridge.run("cmd", "power", "set-mode", mode).ok) {
                return true to if (saver) "Battery saver enabled." else "Standard power mode enabled."
            }
        }
        return settings(Settings.ACTION_BATTERY_SAVER_SETTINGS, "Use Battery Saver settings to change power behavior.")
    }

    fun dnd(query: String): Pair<Boolean, String> {
        val nm = context.getSystemService(NotificationManager::class.java)
        val enable = !query.contains("off", true) && !query.contains("disable", true)
        if (nm.isNotificationPolicyAccessGranted) {
            val filter = if (enable) NotificationManager.INTERRUPTION_FILTER_PRIORITY else NotificationManager.INTERRUPTION_FILTER_ALL
            nm.setInterruptionFilter(filter)
            return true to "Do Not Disturb ${if (enable) "enabled" else "disabled"}."
        }
        if (ShizukuBridge.isAuthorized()) {
            val arg = if (enable) "priority" else "off"
            if (ShizukuBridge.run("cmd", "notification", "set_dnd", arg).ok) {
                return true to "Do Not Disturb ${if (enable) "enabled" else "disabled"}."
            }
        }
        return settings(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS, "Grant Do Not Disturb access or enable Shizuku.")
    }

    fun closeApp(packageName: String): Pair<Boolean, String> {
        if (!packageName.matches(Regex("^[a-zA-Z0-9_.]+$"))) return false to "Could not identify that app package."
        if (packageName == context.packageName) return false to "Use Stop voice or close Mini Alexa manually."
        if (!ShizukuBridge.isAuthorized()) return false to "Enable Shizuku in Setup to close other apps."
        val res = ShizukuBridge.run("am", "force-stop", packageName)
        return res.ok to if (res.ok) "Closed $packageName." else "Could not close $packageName."
    }

    fun ring(): Pair<Boolean, String> {
        val ringtone = RingtoneManager.getRingtone(context, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM))
            ?: return false to "The alarm tone is unavailable."
        ringtone.play()
        Handler(Looper.getMainLooper()).postDelayed({ ringtone.stop() }, 8000)
        return true to "Ringing for eight seconds."
    }

    fun settings(action: String, description: String): Pair<Boolean, String> {
        val ok = runtime.open(Intent(action), description)
        return ok to if (ok) description else "Open Android settings for this action."
    }

    fun terminal(command: String): Pair<Boolean, String> {
        if (command.isBlank() || command.length > 4096 || '\u0000' in command) return false to "Specify a supported terminal command."
        if (context.checkSelfPermission("com.termux.permission.RUN_COMMAND") != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            return false to "Grant the optional Termux command permission in setup."
        }
        val intent = Intent("com.termux.RUN_COMMAND").setClassName("com.termux", "com.termux.app.RunCommandService")
            .putExtra("com.termux.RUN_COMMAND_PATH", "/data/data/com.termux/files/usr/bin/bash")
            .putExtra("com.termux.RUN_COMMAND_ARGUMENTS", arrayOf("-lc", command))
            .putExtra("com.termux.RUN_COMMAND_BACKGROUND", true)
        val accepted = runCatching { context.startService(intent) != null }.getOrDefault(false)
        return accepted to if (accepted) "Sent the confirmed command to Termux." else "Termux did not accept the command."
    }
}
