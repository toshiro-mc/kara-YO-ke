package app.karayoke.tv

import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.io.InterruptedIOException

class TvUpdateTest {
    @get:Rule val folder = TemporaryFolder()
    private val digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    private val info = JSONObject().put("packageName", "app.karayoke.tv").put("versionCode", 8)
        .put("versionName", "0.8.0").put("sizeBytes", 3).put("sha256", digest)
    private fun manifest() = info.toString().toByteArray()

    @Test fun onlyOfferStrictlyNewerBuildsOfThisPackage() {
        assertEquals(TvUpdate(8L, "0.8.0", 3L, digest), TvUpdate.newer(manifest(), 7))
        assertNull(TvUpdate.newer(manifest(), 8))
        assertNull(TvUpdate.newer(manifest(), 9))
        for ((key, value) in listOf(
            "packageName" to "other.app", "versionCode" to "100", "versionCode" to 0,
            "versionName" to "  ", "versionName" to "hi\nthere", "sizeBytes" to 0,
            "sizeBytes" to TvUpdate.MAX_BYTES + 1, "sha256" to "../read", "sha256" to "z".repeat(64)
        )) {
            val invalid = JSONObject(info.toString()).put(key, value).toString().toByteArray()
            assertThrows(LanException::class.java) { TvUpdate.newer(invalid, 7) }
        }
    }

    private fun response(bytes: String) = Response.Builder().code(200).message("OK")
        .request(Request.Builder().url("https://127.0.0.1/v1/update/$digest").build())
        .protocol(Protocol.HTTP_1_1).header("Content-Type", "application/vnd.android.package-archive")
        .body(bytes.toResponseBody()).build()

    @Test fun incompleteCorruptAndCancelledDownloadsLeaveNoFile() {
        val target = File(folder.root, "tv-update/update.apk")
        val update = requireNotNull(TvUpdate.newer(manifest(), 7))
        for (contents in listOf("ab", "bad", "abcd")) {
            assertThrows(IOException::class.java) {
                response(contents).use { it.saveUpdate(LanCalls(), update, target) {} }
            }
            assertFalse(target.exists())
        }
        val calls = LanCalls()
        assertThrows(InterruptedIOException::class.java) {
            response("abc").use { it.saveUpdate(calls, update, target) { calls.cancel() } }
        }
        assertFalse(target.exists())
        response("abc").use { it.saveUpdate(LanCalls(), update, target) {} }
        assertEquals("abc", target.readText())
    }

    @Test fun replacedBuildAndRevokedDeviceDoNotStartAnInstall() {
        val target = File(folder.root, "tv-update/update.apk")
        val update = requireNotNull(TvUpdate.newer(manifest(), 7))
        for (code in listOf(404, 412, 401, 403)) {
            val error = assertThrows(LanException::class.java) {
                response("abc").newBuilder().code(code).build().use {
                    it.saveUpdate(LanCalls(), update, target) {}
                }
            }
            assertEquals(code == 401 || code == 403, error is LanRevoked)
            assertFalse(target.exists())
        }
    }
}
