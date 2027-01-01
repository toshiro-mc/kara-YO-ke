package app.karayoke.tv

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.os.SystemClock
import java.io.Closeable
import java.io.IOException
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.ByteBuffer
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.SynchronousQueue
import java.util.concurrent.ThreadFactory
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit.MILLISECONDS
import java.util.concurrent.TimeUnit.SECONDS
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/** One LAN interface, never the wildcard or public address. */
internal class GuestNetwork(val address: Inet4Address, private val prefix: Int, val unregister: () -> Unit) {
    fun allows(peer: InetAddress): Boolean {
        if (peer !is Inet4Address || prefix !in 1..32) return false
        if (address.isSiteLocalAddress && !peer.isSiteLocalAddress) return false
        val diff = ByteBuffer.wrap(peer.address).int xor ByteBuffer.wrap(address.address).int
        return (diff ushr (32 - prefix)) == 0
    }
}

private fun NetworkCapabilities?.isHomeLan(): Boolean = this != null && !hasTransport(NetworkCapabilities.TRANSPORT_VPN)
    && (hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))

private fun localNetwork(context: Context, lost: () -> Unit): GuestNetwork {
    val manager = context.getSystemService(ConnectivityManager::class.java) ?: throw IOException()
    val network = manager.activeNetwork ?: throw IOException()
    if (!manager.getNetworkCapabilities(network).isHomeLan()) throw IOException()
    val local = manager.getLinkProperties(network)?.linkAddresses?.firstOrNull {
        it.address is Inet4Address && it.address.isSiteLocalAddress && it.prefixLength in 1..32
    } ?: throw IOException()
    val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(current: Network) { if (current != network) lost() }
        override fun onLost(current: Network) { if (current == network) lost() }
        override fun onLinkPropertiesChanged(current: Network, properties: LinkProperties) {
            if (current == network && local !in properties.linkAddresses) lost()
        }
        override fun onCapabilitiesChanged(current: Network, caps: NetworkCapabilities) {
            if (current == network && !caps.isHomeLan()) lost()
        }
    }
    manager.registerDefaultNetworkCallback(callback)
    return GuestNetwork(local.address as Inet4Address, local.prefixLength) {
        manager.unregisterNetworkCallback(callback)
    }
}

/**
 * Single-use. Binding, loading assets and servicing sockets stay off the UI and player threads.
 * Short HTTP tasks and idle WebSocket readers have separate bounded pools, so ten connected
 * phones can still make requests. Changes generate a single invalidation, never a timer poll.
 */
internal class GuestServer(
    private val api: GuestApi,
    private val onGuestsChanged: () -> Unit,
    private val asset: (String) -> ByteArray,
    private val network: (() -> Unit) -> GuestNetwork,
    now: () -> Long
) : Closeable {
    constructor(context: Context, api: GuestApi, onGuestsChanged: () -> Unit) : this(
        api, onGuestsChanged,
        { name -> context.assets.open("remote/$name").use { it.readBytes() } },
        { lost -> localNetwork(context, lost) }, SystemClock::elapsedRealtime
    )

    private val access = GuestAccess(now)
    private val listener = ServerSocket()
    private val clients = ConcurrentHashMap.newKeySet<Socket>()
    private val streams = ConcurrentHashMap<String, GuestServerHttp>()
    private val workers = ThreadFactory { work -> Thread(work, "TV guests").apply {
        isDaemon = true
        priority = Thread.NORM_PRIORITY - 1
    } }
    private val requests = ThreadPoolExecutor(4, 4, 20, SECONDS, ArrayBlockingQueue(24), workers)
        .apply { allowCoreThreadTimeOut(true) }
    private val readers = ThreadPoolExecutor(0, GUEST_LIMIT + 2, 10, SECONDS, SynchronousQueue(), workers)
    private val signals = Executors.newSingleThreadScheduledExecutor(workers)
    private val pending = AtomicBoolean()
    private var lan: GuestNetwork? = null
    private var host = ""
    @Volatile private var closed = false
    val running: Boolean get() = !closed && access.running

    fun start(): String {
        try {
            val page = asset("index.html")
            val assets = mapOf("/" to page, "/index.html" to page, "/app.js" to asset("app.js"), "/app.css" to asset("app.css"))
            val local = network(::close)
            synchronized(this) {
                if (closed) {
                    local.unregister()
                    throw IOException()
                }
                lan = local
            }
            listener.bind(InetSocketAddress(local.address, 0), 24)
            synchronized(this) {
                if (closed) throw IOException()
                host = "${local.address.hostAddress}:${listener.localPort}"
                access.open()
                signals.schedule(::close, SESSION_MS, MILLISECONDS)
                signals.scheduleWithFixedDelay({
                    if (running) broadcast { it.ping() } else close()
                }, 30, 30, SECONDS)
                workers.newThread { accept(local, assets) }.start()
                return "http://$host"
            }
        } catch (e: Exception) {
            close()
            throw e
        }
    }

    private fun accept(local: GuestNetwork, assets: Map<String, ByteArray>) {
        try {
            while (running) {
                val socket = listener.accept()
                clients.add(socket)
                if (!running || !local.allows(socket.inetAddress)) {
                    release(socket)
                    continue
                }
                try {
                    requests.execute { serve(socket, assets) }
                } catch (_: RejectedExecutionException) { release(socket) }
            }
        } catch (_: IOException) {
            // Interface loss or the TV closing this session.
        } finally { close() }
    }

    private fun serve(socket: Socket, assets: Map<String, ByteArray>) {
        var handedOff = false
        try {
            if (!running) return
            val exchange = GuestServerHttp(socket, host)
            val id = exchange.handle(this, assets, api, access) ?: return
            readers.execute {
                try {
                    streams.put(id, exchange)?.let { release(it.socket) }
                    if (isActive(id)) {
                        exchange.changed()
                        exchange.listen()
                    }
                } catch (_: Exception) {
                    // A suspended browser can disconnect without a close frame.
                } finally {
                    streams.remove(id, exchange)
                    release(socket)
                }
            }
            handedOff = true
        } catch (_: Exception) {
            // Isolate malformed requests, socket timeouts and API failures from playback.
        } finally {
            if (!handedOff) release(socket)
        }
    }

    private fun release(socket: Socket) {
        clients.remove(socket)
        try { socket.close() } catch (_: IOException) {}
    }

    private fun broadcast(send: (GuestServerHttp) -> Unit) {
        for (stream in streams.values) {
            try { send(stream) } catch (_: Exception) { release(stream.socket) }
        }
    }

    private fun signal(task: () -> Unit) {
        try { signals.execute(task) } catch (_: RejectedExecutionException) { /* Session closed. */ }
    }

    fun changed() {
        if (running && pending.compareAndSet(false, true)) signal {
            pending.set(false)
            broadcast { it.changed() }
        }
    }

    fun invite() = access.invite("http://$host")
    fun hideInvite() = access.hideInvite()
    fun guests() = if (running) access.guests() else emptyList()
    fun isActive(participantId: String) = running && access.isActive(participantId)
    internal fun notifyGuests() = signal(onGuestsChanged)

    fun revoke(id: String) {
        if (access.revoke(id)) signal {
            streams.remove(id)?.let { release(it.socket) }
            onGuestsChanged()
        }
    }

    @Synchronized override fun close() {
        if (closed) return
        closed = true
        access.close()
        // Credentials already invalid. Never perform socket or binder calls on the TV's UI thread.
        thread(name = "Close TV guests", isDaemon = true) {
            runCatching { listener.close() }
            runCatching { lan?.unregister?.invoke() }
            signals.shutdownNow()
            requests.shutdownNow()
            readers.shutdownNow()
            for (client in clients) release(client)
            onGuestsChanged()
        }
    }
}
