package app.karayoke.tv

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.view.View
import java.util.concurrent.Executors
import kotlin.math.sin
import kotlin.random.Random

/** A 1920 × 1080 stage with the same four fixed baselines as the desktop export. */
internal class StageView(
    context: Context,
    private val kyo: Kyo,
    private val song: Song
) : View(context) {
    private val rows = floatArrayOf(310f, 444f, 636f, 770f)
    private val text = textPaint()
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
    private val frame = RectF(0f, 0f, 1920f, 1080f)
    private val artist = song.artist.uppercase()
    private val timerLabels = if (kyo.language == "ru") arrayOf("Вступление", "Проигрыш")
                              else arrayOf("Intro", "Instrumental break")
    private val worker = Executors.newSingleThreadExecutor()
    private var timeline: StageTimeline? = null
    val titleEndMs get() = timeline?.sections?.firstOrNull()?.startMs ?: 0L
    private var sky: Bitmap? = null
    private val slides = mutableMapOf<Int, Bitmap>()
    private var requested = -1
    private var decoding = false
    private val interval = (kyo.durationMs + kyo.padMs).toDouble() / maxOf(1, kyo.slideCount)
    private val fade = minOf(1200.0, interval / 4)

    var positionMs = 0L
        set(value) {
            if (value == field) return
            field = value
            invalidate()
        }

    fun prepare(ready: () -> Unit) {
        worker.execute {
            val metrics = textPaint()
            val layout = StageTimeline(kyo.words, kyo.padMs, kyo.durationMs, metrics::measureText)
            val first = if (kyo.slideCount > 0) loadPhoto(0) else null
            val background = if (first == null) aurora() else null
            post {
                if (!worker.isShutdown) {
                    timeline = layout
                    sky = background
                    if (first != null) slides[0] = first
                    invalidate()
                    ready()
                }
            }
        }
    }

    private fun loadPhoto(index: Int): Bitmap? =
        try { kyo.slide(index) } catch (_: Exception) { null }

    /** Keep at most a current and next slide. Coalesce scrubbing into the latest request. */
    private fun requestPhotos(index: Int) {
        if (requested == index) return
        requested = index
        slides.keys.retainAll(setOf(index, index + 1))
        if (decoding || worker.isShutdown) return
        val missing = (index..minOf(index + 1, kyo.slideCount - 1)).filterNot(slides::containsKey)
        if (missing.isEmpty()) return
        decoding = true
        worker.execute {
            for (i in missing) {
                val bitmap = loadPhoto(i) ?: continue
                post {
                    if (!worker.isShutdown && i in requested..requested + 1) {
                        slides[i] = bitmap
                        invalidate()
                    }
                }
            }
            post {
                decoding = false
                if (!worker.isShutdown && index != requested) {
                    val latest = requested
                    requested = -1
                    requestPhotos(latest)
                }
            }
        }
    }

    fun release() {
        worker.shutdownNow()
        slides.clear()
        sky = null
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(0xff10121b.toInt())
        val layout = timeline ?: return
        canvas.save()
        val scale = minOf(width / 1920f, height / 1080f)
        canvas.translate((width - 1920f * scale) / 2, (height - 1080f * scale) / 2)
        canvas.scale(scale, scale)
        paintBackground(canvas)
        layout.sectionAt(positionMs)?.let { section ->
            when {
                positionMs < section.startMs -> title(canvas, section.startMs)
                positionMs < section.countdownMs -> interlude(canvas, section, section === layout.sections[0])
                else -> lyrics(canvas, section)
            }
        }
        fill.color = 0xff48556b.toInt()
        canvas.drawRect(0f, 1074f, 1920f, 1080f, fill)
        fill.color = MINT
        canvas.drawRect(0f, 1074f, 1920f * positionMs / layout.totalMs, 1080f, fill)
        canvas.restore()
    }

    private fun paintBackground(canvas: Canvas) {
        fill.alpha = 255
        if (kyo.slideCount == 0) {
            sky?.let { canvas.drawBitmap(it, null, frame, fill) }
            return
        }
        val index = (positionMs / interval).toInt().coerceIn(0, kyo.slideCount - 1)
        requestPhotos(index)
        (slides[index] ?: sky)?.let { canvas.drawBitmap(it, null, frame, fill) }
        val remaining = (index + 1) * interval - positionMs
        if (remaining < fade) slides[index + 1]?.let {
            fill.alpha = (255 * (1 - remaining / fade)).toInt().coerceIn(0, 255)
            canvas.drawBitmap(it, null, frame, fill)
            fill.alpha = 255
        }
    }

    private fun panel(canvas: Canvas, x: Float, y: Float, w: Float, h: Float, alpha: Int = 128) {
        fill.color = alpha shl 24
        canvas.drawRoundRect(x, y, x + w, y + h, 40f, 40f, fill)
    }

    private fun center(canvas: Canvas, value: String, y: Float, size: Float, color: Int, alpha: Int = 255) {
        text.textSize = size
        val width = text.measureText(value)
        val scale = minOf(1f, StageTimeline.LINE_WIDTH / width.coerceAtLeast(1f))
        canvas.save()
        canvas.translate(960f, y)
        canvas.scale(scale, scale)
        text.color = color
        text.alpha = alpha
        canvas.drawText(value, -width / 2, -(text.ascent() + text.descent()) / 2, text)
        canvas.restore()
    }

    private fun title(canvas: Canvas, end: Long) {
        val alpha = ((end - positionMs) * 255 / 300).toInt().coerceIn(0, 255)
        text.textSize = 126f
        val titleWidth = text.measureText(song.title)
        text.textSize = 52f
        val halfWidth = (maxOf(titleWidth, text.measureText(artist)) / 2 + 80).coerceIn(360f, 860f)
        val hasArtist = artist.isNotEmpty()
        panel(canvas, 960f - halfWidth, if (hasArtist) 304f else 376f, 2 * halfWidth,
            if (hasArtist) 392f else 268f, alpha / 2)
        if (hasArtist) center(canvas, artist, 408f, 52f, MINT, alpha)
        center(canvas, song.title, if (hasArtist) 558f else 510f, 126f, Color.WHITE, alpha)
    }

    private fun interlude(canvas: Canvas, section: StageTimeline.Section, intro: Boolean) {
        panel(canvas, 432f, 268f, 1056f, 432f)
        center(canvas, timerLabels[if (intro) 0 else 1], 350f, 55f, MINT)
        val remaining = (section.firstMs - positionMs + 999) / 1000
        center(canvas, clockText(remaining * 1000), 482f, 154f, Color.WHITE)
        val fraction = (positionMs - section.startMs).toFloat() / (section.countdownMs - section.startMs)
        fill.color = 0x4fffffff
        canvas.drawRoundRect(518f, 610f, 1402f, 628f, 9f, 9f, fill)
        fill.color = MINT
        canvas.drawRoundRect(518f, 610f, 518f + 884f * fraction, 628f, 9f, 9f, fill)
    }

    private fun countdown(canvas: Canvas, remainingMs: Long) {
        fill.color = 0x80000000.toInt()
        canvas.drawCircle(960f, 144f, 78f, fill)
        fill.style = Paint.Style.STROKE
        fill.strokeWidth = 6f
        fill.color = 0x31ffffff
        canvas.drawCircle(960f, 144f, 68f, fill)
        fill.color = MINT
        canvas.drawArc(892f, 76f, 1028f, 212f, -90f, 360f * remainingMs / 4000, false, fill)
        fill.style = Paint.Style.FILL
        center(canvas, ((remainingMs + 999) / 1000).toString(), 138f, 92f, Color.WHITE)
    }

    private fun lyrics(canvas: Canvas, section: StageTimeline.Section) {
        panel(canvas, 100f, 232f, 1720f, 616f)
        val now = positionMs - kyo.padMs
        val start = section.pairAt(now) * 2
        text.textSize = FONT_SIZE
        val baseline = -(text.ascent() + text.descent()) / 2
        for (i in start until minOf(start + 4, section.lines.size)) {
            val line = section.lines[i]
            val active = i < start + 2
            val edge = if (active) line.fillEdge(now) else 0f
            val scale = minOf(1f, StageTimeline.LINE_WIDTH / line.width.coerceAtLeast(1f))
            canvas.save()
            canvas.translate(960f - line.width * scale / 2, rows[i % 4])
            canvas.scale(scale, scale)
            text.color = if (active) Color.WHITE else 0xffcdd5df.toInt()
            if (!active) {
                val show = if (start == 0) section.countdownMs - kyo.padMs else section.lines[start].startMs
                if (section.lines[start + 2].startMs - show >= 280) {
                    text.alpha = ((now - show) * 255 / 140).toInt().coerceIn(0, 255)
                }
            }
            for (w in line.words.indices) {
                val word = line.words[w].text
                val x = line.offsets[w]
                if (active) text.color = if (edge >= x + line.widths[w]) SUNG else Color.WHITE
                canvas.drawText(word, x, baseline, text)
                if (edge > x && edge < x + line.widths[w]) {
                    canvas.save()
                    canvas.clipRect(x - 10, -90f, edge, 90f)
                    text.color = SUNG
                    canvas.drawText(word, x, baseline, text)
                    canvas.restore()
                }
            }
            canvas.restore()
        }
        if (positionMs < section.firstMs) countdown(canvas, section.firstMs - positionMs)
    }

    private companion object {
        const val FONT_SIZE = 106f
        const val MINT = 0xff68f6cc.toInt()
        const val SUNG = 0xffffac14.toInt()

        fun textPaint() = Paint(Paint.ANTI_ALIAS_FLAG or Paint.SUBPIXEL_TEXT_FLAG).apply {
            typeface = Typeface.DEFAULT_BOLD
            textSize = FONT_SIZE
            setShadowLayer(4f, 0f, 2f, 0xf0080913.toInt())
        }

        // Recreate the desktop stage's aurora once, off the UI thread.
        fun aurora(): Bitmap {
            val bitmap = Bitmap.createBitmap(1280, 720, Bitmap.Config.ARGB_8888)
            val canvas = Canvas(bitmap)
            canvas.drawColor(0xff090a1d.toInt())
            val glow = Paint(Paint.ANTI_ALIAS_FLAG)
            fun light(x: Float, y: Float, radius: Float, color: Int) {
                glow.shader = RadialGradient(x, y, radius, color, color and 0xffffff, Shader.TileMode.CLAMP)
                canvas.drawRect(0f, 0f, 1280f, 720f, glow)
            }
            light(65f, 25f, 800f, 0xff0c3b50.toInt())
            light(1090f, 90f, 720f, 0xff281956.toInt())
            light(320f, 616f, 635f, 0xff4a216d.toInt())
            glow.shader = null
            glow.style = Paint.Style.STROKE
            val colors = intArrayOf(0x8651fe, 0xde5fe9, 0x33c6fe)
            for (i in colors.indices) {
                val path = Path()
                for (x in 0..1280 step 2) {
                    val y = 566 + 84 * sin(x / 256.0 - 1.4 + i) + 25 * sin(x / 116.0 + i)
                    if (x == 0) path.moveTo(0f, y.toFloat()) else path.lineTo(x.toFloat(), y.toFloat())
                }
                glow.color = colors[i]
                for (j in 12 downTo 1) {
                    glow.strokeWidth = j * j.toFloat()
                    glow.alpha = if (j == 1) 124 else 8
                    canvas.drawPath(path, glow)
                }
            }
            val random = Random(42)
            glow.color = Color.WHITE
            for (i in 0..530) {
                glow.strokeWidth = if (i % 23 == 0) 2f else 1f
                glow.alpha = random.nextInt(32, 132)
                canvas.drawPoint(random.nextFloat() * 1280, random.nextFloat() * 720, glow)
            }
            return bitmap
        }
    }
}
