package app.karayoke.tv

import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.SeekBar
import android.widget.TextView
import java.util.Locale
import kotlin.math.roundToInt

internal fun clockText(ms: Long): String {
    val seconds = (ms.coerceAtLeast(0) / 1000)
    return (seconds / 60).toString().padStart(2, '0') + ":" + (seconds % 60).toString().padStart(2, '0')
}

/** Keep all controls in the reserved lower fifth of the frame, below both lyric pairs. */
internal class PlayerControls(
    private val host: PlayerActivity,
    private val playback: Playback
) : LinearLayout(host) {
    private val scale = minOf(
        resources.displayMetrics.widthPixels / 1920f, resources.displayMetrics.heightPixels / 1080f
    )

    private fun px(value: Int) = (value * scale).roundToInt()
    private fun rounded(color: Int, radius: Int) = GradientDrawable().apply {
        cornerRadius = px(radius).toFloat()
        setColor(color)
    }

    private fun label(name: String, size: Int) = TextView(context).apply {
        text = name
        gravity = Gravity.CENTER
        setTextSize(TypedValue.COMPLEX_UNIT_PX, px(size).toFloat())
        typeface = Typeface.DEFAULT_BOLD
        setTextColor(Color.WHITE)
        includeFontPadding = false
        maxLines = 1
        setAutoSizeTextTypeUniformWithConfiguration(
            px(18).coerceAtLeast(1), px(size).coerceAtLeast(2), 1, TypedValue.COMPLEX_UNIT_PX)
    }

    private val elapsed = label("00:00", 30)
    private val duration = label(clockText(playback.durationMs), 30)
    private val bar = SeekBar(context).apply {
        isFocusable = false
        isClickable = false
        max = playback.durationMs.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
        progressTintList = android.content.res.ColorStateList.valueOf(ACCENT)
        thumbTintList = progressTintList
        setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onStartTrackingTouch(seekBar: SeekBar) = host.beginScrub()
            override fun onProgressChanged(seekBar: SeekBar, progress: Int, fromUser: Boolean) {
                if (fromUser) host.showScrub(progress.toLong())
            }
            override fun onStopTrackingTouch(seekBar: SeekBar) = host.commitScrub()
        })
    }

    private val timeline = LinearLayout(context)
    private val buttons = LinearLayout(context)
    private val play = label("", 32)
    private val vocal = label("", 30)
    private val reset = label(tr("Сброс", "Reset"), 30)
    private val exit = label(tr("Выйти", "Exit"), 30)
    private val queue = label(tr("Очередь", "Queue"), 30).apply {
        if (PlayerSession.party == null || PlayerSession.launch == null) visibility = GONE
    }

    private inner class Dial(
        name: String, val setting: PlayerSound.Adjustment,
        val format: (Int) -> String
    ) {
        val title = label(name, 23)
        val number = label("", 32)
        val view = LinearLayout(context).apply {
            orientation = VERTICAL
            addView(title, LayoutParams(-1, 0, 0.44f))
            addView(number, LayoutParams(-1, 0, 0.56f))
        }
    }

    private val sound = PlayerSound()
    private val speed = Dial(tr("Скорость", "Speed"), sound.speed) {
        String.format(Locale.ROOT, "%.2f×", it / 20f)
    }
    private val pitch = Dial(tr("Тональность", "Key"), sound.pitch, ::signed)
    private val level = Dial(tr("Уровень вокала", "Vocal level"), sound.vocalLevel) { "${sound.vocalPercent}%" }
    private val dials = listOf(speed, pitch, level)
    private val cells = listOf(play, vocal, level.view, speed.view, pitch.view, reset, queue, exit)
    private var selected = 0
    private var editing: Dial? = null
    private val hide = Runnable {
        if (playback.player.isPlaying && editing == null && !host.scrubbing) visibility = GONE
    }
    private val applySound = Runnable {
        playback.changeSound(sound.speed.value, sound.pitch.value)
    }

    val onTimeline get() = selected == -1

    init {
        orientation = VERTICAL
        visibility = GONE
        gravity = Gravity.CENTER
        background = rounded(0xf510141f.toInt(), 30)
        setPadding(px(21), px(6), px(21), px(16))
        addView(timeline, LayoutParams(-1, px(56)))
        addView(buttons, LayoutParams(-1, px(92)).apply { topMargin = px(6) })
        timeline.gravity = Gravity.CENTER_VERTICAL
        timeline.addView(elapsed, LayoutParams(px(136), -1))
        timeline.addView(bar, LayoutParams(0, -1, 1f))
        timeline.addView(duration, LayoutParams(px(136), -1))
        for ((i, button) in cells.withIndex()) {
            buttons.addView(button, LayoutParams(0, -1, if (button === vocal) 1.22f else 1f).apply {
                setMargins(px(5), 0, px(5), 0)
            })
            button.isFocusable = false
            button.setOnClickListener {
                if (selected != i) editing = null
                selected = i
                activate()
            }
        }
        setVocalAvailable(playback.hasVocals(playback.player.currentTracks))
    }

    fun setVocalAvailable(available: Boolean) {
        vocal.visibility = if (available) VISIBLE else GONE
        level.view.visibility = if (available && playback.canMix) VISIBLE else GONE
        if (!available && cells.getOrNull(selected)?.visibility == GONE) {
            selected = 0
            editing = null
        }
        refresh()
    }

    fun position(ms: Long) {
        if (visibility != VISIBLE) return
        val value = ms.coerceIn(0, playback.durationMs)
        if (bar.progress / 1000 != value.toInt() / 1000 || host.scrubbing) elapsed.text = clockText(value)
        bar.progress = value.toInt()
    }

    fun showPanel(seek: Boolean = false) {
        if (visibility != VISIBLE) {
            selected = if (seek) -1 else 0
            visibility = VISIBLE
        }
        refresh()
        position(playback.positionMs)
    }

    fun keepVisible() {
        removeCallbacks(hide)
        postDelayed(hide, 3000)
    }

    fun back() {
        if (editing == null) visibility = GONE
        else {
            editing = null
            refresh()
        }
    }

    fun vertical(up: Boolean) {
        if (visibility != VISIBLE) showPanel()
        else if (editing == null) {
            if (up) selected = -1
            else if (selected == -1) selected = 0
            refresh()
        }
    }

    fun horizontal(direction: Int) {
        val dial = editing
        if (dial != null) {
            dial.setting.change(direction)
            if (dial === level) playback.changeVocalLevel(sound.vocalPercent) else scheduleSound()
        } else {
            var next = selected + direction
            while (next in cells.indices && cells[next].visibility != VISIBLE) next += direction
            if (next in cells.indices) selected = next
        }
        refresh()
    }

    fun activate() {
        val cell = cells.getOrNull(selected)
        when (cell) {
            null, play -> host.toggle()
            vocal -> {
                sound.toggleVocals()
                playback.changeVocalLevel(sound.vocalPercent)
            }
            reset -> {
                sound.reset()
                playback.changeVocalLevel(sound.vocalPercent)
                scheduleSound()
            }
            exit -> host.finish()
            queue -> host.showQueue()
            else -> editing = if (editing == null) dials.first { it.view === cell } else null
        }
        refresh()
    }

    private fun scheduleSound() {
        removeCallbacks(applySound)
        postDelayed(applySound, 40)
    }

    fun refresh() {
        play.text = if (playback.player.playWhenReady) tr("Пауза", "Pause") else tr("Играть", "Play")
        vocal.text = if (sound.vocals) tr("Вокал вкл", "Vocals on") else tr("Вокал выкл", "Vocals off")
        timeline.background = if (selected == -1) rounded(0xff25504e.toInt(), 16) else null
        for ((i, cell) in cells.withIndex()) {
            val active = i == selected
            val color = if (active) 0xff08221e.toInt() else Color.WHITE
            cell.background = rounded(when {
                active -> ACCENT
                cell === vocal && sound.vocals -> 0xff176054.toInt()
                else -> 0xff252c3b.toInt()
            }, 17)
            if (cell is TextView) cell.setTextColor(color)
            val dial = dials.firstOrNull { it.view === cell } ?: continue
            dial.title.setTextColor(if (active) color else 0xffb7c1d4.toInt())
            dial.number.setTextColor(color)
            val value = dial.format(dial.setting.value)
            dial.number.text = if (dial === editing) "‹   $value   ›" else value
        }
        keepVisible()
    }

    fun release() {
        removeCallbacks(hide)
        removeCallbacks(applySound)
    }

    companion object {
        const val ACCENT = 0xff52edc2.toInt()
        private fun signed(value: Int) = if (value > 0) "+$value" else value.toString()
    }
}
