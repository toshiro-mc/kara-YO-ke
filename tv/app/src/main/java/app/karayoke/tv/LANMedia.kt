@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.net.Uri
import android.os.SystemClock
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy.LoadErrorInfo
import okhttp3.Response
import java.io.EOFException

/** Each seek opens a new validated HTTP range. Media3 gets a logical URI, never credentials. */
class LanMediaFactory internal constructor(
    private val size: Long,
    private val fetch: (Long, Long) -> Response
) : DataSource.Factory {
    override fun createDataSource(): DataSource = object : BaseDataSource(true) {
        private var uri: Uri? = null
        private var response: Response? = null
        private var remaining = 0L

        override fun open(dataSpec: DataSpec): Long = lanOperation {
            transferInitializing(dataSpec)
            val start = dataSpec.position
            if (start !in 0..size) invalidData()
            val requested = dataSpec.length.takeIf { it != C.LENGTH_UNSET.toLong() } ?: (size - start)
            remaining = minOf(requested, size - start)
            if (remaining > 0) response = fetch(start, remaining)
            uri = dataSpec.uri
            transferStarted(dataSpec)
            requested
        }

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
            if (length == 0) return 0
            if (remaining == 0L) return C.RESULT_END_OF_INPUT
            return lanOperation {
                val input = response?.body?.source() ?: throw EOFException()
                val count = input.read(buffer, offset, minOf(length.toLong(), remaining).toInt())
                if (count < 0) throw EOFException()
                remaining -= count
                bytesTransferred(count)
                count
            }
        }

        override fun getUri(): Uri? = uri

        override fun close() {
            response?.close()
            response = null
            remaining = 0
            if (uri != null) {
                uri = null
                transferEnded()
            }
        }
    }
}

class LanLoadErrorHandlingPolicy : DefaultLoadErrorHandlingPolicy() {
    private var deadline = 0L

    override fun getRetryDelayMsFor(loadErrorInfo: LoadErrorInfo): Long {
        val cause = loadErrorInfo.exception
        if (cause !is LanOffline) return C.TIME_UNSET
        val now = SystemClock.elapsedRealtime()
        if (loadErrorInfo.errorCount == 1) deadline = now + 15_000
        val delay = when (loadErrorInfo.errorCount) {
            1 -> 1000L
            2 -> 3000L
            3 -> 7000L
            else -> return C.TIME_UNSET
        }
        return if (now + delay <= deadline) delay else C.TIME_UNSET
    }
}
