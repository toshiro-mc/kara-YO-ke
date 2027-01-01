package app.karayoke.tv

import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.util.UUID

// Keep this allowlist shared by the catalogue and queue. A USB Song.id can be a
// content URI, so always use the opaque key supplied by the active catalogue.
internal fun songCard(songId: String, song: Song): JSONObject = JSONObject()
    .put("songId", songId).put("title", song.title).put("artist", song.artist)
    .put("format", song.format).put("durationMs", song.durationMs.takeIf { it > 0 } ?: JSONObject.NULL)
    .put("available", song.available).put("hasVocals", song.hasVocals)

internal data class QueueEntry(
    val entryId: String,
    val owner: String,
    val name: String,
    val songId: String,
    val song: Song,
) {
    val songVersion get() = song.version
    val title get() = song.title
    val artist get() = song.artist
}

private const val TV = "tv"
private const val MAX_WAITING = 100
private const val MAX_PER_PERSON = 10
private const val MAX_COMMANDS = 512
// At most 101 rows with two PC metadata strings of up to 2048 characters,
// allowing for JSON escaping in a locally persisted catalogue.
private const val MAX_SAVED_CHARS = 3 * 1024 * 1024
private fun tvName() = tr("ТВ", "TV")
private fun guestName(number: Int) = tr("Гость", "Guest") + " · $number"
private fun JSONObject.integer(key: String) = when (val value = opt(key)) {
    is Long -> value
    is Int -> value.toLong()
    else -> null
}

// The session serializes access to this state. No player, file, network or
// timer work belongs here. A newly launched turn is already current before
// the caller starts loading it, even if a second order arrives immediately.
internal class SongQueue {
    var version = 0L
        private set
    var launch = 0L
        private set
    var status = "idle"
        private set
    var sourceOnline = true
        private set
    var current: QueueEntry? = null
        private set

    private val pending = mutableListOf<QueueEntry>()
    val hasWaiting get() = pending.isNotEmpty()
    private val ring = linkedSetOf<String>()
    private val history = mutableMapOf<String, MutableMap<String, Receipt>>()

    // The singer rejoins only after finishing. A newcomer therefore goes
    // before that singer's next order, even when it was previously first.
    val waiting: List<QueueEntry> get() = forecast(current, pending, ring)

    private fun forecast(singer: QueueEntry?, entries: List<QueueEntry>, owners: Set<String>): List<QueueEntry> {
        if (entries.size < 2) return entries.toList()
        val lanes = entries.groupBy { it.owner }
        val turns = owners.mapNotNull { lanes[it] }.toMutableList()
        lanes[singer?.owner]?.let { turns.add(it) }
        return buildList(entries.size) {
            for (i in 0 until turns.maxOf { it.size }) {
                for (lane in turns) lane.getOrNull(i)?.let { add(it) }
            }
        }
    }

    private fun advance() {
        current?.owner?.let { singer -> if (pending.any { it.owner == singer }) ring.add(singer) }
        current = ring.firstOrNull()?.let { owner ->
            ring.remove(owner)
            pending.removeAt(pending.indexOfFirst { it.owner == owner })
        }
        startTurn()
    }

    // Issuing a fresh ticket invalidates callbacks from the previous attempt.
    // Waiting for the PC never consumes a turn or moves the owner in the ring.
    private fun startTurn() {
        launch++
        status = when {
            current == null -> "idle"
            sourceOnline -> "loading"
            else -> "waiting_source"
        }
    }

    fun sourceAvailable(online: Boolean) {
        if (sourceOnline == online) return
        sourceOnline = online
        // A downloaded KYO can finish offline. Even a load already in progress
        // may succeed, so only a failed preparation can put it on hold.
        if (online && status == "waiting_source") startTurn()
        version++
    }

    fun waitForSource(runId: Long) {
        if (runId != launch || status != "loading") return
        sourceOnline = false
        startTurn()
        version++
    }

    private fun append(entry: QueueEntry): String? {
        if (!entry.song.available) return "unavailable"
        if (pending.size >= MAX_WAITING) return "queue_full"
        if (pending.count { it.owner == entry.owner } >= MAX_PER_PERSON) return "participant_limit"
        pending.add(entry)
        if (entry.owner != current?.owner) ring.add(entry.owner)
        if (status == "idle") advance()
        version++
        return null
    }

    fun appendTv(songId: String, song: Song): String? =
        append(QueueEntry(UUID.randomUUID().toString(), TV, tvName(), songId, song))

    fun remove(entryId: String): Boolean {
        val entry = pending.firstOrNull { it.entryId == entryId } ?: return false
        pending.remove(entry)
        if (pending.none { it.owner == entry.owner }) ring.remove(entry.owner)
        if (pending.isEmpty() && current == null && status == "interrupted") status = "idle"
        version++
        return true
    }

    fun clearWaiting() {
        if (pending.isEmpty()) return
        pending.clear()
        ring.clear()
        if (current == null && status == "interrupted") status = "idle"
        version++
    }

    fun clear() {
        pending.clear()
        ring.clear()
        history.clear()
        current = null
        status = "idle"
        launch++
        version++
    }

    fun playing(runId: Long, paused: Boolean = false) {
        if (runId != launch || current == null || status == "interrupted" || status == "waiting_source") return
        val next = if (paused) "paused" else "playing"
        if (status != next) {
            status = next
            version++
        }
    }

    fun finish(runId: Long) {
        if (runId != launch || current == null) return
        advance()
        version++
    }

    fun interrupt(runId: Long) {
        if (runId != launch || current == null || status == "interrupted") return
        status = "interrupted"
        launch++ // Reject late end/playing callbacks from the interrupted run.
        version++
    }

    fun retry() {
        if (status != "interrupted") return
        if (current == null) advance() else startTurn()
        version++
    }

    // A one-off file never becomes a queue entry or appears on phones.
    fun busy(active: Boolean) {
        if (active && status == "idle") status = "busy"
        else if (!active && status == "busy") status = if (pending.isEmpty()) "idle" else "interrupted"
        else return
        version++
    }

    fun forgetGuest(participantId: String) {
        history.remove(participantId)
        anonymize(participantId)
    }

    fun closeGuests() {
        history.clear()
        anonymize(null)
    }

    private fun anonymize(id: String?) {
        val owners = (listOfNotNull(current) + pending).map { it.owner }.distinct().filter { it != TV }
        fun hide(entry: QueueEntry): QueueEntry {
            if (entry.owner == TV || (id != null && id != entry.owner)) return entry
            return entry.copy(name = guestName(owners.indexOf(entry.owner) + 1))
        }
        if (owners.isEmpty() || (id != null && id !in owners)) return
        current = current?.let(::hide)
        pending.indices.forEach { pending[it] = hide(pending[it]) }
        version++
    }

    fun snapshot(participantId: String, revision: String, lookup: (String) -> Song?): JSONObject {
        fun card(entry: QueueEntry, waitingForSource: Boolean): JSONObject {
            val song = lookup(entry.songId)
            val available = song?.available == true && song.version == entry.songVersion
            return songCard(entry.songId, entry.song)
                .put("available", available)
                .put("waitingForSource", available && waitingForSource)
                .put("entryId", entry.entryId).put("name", entry.name).put("mine", entry.owner == participantId)
        }
        return JSONObject().put("catalogRevision", revision).put("queueVersion", version).put("status", status)
            .put("sourceOnline", sourceOnline)
            .put("current", current?.let { card(it, status == "waiting_source") } ?: JSONObject.NULL)
            .put("waiting", JSONArray().also { rows -> waiting.forEach { rows.put(card(it, !sourceOnline)) } })
    }

    // Retain results, including version conflicts, until the participant
    // leaves. A bounded history rejects new IDs instead of evicting old ones
    // and risking a second performance after a delayed retry.
    private data class Receipt(val action: String, val target: String, val expected: String, val reply: GuestReply)

    fun command(
        participantId: String,
        name: String,
        body: JSONObject,
        revision: String,
        lookup: (String) -> Song?,
    ): GuestReply {
        fun error(status: Int, code: String) = GuestReply(status, JSONObject().put("error", code))
        fun invalid() = error(400, "invalid_command")
        val requestId = body.opt("requestId") as? String ?: return invalid()
        val action = body.opt("action") as? String ?: return invalid()
        if (body.length() != 4 || requestId.length > 96 || !requestId.validId()) return invalid()
        val target: String
        val expected: String
        when (action) {
            "append" -> {
                target = body.opt("songId") as? String ?: return invalid()
                expected = body.opt("catalogRevision") as? String ?: return invalid()
                if (expected.isEmpty() || expected.length > 128) return invalid()
            }
            "remove" -> {
                target = body.opt("entryId") as? String ?: return invalid()
                expected = body.integer("expectedVersion")?.takeIf { it >= 0 }?.toString() ?: return invalid()
            }
            else -> return invalid()
        }
        if (!target.validId()) return invalid()
        val receipts = history.getOrPut(participantId) { mutableMapOf() }
        receipts[requestId]?.let {
            if (it.action != action || it.target != target || it.expected != expected) return error(409, "request_conflict")
            return it.reply
        }
        if (receipts.size >= MAX_COMMANDS) return error(429, "command_limit")
        fun success() = JSONObject().put("requestId", requestId).put("queueVersion", version)
        fun execute(): GuestReply {
            if (action == "append") {
                if (expected != revision) return error(409, "stale_catalog")
                val song = lookup(target) ?: return error(404, "not_found")
                val entry = QueueEntry(UUID.randomUUID().toString(), participantId, name, target, song)
                append(entry)?.let { return error(if (it == "unavailable") 409 else 429, it) }
                val position = if (current == entry) JSONObject.NULL else waiting.indexOf(entry) + 1
                return GuestReply(200, success().put("entryId", entry.entryId).put("position", position)
                    .put("waitingForSource", !sourceOnline))
            }
            if (expected != version.toString()) return error(409, "stale_queue")
            if (current?.entryId == target) return error(409, "current")
            val entry = pending.firstOrNull { it.entryId == target } ?: return error(404, "not_found")
            if (entry.owner != participantId) return error(403, "forbidden")
            remove(target)
            return GuestReply(200, success())
        }
        return execute().also { receipts[requestId] = Receipt(action, target, expected, it) }
    }

    // The forecast contains each owner's FIFO in order, and the first
    // occurrence of each waiting owner is precisely the ring order. Store
    // only this projection and the current turn, without personal names,
    // authentication data or player progress. Used for PC catalogues only.
    fun save(): String {
        fun row(entry: QueueEntry) = songCard(entry.songId, entry.song)
            .put("entryId", entry.entryId).put("owner", entry.owner).put("version", entry.songVersion)
        return JSONObject().put("schema", 1)
            .put("current", current?.let(::row) ?: JSONObject.NULL)
            .put("waiting", JSONArray().also { rows -> waiting.forEach { rows.put(row(it)) } })
            .toString()
    }

    fun restore(data: String): Boolean {
        if (status != "idle" || data.length > MAX_SAVED_CHARS) return false
        val ids = mutableSetOf<String>()
        val guests = mutableSetOf<String>()
        fun decode(row: JSONObject): QueueEntry {
            val id = row.id("entryId")
            require(ids.add(id) && row.length() == 10 && row.opt("available") == true)
            val owner = row.id("owner")
            val name = if (owner == TV) tvName() else {
                guests.add(owner)
                guestName(guests.indexOf(owner) + 1)
            }
            val songId = row.id("songId")
            val song = Song(songId, row.text("title"), row.text("artist"), "", requireNotNull(row.integer("durationMs")),
                row.text("format"), row.opt("hasVocals") as Boolean, version = row.id("version"))
            require(song.durationMs > 0 && (song.format == "mp4" || (song.format == "kyo" && song.durationMs <= 7_209_000L)))
            return QueueEntry(id, owner, name, songId, song)
        }
        return try {
            val tokens = JSONTokener(data)
            val saved = tokens.nextValue() as JSONObject
            require(tokens.nextClean() == '\u0000' && saved.length() == 3)
            require(saved.opt("schema") == 1 && saved.has("current"))
            val first = if (saved.isNull("current")) null else decode(saved.getJSONObject("current"))
            val rows = saved.getJSONArray("waiting")
            require(rows.length() <= MAX_WAITING && (first != null || rows.length() > 0))
            val next = List(rows.length()) { decode(rows.getJSONObject(it)) }
            require(next.groupingBy { it.owner }.eachCount().values.all { it <= MAX_PER_PERSON })
            val owners = next.map { it.owner }.filter { it != first?.owner }.toSet()
            require(forecast(first, next, owners) == next)
            current = first
            pending.addAll(next)
            ring.addAll(owners)
            launch++
            status = "interrupted"
            version++
            true
        } catch (_: Exception) {
            false
        }
    }
}
