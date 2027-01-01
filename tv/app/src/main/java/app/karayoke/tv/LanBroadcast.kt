package app.karayoke.tv

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import java.io.Closeable
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

private const val PORT = 38443
private const val RESPONSE_LIMIT = 512

/** One bounded query of the app's own service. No subnet enumeration or saved credentials. */
internal class LanBroadcast(context: Context, found: (Pc) -> Unit) : Closeable {
    @Volatile private var closed = false
    @Volatile private var socket: DatagramSocket? = null

    init {
        thread(name = "Karaoke TV discovery", isDaemon = true) {
            // Some TV firmwares block broadcasts. NSD is independent of this route.
            try {
                val manager = context.getSystemService(ConnectivityManager::class.java) ?: return@thread
                val network = manager.activeNetwork ?: return@thread
                val caps = manager.getNetworkCapabilities(network) ?: return@thread
                if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) &&
                    !caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) return@thread
                val local = manager.getLinkProperties(network)?.linkAddresses?.firstOrNull {
                    it.address is Inet4Address && it.address.isSiteLocalAddress
                } ?: return@thread
                val targets = broadcastTargets(local.address as Inet4Address, local.prefixLength)
                DatagramSocket(0, local.address).use { client ->
                    socket = client
                    if (closed) return@thread
                    network.bindSocket(client)
                    client.broadcast = true
                    discoverKaraoke(client, targets, found)
                }
            } catch (_: IOException) {
                // Interface disconnected, the picker closed, or broadcast unavailable.
            } catch (_: RuntimeException) {
                // Missing network permissions or platform support.
            } finally {
                socket = null
            }
        }
    }

    override fun close() {
        closed = true
        socket?.close()
    }
}

// InterfaceAddress.broadcast can be null on a TV. Use the prefix reported by Android,
// and still send a limited broadcast if the interface has no broadcast subnet.
internal fun broadcastTargets(local: Inet4Address, prefix: Int): List<InetSocketAddress> {
    val limited = InetSocketAddress("255.255.255.255", PORT)
    if (prefix !in 1..30) return listOf(limited, limited)
    val packed = ByteBuffer.wrap(local.address)
    packed.putInt(0, packed.getInt(0) or (-1 ushr prefix))
    val directed = InetSocketAddress(InetAddress.getByAddress(packed.array()), PORT)
    return listOf(directed, limited, directed)
}

internal fun discoverKaraoke(socket: DatagramSocket, targets: List<InetSocketAddress>, found: (Pc) -> Unit) {
    val nonce = UUID.randomUUID().toString().replace("-", "")
    val request = "KARAYOKE/1 DISCOVER $nonce".toByteArray(Charsets.US_ASCII)
    val storage = ByteArray(RESPONSE_LIMIT + 1)
    val seen = hashSetOf<String>()
    for (target in targets) {
        if (socket.isClosed) return
        try {
            socket.send(DatagramPacket(request, request.size, target))
        } catch (_: IOException) { continue }
        val until = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(1200)
        while (seen.size < 50 && !socket.isClosed) {
            val left = until - System.nanoTime()
            if (left <= 0) break
            socket.soTimeout = TimeUnit.NANOSECONDS.toMillis(left).toInt().coerceAtLeast(1)
            val reply = DatagramPacket(storage, storage.size)
            try {
                socket.receive(reply)
            } catch (_: SocketTimeoutException) { break }
            val pc = readAnnouncement(reply.address, storage.copyOf(reply.length), nonce) ?: continue
            if (seen.add(pc.address)) found(pc)
        }
    }
}

internal fun readAnnouncement(address: InetAddress, payload: ByteArray, nonce: String): Pc? {
    if (!address.isLanAddress() || payload.size > RESPONSE_LIMIT) return null
    return try {
        val fields = jsonObject(payload)
        if (fields.opt("api") != 1 || fields.text("nonce") != nonce) return null
        val port = fields.opt("port") as? Int ?: return null
        val name = fields.text("name").trim()
        if (port !in 1..65535 || name.isEmpty()) return null
        // Never follow an address supplied in an announcement. HTTPS still checks the pinned key.
        Pc(name, "${address.hostAddress}:$port", fields.id("libraryId"))
    } catch (_: LanException) { null }
}
