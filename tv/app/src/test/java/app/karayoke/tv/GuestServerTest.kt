package app.karayoke.tv

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import java.net.Inet4Address
import java.net.InetAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit.SECONDS
import java.util.concurrent.atomic.AtomicLong

/** Real loopback HTTP and WebSocket traffic. The Android network adapter alone is replaced. */
class GuestServerTest {
    private val clock = AtomicLong(1000)
    private val client = OkHttpClient.Builder().callTimeout(5, SECONDS).build()
    private val unregistered = CountDownLatch(1)
    private lateinit var lost: () -> Unit
    private lateinit var base: String
    private val fixture = object : GuestApi {
        override fun songs() = """{"items":[]}""".toByteArray()
        override fun queue(participantId: String) = JSONObject().put("id", participantId).toString().toByteArray()
        override fun command(participantId: String, name: String, body: JSONObject) =
            GuestReply(200, JSONObject().put("author", participantId).put("name", name))
        override fun invite() = GuestReply(200, JSONObject().put("active", true))
    }
    private val server = GuestServer(fixture, {}, { it.toByteArray() }, { changed ->
        lost = changed
        GuestNetwork(InetAddress.getByName("127.0.0.1") as Inet4Address, 32) { unregistered.countDown() }
    }, clock::get)

    @Before fun start() { base = server.start() }

    @After fun close() {
        server.close()
        assertTrue(unregistered.await(5, SECONDS))
        client.dispatcher.executorService.shutdown()
        client.connectionPool.evictAll()
    }

    private fun call(
        route: String,
        body: String? = null,
        token: String? = null,
        status: Int = 200,
        origin: String? = base,
        clientHeader: Boolean = true,
        host: String? = null,
        contentType: String = "application/json"
    ): JSONObject {
        val request = Request.Builder().url("$base/guest/v1/$route")
        token?.let { request.header("Authorization", "Bearer $it") }
        origin?.let { request.header("Origin", it) }
        host?.let { request.header("Host", it) }
        if (clientHeader) request.header("X-KYO-Client", "web")
        body?.let { request.post(it.toRequestBody(contentType.toMediaType())) }
        return client.newCall(request.build()).execute().use {
            assertEquals(status, it.code)
            assertEquals("no-store", it.header("Cache-Control"))
            JSONObject(it.body!!.string())
        }
    }

    private fun join(invite: GuestInvite, status: Int = 200): JSONObject {
        val secret = invite.url.substringAfter("#join=")
        return call("join", """{"invite":"$secret","name":"Sam"}""", status = status)
    }

    @Test fun invitationCodeLocksUntilReplacedAndOldQrCannotBeReused() {
        val invite = server.invite()
        assertTrue(invite.code.matches(Regex("[0-9]{6}")))
        assertTrue(invite.url.startsWith("$base/#join="))
        val wrong = if (invite.code == "123456") "654321" else "123456"
        repeat(4) { call("join", """{"code":"$wrong"}""", status = 401) }
        clock.addAndGet(61_000)
        repeat(4) { call("join", """{"code":"$wrong"}""", status = 401) }
        call("join", """{"code":"$wrong"}""", status = 429)
        assertEquals("code_locked", call("join", """{"code":"${invite.code}"}""", status = 429).get("error"))
        val guest = join(invite)
        val next = server.invite()
        join(invite, 401)
        call("join", """{"code":"${next.code}"}""")
        clock.addAndGet(INVITE_MS)
        join(next, 401)
        server.hideInvite()
        val token = guest.getString("token")
        assertEquals(guest.get("participantId"), call("queue", token = token).get("id"))
        assertTrue(call("invite", token = token).getBoolean("active"))
        assertEquals(0, call("songs", token = token).getJSONArray("items").length())
        val result = call("commands", "{}", token)
        assertEquals(guest.get("participantId"), result.get("author"))
        assertEquals(guest.get("name"), result.get("name"))
        call("leave", "{}", token)
        call("songs", token = token, status = 401)
    }

    @Test fun assetsStayLocalAndCrossSiteAndMalformedRequestsDoNotEnterTheApi() {
        for (path in listOf("/", "/app.css", "/app.js")) {
            client.newCall(Request.Builder().url(base + path).build()).execute().use {
                assertEquals(200, it.code)
                assertEquals("no-referrer", it.header("Referrer-Policy"))
                assertTrue(it.header("Content-Security-Policy")!!.contains("frame-ancestors 'none'"))
                assertNull(it.header("Access-Control-Allow-Origin"))
                assertEquals(if (path == "/") "index.html" else path.drop(1), it.body!!.string())
            }
        }
        val invite = server.invite()
        val pin = """{"code":"${invite.code}"}"""
        call("join", pin, status = 403, origin = null)
        call("join", pin, status = 403, origin = "http://example.invalid")
        call("join", pin, status = 403, host = "example.invalid")
        call("join", pin, status = 400, clientHeader = false)
        call("join", pin, status = 400, contentType = "text/plain")
        call("join", "{", status = 400)
        call("join", "[".repeat(2000) + "]".repeat(2000), status = 400)
        call("join", "x".repeat(4097), status = 413)
        call("join", status = 405)
        call("songs", status = 401)
        call("invite", status = 401)
        call("queue", status = 401)
        call("commands", "{}", status = 401)
        assertTrue(server.guests().isEmpty())
        server.hideInvite()
        join(invite, status = 401)
    }

    private fun observe(token: String): LinkedBlockingQueue<String> {
        val inbox = LinkedBlockingQueue<String>()
        val request = Request.Builder().url("$base/guest/v1/events").header("Origin", base).build()
        client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { webSocket.send(token) }
            override fun onMessage(webSocket: WebSocket, text: String) { inbox.offer(text) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { inbox.offer("closed") }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { inbox.offer("closed") }
        })
        return inbox
    }

    @Test fun tenSocketsLeaveHttpCapacityAndRevocationClosesOnlyOne() {
        val invite = server.invite()
        assertEquals("closed", observe("invalid").poll(5, SECONDS))
        val guests = List(10) { join(invite) }
        val inboxes = guests.map {
            observe(it.getString("token")).also { box -> assertEquals("changed", box.poll(5, SECONDS)) }
        }
        assertEquals(10, server.guests().map { it.id }.toSet().size)
        assertEquals(10, server.guests().map { it.name }.toSet().size)
        assertEquals("guests_full", join(invite, 429).get("error"))
        val first = guests.first()
        val id = first.getString("participantId")
        assertTrue(server.isActive(id))
        server.revoke(id)
        assertFalse(server.isActive(id))
        assertEquals("closed", inboxes.first().poll(5, SECONDS))
        call("queue", token = first.getString("token"), status = 401)
        server.changed()
        for (box in inboxes.drop(1)) assertEquals("changed", box.poll(5, SECONDS))
        assertNotEquals(id, join(invite).get("participantId"))
        lost()
        assertFalse(server.running)
        assertTrue(server.guests().isEmpty())
        assertEquals("closed", inboxes.last().poll(5, SECONDS))
    }

    @Test fun sessionExpiresAndLanScopeMatchesPrefixPrecisely() {
        fun address(ip: String) = InetAddress.getByName(ip) as Inet4Address
        val lan = GuestNetwork(address("192.168.10.135"), 25) {}
        assertTrue(lan.allows(address("192.168.10.148")))
        assertFalse(lan.allows(address("192.168.10.56")))
        val guest = join(server.invite())
        clock.addAndGet(SESSION_MS)
        assertFalse(server.running)
        assertFalse(server.isActive(guest.getString("participantId")))
    }
}
