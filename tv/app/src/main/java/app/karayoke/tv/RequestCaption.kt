package app.karayoke.tv

import android.content.Context
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout

/** Below the 16:9 title card, above the player controls. Uses the existing audio clock. */
internal class RequestCaption(context: Context) {
    private val name = context.label("", 22, LIGHT, true).apply { maxWidth = context.unit(610) }
    val body = context.row().apply {
        visibility = View.INVISIBLE
        background = context.shape(0xb0000000.toInt(), radius = 16)
        setPadding(context.unit(18), context.unit(8), context.unit(18), context.unit(8))
        put(context.label(tr("Заказ", "Requested by"), 17, MINT, true))
        put(name, left = 12)
        layoutParams = FrameLayout.LayoutParams(WRAP, WRAP, Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL)
            .apply { bottomMargin = context.unit(130) }
    }

    fun requester(value: String?) {
        if (name.text != value.orEmpty()) name.text = value.orEmpty()
        if (value.isNullOrEmpty()) body.visibility = View.INVISIBLE
    }

    fun position(positionMs: Long, endMs: Long) {
        val remaining = endMs - positionMs
        if (remaining <= 0 || name.text.isEmpty()) {
            if (body.visibility == View.VISIBLE) body.visibility = View.INVISIBLE
            return
        }
        body.alpha = (remaining / 300f).coerceAtMost(1f)
        body.visibility = View.VISIBLE
    }
}
