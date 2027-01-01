@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import org.json.JSONArray
import org.json.JSONObject
import java.io.EOFException
import java.io.IOException
import java.io.InterruptedIOException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import android.system.ErrnoException
import android.system.Os
import java.io.FileInputStream
import java.util.zip.CRC32

internal fun checkCancelled() {
    if (Thread.currentThread().isInterrupted) throw InterruptedIOException()
}

// Positional reads let both Opus decoders and the slideshow share one read-only handle.
internal interface ReadAt {
    val size: Long
    fun read(buffer: ByteArray, offset: Int, length: Int, position: Long): Int
}

internal class Descriptor(private val stream: FileInputStream) : ReadAt {
    override val size = stream.channel.size()
    override fun read(buffer: ByteArray, offset: Int, length: Int, position: Long): Int {
        return try {
            Os.pread(stream.fd, buffer, offset, length, position)
        } catch (e: ErrnoException) {
            throw IOException(e)
        }
    }
}

internal fun ReadAt.block(offset: Long, length: Int): ByteBuffer {
    val result = ByteBuffer.allocate(length).order(ByteOrder.LITTLE_ENDIAN)
    while (result.hasRemaining()) {
        checkCancelled()
        val n = read(result.array(), result.position(), result.remaining(), offset + result.position())
        if (n <= 0) throw EOFException()
        result.position(result.position() + n)
    }
    result.flip()
    return result
}

private fun ByteBuffer.u16(at: Int) = getShort(at).toInt() and 65535
private fun ByteBuffer.u32(at: Int) = getInt(at).toLong() and 0xffffffffL
private const val MIB = 1024 * 1024
private const val AUDIO = "instrumental.opus"
private const val ORIGINAL = "original.opus"
private const val MANIFEST = "manifest.json"
private const val LYRICS = "lyrics.json"

private data class Entry(val start: Long, val length: Int, val crc: Long) {
    fun check(file: ReadAt) {
        val checksum = CRC32()
        val buffer = ByteArray(minOf(65536, length))
        var consumed = 0
        while (consumed < length) {
            checkCancelled()
            val n = file.read(buffer, 0, minOf(buffer.size, length - consumed), start + consumed)
            if (n <= 0) throw EOFException()
            checksum.update(buffer, 0, n)
            consumed += n
        }
        require(crc == checksum.value)
    }
}

// KYO v1 only permits small, uncompressed ZIPs. Never pass archive names to the filesystem.
private fun directory(file: ReadAt): Map<String, Entry> {
    val size = file.size
    require(size in 22..256L * MIB)
    val tail = file.block(size - minOf(size, 65557), minOf(size, 65557).toInt())
    val end = (tail.capacity() - 22 downTo 0).first {
        tail.getInt(it) == 0x06054b50 && it + 22 + tail.u16(it + 20) == tail.capacity()
    }
    require(tail.getInt(end + 4) == 0)
    val count = tail.u16(end + 10)
    require(count in 3..132 && tail.u16(end + 8) == count)
    val start = tail.u32(end + 16)
    val bytes = tail.u32(end + 12)
    require(start + bytes == size - tail.capacity() + end)
    val entries = mutableMapOf<String, Entry>()
    val ranges = mutableListOf<LongRange>()
    var at = start
    repeat(count) {
        val dir = file.block(at, 46)
        val nameSize = dir.u16(28)
        require(dir.getInt(0) == 0x02014b50 && nameSize in 1..32 && dir.u16(34) == 0)
        val nameBytes = file.block(at + 46, nameSize).array()
        val name = nameBytes.toString(Charsets.US_ASCII)
        val limit = when (name) {
            MANIFEST -> 65536
            LYRICS -> 2 * MIB
            AUDIO, ORIGINAL -> 256 * MIB
            else -> {
                require(name.matches(Regex("slide[0-9]{1,3}\\.jpg")))
                4 * MIB
            }
        }
        val length = dir.u32(24)
        val flags = dir.u16(8)
        require(flags and 0x0808.inv() == 0 && dir.u16(10) == 0)
        require(length in 1..limit.toLong() && length == dir.u32(20))
        val local = dir.u32(42)
        val header = file.block(local, 30)
        require(header.getInt(0) == 0x04034b50 && header.u16(6) == flags && header.u16(8) == 0)
        require(header.u16(26) == nameSize && file.block(local + 30, nameSize).array().contentEquals(nameBytes))
        if (flags and 8 == 0) {
            require(header.u32(14) == dir.u32(16) && header.u32(18) == length && header.u32(22) == length)
        }
        val data = local + 30 + nameSize + header.u16(28)
        require(data + length <= start)
        require(ranges.none { local <= it.last && it.first < data + length })
        ranges += local until data + length
        require(entries.put(name, Entry(data, length.toInt(), dir.u32(16))) == null)
        at += 46 + nameSize + dir.u16(30) + dir.u16(32)
    }
    require(at == start + bytes && setOf(MANIFEST, LYRICS, AUDIO).all(entries::containsKey))
    return entries
}

private fun JSONObject.number(key: String): Long {
    val value = get(key)
    require(value is Int || value is Long)
    return (value as Number).toLong()
}

private fun JSONObject.kyoText(key: String): String {
    val s = get(key) as String
    require(s.length <= 512 && s.none { it < ' ' })
    return s
}

class Kyo private constructor(private val file: ReadAt) {
    private val entries = directory(file)
    private fun bytes(name: String): ByteArray = entries.getValue(name).let { file.block(it.start, it.length).array() }
    private val meta = JSONObject(bytes(MANIFEST).decodeToString(throwOnInvalidSequence = true))
    val durationMs = meta.number("duration_ms")
    val padMs = meta.number("pad_ms")
    val language = meta.kyoText("label_language")
    val slideCount = meta.getJSONArray("images").length()
    val hasOriginal = ORIGINAL in entries
    val title = meta.kyoText("title")
    val artist = meta.kyoText("artist")
    internal val version = entries.values.joinToString("-") { it.crc.toString(16) }
    var words: List<Word> = emptyList()
        private set

    init {
        entries.getValue(MANIFEST).check(file)
        require(meta.number("version") == 1L && durationMs in 1..7_200_000L && padMs in 0..9000L)
        require(language == "ru" || language == "en")
        require(hasOriginal == meta.has("original") && (!hasOriginal || meta.get("original") == ORIGINAL))
        require(slideCount <= 128 && entries.size == slideCount + if (hasOriginal) 4 else 3)
        repeat(slideCount) {
            require(meta.getJSONArray("images").get(it) == "slide$it.jpg" && "slide$it.jpg" in entries)
        }
    }

    private fun verify() {
        for ((name, entry) in entries) {
            checkCancelled()
            if (name != MANIFEST) entry.check(file)
            if (name == AUDIO || name == ORIGINAL) {
                require(entry.length >= 64)
                val head = file.block(entry.start, 64)
                require(head.getInt(0) == 0x5367674f && head.u16(4) == 512 && head.u16(26) == 0x1301)
                require(head.array().copyOfRange(28, 36).decodeToString() == "OpusHead")
                require(head.u16(36) == 0x0201 && head.getInt(40) == 48000 && head.get(46).toInt() == 0)
            } else if (name.endsWith(".jpg")) {
                val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes(name), 0, entry.length, options)
                require(options.outMimeType == "image/jpeg" && options.outWidth == 1920 && options.outHeight == 1080)
            }
        }
        val data = JSONArray(bytes(LYRICS).decodeToString(throwOnInvalidSequence = true))
        require(data.length() in 1..20_000)
        var previous = 0L
        words = List(data.length()) {
            val item = data.getJSONObject(it)
            val word = Word(item.kyoText("text"), item.number("start_ms"), item.number("end_ms"),
                if (item.has("line_end")) item.get("line_end") as Boolean else false)
            require(word.text.isNotBlank() && previous <= word.startMs && word.startMs < word.endMs && word.endMs <= durationMs)
            previous = word.endMs
            word
        }
        require(padMs == maxOf(0L, 9000L - words.first().startMs))
    }

    fun slide(index: Int): Bitmap {
        val data = bytes("slide$index.jpg")
        return BitmapFactory.decodeByteArray(data, 0, data.size) ?: throw IOException("JPEG")
    }

    fun audio(original: Boolean): DataSource.Factory {
        val entry = entries.getValue(if (original) ORIGINAL else AUDIO)
        return DataSource.Factory { FileSlice(file, entry.start, entry.length.toLong()) }
    }

    companion object {
        internal fun read(file: ReadAt, metadataOnly: Boolean = false): Kyo =
            Kyo(file).also { if (!metadataOnly) it.verify() }
    }
}

internal class FileSlice(
    private val file: ReadAt,
    private val offset: Long,
    private val length: Long,
) : BaseDataSource(false) {
    private var currentUri: Uri? = null
    private var cursor = 0L
    private var remaining = 0L

    override fun open(dataSpec: DataSpec): Long {
        transferInitializing(dataSpec)
        if (dataSpec.position !in 0..length) throw EOFException()
        cursor = offset + dataSpec.position
        remaining = length - dataSpec.position
        if (dataSpec.length != C.LENGTH_UNSET.toLong()) remaining = minOf(remaining, dataSpec.length)
        currentUri = dataSpec.uri
        transferStarted(dataSpec)
        return remaining
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (remaining == 0L) return C.RESULT_END_OF_INPUT
        val n = file.read(buffer, offset, minOf(remaining, length.toLong()).toInt(), cursor)
        if (n <= 0) throw EOFException()
        remaining -= n
        cursor += n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = currentUri

    override fun close() {
        if (currentUri != null) {
            currentUri = null
            transferEnded()
        }
    }
}
