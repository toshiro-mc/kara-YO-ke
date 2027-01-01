package app.karayoke.tv

import okhttp3.HttpUrl
import okhttp3.Response
import org.json.JSONObject
import org.json.JSONTokener
import java.io.IOException
import java.io.InterruptedIOException
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.security.MessageDigest
import java.security.cert.X509Certificate
import javax.net.ssl.SSLPeerUnverifiedException

open class LanException(message: String, cause: Throwable? = null) : IOException(message, cause)
class LanRevoked : LanException(tr("Доступ отозван. Подключите ТВ заново.", "Access revoked. Pair this TV again."))
class LanKeyChanged : LanException(tr("Ключ ПК изменился. Проверьте подключение.", "Computer key changed. Pair again."))
class LanVersionChanged : LanException(tr("Песня изменилась или удалена. Обновите список.", "Song changed or removed. Refresh the list."))
internal class LanOffline(cause: Throwable? = null) : LanException(
    tr("Нет связи с ПК. Проверьте сеть и доступ с телевизора.", "Can't reach the computer. Check the network and TV access."), cause
)

internal fun invalidData(): Nothing = throw LanException(
    tr("Некорректный ответ от компьютера.", "Invalid response from the computer.")
)

internal inline fun <T> lanOperation(block: () -> T): T = try {
    block()
} catch (e: LanException) {
    throw e
} catch (e: SSLPeerUnverifiedException) {
    throw LanKeyChanged()
} catch (e: IOException) {
    if (Thread.currentThread().isInterrupted || (e is InterruptedIOException && e !is SocketTimeoutException)) {
        throw InterruptedIOException()
    }
    throw LanOffline(e)
}

internal const val KYO_MAX_BYTES = 256L * 1024 * 1024
private val identifier = Regex("[A-Za-z0-9_-]{1,128}")
internal fun String.validId() = identifier.matches(this)

internal inline fun <T> parseLanData(block: () -> T): T = try {
    block()
} catch (e: LanException) {
    throw e
} catch (_: Exception) {
    invalidData()
}

internal fun jsonObject(data: ByteArray): JSONObject = parseLanData {
    val tokens = JSONTokener(data.decodeToString(throwOnInvalidSequence = true))
    val body = tokens.nextValue() as? JSONObject ?: invalidData()
    if (tokens.nextClean() != '\u0000') invalidData()
    body
}

internal fun JSONObject.text(key: String): String {
    val field = opt(key) as? String ?: invalidData()
    if (field.length > 2048 || field.any { it.isISOControl() }) invalidData()
    return field
}

internal fun JSONObject.id(key: String) = text(key).takeIf { it.validId() } ?: invalidData()

private fun JSONObject.number(key: String): Long = when (val value = opt(key)) {
    is Long -> value
    is Int -> value.toLong()
    else -> invalidData()
}

private fun JSONObject.track(key: String): Int =
    number(key).takeIf { it in 0..Int.MAX_VALUE.toLong() }?.toInt() ?: invalidData()

internal fun parseCatalog(data: ByteArray, expectedLibrary: String): List<Song> = parseLanData {
    val root = jsonObject(data)
    if (root.number("schemaVersion") != 1L || root.id("libraryId") != expectedLibrary) invalidData()
    root.id("revision")
    root.text("name")
    val rows = root.getJSONArray("songs")
    val seen = HashSet<String>()
    List(rows.length()) { index ->
        val row = rows.getJSONObject(index)
        val songId = row.id("songId")
        if (!seen.add(songId)) invalidData()
        val format = row.text("format")
        val duration = row.number("durationMs")
        val size = row.number("sizeBytes")
        val vocals = row.opt("hasVocals") as? Boolean ?: invalidData()
        val available = row.opt("available") as? Boolean ?: invalidData()
        if (duration <= 0 || size <= 0 || (format != "kyo" && format != "mp4")) invalidData()
        if (format == "kyo" && (size > KYO_MAX_BYTES || duration > 7_209_000L)) invalidData()
        val stem = row.text("fileStem")
        if (stem.isBlank() || '/' in stem || '\\' in stem) invalidData()
        val tracks = if (format == "mp4" && vocals) row.getJSONObject("audioTracks") else null
        val instrumental = tracks?.track("instrumental")
        val original = tracks?.track("original")
        if (instrumental != null && instrumental == original) invalidData()
        Song(
            id = songId, title = row.text("title"), artist = row.text("artist"), fileStem = stem,
            durationMs = duration, format = format, hasVocals = vocals, available = available,
            sizeBytes = size, version = row.id("fileVersion"), instrumental = instrumental, original = original
        )
    }
}

internal fun Response.bytesUpTo(limit: Int): ByteArray {
    val payload = body ?: invalidData()
    if (payload.contentLength() > limit) invalidData()
    val source = payload.source()
    if (source.request(limit.toLong() + 1)) invalidData()
    return source.readByteArray()
}

internal fun Response.validateContent(song: Song, start: Long, length: Long) {
    if (header("ETag") != "\"" + song.version + "\"") throw LanVersionChanged()
    val encoding = header("Content-Encoding") ?: "identity"
    if (body?.contentLength() != length || !encoding.equals("identity", ignoreCase = true)) invalidData()
    val expectedType = if (song.format == "kyo") "application/octet-stream" else "video/mp4"
    if (header("Content-Type")?.substringBefore(';')?.trim() != expectedType) invalidData()
    if (song.format == "mp4") {
        val expected = "bytes $start-" + (start + length - 1) + "/" + song.sizeBytes
        if (code != 206 || header("Content-Range") != expected) invalidData()
    } else if (code != 200 || start != 0L || length != song.sizeBytes) invalidData()
}

internal fun X509Certificate.pin(): String =
    MessageDigest.getInstance("SHA-256").digest(publicKey.encoded).joinToString("") {
        (it.toInt() and 255).toString(16).padStart(2, '0')
    }.uppercase()

internal fun InetAddress.isLanAddress() =
    this is Inet4Address && (isSiteLocalAddress || isLoopbackAddress)

internal fun localAddresses(hostname: String): List<InetAddress> =
    InetAddress.getAllByName(hostname).filter { it.isLanAddress() }.ifEmpty { throw UnknownHostException() }

data class Pc(val name: String, val address: String, val libraryId: String = "") {
    internal fun endpoint(): HttpUrl {
        val match = addressPattern.matchEntire(address) ?: throw invalidAddress()
        val host = match.groupValues[1]
        // OkHttp skips its Dns implementation for literals. Validate them locally,
        // including NSD addresses, before starting even an unauthenticated pairing.
        if (host.all { it == '.' || it.isDigit() }) {
            val parts = host.split('.')
            if (parts.size != 4) throw invalidAddress()
            val bytes = parts.map {
                val value = it.toIntOrNull() ?: throw invalidAddress()
                if (value !in 0..255 || it != value.toString()) throw invalidAddress()
                value.toByte()
            }.toByteArray()
            if (!InetAddress.getByAddress(bytes).isLanAddress()) throw invalidAddress()
        }
        val port = match.groupValues[2].ifEmpty { "8443" }.toIntOrNull() ?: throw invalidAddress()
        return try {
            HttpUrl.Builder().scheme("https").host(host).port(port).build()
        } catch (_: IllegalArgumentException) {
            throw invalidAddress()
        }
    }

    companion object {
        private val addressPattern = Regex("""(?:https://)?([a-z0-9.-]{1,253})(?::([0-9]{1,5}))?/?""", RegexOption.IGNORE_CASE)
        private fun invalidAddress() = LanException(
            tr("Введите адрес ПК, например 192.168.1.5:8443.", "Enter a computer address such as 192.168.1.5:8443.")
        )

        fun manual(input: String): Pc {
            val url = Pc("", input.trim()).endpoint()
            return Pc(url.host, url.host + ":" + url.port)
        }
    }
}
