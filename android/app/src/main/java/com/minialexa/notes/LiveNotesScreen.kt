package com.minialexa.notes

import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.minialexa.bridge.AlexaRuntime
import java.io.File

@Composable
fun LiveNotesScreen(runtime: AlexaRuntime, recording: Boolean, liveText: String) {
    var selected by remember { mutableStateOf<File?>(null) }
    val export = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("text/markdown")) { uri ->
        val file = selected
        if (file != null && uri != null) {
            runCatching {
                runtime.context.contentResolver.openOutputStream(uri)!!.use { out ->
                    file.inputStream().use { it.copyTo(out) }
                }
            }.onSuccess { runtime.status("Notes exported.") }.onFailure { runtime.status("Could not export that file.") }
        }
    }
    Text("Live notes", style = MaterialTheme.typography.titleLarge)
    OutlinedButton(onClick = { runtime.submit(if (recording) "stop taking notes" else "start taking notes") }) {
        Text(if (recording) "Stop and save" else "Start taking notes")
    }
    val preview = selected?.takeIf { !recording }?.let { runCatching { it.readText() }.getOrNull() } ?: liveText
    if (preview.isNotBlank()) Text(preview.takeLast(6000))
    runtime.notes.files().take(10).forEach { file ->
        OutlinedButton(onClick = { selected = file }) {
            Text(if (file.name.startsWith(".live_")) "Recover ${file.name.removePrefix(".live_")}" else file.name)
        }
    }
    selected?.let { file ->
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { export.launch(file.name.removePrefix(".live_")) }) { Text("Export") }
            OutlinedButton(onClick = {
                val uri = FileProvider.getUriForFile(runtime.context, "${runtime.context.packageName}.notes", file)
                val share = Intent(Intent.ACTION_SEND).setType("text/markdown").putExtra(Intent.EXTRA_STREAM, uri)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                runtime.open(Intent.createChooser(share, "Share notes"), "Share the selected notes")
            }) { Text("Share") }
        }
    }
}
