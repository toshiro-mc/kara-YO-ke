package app.karayoke.tv

import okio.ByteString.Companion.decodeBase64
import okio.ByteString.Companion.encodeUtf8
import okio.buffer
import okio.sink
import okio.source
import org.json.JSONObject
import java.io.EOFException
import java.net.Socket
import java.util.concurrent.TimeUnit.SECONDS

private const val API = "/guest/v1/"
private val headerName = Regex("[a-z0-9_-]+")
private const val MAX_HEADER = 8192
private const val MAX_BODY = 4096L

/** Exactly one bounded HTTP/1.1 request per connection. Only /events can upgrade. */
internal class GuestServerHttp(val socket: Socket, private val host: String) {
    private val input = socket.source().buffer()
    private val output = socket.sink().buffer()
    private val headers = mutableMapOf<String, String>()
    private var remaining = MAX_HEADER
    private var committed = false

    private fun line(): String {
        if (remaining < 2) throw GuestError(400)
        val text = try {
            input.readUtf8LineStrict(remaining.toLong() - 2)
        } catch (_: EOFException) {
            throw GuestError(400)
        }
        remaining -= text.length + 2
        if (text.any { it !in ' '..'~' }) throw GuestError(400)
        return text
    }

    /** Returns the authenticated owner only when the socket has become an event stream. */
    fun handle(server: GuestServer, assets: Map<String, ByteArray>, api: GuestApi, access: GuestAccess): String? {
        input.timeout().deadline(5, SECONDS)
        output.timeout().timeout(5, SECONDS)
        try {
            val request = line().split(' ')
            if (request.size != 3 || request[2] != "HTTP/1.1") throw GuestError(400)
            val (method, path) = request
            while (true) {
                val line = line()
                if (line.isEmpty()) break
                val name = line.substringBefore(':').lowercase()
                if (!headerName.matches(name) || ':' !in line || headers.size >= 64 ||
                    headers.put(name, line.substringAfter(':').trim()) != null) throw GuestError(400)
            }
            if (headers["host"] != host) throw GuestError(403, "forbidden")
            val route = path.removePrefix(API)
            val writes = route in listOf("join", "commands", "leave")
            val events = path == API + "events"
            val origin = headers["origin"]
            if ((origin != null || writes || events) && origin != "http://$host") throw GuestError(403, "forbidden")
            if (method != (if (writes) "POST" else "GET")) throw GuestError(405)
            if ("transfer-encoding" in headers || "content-encoding" in headers) throw GuestError(400)
            val length = (headers["content-length"] ?: "0").toLongOrNull() ?: throw GuestError(400)
            if (length > MAX_BODY) throw GuestError(413, "too_large")
            if (!writes && length != 0L) throw GuestError(400)
            val asset = assets[path]
            if (asset != null) {
                val type = when (path) {
                    "/app.css" -> "text/css"
                    "/app.js" -> "text/javascript"
                    else -> "text/html"
                }
                respond(200, asset, type)
                return null
            }
            if (!path.startsWith(API)) throw GuestError(404, "not_found")
            if (events) return upgrade(access)
            val body = if (writes) {
                if (headers["x-kyo-client"] != "web" ||
                    headers["content-type"]?.substringBefore(';')?.trim()?.lowercase() != "application/json" ||
                    length <= 0) throw GuestError(400)
                val bytes = input.readByteArray(length)
                // Commands are flat. Bound recursive JSON parsing even for malformed input.
                if (bytes.count { it == '{'.code.toByte() || it == '['.code.toByte() } > 32) throw GuestError(400)
                try { jsonObject(bytes) } catch (_: LanException) { throw GuestError(400) }
            } else null
            if (route == "join") {
                val reply = access.join(body!!)
                server.notifyGuests()
                respond(reply)
            } else {
                val token = headers["authorization"]?.takeIf { it.startsWith("Bearer ") }?.drop(7) ?: ""
                val guest = access.authenticate(token, route)
                when (route) {
                    "songs" -> respond(200, api.songs())
                    "queue" -> respond(200, api.queue(guest.id))
                    "invite" -> respond(api.invite())
                    "commands" -> respond(api.command(guest.id, guest.name, body!!))
                    "leave" -> {
                        server.revoke(guest.id)
                        respond(200, "{}".toByteArray())
                    }
                    else -> throw GuestError(404, "not_found")
                }
            }
        } catch (e: GuestError) {
            if (!committed) respond(e.status, JSONObject().put("error", e.code).toString().toByteArray())
        }
        return null
    }

    private fun respond(reply: GuestReply) = respond(reply.status, reply.body.toString().toByteArray())

    private fun respond(status: Int, bytes: ByteArray, type: String = "application/json") {
        committed = true
        val reason = if (status == 200) "OK" else "Error"
        output.writeUtf8("HTTP/1.1 $status $reason\r\nConnection: close\r\n" +
            "Content-Type: $type; charset=utf-8\r\nContent-Length: ${bytes.size}\r\nCache-Control: no-store\r\n" +
            "Referrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n" +
            "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; " +
            "connect-src 'self' ws://$host; frame-ancestors 'none'; base-uri 'none'; form-action 'none'\r\n\r\n")
        // Keep only small slices of the shared catalog in the output buffer.
        for (start in bytes.indices step 16384) output.write(bytes, start, minOf(16384, bytes.size - start))
        output.flush()
    }

    private fun upgrade(access: GuestAccess): String {
        val key = headers["sec-websocket-key"] ?: throw GuestError(400)
        if (headers["upgrade"]?.lowercase() != "websocket" ||
            headers["connection"]?.split(',')?.none { it.trim().equals("upgrade", true) } != false ||
            headers["sec-websocket-version"] != "13" || key.decodeBase64()?.size != 16) throw GuestError(400)
        // The fixed RFC 6455 handshake. No extensions or compression negotiated.
        val accept = (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encodeUtf8().sha1().base64()
        committed = true
        output.writeUtf8("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n" +
            "Connection: Upgrade\r\nSec-WebSocket-Accept: $accept\r\n\r\n").flush()
        input.timeout().deadline(4, SECONDS)
        val (op, payload) = readFrame()
        if (op != 1) throw GuestError(401)
        val guest = access.authenticate(payload.decodeToString(), "events")
        input.timeout().clearDeadline().timeout(80, SECONDS)
        return guest.id
    }

    // One short text token at connect, then only masked final control frames.
    private fun readFrame(): Pair<Int, ByteArray> {
        val op = input.readByte().toInt() and 255
        val len = input.readByte().toInt() and 255
        if ((op and 0xf0) != 0x80 || len !in 128..253) throw GuestError(400)
        val mask = input.readByteArray(4)
        val bytes = input.readByteArray((len - 128).toLong())
        for (i in bytes.indices) bytes[i] = (bytes[i].toInt() xor mask[i % 4].toInt()).toByte()
        return (op and 15) to bytes
    }

    fun listen() {
        while (!socket.isClosed) {
            val (opcode, data) = readFrame()
            when (opcode) {
                8 -> { send(8, ByteArray(0)); return }
                9 -> send(10, data)
                10 -> Unit
                else -> return
            }
        }
    }

    fun ping() = send(9, ByteArray(0))
    fun changed() = send(1, "changed".toByteArray())
    @Synchronized private fun send(op: Int, data: ByteArray) {
        output.writeByte(0x80 or op).writeByte(data.size).write(data).flush()
    }
}
