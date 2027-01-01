package app.karayoke.tv

import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.util.concurrent.TimeUnit

/** Opt in with KYO_TV_PYTHON pointing to the desktop environment's Python executable. */
class LANInteropTest {
    @Test(timeout = 90_000)
    fun pairReadSeekAndRevoke() {
        val python = System.getenv("KYO_TV_PYTHON")
        assumeTrue(!python.isNullOrBlank())
        val repo = generateSequence(File("").absoluteFile) { it.parentFile }
            .first { File(it, "karaoke/tv_server.py").isFile }
        val server = ProcessBuilder(python, "-u", "tv/app/src/test/resources/lan_fixture.py")
            .directory(repo)
            .redirectError(ProcessBuilder.Redirect.INHERIT)
            .apply {
                environment()["PYTHONPATH"] = repo.path
            }.start()
        try {
            val info = server.inputStream.bufferedReader()
            val control = server.outputStream.bufferedWriter()
            val pc = Pc.manual("127.0.0.1:" + requireNotNull(info.readLine()))
            val udp = InetSocketAddress("127.0.0.1", requireNotNull(info.readLine()).toInt())
            val computers = mutableListOf<Pc>()
            DatagramSocket(0, udp.address).use { socket ->
                discoverKaraoke(socket, listOf(udp), computers::add)
            }
            assertEquals(Pc("Test", pc.address, "fixture"), computers.single())
            val fingerprint = info.readLine()
            val expectedRange = info.readLine()
            val calls = LanCalls()
            val first = LanConnection.begin(pc, calls, "Test TV")
            assertEquals(fingerprint, first.fingerprint)
            first.cancel()

            val pairing = LanConnection.begin(computers.single(), calls, "Test TV")
            assertEquals(fingerprint, pairing.fingerprint)
            val pin = requireNotNull(pairing.pin)
            assertTrue(pin.matches(Regex("[0-9]{6}")))
            assertTrue(pairing.secondsLeft in 240L..300L)
            val wrongPin = ((pin.toInt() + 1) % 1_000_000).toString().padStart(6, '0')
            control.write("approve $wrongPin\n")
            control.flush()
            assertEquals("declined", info.readLine())
            control.write("approve $pin\n")
            control.flush()
            assertEquals("ok", info.readLine())
            val bound = pairing.confirm(calls)
            assertEquals("fixture", bound.pc.libraryId)
            bound.checkCatalogAccess(calls)
            val cancelled = LanCalls().apply { cancel() }
            assertThrows(java.io.InterruptedIOException::class.java) { bound.checkCatalogAccess(cancelled) }
            assertNull(bound.availableUpdate(calls, 27))
            val update = requireNotNull(bound.availableUpdate(calls, 26))
            assertEquals(27L, update.versionCode)
            val apk = File.createTempFile("tv-update", ".apk")
            try {
                var progress = -1
                bound.downloadUpdate(calls, update, apk) { progress = it }
                assertEquals(100, progress)
                assertArrayEquals(ByteArray(256 * 1025) { it.toByte() }, apk.readBytes())
            } finally {
                apk.delete()
            }

            fun catalog(etag: String? = null) = calls.execute(bound.connection.call(
                bound.request("catalog").apply { if (etag != null) header("If-None-Match", etag) }.build()
            )) { response -> response.code to (response.header("ETag") to response.bytesUpTo(8192)) }

            val (code, payload) = catalog()
            assertEquals(200, code)
            assertEquals(304, catalog(requireNotNull(payload.first)).first)
            val songs = parseCatalog(payload.second, "fixture")
            fun download(song: Song): ReadAt = calls.execute(bound.content(song, 0, song.sizeBytes)) { response ->
                response.validateContent(song, 0, song.sizeBytes)
                val data = response.body!!.bytes()
                assertEquals(song.sizeBytes, data.size.toLong())
                object : ReadAt {
                    override val size = data.size.toLong()
                    override fun read(buffer: ByteArray, offset: Int, length: Int, position: Long): Int {
                        data.copyInto(buffer, offset, position.toInt(), position.toInt() + length)
                        return length
                    }
                }
            }

            val kyo = songs.single { it.format == "kyo" }
            val archive = Kyo.read(download(kyo))
            assertTrue(archive.hasOriginal && kyo.hasVocals)
            assertEquals("Ёж", archive.title)
            assertEquals("Дуэт", archive.artist)
            assertEquals(kyo.title, archive.title)
            assertEquals(kyo.artist, archive.artist)
            assertEquals(kyo.durationMs, archive.durationMs + archive.padMs)
            assertEquals(8800L, archive.padMs)
            assertEquals("Тест", archive.words.single().text)

            val mp4 = songs.single { it.format == "mp4" }
            assertEquals(kyo.title, mp4.title)
            assertEquals(kyo.artist, mp4.artist)
            assertTrue(mp4.hasVocals)
            assertEquals(0, mp4.instrumental)
            assertEquals(2, mp4.original)
            assertEquals(0 to 2, audioRoles(download(mp4)))
            calls.execute(bound.content(mp4, 12, 64)) { response ->
                response.validateContent(mp4, 12, 64)
                assertEquals(expectedRange, response.body!!.byteString().hex())
            }
            val rangeSize = 3L * 1024 * 1024
            val start = mp4.sizeBytes - rangeSize
            calls.execute(bound.content(mp4, start, rangeSize)) { response ->
                response.validateContent(mp4, start, rangeSize)
                val data = response.body!!.bytes()
                assertEquals(rangeSize, data.size.toLong())
                assertTrue(data.indices.all { data[it] == it.toByte() })
            }
            calls.execute(bound.content(mp4.copy(version = "older"), 12, 64)) { assertEquals(412, it.code) }
            val wrongKey = Binding(bound.pc, "0".repeat(64), bound.deviceId, bound.token)
            assertThrows(LanKeyChanged::class.java) { wrongKey.checkCatalogAccess(calls) }
            assertThrows(LanKeyChanged::class.java) {
                lanOperation { calls.execute(wrongKey.content(mp4, 12, 64)) { fail("Different key accepted") } }
            }
            control.write("revoke\n")
            control.flush()
            assertEquals("ok", info.readLine())
            assertEquals(403, catalog().first)
            assertThrows(LanRevoked::class.java) { bound.checkCatalogAccess(calls) }
            assertThrows(java.io.IOException::class.java) { bound.availableUpdate(calls, 26) }
            control.write("stop\n")
            control.flush()
            assertTrue(server.waitFor(5, TimeUnit.SECONDS))
            assertThrows(LanOffline::class.java) { bound.checkCatalogAccess(calls) }
        } finally {
            server.outputStream.close()
            if (!server.waitFor(3, TimeUnit.SECONDS)) server.destroyForcibly()
        }
    }
}
