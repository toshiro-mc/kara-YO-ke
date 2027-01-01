package app.karayoke.tv

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.os.SystemClock
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.util.UUID
import java.util.concurrent.Executors

// IDs from the PC are opaque. A USB Song.id, on the other hand, is a private URI.
internal fun Song.publicId(): String =
    if (uri.isEmpty()) id else UUID.nameUUIDFromBytes(id.toByteArray()).toString()

internal class GuestCatalog(val rows: List<Song>) {
    val revision = UUID.randomUUID().toString()
    private val songs = rows.associateBy { it.publicId() }
    fun lookup(id: String) = songs[id]

    // Serialize once on demand, outside the queue lock. Don't build a second huge
    // JSON object tree, and never put filenames, URIs or media credentials on the wire.
    val bytes by lazy {
        val output = ByteArrayOutputStream()
        output.bufferedWriter().use { writer ->
            writer.write("""{"catalogRevision":"$revision","items":[""")
            songs.entries.forEachIndexed { index, (id, song) ->
                if (index > 0) writer.write(",")
                val card = songCard(id, song)
                val hints = song.searchHints()
                if (hints.isNotEmpty()) card.put("searchHints", hints)
                writer.write(card.toString())
            }
            writer.write("]}")
        }
        output.toByteArray()
    }
}

internal data class QueueView(
    val current: QueueEntry?, val waiting: List<QueueEntry>, val status: String, val launch: Long,
    val sourceOnline: Boolean
)

// One session per open library. The queue lock never covers file or network IO.
// Only MainActivity consumes a loading ticket, after the previous player has released.
internal class Party(
    context: Context,
    private val pcLibrary: String?,
    private val changed: () -> Unit,
    private val createServer: (Context, GuestApi, () -> Unit) -> GuestServer = ::GuestServer,
) {
    private val app = context.applicationContext
    private val preferences = app.getSharedPreferences("tv-guests", Context.MODE_PRIVATE)
    private var autoChecked = false
    var opening = false
        private set
    private val main = Handler(Looper.getMainLooper())
    private val queue = SongQueue()
    private val file = File(app.noBackupFilesDir, "tv-queue")
    private var catalog = GuestCatalog(emptyList())
    private var requested: List<Song>? = null
    private var onCatalogReady: (() -> Unit)? = null
    private var ended = false
    private var guestIds = emptySet<String>()
    private var dirty = false
    private var shared = false
    private var closed = false
    private var generation = 0
    @Volatile var server: GuestServer? = null
        private set
    var panel: QueuePanel? = null
    @Volatile var invitation: Invitation? = null
        private set
    var onEnd: (() -> Unit)? = null
    var onRequesterChanged: (() -> Unit)? = null
    var reviewPending = false
        private set

    init {
        if (pcLibrary != null) io.execute {
            val data = runCatching {
                if (file.length() > 4 * 1024 * 1024) null else file.readText()
            }.getOrNull()
            if (data != null && data.substringBefore('\n') == pcLibrary) {
                main.post {
                    if (!closed && !ended && synchronized(queue) {
                            queue.status == "idle" && queue.restore(data.substringAfter('\n'))
                        }) {
                        reviewPending = true
                        shared = true
                        notifyUi()
                    }
                }
            }
        }
    }

    fun update(rows: List<Song>, ready: () -> Unit = {}) {
        // A 304 can arrive while the cached rows are still being indexed. Publish
        // them once, using the latest callback so verified access isn't lost.
        if (requested === rows) {
            if (songs() === rows) ready() else onCatalogReady = ready
            return
        }
        requested = rows
        onCatalogReady = ready
        io.execute {
            val next = GuestCatalog(rows)
            main.post {
                if (closed || requested !== rows) return@post
                synchronized(queue) { catalog = next }
                val published = onCatalogReady
                onCatalogReady = null
                published?.invoke()
                notifyUi()
            }
        }
    }

    fun disconnected() {
        update(requested.orEmpty().map { it.copy(available = false) })
    }

    private val notify = Runnable {
        if (!closed) {
            server?.changed()
            panel?.refresh()
            onRequesterChanged?.invoke()
            changed()
        }
    }

    private fun notifyUi() {
        main.removeCallbacks(notify)
        main.post(notify)
    }

    val fromPc get() = pcLibrary != null
    val sourceOnline get() = synchronized(queue) { queue.sourceOnline }
    var playerVisible = false
        set(value) {
            field = value
            if (!closed) changed()
        }
    val needsProbe get() = fromPc && playerVisible && synchronized(queue) { queue.hasWaiting }
    fun sourceAvailable(online: Boolean) {
        if (fromPc) edit { this.sourceAvailable(online) }
    }
    fun waitForSource(runId: Long) {
        if (fromPc) edit { this.waitForSource(runId) }
    }
    fun state() = synchronized(queue) {
        QueueView(queue.current, queue.waiting, queue.status, queue.launch, queue.sourceOnline)
    }
    // The title card belongs to this turn even if the same song was ordered twice.
    // Use the display name from the queue, including the anonymous name after revocation.
    fun requester(runId: Long?): String? = synchronized(queue) {
        if (shared && runId == queue.launch) queue.current?.name else null
    }
    fun songs() = synchronized(queue) { catalog.rows }
    fun lookup(entry: QueueEntry) = synchronized(queue) {
        catalog.lookup(entry.songId)?.takeIf { it.available && it.version == entry.songVersion }
    }

    private fun <T> edit(action: SongQueue.() -> T): T = synchronized(queue) {
        val before = queue.version
        val result = queue.action()
        if (queue.version != before) {
            if (pcLibrary != null && !dirty) {
                dirty = true
                io.execute {
                    val data = synchronized(queue) {
                        dirty = false
                        if (!shared || ended || (queue.current == null && queue.waiting.isEmpty())) null else queue.save()
                    }
                    runCatching {
                        if (data == null) file.delete()
                        else {
                            val next = File(file.parentFile, "tv-queue.tmp")
                            next.outputStream().use {
                                it.write(("$pcLibrary\n" + data).toByteArray())
                                it.fd.sync()
                            }
                            Files.move(next.toPath(), file.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
                        }
                    }
                }
            }
            notifyUi()
        }
        result
    }

    fun append(song: Song) = edit {
        val result = appendTv(song.publicId(), song)
        if (result == null && waiting.isNotEmpty()) {
            shared = true
            ended = false
        }
        result
    }
    fun removeWaiting(entry: QueueEntry) = edit { remove(entry.entryId) }
    fun clearWaiting() = edit { this.clearWaiting() }
    fun retry() = edit { this.retry() }
    fun skip(runId: Long) = edit { finish(runId) }
    fun playing(runId: Long, paused: Boolean) = edit { this.playing(runId, paused) }
    fun busy(active: Boolean) = edit {
        val wasBusy = status == "busy"
        this.busy(active)
        if (wasBusy && !active && status == "interrupted") reviewPending = true
    }

    // Requests received on the source picker can start when we return. If a
    // one-off file played instead, busy(false) already put them on hold.
    fun returnToLibrary() = edit {
        if (status == "busy") {
            this.busy(false)
            this.retry()
        }
    }
    fun interrupt(runId: Long) = edit {
        if (runId == launch) {
            if (!shared && waiting.isEmpty()) clear() else this.interrupt(runId)
        }
    }

    fun stopped(runId: Long) {
        interrupt(runId)
        reviewPending = state().status == "interrupted"
    }

    fun consumeReview() { reviewPending = false }

    private inner class Api(private val session: Int) : GuestApi {
        override fun invite(): GuestReply {
            val active = synchronized(queue) { invitation.takeIf { session == generation } }
            return if (active == null) GuestReply(403, JSONObject().put("error", "hidden"))
                else GuestReply(200, active.json())
        }

        override fun songs() = synchronized(queue) { catalog }.bytes
        override fun queue(participantId: String) = synchronized(queue) {
            queue.snapshot(participantId, catalog.revision, catalog::lookup)
                .put("inviteRevision", if (invitation == null) 0 else visibleRevision)
        }.toString().toByteArray()

        override fun command(participantId: String, name: String, body: JSONObject) = edit {
            if (session != generation || closed || server?.isActive(participantId) != true)
                GuestReply(401, JSONObject().put("error", "unauthorized"))
            else this.command(participantId, name, body, catalog.revision, catalog::lookup)
        }
    }

    // Remember only the owner's choice. Each foreground session gets a new
    // server, invitation and credentials, independent of the selected library.
    fun enterLibrary() {
        if (closed || autoChecked) return
        autoChecked = true
        if (preferences.getBoolean(AUTO_ACCESS, false)) {
            startAccess { success ->
                // The TV network may still be starting just after power-on.
                if (!success) main.postDelayed(retryAccess, 5_000)
            }
        }
    }

    private val retryAccess = Runnable { startAccess {} }

    fun enable(done: (Boolean) -> Unit) {
        autoChecked = true
        main.removeCallbacks(retryAccess)
        startAccess { success ->
            if (success) preferences.edit().putBoolean(AUTO_ACCESS, true).apply()
            done(success)
        }
    }

    private fun startAccess(done: (Boolean) -> Unit) {
        if (closed || opening) return
        if (server?.running == true) return done(true)
        opening = true
        panel?.refresh()
        val session = synchronized(queue) { ++generation }
        val host = createServer(app, Api(session)) {
            main.post {
                val current = server
                if (session != generation || current == null) return@post
                if (!current.running) stopAccess()
                else {
                    val connected = current.guests().map { it.id }.toSet()
                    edit { (guestIds - connected).forEach { forgetGuest(it) } }
                    guestIds = connected
                    panel?.refresh()
                    changed()
                }
            }
        }
        io.execute {
            val success = runCatching { host.start() }.isSuccess
            main.post {
                if (session != generation || closed) {
                    host.close()
                    return@post
                }
                opening = false
                if (!success || !host.running) {
                    host.close()
                    panel?.refresh()
                    done(false)
                } else {
                    server = host
                    synchronized(queue) { shared = true; ended = false }
                    showQr()
                    done(true)
                    notifyUi()
                }
            }
        }
    }

    private val rotate = Runnable { showQr() }
    private var qrGeneration = 0
    @Volatile private var visibleRevision = 0

    fun showQr() {
        val host = server ?: return
        val request = ++qrGeneration
        main.removeCallbacks(rotate)
        val issued = SystemClock.elapsedRealtime()
        val info = runCatching { host.invite() }.getOrNull() ?: return stopAccess()
        io.execute {
            val next = runCatching { Invitation(info.url, info.code, issued + INVITE_MS) }.getOrNull()
            main.post {
                if (server !== host || request != qrGeneration) return@post
                if (next == null) return@post stopAccess()
                visibleRevision = request
                invitation = next
                notifyUi()
                main.postDelayed(rotate, (issued + INVITE_MS - SystemClock.elapsedRealtime()).coerceAtLeast(1))
            }
        }
    }

    fun hideQr() {
        qrGeneration++
        main.removeCallbacks(rotate)
        server?.hideInvite()
        invitation = null
        notifyUi()
    }

    fun disable() {
        preferences.edit().putBoolean(AUTO_ACCESS, false).apply()
        stopAccess()
    }

    private fun stopAccess() {
        main.removeCallbacks(retryAccess)
        opening = false
        synchronized(queue) { ++generation }
        val previous = server ?: return
        server = null
        hideQr()
        previous.close()
        guestIds = emptySet()
        edit { closeGuests() }
        notifyUi()
    }

    fun background() {
        panel?.dismiss()
        stopAccess()
        autoChecked = false
    }

    fun end() {
        background()
        autoChecked = true
        reviewPending = false
        synchronized(queue) {
            shared = false
            ended = true
            queue.clear()
        }
        io.execute { file.delete() }
        notifyUi()
        onEnd?.invoke()
    }

    fun close(discard: Boolean) {
        onEnd = null
        onRequesterChanged = null
        if (discard) end() else background()
        synchronized(queue) { closed = true }
        main.removeCallbacks(notify)
    }

    companion object {
        private const val AUTO_ACCESS = "autoAccess"
        // A single serial executor also orders old-source deletion before a new-source restore.
        private val io = Executors.newSingleThreadExecutor { job ->
            Thread({
                Process.setThreadPriority(Process.THREAD_PRIORITY_BACKGROUND)
                job.run()
            }, "Karaoke library")
        }
    }
}
