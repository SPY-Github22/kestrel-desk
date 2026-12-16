package com.minialexa.voice

import ai.onnxruntime.OnnxJavaType
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import ai.onnxruntime.TensorInfo
import android.content.Context
import android.system.Os
import android.system.OsConstants
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.nio.FloatBuffer
import java.security.MessageDigest

internal class AndroidSpeakerVerifier(private val context: Context) {
    private data class Model(
        val env: OrtEnvironment, val session: OrtSession, val input: String,
        val output: String, val width: Int, val hash: String,
    )

    private val profile = File(context.filesDir, "owner_voiceprint.json")
    private val prefs = context.getSharedPreferences("mini-alexa-owner", Context.MODE_PRIVATE)
    @Volatile private var model: Model? = null

    val enrolled get() = profile.exists() || runCatching { Os.lstat(profile.path) }.isSuccess
    val locked get() = prefs.getBoolean("speaker_lock", false)
    val modelAvailable get() = "speaker_embed.onnx" in context.assets.list("").orEmpty()

    @Synchronized private fun model(): Model {
        model?.let { return it }
        require(modelAvailable) { "Install an APK with the local speaker model." }
        val bytes = context.assets.open("speaker_embed.onnx").use { it.readBytes() }
        val hash = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it.toInt() and 255) }
        val env = OrtEnvironment.getEnvironment()
        val session = OrtSession.SessionOptions().use {
            it.setIntraOpNumThreads(1)
            it.setInterOpNumThreads(1)
            env.createSession(bytes, it)
        }
        try {
            val input = session.inputInfo.entries.single()
            val features = input.value.info as TensorInfo
            require(features.type == OnnxJavaType.FLOAT && features.shape.size == 3 && features.shape.last() == 80L)
            val output = session.outputInfo["embs"] ?: session.outputInfo.values.single()
            val embedding = output.info as TensorInfo
            require(embedding.type == OnnxJavaType.FLOAT && embedding.shape.size == 2 && embedding.shape.last() in 1L..4096L)
            val width = embedding.shape.last().toInt()
            return Model(env, session, input.key, output.name, width, hash).also { model = it }
        } catch (e: Exception) {
            session.close()
            throw e
        }
    }

    private fun profiles(value: JSONObject, model: Model): List<FloatArray> {
        require(value.getInt("version") == 1 && value.getString("model_sha256") == model.hash) {
            "The voiceprint belongs to a different speaker model."
        }
        val entries = value.getJSONArray("embeddings")
        require(entries.length() in 1..16)
        return List(entries.length()) { index ->
            val row = entries.getJSONArray(index)
            require(row.length() == model.width)
            SpeakerFeatures.normalize(FloatArray(row.length()) { row.getDouble(it).toFloat() })
        }
    }

    @Synchronized private fun loadProfiles(model: Model): List<FloatArray> {
        val info = Os.lstat(profile.path)
        require(OsConstants.S_ISREG(info.st_mode) && info.st_size in 1..MAX_PROFILE_BYTES)
        require(info.st_mode and 0x1ff == 0x100) { "The owner voiceprint must be read-only." }
        return profiles(JSONObject(profile.readText()), model)
    }

    fun setLocked(enabled: Boolean): Pair<Boolean, String> {
        if (enabled) {
            if (!enrolled) return false to "Enroll or import your owner voiceprint in Setup first."
            if (!runCatching { loadProfiles(model()) }.isSuccess) {
                return false to "The owner voiceprint or speaker model is unavailable."
            }
        }
        if (!prefs.edit().putBoolean("speaker_lock", enabled).commit()) return false to "Could not save the speaker setting."
        return true to if (enabled) "I'll only respond to the enrolled owner." else "I can listen to other voices again."
    }

    fun embed(pcm: ShortArray): FloatArray {
        val features = SpeakerFeatures.logMel(pcm)
        val model = model()
        val shape = longArrayOf(1, (features.size / SpeakerFeatures.BINS).toLong(), SpeakerFeatures.BINS.toLong())
        return OnnxTensor.createTensor(model.env, FloatBuffer.wrap(features), shape).use { tensor ->
            model.session.run(mapOf(model.input to tensor), setOf(model.output)).use { result ->
                val output = (result[0].value as? Array<*>)?.singleOrNull() as? FloatArray
                    ?: error("The speaker model returned an invalid embedding.")
                require(output.size == model.width)
                SpeakerFeatures.normalize(output)
            }
        }
    }

    fun verify(pcm: ShortArray): Boolean = runCatching {
        val profiles = loadProfiles(model())
        val current = embed(pcm)
        profiles.maxOf { SpeakerFeatures.cosine(it, current) } >= 0.62
    }.getOrDefault(false)

    fun enroll(samples: List<FloatArray>) {
        val model = model()
        val embedding = SpeakerFeatures.enrollment(samples)
        save(JSONObject().put("version", 1).put("model_sha256", model.hash)
            .put("embeddings", JSONArray().put(JSONArray(embedding.toList()))))
    }

    @Synchronized fun save(value: JSONObject) {
        require(!enrolled) { "An owner voiceprint already exists." }
        val rows = profiles(value, model())
        val canonical = JSONObject().put("version", 1).put("model_sha256", model().hash)
            .put("embeddings", JSONArray(rows.map { JSONArray(it.toList()) }))
        val staged = File.createTempFile(".owner-voice-", ".json", context.filesDir)
        try {
            FileOutputStream(staged).use {
                it.write(canonical.toString().toByteArray())
                it.fd.sync()
            }
            Os.chmod(staged.path, 0x100)
            Os.link(staged.path, profile.path)
        } finally {
            staged.delete()
        }
    }

    companion object { const val MAX_PROFILE_BYTES = 1024L * 1024L }
}
