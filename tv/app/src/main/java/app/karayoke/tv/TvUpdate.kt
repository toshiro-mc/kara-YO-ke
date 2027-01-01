package app.karayoke.tv

import okhttp3.Response
import java.io.File
import java.io.IOException
import java.security.MessageDigest

internal data class TvUpdate(
    val versionCode: Long,
    val versionName: String,
    val sizeBytes: Long,
    val sha256: String
) {
    companion object {
        const val MAX_BYTES = 128L * 1024 * 1024
        private val hash = Regex("[0-9a-f]{64}")

        fun newer(data: ByteArray, installed: Long): TvUpdate? {
            val info = jsonObject(data)
            if (info.text("packageName") != BuildConfig.APPLICATION_ID) invalidData()
            val code = (info.opt("versionCode") as? Int)?.toLong() ?: invalidData()
            if (code !in 1..2_100_000_000L) invalidData()
            if (code <= installed) return null
            val name = info.text("versionName")
            val size = (info.opt("sizeBytes") as? Int)?.toLong() ?: invalidData()
            val digest = info.text("sha256")
            if (name.isBlank() || name.length > 64 || size !in 1..MAX_BYTES || !hash.matches(digest)) invalidData()
            return TvUpdate(code, name, size, digest)
        }
    }
}

// Reuse the pinned connection and the device's access token. Neither the server's
// manifest nor an HTTP redirect can choose a download host or an arbitrary path.
internal fun Binding.availableUpdate(calls: LanCalls, installed: Long): TvUpdate? {
    return calls.execute(connection.call(request("update").build())) { response ->
        when (response.code) {
            200 -> TvUpdate.newer(response.bytesUpTo(4096), installed)
            204, 404 -> null // No published build, or a desktop predating updates.
            else -> throw IOException("Update check failed")
        }
    }
}

internal fun Binding.downloadUpdate(calls: LanCalls, update: TvUpdate, apk: File, progress: (Int) -> Unit) {
    val request = request("update/${update.sha256}").header("Accept-Encoding", "identity").build()
    calls.execute(connection.call(request)) { response ->
        response.saveUpdate(calls, update, apk, progress)
    }
}

internal fun Response.saveUpdate(calls: LanCalls, update: TvUpdate, apk: File, progress: (Int) -> Unit) {
    if (code == 404 || code == 412) throw LanException(tr(
        "Файл обновления на ПК изменился или удалён. Откройте Kara-YO-ke на ТВ заново, чтобы проверить версию.",
        "The update on the PC has changed or was removed. Reopen Kara-YO-ke on the TV to check again."
    ))
    if (code == 401 || code == 403) throw LanRevoked()
    val size = update.sizeBytes
    if (code != 200 || size !in 1..TvUpdate.MAX_BYTES || body?.contentLength() != size ||
        !(header("Content-Encoding") ?: "identity").equals("identity", true) ||
        header("Content-Type")?.substringBefore(';')?.trim() != "application/vnd.android.package-archive"
    ) throw IOException("Invalid update response")
    val folder = requireNotNull(apk.parentFile)
    if (!folder.isDirectory && !folder.mkdirs()) throw IOException("No update cache")
    val sha = MessageDigest.getInstance("SHA-256")
    var complete = false
    try {
        val input = body!!.byteStream()
        apk.outputStream().buffered().use { out ->
            val buffer = ByteArray(64 * 1024)
            var remaining = size
            var shown = -1
            while (remaining > 0) {
                calls.checkActive()
                val count = input.read(buffer)
                if (count < 1 || count > remaining) throw IOException("Truncated update")
                sha.update(buffer, 0, count)
                out.write(buffer, 0, count)
                remaining -= count
                val percent = (100 * (size - remaining) / size).toInt()
                if (percent != shown) {
                    progress(percent)
                    shown = percent
                }
            }
        }
        calls.checkActive()
        val actual = sha.digest().joinToString("") { (it.toInt() and 255).toString(16).padStart(2, '0') }
        if (actual != update.sha256) throw IOException("Invalid update checksum")
        complete = true
    } finally {
        if (!complete) apk.delete()
    }
}
