package app.karayoke.tv

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import java.io.Closeable
import java.net.Inet4Address
import java.util.ArrayDeque

// Android 9 permits just one resolveService operation in flight. Serialize callbacks
// on the main looper and discard results once the source picker has been closed.
@Suppress("DEPRECATION")
internal class LanDiscovery(
    context: Context,
    private val found: (Pc) -> Unit,
    private val failed: () -> Unit
) : NsdManager.DiscoveryListener, NsdManager.ResolveListener, Closeable {
    private val manager = context.getSystemService(NsdManager::class.java)
    private val main = Handler(Looper.getMainLooper())
    private val pending = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private var closed = false
    private val broadcast = LanBroadcast(context) { pc ->
        main.post { if (!closed) found(pc) }
    }
    private val multicast = runCatching {
        context.getSystemService(WifiManager::class.java)
            ?.createMulticastLock("Kara-YO-ke discovery")?.apply { acquire() }
    }.getOrNull()

    init {
        try {
            checkNotNull(manager).discoverServices("_karayoke._tcp.", NsdManager.PROTOCOL_DNS_SD, this)
        } catch (_: RuntimeException) {
            fail()
        }
    }

    private fun fail() {
        main.post {
            if (!closed) failed()
        }
    }

    override fun onDiscoveryStarted(type: String) = Unit
    override fun onDiscoveryStopped(type: String) = Unit
    override fun onStartDiscoveryFailed(type: String, error: Int) = fail()
    override fun onStopDiscoveryFailed(type: String, error: Int) = Unit

    override fun onServiceFound(service: NsdServiceInfo) {
        main.post {
            if (!closed && pending.size < 64) {
                pending.addLast(service)
                next()
            }
        }
    }

    override fun onServiceLost(service: NsdServiceInfo) {
        main.post { pending.removeAll { it.serviceName == service.serviceName } }
    }

    private fun next() {
        if (closed || resolving || pending.isEmpty()) return
        resolving = true
        try {
            val service = pending.removeFirst()
            checkNotNull(manager).resolveService(service, this)
        } catch (_: RuntimeException) {
            resolving = false
            fail()
            main.post { next() }
        }
    }

    override fun onResolveFailed(service: NsdServiceInfo, error: Int) {
        main.post {
            resolving = false
            next()
        }
    }

    override fun onServiceResolved(service: NsdServiceInfo) {
        main.post {
            resolving = false
            if (closed) return@post
            val address = if (Build.VERSION.SDK_INT >= 34) {
                service.hostAddresses.firstOrNull { it is Inet4Address }
            } else service.host
            val txt = service.attributes.mapKeys { it.key.lowercase() }
            // Some NSD providers resolve the service and its endpoint without TXT.
            // Treat it like a manually supplied address, never an identity match.
            val id = txt["libraryid"]?.decodeToString().orEmpty()
            val api = txt["api"]?.decodeToString()
            if ((api == null || api == "1") && (id.isEmpty() || id.validId()) &&
                address?.isLanAddress() == true && service.port in 1..65535
            ) {
                val name = service.serviceName.orEmpty().filterNot { it.isISOControl() }
                address.hostAddress?.let { found(Pc(name, it + ":" + service.port, id)) }
            }
            next()
        }
    }

    override fun close() {
        if (closed) return
        closed = true
        broadcast.close()
        pending.clear()
        runCatching { manager?.stopServiceDiscovery(this) }
        runCatching { multicast?.release() }
    }
}
