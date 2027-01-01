package app.karayoke.tv

import android.content.Context
import android.os.Build
import android.util.AtomicFile
import androidx.media3.datasource.DataSource
import okhttp3.Call
import okhttp3.Response
import java.io.Closeable
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicReference

internal class LanCalls {
    private val active = ConcurrentHashMap.newKeySet<Call>()
    @Volatile private var cancelled = false

    fun checkActive() {
        if (cancelled || Thread.currentThread().isInterrupted) throw InterruptedIOException()
    }

    fun <T> execute(call: Call, read: (Response) -> T): T {
        active.add(call)
        return try {
            checkActive()
            call.execute().use(read)
        } finally {
            active.remove(call)
            checkActive()
        }
    }

    fun cancel() {
        cancelled = true
        active.forEach { it.cancel() }
    }
}

private class Snapshot(val etag: String, val songs: List<Song>)

/** One bound computer. All I/O runs on the caller's worker except NSD lifecycle callbacks. */
class DesktopSource(context: Context) {
    private val app = context.applicationContext
    private val saved = PairingStore(app)
    private val cache = AtomicFile(File(app.noBackupFilesDir, "tv-catalog"))
    private val downloads = File(app.cacheDir, "kyo")
    private val calls = AtomicReference(LanCalls())
    @Volatile private var current: Binding? = null
    private var snapshot: Snapshot? = null

    val libraryId get() = saved.libraryId
    val paired get() = libraryId != null
    internal val connectedPc get() = current

    fun discover(onFound: (Pc) -> Unit, onError: () -> Unit): Closeable =
        LanDiscovery(app, onFound, onError)

    fun cancel() = calls.getAndSet(LanCalls()).cancel()

    fun beginPairing(pc: Pc): Pairing = lanOperation {
        LanConnection.begin(pc, calls.get(), Build.MODEL.trim().take(48).ifBlank { "Android TV" })
    }

    fun confirmPairing(pairing: Pairing) = lanOperation {
        val scope = calls.get()
        val binding = pairing.confirm(scope)
        synchronized(this) {
            scope.checkActive()
            save(binding)
            clearCatalog()
        }
    }

    fun cancelPairing(pairing: Pairing) {
        runCatching { pairing.cancel() }
    }

    private fun save(binding: Binding) {
        try {
            saved.save(binding)
        } catch (_: Exception) {
            throw LanException(tr("Не удалось сохранить привязку на ТВ.", "Could not save this pairing on the TV."))
        }
        current = binding
    }

    @Synchronized private fun binding(): Binding {
        current?.let { return it }
        return try {
            saved.load().also { current = it }
        } catch (_: Exception) {
            forget()
            throw LanRevoked()
        }
    }

    @Synchronized fun forget() {
        cancel()
        saved.clear()
        current = null
        clearCatalog()
    }

    private fun clearCatalog() {
        snapshot = null
        cache.delete()
    }

    @Synchronized fun cached(): List<Song>? {
        if (!paired) return null
        snapshot?.let { return it.songs }
        val binding = binding()
        val stored = runCatching {
            DataInputStream(cache.openRead().buffered()).use { stream ->
                if (stream.readUTF() != binding.deviceId) invalidData()
                Snapshot(stream.readUTF(), parseCatalog(stream.readBytes(), binding.pc.libraryId))
            }
        }.getOrNull()
        snapshot = stored
        return stored?.songs
    }

    private fun checkStatus(binding: Binding, response: Response) {
        when (response.code) {
            401, 403 -> {
                synchronized(this) {
                    if (current?.deviceId == binding.deviceId) {
                        saved.clear()
                        current = null
                        clearCatalog()
                    }
                }
                throw LanRevoked()
            }
            404, 412, 416 -> throw LanVersionChanged()
            in 500..599 -> throw LanOffline()
        }
    }

    // Serialize catalog refreshes. Verify the complete snapshot before publishing it,
    // including the empty snapshot. An interrupted or invalid update leaves the last one intact.
    @Synchronized fun catalog(pc: Pc? = null): List<Song> = lanOperation {
        val scope = calls.get()
        val previous = binding()
        val source = if (pc != null && pc.address != previous.pc.address) {
            if (pc.libraryId.isNotBlank() && pc.libraryId != previous.pc.libraryId) throw LanKeyChanged()
            Binding(pc.copy(libraryId = previous.pc.libraryId), previous.pin, previous.deviceId, previous.token)
        } else previous
        val old = cached()
        val request = source.request("catalog")
        snapshot?.let { request.header("If-None-Match", it.etag) }
        scope.execute(source.connection.call(request.build())) { response ->
            checkStatus(source, response)
            val songs = when (response.code) {
                304 -> old ?: invalidData()
                200 -> {
                    val etag = response.header("ETag")?.takeIf {
                        it.length in 2..512 && it.removePrefix("W/").startsWith('"') && it.endsWith('"')
                    } ?: invalidData()
                    val data = response.bytesUpTo(16 * 1024 * 1024)
                    val rows = parseCatalog(data, source.pc.libraryId)
                    scope.checkActive()
                    cache.replace { file ->
                        val output = DataOutputStream(file.buffered())
                        output.writeUTF(source.deviceId)
                        output.writeUTF(etag)
                        output.write(data)
                        output.flush()
                    }
                    snapshot = Snapshot(etag, rows)
                    rows
                }
                else -> invalidData()
            }
            scope.checkActive()
            if (source !== previous) save(source)
            songs
        }
    }

    fun cleanup() {
        downloads.listFiles()?.forEach { file ->
            if (file.extension == "part" || file.extension == "kyo") file.delete()
        }
    }

    fun download(song: Song, onProgress: (Int) -> Unit = {}): File = lanOperation {
        val scope = calls.get()
        val source = binding()
        val size = song.sizeBytes
        if (song.format != "kyo" || size !in 1..KYO_MAX_BYTES) invalidData()
        if ((!downloads.isDirectory && !downloads.mkdirs()) || downloads.usableSpace < size + 128L * 1024 * 1024) {
            throw LanException(tr("Недостаточно места на ТВ.", "Not enough space on the TV."))
        }
        val temp = File.createTempFile("song-", ".part", downloads)
        try {
            scope.execute(source.content(song, 0, size)) { response ->
                checkStatus(source, response)
                response.validateContent(song, 0, size)
                val stream = response.body!!.byteStream()
                temp.outputStream().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    var written = 0L
                    var progress = -1
                    while (written < size) {
                        scope.checkActive()
                        val count = stream.read(buffer)
                        if (count < 1 || written + count > size) invalidData()
                        output.write(buffer, 0, count)
                        written += count
                        val percent = (written * 100 / size).toInt()
                        if (percent != progress) {
                            progress = percent
                            onProgress(percent)
                        }
                    }
                }
            }
            val ready = File(downloads, temp.nameWithoutExtension + ".kyo")
            if (!temp.renameTo(ready)) throw IOException()
            ready
        } finally {
            temp.delete()
        }
    }

    fun media(song: Song): DataSource.Factory {
        if (song.format != "mp4" || song.sizeBytes <= 0) invalidData()
        val source = binding()
        return LanMediaFactory(song.sizeBytes) { start, length ->
            val response = source.content(song, start, length).execute()
            try {
                checkStatus(source, response)
                response.validateContent(song, start, length)
                response
            } catch (failure: Throwable) {
                response.close()
                throw failure
            }
        }
    }
}

internal fun Binding.content(song: Song, start: Long, length: Long): Call {
    if (!song.id.validId() || !song.version.validId()) invalidData()
    val request = request("songs/" + song.id + "/content")
        .header("Accept-Encoding", "identity")
        .header("If-Match", "\"" + song.version + "\"")
    if (song.format == "mp4") request.header("Range", "bytes=$start-" + (start + length - 1))
    return connection.call(request.build())
}
