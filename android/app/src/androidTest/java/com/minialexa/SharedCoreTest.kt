package com.minialexa

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.minialexa.notes.NoteStorage
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

@RunWith(AndroidJUnit4::class)
class SharedCoreTest {
    class Callback {
        fun invoke(action: String, args: String, prepare: Boolean): String =
            JSONObject().put("ok", action == "HELP" && !prepare).put("message", action).toString()
    }

    @Test fun sharedParserBootsAndFormatsNotes() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        val core = Python.getInstance().getModule("src.core.android_bridge")
        val root = File(context.cacheDir, "bridge-test")
        core.callAttr("initialize", Callback(), root.path)
        val reply = JSONObject(core.callAttr("process_json", "what all can you do for me").toString())
        assertEquals("ok", reply.getString("status"))
        assertEquals("HELP", reply.getString("message"))
        val storage = NoteStorage(File(root, "notes"))
        val header = JSONObject(core.callAttr("notes_json", "start").toString()).getString("header")
        storage.start(header)
        val outcome = JSONObject(core.callAttr("notes_json", "append", "We need to ship the update.").toString())
        storage.append(listOf(outcome.getJSONArray("lines").getString(0)))
        val footer = JSONObject(core.callAttr("notes_json", "finish", "", 5).toString()).getString("footer")
        assertTrue(storage.finish(footer)!!.readText().contains("**Action:**"))
    }
}
