package com.minialexa.notes

import android.util.AtomicFile
import java.io.File
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

class NoteStorage(private val directory: File) {
    private var draft: File? = null
    private var finalFile: File? = null
    private var document = ""
    val active: Boolean get() = synchronized(this) { draft != null }
    var generation: Long = 0
        @Synchronized get
        private set
    private var started = 0L

    @Synchronized
    fun start(header: String) {
        check(draft == null)
        check(directory.isDirectory || directory.mkdirs())
        val stem = LocalDateTime.now().format(DateTimeFormatter.ofPattern("'discussion_'yyyy-MM-dd_HH-mm-ss"))
        val candidate = generateSequence(0) { it + 1 }
            .map { if (it == 0) File(directory, "$stem.md") else File(directory, "${stem}_$it.md") }
            .first { !it.exists() && !File(directory, ".live_${it.name}").exists() }
        val recovery = File(directory, ".live_${candidate.name}")
        commit(recovery, header)
        finalFile = candidate
        draft = recovery
        document = header
        generation += 1
        started = System.nanoTime()
    }

    @Synchronized
    fun append(lines: List<String>) {
        val recovery = draft ?: return
        if (lines.isEmpty()) return
        val updated = document + lines.joinToString("\n", postfix = "\n")
        commit(recovery, updated)
        document = updated
    }

    @Synchronized
    fun finish(footer: String): File? {
        val recovery = draft ?: return null
        val target = requireNotNull(finalFile)
        commit(target, document + footer)
        AtomicFile(recovery).delete()
        finalFile = null
        draft = null
        document = ""
        return target
    }

    @Synchronized fun snapshot() = document
    @Synchronized fun elapsedSeconds() = (System.nanoTime() - started) / 1e9

    fun files(): List<File> = directory.listFiles { file ->
        file.isFile && file.name.endsWith(".md")
    }?.sortedByDescending { it.lastModified() }.orEmpty()

    private fun commit(file: File, text: String) {
        val atomic = AtomicFile(file)
        val output = atomic.startWrite()
        try {
            output.write(text.toByteArray(Charsets.UTF_8))
            atomic.finishWrite(output)
        } catch (failure: Exception) {
            atomic.failWrite(output)
            throw failure
        }
    }
}
