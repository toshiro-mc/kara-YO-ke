package app.karayoke.tv

import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.net.Inet4Address
import java.net.InetAddress

class LANProtocolTest {
    @Test fun discoveryUsesTheActualSubnetAndDoesNotRequireABroadcastAddress() {
        val local = InetAddress.getByName("192.168.10.50") as Inet4Address
        val targets = broadcastTargets(local, 23)
        assertEquals(listOf("192.168.11.255", "255.255.255.255", "192.168.11.255"),
            targets.map { it.address.hostAddress })
        assertTrue(targets.all { it.port == 38443 })
        assertEquals("192.168.10.63", broadcastTargets(local, 27).first().address.hostAddress)
        assertEquals("255.255.255.255", broadcastTargets(local, 32).first().address.hostAddress)
    }

    @Test fun serviceReplyIsForThisQueryAndUsesOnlyTheSenderAddress() {
        val ip = InetAddress.getByName("192.168.1.5")
        val data = """{"api":1,"nonce":"abc","libraryId":"lib","name":"PC","port":8543,"address":"other"}"""
        val body = data.toByteArray()
        assertEquals(Pc("PC", "192.168.1.5:8543", "lib"), readAnnouncement(ip, body, "abc"))
        assertNull(readAnnouncement(ip, body, "other"))
        assertNull(readAnnouncement(InetAddress.getByName("203.0.113.1"), body, "abc"))
        assertNull(readAnnouncement(ip, ByteArray(513), "abc"))
        for (invalid in listOf("85430", "0", "false", "\"1\"")) {
            assertNull(readAnnouncement(ip, data.replace("8543", invalid).toByteArray(), "abc"))
        }
    }

    @Test fun pairingPinUsesTheSameInputsAsTheDesktop() {
        assertEquals("198990", pairingPin("abcd-efgh_1234", "A9".repeat(32), "23AFBC"))
    }

    private val video = """{
        "songId":"s18","fileVersion":"v1","title":"Город","artist":"Дуэт","fileStem":"Дуэт - Город",
        "format":"mp4","durationMs":192500,"sizeBytes":8500000000,"hasVocals":true,
        "audioTracks":{"instrumental":0,"original":1},"available":true
    }"""

    private fun catalog(vararg rows: JSONObject): ByteArray = JSONObject().apply {
        put("schemaVersion", 1)
        put("libraryId", "lib")
        put("name", "Test")
        put("revision", "r1")
        put("songs", JSONArray().apply { rows.forEach { put(it) } })
    }.toString().toByteArray()

    @Test fun manualAddressUsesHttpsAndDoesNotInterpretPathsOrCredentials() {
        assertEquals("192.168.10.1:8443", Pc.manual(" 192.168.10.1 ").address)
        assertEquals("https://pc.local:9090/", Pc.manual("https://pc.local:9090/").endpoint().toString())
        listOf("", "http://192.168.1.1", "localhost:0", "pc:65536", "user@pc", "pc/v1", "pc?q", "pc#",
            "203.0.113.1", "2130706433", "192.168.1.999", "010.0.0.1").forEach {
            assertThrows(LanException::class.java) { Pc.manual(it) }
        }
    }

    @Test fun supportsEmptyCatalogAdditionalFieldsAndLargeFiles() {
        assertTrue(parseCatalog(catalog(), "lib").isEmpty())
        val row = JSONObject(video).put("future", "allowed")
        val item = parseCatalog(catalog(row), "lib").single()
        assertEquals(8_500_000_000L, item.sizeBytes)
        assertEquals("Город", item.title)
        assertEquals(0, item.instrumental)
        assertEquals(1, item.original)
    }

    @Test fun rejectInvalidSnapshotsBeforePublication() {
        val row = JSONObject(video)
        val valid = catalog(row)
        val errors = listOf(
            valid.copyOf(valid.size - 1), valid + byteArrayOf(49),
            JSONObject(valid.decodeToString()).put("schemaVersion", 2).toString().toByteArray(),
            catalog(row, row),
            catalog(JSONObject(video).put("songId", "../s18")),
            catalog(JSONObject(video).put("sizeBytes", -4)),
            catalog(JSONObject(video).put("durationMs", 2.5)),
            catalog(JSONObject(video).put("fileVersion", "bad\"header")),
            catalog(JSONObject(video).put("available", "true")),
            catalog(JSONObject(video).put("fileStem", "../dir")),
            catalog(JSONObject(video).put("format", "kyo")),
            catalog(JSONObject(video).apply { remove("audioTracks") }),
            catalog(JSONObject(video).apply { getJSONObject("audioTracks").put("original", 0) })
        )
        errors.forEach { assertThrows(LanException::class.java) { parseCatalog(it, "lib") } }
        assertThrows(LanException::class.java) { parseCatalog(valid, "other") }
    }

    @Test fun rejectChangedOrMisalignedMediaRanges() {
        val song = parseCatalog(catalog(JSONObject(video)), "lib").single()
        val response = Response.Builder().request(Request.Builder().url("https://pc.local/").build())
            .protocol(Protocol.HTTP_1_1).code(206).message("Partial Content")
            .header("Content-Type", "video/mp4").header("ETag", "\"v1\"")
            .header("Content-Range", "bytes 5-7/8500000000").body(ByteArray(3).toResponseBody()).build()
        response.use {
            it.validateContent(song, 5, 3)
            assertThrows(LanException::class.java) { it.validateContent(song, 9, 3) }
            assertThrows(LanException::class.java) { it.validateContent(song, 5, 2) }
            assertThrows(LanVersionChanged::class.java) { it.validateContent(song.copy(version = "v2"), 5, 3) }
        }
    }
}
