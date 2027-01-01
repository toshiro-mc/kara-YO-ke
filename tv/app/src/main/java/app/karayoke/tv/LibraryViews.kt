package app.karayoke.tv

import android.content.Context
import android.graphics.*
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.StateListDrawable
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.*
import kotlin.math.*

internal const val MINT = 0xff52edc2.toInt()
internal const val LIGHT = 0xfff4f6fb.toInt()
internal const val MUTED = 0xffaeb6cd.toInt()
internal const val INK = 0xff10121b.toInt()
internal const val SURFACE = 0xff202532.toInt()
internal const val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
internal const val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT

// The same 960 x 540 layout on 720p sticks and high-density TV panels.
internal fun Context.unit(value: Int): Int {
    val dm = resources.displayMetrics
    return (value * min(dm.widthPixels / 960f, dm.heightPixels / 540f)).roundToInt()
}

internal fun Context.label(value: String, size: Int, color: Int = LIGHT, bold: Boolean = false) =
    TextView(this).apply {
        text = value
        setTextSize(TypedValue.COMPLEX_UNIT_PX, unit(size).toFloat())
        typeface = Typeface.create(if (bold) "sans-serif-medium" else "sans-serif", Typeface.NORMAL)
        setTextColor(color)
        gravity = Gravity.CENTER_VERTICAL
        includeFontPadding = false
        setSingleLine()
        ellipsize = TextUtils.TruncateAt.END
    }

internal fun Context.shape(fill: Int, border: Int = Color.TRANSPARENT, radius: Int = 12) =
    GradientDrawable().apply {
        cornerRadius = unit(radius).toFloat()
        setColor(fill)
        setStroke(unit(2), border)
    }

internal fun Context.control(value: String, action: () -> Unit) = label(value, 16, LIGHT, true).apply {
    isFocusable = true
    gravity = Gravity.CENTER
    setPadding(unit(15), 0, unit(15), 0)
    background = StateListDrawable().apply {
        addState(intArrayOf(android.R.attr.state_focused), shape(MINT))
        addState(intArrayOf(android.R.attr.state_pressed), shape(MINT))
        addState(intArrayOf(), shape(SURFACE))
    }
    setOnFocusChangeListener { _, focused -> setTextColor(if (focused) INK else LIGHT) }
    setOnClickListener { action() }
}

internal fun LinearLayout.put(child: View, width: Int = WRAP, height: Int = WRAP, weight: Float = 0f, left: Int = 0, top: Int = 0) {
    addView(child, LinearLayout.LayoutParams(
        if (width > 0) context.unit(width) else width,
        if (height > 0) context.unit(height) else height, weight
    ).apply { leftMargin = context.unit(left); topMargin = context.unit(top) })
}

internal class Backdrop(context: Context) : View(context) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private lateinit var gradient: RadialGradient

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        gradient = RadialGradient(w*.85f, 0f, maxOf(1f, w*.76f), 0xff1a3342.toInt(), INK, Shader.TileMode.CLAMP)
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(INK)
        paint.shader = gradient
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
        paint.shader = null
        paint.strokeWidth = width / 750f
        paint.strokeCap = Paint.Cap.ROUND
        for (i in 0..94) {
            val x = width * (.52f + i*.0052f)
            val h = height * (.003 + .095 * sin(i*.51).absoluteValue * sin(i*.11).absoluteValue *
                sin(i*.034).absoluteValue).toFloat()
            val y = height * .193f
            paint.color = Color.argb((64 * sin(i*.033)).toInt().coerceIn(0, 64), 83, 229, 207)
            canvas.drawLine(x, y - h, x, y + h, paint)
        }
    }
}

internal class SourceTile(context: Context, private val usb: Boolean, private val title: String, private val hint: String,
                          action: () -> Unit) : View(context) {
    private val box = RectF()
    private val pen = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        strokeJoin = Paint.Join.ROUND
        strokeCap = Paint.Cap.ROUND
    }
    init {
        isFocusable = true
        contentDescription = "$title. $hint"
        setOnClickListener { action() }
        setOnFocusChangeListener { _, _ -> invalidate() }
    }
    override fun onDraw(canvas: Canvas) {
        val active = isFocused || isPressed
        val accent = if (usb) 0xffb8afff.toInt() else MINT
        val w = width.toFloat()
        val h = height.toFloat()
        val d = h / 176f
        canvas.save()
        canvas.scale(d, d)
        box.set(2f, 2f, w/d - 2f, 174f)
        pen.style = Paint.Style.FILL
        pen.color = if (!active) SURFACE else if (usb) 0xff332d51.toInt() else 0xff153e3d.toInt()
        canvas.drawRoundRect(box, 18f, 18f, pen)
        pen.style = Paint.Style.STROKE
        pen.strokeWidth = if (active) 3f else 1f
        pen.color = if (active) accent else 0xff343b4e.toInt()
        canvas.drawRoundRect(box, 18f, 18f, pen)
        pen.color = accent
        pen.strokeWidth = 3f
        if (usb) {
            canvas.drawRoundRect(31f, 37f, 65f, 68f, 6f, 6f, pen)
            canvas.drawRect(37f, 22f, 59f, 37f, pen)
            canvas.drawLine(44f, 29f, 44f, 31f, pen)
            canvas.drawLine(52f, 29f, 52f, 31f, pen)
            canvas.drawLine(44f, 58f, 52f, 58f, pen)
        } else {
            canvas.drawRoundRect(25f, 26f, 77f, 60f, 5f, 5f, pen)
            canvas.drawLine(51f, 60f, 51f, 68f, pen)
            canvas.drawLine(39f, 68f, 63f, 68f, pen)
        }
        val end = w/d - 28
        canvas.drawLine(end - 17, 47f, end, 47f, pen)
        canvas.drawLine(end - 7, 40f, end, 47f, pen)
        canvas.drawLine(end - 7, 54f, end, 47f, pen)
        pen.style = Paint.Style.FILL
        pen.color = LIGHT
        pen.textSize = 25f
        pen.typeface = Typeface.DEFAULT_BOLD
        canvas.drawText(title, 25f, 116f, pen)
        pen.textSize = 16f
        pen.color = MUTED
        pen.typeface = Typeface.DEFAULT
        canvas.drawText(hint, 25f, 145f, pen)
        canvas.restore()
    }
}

internal class Songs(private val context: Context) : BaseAdapter() {
    var rows = emptyList<Song>()
        private set
    fun replace(songs: List<Song>) {
        rows = songs
        notifyDataSetChanged()
    }
    override fun getCount() = rows.size
    override fun getItem(position: Int) = rows[position]
    override fun getItemId(position: Int) = position.toLong()

    private class SongRow(context: Context) : LinearLayout(context) {
        val title = context.label("", 19, LIGHT, true)
        val artist = context.label("", 15, MUTED)
        val type = context.label("", 14, MINT, true)
        val voice = context.label("", 14, MUTED)
        val duration = context.label("", 16).apply { gravity = Gravity.END or Gravity.CENTER_VERTICAL }
        init {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(context.unit(17), 0, context.unit(17), 0)
            layoutParams = AbsListView.LayoutParams(MATCH, context.unit(63))
            val names = LinearLayout(context).apply {
                orientation = VERTICAL
                put(title, MATCH, 26)
                put(artist, MATCH, 21)
            }
            put(names, 0, WRAP, 1f)
            put(voice, 136)
            put(type, 52)
            put(duration, 77)
            background = StateListDrawable().apply {
                addState(intArrayOf(android.R.attr.state_selected), context.shape(0xff183c3b.toInt(), MINT))
                addState(intArrayOf(android.R.attr.state_pressed), context.shape(0xff183c3b.toInt(), MINT))
                addState(intArrayOf(), context.shape(0xff1b1f2c.toInt()))
            }
            title.ellipsize = TextUtils.TruncateAt.MARQUEE
            title.marqueeRepeatLimit = -1
        }
        fun bind(song: Song) {
            title.text = song.title
            artist.text = song.artist.ifBlank { "—" }
            type.text = song.format.uppercase()
            voice.text = when {
                !song.available -> tr("Недоступно", "Unavailable")
                song.hasVocals -> tr("С вокалом", "Vocals")
                else -> ""
            }
            val sec = song.durationMs / 1000
            duration.text = "%d:%02d".format(sec / 60, sec % 60)
            alpha = if (song.available) 1f else .65f
        }
    }
    override fun getView(position: Int, convertView: View?, parent: ViewGroup): View =
        (convertView as? SongRow ?: SongRow(context)).apply { bind(rows[position]) }
}
