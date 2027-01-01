package app.karayoke.tv

import app.karayoke.tv.TestKyo.pack
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.CRC32
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

private class Bytes(private val data: ByteArray) : ReadAt {
    override val size = data.size.toLong()
    override fun read(buffer: ByteArray, offset: Int, length: Int, position: Long): Int {
        val n = minOf(length, 103, data.size - position.toInt())
        if (n <= 0) return -1
        data.copyInto(buffer, offset, position.toInt(), position.toInt() + n)
        return n
    }
}

internal object TestKyo {
    fun pack(
        pad: Int = 7500,
        extra: String? = null,
        second: Int = 2100,
        compressed: Boolean = false,
        version: Int = 1,
    ): ByteArray {
        val output = ByteArrayOutputStream()
        ZipOutputStream(output).use { zip ->
            fun put(name: String, data: ByteArray) {
                val entry = ZipEntry(name)
                if (!compressed) {
                    entry.method = ZipEntry.STORED
                    entry.size = data.size.toLong()
                    entry.crc = CRC32().apply { update(data) }.value
                }
                zip.putNextEntry(entry)
                zip.write(data)
                zip.closeEntry()
            }
            put("manifest.json", """{"version":$version,"title":"Test","artist":"","duration_ms":3000,"pad_ms":$pad,"images":[],"label_language":"en"}""".toByteArray())
            put("lyrics.json", """[{"text":"a","start_ms":1500,"end_ms":2000,"line_end":true},{"text":"b","start_ms":$second,"end_ms":2750}]""".toByteArray())
            val opus = ByteArray(2100)
            "OggS".toByteArray().copyInto(opus)
            opus[5] = 2
            opus[26] = 1
            opus[27] = 19
            "OpusHead".toByteArray().copyInto(opus, 28)
            opus[36] = 1
            opus[37] = 2
            ByteBuffer.wrap(opus).order(ByteOrder.LITTLE_ENDIAN).putInt(40, 48000)
            put("instrumental.opus", opus)
            if (extra != null) put(extra, byteArrayOf(1))
        }
        return output.toByteArray()
    }
}

class LibraryTest {
    @Test fun smallReadsAndTimeline() {
        val kyo = Kyo.read(Bytes(pack()))
        assertEquals(10500L, kyo.padMs + kyo.durationMs)
        assertFalse(kyo.hasOriginal)
        assertTrue(kyo.words.first().lineEnd)
        assertEquals("b", kyo.words.last().text)
        assertTrue(Kyo.read(Bytes(pack()), metadataOnly = true).words.isEmpty())
    }

    @Test fun invalidArchivesAndOverlaps() {
        listOf(pack(pad = 7499), pack(extra = "../escape"), pack(second = 1999),
            pack(compressed = true), pack(version = 2), pack().copyOf(36),
            pack().also { it[1500] = 42 }).forEach {
            assertThrows(Exception::class.java) { Kyo.read(Bytes(it)) }
        }
    }

    @Test fun hintsKeepOnlyExtraTermsAndSearchUsesTheSameUsbTieBreakerAsPhones() {
        val song = Song("content://private/1", "Песня", "Группа",
            "C:\\private\\Группа_ЖЁЛТЫЙ-диск_диск_Песня", 1, "kyo", true, uri = "content://private/1")
        val other = song.copy(id = "content://private/2", uri = "content://private/2")
        val tracks = listOf(song, other)
        assertEquals("диск желтый", song.searchHints())
        assertEquals("", song.copy(fileStem = "грУППа_Пес").searchHints())
        val catalog = Catalog(tracks)
        assertEquals(tracks.sortedBy { it.publicId() }, catalog.search("желт гру ДИСК", null, false))
        assertTrue(catalog.search("private", null, false).isEmpty())
    }

    @Test fun searchNormalizesAndFilters() {
        val a = Song("2", "Е\u0308ж и чай", "Группа", "Жёлтый_диск", 1, "kyo", true)
        val b = a.copy(id = "1", format = "mp4", hasVocals = false)
        val index = Catalog(listOf(a,b))
        assertEquals(listOf(b,a), index.search("ДИСК  еж-ГРУ", null, false))
        assertEquals(listOf(a), index.search("Ёж", "kyo", true))
        assertEquals(listOf(b), index.search("", "mp4", false))
        assertTrue(index.search("желтый", "mp4", true).isEmpty())
    }

    @Test fun largeLibrary() {
        val index = Catalog(List(10000) { Song("$it", "Track $it", "Artist", "song", 1, "kyo", false) })
        assertEquals("9345", index.search("9345 art", null, false).single().id)
    }

    @Test fun explicitAudioTracksOnly() {
        fun atom(type: String, body: ByteArray) = ByteBuffer.allocate(body.size + 8)
            .putInt(body.size + 8).put(type.toByteArray()).put(body).array()
        fun track(type: String, label: String) = atom("trak", atom("mdia", atom("hdlr",
            ByteArray(8) + type.toByteArray() + ByteArray(12) + label.toByteArray() + byteArrayOf(0))))
        fun roles(vararg labels: String): Pair<Int, Int>? {
            val movie = labels.fold(track("vide", "Video")) { bytes, label -> bytes + track("soun", label) }
            return audioRoles(Bytes(atom("moov", movie)))
        }
        assertEquals(1 to 0, roles("KYO Original", "KYO Instrumental"))
        assertNull(roles("Russian", "English"))
        assertNull(roles("KYO Original", "KYO Instrumental", "KYO Original"))
    }
}
