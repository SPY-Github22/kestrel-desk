package com.minialexa.link

import org.json.JSONObject
import java.net.URI
import java.net.URLDecoder
import java.util.UUID
import kotlin.math.abs

internal const val FRAME_LIMIT = 65_536

internal data class PairInvitation(val host: String, val port: Int, val pin: String, val token: String) {
    companion object {
        private val hostname = Regex("[a-zA-Z0-9._:%-]{1,253}")
        private val fingerprint = Regex("[0-9a-f]{64}")
        private val secret = Regex("[A-Za-z0-9_-]{22}")

        fun parse(text: String): PairInvitation {
            val uri = URI(text.trim())
            val names = setOf("host", "port", "cert_fp", "pair_token")
            require(uri.scheme == "kestrel" && uri.rawAuthority == "pair" && uri.rawPath.isNullOrEmpty() && uri.fragment == null)
            val fields = requireNotNull(uri.rawQuery).split('&').map {
                val pair = it.split('=', limit = 2)
                require(pair.size == 2)
                pair[0] to URLDecoder.decode(pair[1], "UTF-8")
            }
            val data = fields.toMap()
            require(fields.size == names.size && data.keys == names)
            val host = data.getValue("host")
            val port = requireNotNull(data.getValue("port").toIntOrNull())
            val pin = data.getValue("cert_fp")
            val token = data.getValue("pair_token")
            require(hostname.matches(host) && port in 1..65534 && fingerprint.matches(pin) && secret.matches(token))
            return PairInvitation(host, port, pin, token)
        }

        fun validHost(host: String) = hostname.matches(host)
    }
}

internal fun linkOpId(): String = UUID.randomUUID().toString()

internal fun validLinkId(text: String): Boolean = text.length == 36 && runCatching {
    val uuid = UUID.fromString(text)
    uuid.version() == 4 && uuid.toString() == text
}.getOrDefault(false)

internal fun linkFrame(type: String, operation: String, payload: JSONObject): String =
    JSONObject().put("v", 1).put("id", linkOpId()).put("op_id", operation)
        .put("ts", System.currentTimeMillis() / 1000).put("type", type).put("payload", payload)
        .toString().also { require(it.toByteArray().size <= FRAME_LIMIT) }

internal fun linkReply(ok: Boolean, message: String): JSONObject = JSONObject().put("ok", ok).put("message", message)

internal fun readFrame(text: String): JSONObject {
    require(text.length <= FRAME_LIMIT && text.toByteArray().size <= FRAME_LIMIT)
    val frame = JSONObject(text)
    require(frame.keys().asSequence().toSet() == setOf("v", "id", "op_id", "ts", "type", "payload"))
    require(frame.opt("v") == 1 && validLinkId(frame.getString("id")) && validLinkId(frame.getString("op_id")))
    require(abs(System.currentTimeMillis() / 1000.0 - (frame.get("ts") as Number).toDouble()) <= 30)
    require(frame.get("payload") is JSONObject)
    return frame
}
