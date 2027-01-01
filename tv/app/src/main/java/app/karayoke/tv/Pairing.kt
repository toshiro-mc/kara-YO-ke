package app.karayoke.tv

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import okhttp3.Call
import okhttp3.Dns
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Response
import org.json.JSONObject
import java.io.File
import java.io.InterruptedIOException
import java.net.Proxy
import java.nio.ByteBuffer
import java.security.KeyStore
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.Base64
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.Mac
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

// The PC generates its own long-lived key. Verify its self-signature, then identify the
// peer by its SPKI rather than a DNS name or an IP that DHCP may assign to another PC.
private object DesktopCertificate : X509TrustManager {
    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException()
    }

    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        val cert = chain.singleOrNull() ?: throw CertificateException()
        cert.checkValidity()
        try {
            cert.verify(cert.publicKey)
        } catch (e: Exception) {
            throw CertificateException(e)
        }
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

internal class LanConnection private constructor(val pc: Pc, pin: String?) {
    private val key = AtomicReference(pin)
    private val base = pc.endpoint()
    private val client = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(5, TimeUnit.SECONDS)
        .writeTimeout(5, TimeUnit.SECONDS)
        .proxy(Proxy.NO_PROXY)
        .dns(object : Dns {
            override fun lookup(hostname: String) = localAddresses(hostname)
        })
        .followRedirects(false)
        .followSslRedirects(false)
        .retryOnConnectionFailure(false)
        .sslSocketFactory(SSLContext.getInstance("TLS").apply {
            init(null, arrayOf(DesktopCertificate), null)
        }.socketFactory, DesktopCertificate)
        .hostnameVerifier { host, session ->
            val leaf = session.peerCertificates.firstOrNull() as? X509Certificate
            if (host != base.host || leaf == null) return@hostnameVerifier false
            val actual = leaf.pin()
            // Only a new pairing has an empty pin. Bind it to this handshake, before
            // displaying the code. A bearer token always requires a preexisting pin.
            key.compareAndSet(null, actual)
            actual == key.get()
        }.build()

    val fingerprint: String get() = key.get() ?: invalidData()

    fun request(path: String): Request.Builder = Request.Builder()
        // The desktop server closes each HTTP/1.0 connection. Do not retry a
        // single-use pairing request against a socket from the previous exchange.
        .header("Connection", "close")
        .url(base.newBuilder().addPathSegments("v1/$path").build())

    fun call(request: Request): Call = client.newCall(request)

    companion object {
        fun paired(pc: Pc, pin: String) = LanConnection(pc, pin)

        fun begin(pc: Pc, calls: LanCalls, name: String): Pairing {
            val connection = LanConnection(pc, null)
            val json = JSONObject().put("name", name).put("pairingMode", "pin").toString()
            val request = connection.request("pairings")
                .post(json.toRequestBody("application/json".toMediaType())).build()
            return calls.execute(connection.call(request)) { response ->
                when (response.code) {
                    202 -> {
                        val body = jsonObject(response.bytesUpTo(8192))
                        val pinMode = when (body.optString("pairingMode")) {
                            "pin" -> true
                            "" -> false // Desktop 0.1 only supports comparing the fingerprint.
                            else -> invalidData()
                        }
                        val seconds = body.optInt("expiresIn", 120).coerceIn(1, if (pinMode) 300 else 120)
                        Pairing(
                            connection, name, body.id("pairingId"), body.secret("pairingSecret"),
                            System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds.toLong()), pinMode
                        )
                    }
                    403 -> throw LanException(tr("На ПК обновите приложение или нажмите «Подключить ТВ» в настройках доступа.",
                        "Update the desktop app or choose Pair TV in its TV access settings."))
                    409 -> throw LanException(tr("На ПК уже есть запрос. Повторите позже.", "Another TV is pairing. Try later."))
                    429 -> throw LanException(tr("Слишком много попыток. Повторите позже.", "Too many attempts. Try later."))
                    else -> invalidData()
                }
            }
        }
    }
}

private fun JSONObject.secret(field: String) = text(field).takeIf {
    it.isNotBlank() && it.all { c -> c in '!'..'~' }
} ?: invalidData()

// The TV uses the key from the pinned TLS session. The short code never travels over HTTP.
internal fun pairingPin(secret: String, fingerprint: String, id: String): String {
    val mac = Mac.getInstance("HmacSHA256")
    mac.init(SecretKeySpec(secret.toByteArray(Charsets.US_ASCII), mac.algorithm))
    val payload = "Kara-YO-ke/v1\n$fingerprint\n$id".toByteArray(Charsets.US_ASCII)
    val value = ByteBuffer.wrap(mac.doFinal(payload)).int.toLong() and 0xffffffffL
    return (value % 1_000_000L).toString().padStart(6, '0')
}

class Pairing internal constructor(
    private val connection: LanConnection,
    val tvName: String,
    val id: String,
    private val secret: String,
    private val expiresAt: Long,
    pinMode: Boolean
) {
    val fingerprint = connection.fingerprint.take(16).chunked(4).joinToString(" ")
    val pin = if (pinMode) pairingPin(secret, connection.fingerprint, id) else null
    val secondsLeft: Long get() = ((expiresAt - System.nanoTime() + 999_999_999L) / 1_000_000_000L).coerceAtLeast(0)
    @Volatile private var cancelled = false

    private fun request() = connection.request("pairings/$id").header("Authorization", "Pair $secret")

    internal fun cancel() {
        cancelled = true
        connection.call(request().delete().build()).execute().use {
            if (it.code != 204 && it.code != 410) invalidData()
        }
    }

    internal fun confirm(calls: LanCalls): Binding {
        while (System.nanoTime() < expiresAt) {
            if (cancelled) throw InterruptedIOException()
            val credentials = calls.execute(connection.call(request().build())) { response ->
                when (response.code) {
                    202 -> null
                    200 -> jsonObject(response.bytesUpTo(8192))
                    403 -> throw LanException(tr("Подключение отклонено.", "Pairing declined."))
                    410 -> throw expired()
                    else -> invalidData()
                }
            }
            if (cancelled) throw InterruptedIOException()
            if (credentials != null) {
                val library = credentials.id("libraryId")
                val pc = connection.pc
                if (pc.libraryId.isNotBlank() && library != pc.libraryId) invalidData()
                return Binding(pc.copy(libraryId = library), connection.fingerprint,
                    credentials.id("deviceId"), credentials.secret("deviceToken"))
            }
            try {
                Thread.sleep(2000)
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                throw InterruptedIOException()
            }
        }
        throw expired()
    }

    private fun expired() = LanException(tr("Время подключения истекло.", "Pairing timed out."))
}

internal class Binding(val pc: Pc, val pin: String, val deviceId: String, val token: String) {
    val connection = LanConnection.paired(pc, pin)
    fun request(path: String) = connection.request(path).header("Authorization", "Bearer $token")
}

internal inline fun AtomicFile.replace(write: (java.io.FileOutputStream) -> Unit) {
    val stream = startWrite()
    try {
        write(stream)
        finishWrite(stream)
    } catch (failure: Throwable) {
        failWrite(stream)
        throw failure
    }
}

// Store no credential in Android backup. The library ID outside encryption permits
// matching mDNS announcements without unlocking the Android Keystore on the UI thread.
internal class PairingStore(context: Context) {
    private val file = AtomicFile(File(context.noBackupFilesDir, "tv-pairing"))
    private val alias = "karayoke.tv.pairing"
    private val cipherMode = "AES/GCM/NoPadding"

    @Volatile var libraryId: String? = runCatching { jsonObject(file.readFully()).id("libraryId") }.getOrNull()
        private set

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build())
        return generator.generateKey()
    }

    fun save(binding: Binding) {
        val pc = binding.pc
        val plain = JSONObject().put("name", pc.name).put("address", pc.address)
            .put("pin", binding.pin).put("deviceId", binding.deviceId).put("deviceToken", binding.token)
        val cipher = Cipher.getInstance(cipherMode)
        cipher.init(Cipher.ENCRYPT_MODE, key())
        cipher.updateAAD(pc.libraryId.toByteArray())
        val encrypted = cipher.doFinal(plain.toString().toByteArray())
        val json = JSONObject().put("libraryId", pc.libraryId)
            .put("iv", Base64.getEncoder().encodeToString(cipher.iv))
            .put("data", Base64.getEncoder().encodeToString(encrypted))
        file.replace { it.write(json.toString().toByteArray()) }
        libraryId = pc.libraryId
    }

    fun load(): Binding {
        val data = jsonObject(file.readFully())
        val id = data.id("libraryId")
        val decode = Base64.getDecoder()
        val cipher = Cipher.getInstance(cipherMode)
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, decode.decode(data.text("iv"))))
        cipher.updateAAD(id.toByteArray())
        val plain = jsonObject(cipher.doFinal(decode.decode(data.text("data"))))
        val pc = Pc(plain.text("name"), plain.text("address"), id)
        return Binding(pc, plain.text("pin"), plain.id("deviceId"), plain.secret("deviceToken"))
    }

    fun clear() {
        file.delete()
        libraryId = null
    }
}
