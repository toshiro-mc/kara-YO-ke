package app.karayoke.tv

import org.json.JSONObject
import java.security.SecureRandom
import java.util.ArrayDeque
import java.util.Base64
import java.util.UUID

internal interface GuestApi {
    fun songs(): ByteArray
    fun queue(participantId: String): ByteArray
    fun command(participantId: String, name: String, body: JSONObject): GuestReply
    fun invite(): GuestReply = GuestReply(404, JSONObject().put("error", "not_found"))
}

internal data class GuestReply(val status: Int, val body: JSONObject)
internal data class GuestParticipant(val id: String, val name: String)
internal class GuestInvite(val code: String, val url: String)

internal const val GUEST_LIMIT = 10
internal const val INVITE_MS = 120_000L
internal const val SESSION_MS = 8 * 60 * 60 * 1000L

internal class GuestError(val status: Int, val code: String = "invalid_request") : Exception()

/** One evening on one TV. Secrets never enter the queue, URLs sent to the server or logs. */
internal class GuestAccess(private val now: () -> Long) {
    private val random = SecureRandom()
    private val participants = mutableMapOf<String, Member>()
    private var nextNumber = 1
    private var secret = ""
    private var pin = ""
    private var validUntil = 0L
    @Volatile private var expires = 0L
    val running: Boolean get() = now() < expires
    private val failures = ArrayDeque<Long>()

    private class Member(val guest: GuestParticipant) {
        val commands = ArrayDeque<Long>()
        val catalogs = ArrayDeque<Long>()
    }

    private fun token() = Base64.getUrlEncoder().withoutPadding()
        .encodeToString(ByteArray(24).also { random.nextBytes(it) })

    @Synchronized fun open() {
        random.nextBytes(ByteArray(1)) // Seed on the startup worker, before the TV requests a QR.
        expires = now() + SESSION_MS
    }

    @Synchronized fun invite(base: String): GuestInvite {
        check(now() < expires)
        secret = token()
        pin = random.nextInt(1_000_000).toString().padStart(6, '0')
        validUntil = now() + INVITE_MS
        failures.clear()
        return GuestInvite(pin, "$base/#join=$secret")
    }

    @Synchronized fun hideInvite() {
        pin = ""
        secret = ""
        validUntil = 0
    }

    @Synchronized fun close() {
        hideInvite()
        expires = 0
        participants.clear()
    }

    @Synchronized fun join(body: JSONObject): GuestReply {
        val time = now()
        if (time >= expires || time >= validUntil) throw GuestError(401, "invalid_invite")
        val byCode = body.has("code")
        val expectedFields = if (body.has("name")) 2 else 1
        if (byCode == body.has("invite") || body.length() != expectedFields) throw GuestError(400)
        if (byCode) {
            if (failures.size == 5) throw GuestError(429, "code_locked")
            if (body.opt("code") != pin) {
                failures.record(time, 60_000, 5)
                if (failures.size == 5) throw GuestError(429, "code_locked")
                throw GuestError(401, "invalid_invite")
            }
        } else if (body.opt("invite") != secret) {
            throw GuestError(401, "invalid_invite")
        }
        if (participants.size == GUEST_LIMIT) throw GuestError(429, "guests_full")
        val label = if (body.has("name")) body.opt("name") as? String ?: throw GuestError(400) else ""
        if (label.length > 24 || label.any { it.isISOControl() || it in '\u2028'..'\u202e' || it in '\u2066'..'\u2069' }) {
            throw GuestError(400)
        }
        val display = label.trim().ifEmpty { tr("Гость", "Guest") } + " · " + nextNumber++
        val guest = GuestParticipant(UUID.randomUUID().toString(), display)
        val token = token()
        participants[token] = Member(guest)
        return GuestReply(200, JSONObject().put("participantId", guest.id).put("name", guest.name)
            .put("token", token).put("expiresInMs", expires - time))
    }

    private fun ArrayDeque<Long>.record(time: Long, period: Long, limit: Int) {
        while (isNotEmpty() && first <= time - period) removeFirst()
        if (size >= limit) throw GuestError(429, "rate_limited")
        addLast(time)
    }

    @Synchronized fun authenticate(token: String, route: String): GuestParticipant {
        val time = now()
        val member = participants[token]
        if (time >= expires || member == null) throw GuestError(401, "unauthorized")
        when (route) {
            "commands" -> member.commands.record(time, 5_000, 20)
            "songs" -> member.catalogs.record(time, 10_000, 5)
        }
        return member.guest
    }

    @Synchronized fun guests() = participants.values.map { it.guest }
    @Synchronized fun isActive(id: String) = now() < expires && participants.values.any { it.guest.id == id }
    @Synchronized fun revoke(id: String): Boolean {
        val token = participants.entries.find { it.value.guest.id == id }?.key ?: return false
        participants.remove(token)
        return true
    }
}
