package app.karayoke.tv

import android.graphics.Bitmap
import android.os.SystemClock
import android.widget.ImageView
import android.graphics.drawable.BitmapDrawable
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.Base64

internal fun ImageView.display(invite: Invitation?, side: Int) {
    setImageDrawable(invite?.let {
        BitmapDrawable(resources, it.bitmap(context.unit(side))).apply { isFilterBitmap = false }
    })
}

// A single code for the TV library and participating phones. Each scan still
// creates a new participant. Never include a phone token or PC credential.
internal class Invitation(val url: String, val code: String, private val expires: Long) {
    private val modules = QRCodeWriter().encode(url, BarcodeFormat.QR_CODE, 1, 1,
        mapOf(EncodeHintType.ERROR_CORRECTION to ErrorCorrectionLevel.M, EncodeHintType.MARGIN to 4))

    fun bitmap(size: Int): Bitmap {
        val n = modules.width
        val scale = (size / n).coerceAtLeast(1)
        val width = scale * n
        val pixels = IntArray(width * width) { i ->
            if (modules[i % width / scale, i / width / scale]) 0xff0b121a.toInt() else LIGHT
        }
        return Bitmap.createBitmap(pixels, width, width, Bitmap.Config.ARGB_8888).apply {
            density = Bitmap.DENSITY_NONE
        }
    }

    private val png by lazy {
        val buffer = ByteArrayOutputStream()
        val image = bitmap(512)
        image.compress(Bitmap.CompressFormat.PNG, 100, buffer)
        image.recycle()
        "data:image/png;base64," + Base64.getEncoder().encodeToString(buffer.toByteArray())
    }

    fun json(): JSONObject = JSONObject().put("url", url).put("code", code).put("qr", png)
        .put("expiresIn", ((expires - SystemClock.elapsedRealtime()) / 1000).coerceAtLeast(1))
}
