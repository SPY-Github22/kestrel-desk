package com.minialexa.link

import android.app.KeyguardManager
import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import com.minialexa.bridge.AlexaRuntime
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

internal data class LinkedDesktop(val id: String, val name: String, val host: String, val port: Int, val pin: String, val mesh: String?) {
    fun toJson(): JSONObject = JSONObject().put("id", id).put("name", name).put("host", host)
        .put("port", port).put("pin", pin).put("mesh", mesh)

    companion object {
        fun fromJson(json: JSONObject) = LinkedDesktop(json.getString("id"), json.getString("name"), json.getString("host"),
            json.getInt("port"), json.getString("pin"), json.optString("mesh").ifBlank { null })
    }
}

internal class KestrelLinkClient(private val context: Context, private val runtime: AlexaRuntime) {
    data class State(val devices: List<LinkedDesktop> = emptyList(), val paths: Map<String, String> = emptyMap(),
        val paused: Boolean = false, val detail: String = "", val pairing: Boolean = false,
        val capabilities: Set<String> = LinkOperations.capabilities)

    private data class Endpoint(val host: String, val port: Int, val mesh: Boolean)
    private class Session(val endpoint: Endpoint) {
        @Volatile var socket: WebSocket? = null
        @Volatile var connected = false
        val waiting = ConcurrentHashMap<String, CompletableFuture<JSONObject?>>()
        val seen = LinkedHashSet<String>()
        @Volatile var presence: JSONObject? = null
        @Volatile var presenceAt = 0L
        @Volatile var wakeClaim: Pair<Double, Long>? = null
    }

    private val preferences = context.getSharedPreferences("kestrel_link", Context.MODE_PRIVATE)
    private val deviceId = preferences.getString("device_id", null) ?: linkOpId().also {
        check(preferences.edit().putString("device_id", it).commit())
    }
    private val identity by lazy { LinkIdentity(deviceId) }
    internal val database by lazy { LinkDatabase(context) }
    private val control = Executors.newSingleThreadScheduledExecutor()
    private val tasks = Executors.newCachedThreadPool()
    private val connectivity = context.getSystemService(ConnectivityManager::class.java)
    private val nsd = context.getSystemService(NsdManager::class.java)
    private val sessions = ConcurrentHashMap<String, Session>()
    private val upgrades = mutableMapOf<String, Session>()
    private val revoked = ConcurrentHashMap.newKeySet<String>()
    private val clients = ConcurrentHashMap<String, OkHttpClient>()
    private val discovered = mutableMapOf<String, Endpoint>()
    private val attempts = mutableMapOf<String, Int>()
    private var discovery: NsdManager.DiscoveryListener? = null
    private var resolving = false
    private var enabled = false
    private var callbackRegistered = false
    private var pairingVersion = 0
    @Volatile private var lastInteraction = SystemClock.elapsedRealtime()
    private val current = MutableStateFlow(State(readPeers(), paused = preferences.getBoolean("paused", false),
        capabilities = enabledCapabilities()))
    val state = current.asStateFlow()

    private fun readPeers(): List<LinkedDesktop> = runCatching {
        val peers = JSONArray(preferences.getString("peers", "[]"))
        List(peers.length()) { LinkedDesktop.fromJson(peers.getJSONObject(it)) }
    }.getOrDefault(emptyList())

    private fun savePeers(peers: List<LinkedDesktop>) {
        check(preferences.edit().putString("peers", JSONArray(peers.map { it.toJson() }).toString()).commit())
        current.value = current.value.copy(devices = peers)
    }

    fun userActive() { lastInteraction = SystemClock.elapsedRealtime() }

    fun hasPeers() = current.value.devices.isNotEmpty()
    fun isPaused() = preferences.getBoolean("paused", false)
    fun enabledCapabilities(): Set<String> =
        preferences.getStringSet("capabilities", LinkOperations.capabilities).orEmpty().toSet()

    fun toggleCapabilities(group: Set<String>) {
        val previous = enabledCapabilities()
        val updated = if (previous.containsAll(group)) previous - group else previous + group
        check(preferences.edit().putStringSet("capabilities", updated).commit())
        control.execute { current.value = current.value.copy(capabilities = updated) }
    }

    private val networkChanges = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) { control.execute { networkChanged() } }
        override fun onLost(network: Network) { control.execute { networkChanged() } }
    }

    private fun networkChanged() {
        if (!enabled || isPaused()) return
        attempts.clear()
        sessions.keys.toList().forEach(::disconnect)
        state.value.devices.forEach { connect(it) }
    }

    fun start() = control.execute {
        if (enabled || Build.VERSION.SDK_INT < 29) return@execute
        enabled = true
        callbackRegistered = runCatching { connectivity.registerDefaultNetworkCallback(networkChanges) }.isSuccess
        if (!state.value.paused) {
            discover()
            state.value.devices.forEach { connect(it) }
        }
    }

    fun stop() = control.execute {
        enabled = false
        pairingVersion++
        if (callbackRegistered) runCatching { connectivity.unregisterNetworkCallback(networkChanges) }
        callbackRegistered = false
        discovery?.let { runCatching { nsd.stopServiceDiscovery(it) } }
        discovery = null
        sessions.keys.toList().forEach(::disconnect)
    }

    fun setPaused(paused: Boolean) {
        // The runtime checks this preference at the point of execution, even before socket cleanup.
        check(preferences.edit().putBoolean("paused", paused).commit())
        control.execute {
            current.value = current.value.copy(paused = paused, detail = if (paused) "Link paused." else "")
            if (paused) {
                pairingVersion++
                sessions.keys.toList().forEach(::disconnect)
            } else {
                attempts.clear()
                if (enabled) {
                    discover()
                    state.value.devices.forEach { connect(it) }
                }
            }
        }
    }

    fun unpair(device: LinkedDesktop) {
        revoked.add(device.id)
        control.execute {
            savePeers(state.value.devices.filterNot { it.id == device.id })
            disconnect(device.id)
            clients.remove(device.pin)?.let { it.dispatcher.cancelAll(); it.connectionPool.evictAll() }
            database.revoke(device.id)
            database.audit(device.id, "LINK", "unpaired")
        }
    }

    fun setMesh(device: LinkedDesktop, host: String) {
        control.execute {
            val address = host.trim()
            if (address.isNotEmpty() && !PairInvitation.validHost(address)) {
                current.value = current.value.copy(detail = "Enter a Tailscale or WireGuard host name or IP address.")
                return@execute
            }
            val updated = device.copy(mesh = address.ifBlank { null })
            savePeers(state.value.devices.map { if (it.id == device.id) updated else it })
            disconnect(device.id)
            attempts.remove(device.id)
            if (enabled) connect(updated)
        }
    }

    fun rename(device: LinkedDesktop, name: String) {
        control.execute {
            val alias = name.trim()
            if (alias.isNotEmpty() && alias.length <= 64 && alias.none(Char::isISOControl)) {
                savePeers(state.value.devices.map { if (it.id == device.id) it.copy(name = alias) else it })
            }
        }
    }

    fun pair(text: String, onReady: () -> Unit) {
        control.execute {
            if (Build.VERSION.SDK_INT < 29) {
                current.value = current.value.copy(detail = "Kestrel Link requires Android 10 or later.")
                return@execute
            }
            if (state.value.paused) {
                current.value = current.value.copy(detail = "Resume Kestrel Link to pair.")
                return@execute
            }
            val invitation = runCatching { PairInvitation.parse(text) }.getOrElse {
                current.value = current.value.copy(detail = "Scan or paste a valid Kestrel pairing invitation.")
                return@execute
            }
            val version = ++pairingVersion
            current.value = current.value.copy(detail = "Contacting laptop…", pairing = true)
            tasks.execute {
                val paired = runCatching {
                    val pairingClient = identity.client(invitation.pin, mutual = false)
                    try {
                        val request = JSONObject().put("token", invitation.token).put("device_id", deviceId)
                            .put("name", (Build.MODEL ?: "Android").take(64)).put("kind", "phone").put("certificate", identity.pem)
                        val initial = exchange(pairingClient, invitation, request)
                        if (!initial.optBoolean("ok")) error("This pairing invitation was rejected.")
                        val token = initial.getString("check_token")
                        control.execute {
                            if (pairingVersion == version) current.value = current.value.copy(
                                detail = "Approve on the laptop. Compare your phone fingerprint:\n${identity.fingerprint}",
                            )
                        }
                        val deadline = SystemClock.elapsedRealtime() + 115_000
                        var response = JSONObject()
                        while (SystemClock.elapsedRealtime() < deadline && !preferences.getBoolean("paused", false)) {
                            Thread.sleep(2_000)
                            response = exchange(pairingClient, invitation, JSONObject().put("check_token", token))
                            if (!response.optBoolean("pending")) break
                        }
                        check(response.optBoolean("ok") && !response.optBoolean("pending")) { "Laptop approval expired." }
                        val id = response.getString("device_id")
                        check(validLinkId(id) && id != deviceId)
                        LinkedDesktop(id, response.getString("name").take(64), invitation.host, invitation.port, invitation.pin, null)
                    } finally {
                        pairingClient.dispatcher.cancelAll()
                        pairingClient.connectionPool.evictAll()
                    }
                }
                control.execute completed@{
                    if (pairingVersion != version || state.value.paused) return@completed
                    val device = paired.getOrNull()
                    if (device != null) {
                        savePeers(state.value.devices.filterNot { it.id == device.id } + device)
                        revoked.remove(device.id)
                        current.value = current.value.copy(detail = "Paired ${device.name}.", pairing = false)
                        database.audit(device.id, "LINK", "paired")
                        onReady()
                        if (enabled) connect(device)
                    } else {
                        current.value = current.value.copy(detail = "Pairing failed or expired. Create a new invitation.", pairing = false)
                    }
                }
            }
        }
    }

    private fun exchange(client: OkHttpClient, invitation: PairInvitation, payload: JSONObject): JSONObject {
        val response = CompletableFuture<JSONObject>()
        val socket = client.newWebSocket(request(invitation.host, invitation.port + 1, "pair"), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, handshake: Response) { webSocket.send(payload.toString()) }
            override fun onMessage(webSocket: WebSocket, text: String) {
                runCatching { require(text.length <= 16_384); JSONObject(text) }
                    .onSuccess(response::complete).onFailure(response::completeExceptionally)
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, handshake: Response?) {
                response.completeExceptionally(t)
            }
        })
        return try { response.get(7, TimeUnit.SECONDS) } finally { socket.close(1000, null); socket.cancel() }
    }

    private fun request(host: String, port: Int, vararg segments: String): Request = Request.Builder()
        .url(HttpUrl.Builder().scheme("https").host(host.removeSuffix(".")).port(port).apply {
            segments.forEach { addPathSegment(it) }
        }.build()).build()

    fun resolve(alias: String): LinkedDesktop {
        val matches = state.value.devices.filter { it.name.equals(alias, true) || it.id == alias }
            .ifEmpty { state.value.devices.takeIf { alias == "laptop" }.orEmpty() }
        require(matches.isNotEmpty()) { "No paired device matches $alias." }
        require(matches.size == 1) { "Which device: ${matches.joinToString { it.name }}?" }
        return matches.single()
    }

    fun allowed(peer: String): Boolean = !preferences.getBoolean("paused", false) &&
        peer !in revoked && state.value.devices.any { it.id == peer }

    private fun connect(peer: LinkedDesktop, preferred: Endpoint? = null) {
        if (!enabled || !allowed(peer.id)) return
        if (preferred == null && sessions.containsKey(peer.id)) return
        if (preferred != null && (sessions[peer.id]?.endpoint?.mesh != true || peer.id in upgrades)) return
        val candidates = listOfNotNull(discovered[peer.id], Endpoint(peer.host, peer.port, false),
            peer.mesh?.let { Endpoint(it, peer.port, true) }).distinct()
        val attempt = attempts[peer.id] ?: 0
        val endpoint = preferred ?: candidates[attempt % candidates.size]
        val session = Session(endpoint)
        if (preferred == null) sessions[peer.id] = session else upgrades[peer.id] = session
        val client = runCatching { clients.getOrPut(peer.pin) { identity.client(peer.pin, mutual = true) } }.getOrElse {
            failed(peer, session)
            return
        }
        val path = if (endpoint.mesh) arrayOf("link", "mesh") else arrayOf("link")
        session.socket = client.newWebSocket(request(endpoint.host, endpoint.port, *path), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                control.execute opened@{
                    if ((sessions[peer.id] !== session && upgrades[peer.id] !== session) || !allowed(peer.id)) {
                        webSocket.cancel()
                        return@opened
                    }
                    if (upgrades.remove(peer.id, session)) {
                        sessions.put(peer.id, session)?.let { previous ->
                            previous.socket?.cancel()
                            previous.waiting.values.forEach { it.complete(null) }
                        }
                    }
                    session.connected = true
                    current.value = state.value.copy(paths = state.value.paths + (peer.id to if (endpoint.mesh) "Mesh" else "LAN"))
                    publish(peer.id, session)
                    tasks.execute { drain(peer, session) }
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val frame = runCatching { readFrame(text) }.getOrElse { webSocket.close(1008, null); return }
                control.execute { handle(peer, session, frame) }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, null)
                control.execute { failed(peer, session) }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                control.execute { failed(peer, session) }
            }
        })
    }

    private fun failed(peer: LinkedDesktop, session: Session) {
        if (upgrades.remove(peer.id, session)) {
            if (peer.id !in sessions.keys) control.schedule({ connect(peer) }, 500, TimeUnit.MILLISECONDS)
            return
        }
        if (sessions[peer.id] !== session) return
        val previous = attempts[peer.id] ?: 0
        val attempt = if (session.connected) 1 else previous + 1
        attempts[peer.id] = attempt
        disconnect(peer.id, keepUpgrade = true)
        val delay = if (attempt == 1) 150L else listOf(1, 2, 5, 10, 30)[(attempt - 2).coerceIn(0, 4)] * 1000L
        control.schedule({
            if (peer.id !in upgrades) state.value.devices.firstOrNull { it.id == peer.id }?.let { connect(it) }
        }, delay + (0L..200L).random(), TimeUnit.MILLISECONDS)
    }

    private fun disconnect(id: String, keepUpgrade: Boolean = false) {
        if (!keepUpgrade) upgrades.remove(id)?.socket?.cancel()
        val session = sessions.remove(id) ?: return
        session.socket?.cancel()
        session.waiting.values.forEach { it.complete(null) }
        current.value = state.value.copy(paths = state.value.paths - id)
    }

    private fun handle(peer: LinkedDesktop, session: Session, frame: JSONObject) {
        if (sessions[peer.id] !== session || !allowed(peer.id)) return
        val id = frame.getString("id")
        if (!session.seen.add(id)) return
        if (session.seen.size > 1024) session.seen.remove(session.seen.first())
        val opId = frame.getString("op_id")
        val payload = frame.getJSONObject("payload")
        when (frame.getString("type")) {
            "reply" -> {
                val message = payload.opt("message")
                val ok = payload.opt("ok")
                val answer = if (message is String && ok is Boolean) {
                    linkReply(ok, message.filterNot { it.isISOControl() || Character.getType(it) == Character.FORMAT.toInt() }.take(900))
                } else linkReply(false, "The linked device returned an invalid response.")
                val token = payload.optString("confirm_id")
                if (token.matches(Regex("[A-Za-z0-9_-]{22,64}"))) answer.put("confirm_id", token)
                session.waiting[opId]?.complete(answer)
            }
            "presence" -> {
                session.presence = payload
                session.presenceAt = SystemClock.elapsedRealtime()
            }
            "wake_claim" -> {
                val score = payload.optDouble("rms")
                val now = SystemClock.elapsedRealtime()
                if (!session.endpoint.mesh && score in 0.0..32768.0 &&
                    now - (session.wakeClaim?.second ?: -1_000) > 350) session.wakeClaim = score to now
            }
            "exec" -> runtime.receiveLinkedOperation(peer.id, opId, payload) { answer ->
                control.execute {
                    if (sessions[peer.id] === session && allowed(peer.id)) session.socket?.send(linkFrame("reply", opId, answer))
                }
            }
            "tasks" -> tasks.execute {
                val response = if (payload.length() == 0) linkReply(true, "Here are this device's link tasks.")
                    .put("tasks", JSONArray(database.tasks().take(30).map { task ->
                        JSONObject().put("number", task.number).put("target_device_id", task.target).put("status", task.state)
                            .put("actions", JSONArray((0 until task.actions.length()).map { task.actions.getJSONObject(it).getString("name") }))
                    })) else if (payload.length() == 1 && payload.optLong("cancel", -1) > 0 && allowed(peer.id)) {
                    val ok = database.cancel(payload.getLong("cancel"))
                    database.audit(peer.id, "TASK_CANCEL", if (ok) "success" else "rejected")
                    linkReply(ok, if (ok) "Queued task cancelled." else "That task is already sending, finished, or missing.")
                } else linkReply(false, "Invalid task request.")
                if (sessions[peer.id] === session && allowed(peer.id)) session.socket?.send(linkFrame("reply", opId, response))
            }
        }
    }

    fun shouldAnswerWake(rms: Double): Boolean {
        val peers = sessions.entries.filter { (id, session) ->
            session.connected && !session.endpoint.mesh && allowed(id)
        }
        if (peers.isEmpty()) return true
        val now = SystemClock.elapsedRealtime()
        val frame = linkFrame("wake_claim", linkOpId(), JSONObject().put("rms", rms))
        peers.forEach { it.value.socket?.send(frame) }
        Thread.sleep(35)
        return peers.none { (peer, session) ->
            val claim = session.wakeClaim
            claim != null && claim.second >= now - 350 &&
                (claim.first > rms || claim.first == rms && peer > deviceId)
        }
    }

    private fun publish(peerId: String, session: Session) {
        if (!enabled || sessions[peerId] !== session || !allowed(peerId)) return
        val battery = context.getSystemService(BatteryManager::class.java)
        val presence = JSONObject()
            .put("screen_on", context.getSystemService(PowerManager::class.java).isInteractive)
            .put("locked", context.getSystemService(KeyguardManager::class.java).isDeviceLocked)
            .put("idle_sec", (SystemClock.elapsedRealtime() - lastInteraction) / 1000)
            .put("battery", battery.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY))
            .put("charging", battery.isCharging)
            .put("capabilities", JSONArray(enabledCapabilities().sorted()))
        session.socket?.send(linkFrame("presence", linkOpId(), presence))
        control.schedule({ publish(peerId, session) }, 15, TimeUnit.SECONDS)
    }

    fun send(peer: LinkedDesktop, actions: JSONArray, opId: String = linkOpId(), confirm: String? = null, deadline: Long? = null): JSONObject? {
        val session = sessions[peer.id]?.takeIf { it.connected } ?: return null
        if (!allowed(peer.id)) return null
        val waiting = CompletableFuture<JSONObject?>()
        if (session.waiting.putIfAbsent(opId, waiting) != null) return null
        return try {
            val payload = JSONObject().put("actions", actions).put("confirm_id", confirm).put("deadline", deadline)
            if (session.socket?.send(linkFrame("exec", opId, payload)) != true) null
            else runCatching { waiting.get(12, TimeUnit.SECONDS) }.getOrNull()
        } finally { session.waiting.remove(opId) }
    }

    fun enqueue(peer: LinkedDesktop, actions: JSONArray, deadline: Long, operation: String = linkOpId()): Long {
        check(allowed(peer.id)) { "Resume Kestrel Link before queuing work." }
        linkFrame("exec", operation, JSONObject().put("actions", actions).put("deadline", deadline))
        val number = database.enqueue(peer.id, actions, deadline, operation)
        sessions[peer.id]?.let { session -> tasks.execute { drain(peer, session) } }
        return number
    }

    private fun drain(peer: LinkedDesktop, session: Session) {
        for (task in database.tasks(peer.id, pendingOnly = true)) {
            if (sessions[peer.id] !== session || !allowed(peer.id)) break
            if (session.waiting.containsKey(task.opId) || !database.sent(task.opId)) continue
            val answer = send(peer, task.actions, task.opId, deadline = task.deadline) ?: break
            if (database.done(task.opId, answer)) notifyCompletion(task, peer, answer.optBoolean("ok"))
        }
    }

    private fun notifyCompletion(task: QueuedLinkTask, peer: LinkedDesktop, success: Boolean) {
        val now = SystemClock.elapsedRealtime()
        val screenOn = context.getSystemService(PowerManager::class.java).isInteractive
        val locked = context.getSystemService(KeyguardManager::class.java).isDeviceLocked
        val localIdle = if (screenOn && !locked) (now - lastInteraction) / 1_000 else Long.MAX_VALUE
        val activeDesktop = sessions.entries.filter { (id, session) ->
            session.connected && allowed(id) && now - session.presenceAt < 35_000 &&
                session.presence?.optBoolean("locked", true) == false &&
                session.presence?.optBoolean("screen_on", false) == true &&
                (session.presence?.optLong("idle_sec", Long.MAX_VALUE) ?: Long.MAX_VALUE) < minOf(localIdle, 120)
        }.minByOrNull { it.value.presence?.optLong("idle_sec", Long.MAX_VALUE) ?: Long.MAX_VALUE }
        val delivered = activeDesktop?.value?.socket?.send(linkFrame("task_reply", task.opId,
            JSONObject().put("number", task.number).put("ok", success))) == true
        if (!delivered) runtime.linkTaskCompleted(task.number, peer.name, success)
    }

    private fun discover() {
        if (discovery != null) return
        val listener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(serviceType: String) = Unit
            override fun onDiscoveryStopped(serviceType: String) = Unit
            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                control.execute { if (discovery === this) discovery = null }
            }
            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) = Unit
            override fun onServiceLost(service: NsdServiceInfo) = Unit
            override fun onServiceFound(service: NsdServiceInfo) {
                control.execute {
                    if (!enabled || resolving || service.serviceType != "_kestrel._tcp.") return@execute
                    resolving = true
                    runCatching {
                        @Suppress("DEPRECATION")
                        nsd.resolveService(service, object : NsdManager.ResolveListener {
                            override fun onResolveFailed(service: NsdServiceInfo, errorCode: Int) {
                                control.execute { resolving = false }
                            }
                            override fun onServiceResolved(info: NsdServiceInfo) {
                                control.execute {
                                    resolving = false
                                    val resolvedId = info.attributes["id"]?.toString(Charsets.UTF_8)
                                    val peer = state.value.devices.firstOrNull { it.id == resolvedId }
                                    @Suppress("DEPRECATION")
                                    val address = info.host?.hostAddress
                                    if (peer != null && address != null && info.port == peer.port) {
                                        val endpoint = Endpoint(address.substringBefore('%'), info.port, false)
                                        discovered[peer.id] = endpoint
                                        if (sessions[peer.id]?.connected != true) {
                                            disconnect(peer.id)
                                            attempts.remove(peer.id)
                                            connect(peer)
                                        } else if (sessions[peer.id]?.endpoint?.mesh == true) {
                                            connect(peer, endpoint)
                                        }
                                    }
                                }
                            }
                        })
                    }.onFailure { resolving = false }
                }
            }
        }
        discovery = listener
        runCatching { nsd.discoverServices("_kestrel._tcp.", NsdManager.PROTOCOL_DNS_SD, listener) }
            .onFailure { discovery = null }
    }
}
