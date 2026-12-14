package com.minialexa.system

import android.content.pm.PackageManager
import rikka.shizuku.Shizuku
import java.io.BufferedReader
import java.io.InputStreamReader
import java.util.concurrent.TimeUnit

/**
 * Optional ADB-level privilege bridge via Shizuku (no root required).
 * Only executes fixed, structured argument vectors — never raw shell strings.
 */
object ShizukuBridge {
    private const val REQUEST_CODE = 1042

    fun isRunning(): Boolean = runCatching { Shizuku.pingBinder() }.getOrDefault(false)

    fun isAuthorized(): Boolean = isRunning() &&
        runCatching { Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED }.getOrDefault(false)

    fun requestPermission(): Boolean {
        if (!isRunning()) return false
        if (isAuthorized()) return true
        return runCatching {
            Shizuku.requestPermission(REQUEST_CODE)
            true
        }.getOrDefault(false)
    }

    data class ExecResult(val ok: Boolean, val stdout: String, val exitCode: Int)

    fun run(vararg argv: String, timeoutSeconds: Long = 5): ExecResult {
        if (!isAuthorized() || argv.isEmpty()) return ExecResult(false, "", -1)
        return runCatching {
            val method = Shizuku::class.java.getDeclaredMethod(
                "newProcess",
                Array<String>::class.java,
                Array<String>::class.java,
                String::class.java,
            ).apply { isAccessible = true }
            val process = method.invoke(null, argv, null, null) as Process
            val finished = process.waitFor(timeoutSeconds, TimeUnit.SECONDS)
            if (!finished) {
                process.destroyForcibly()
                return ExecResult(false, "", -1)
            }
            val output = BufferedReader(InputStreamReader(process.inputStream)).use { it.readText().trim() }
            ExecResult(process.exitValue() == 0, output, process.exitValue())
        }.getOrElse { ExecResult(false, "", -1) }
    }
}
