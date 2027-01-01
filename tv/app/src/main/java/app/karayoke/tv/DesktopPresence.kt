package app.karayoke.tv

import java.io.InterruptedIOException
import java.util.concurrent.TimeUnit

/** Check the paired PC during playback without transferring the catalog or opening a song. */
internal fun Binding.checkCatalogAccess(calls: LanCalls): Unit = lanOperation {
    val probe = connection.call(request("catalog").head().build())
    probe.timeout().timeout(4, TimeUnit.SECONDS)
    try {
        calls.execute(probe) { response ->
            when (response.code) {
                // Older desktop builds authorize first, then reject HEAD on the catalog.
                200, 405 -> Unit
                401, 403 -> throw LanRevoked()
                in 500..599 -> throw LanOffline()
                else -> invalidData()
            }
        }
    } catch (e: InterruptedIOException) {
        // OkHttp's whole-call deadline also raises InterruptedIOException.
        // Preserve explicit cancellation, but count a deadline as a lost connection.
        calls.checkActive()
        throw LanOffline(e)
    }
}
