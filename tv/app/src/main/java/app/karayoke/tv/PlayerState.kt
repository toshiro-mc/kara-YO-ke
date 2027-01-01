package app.karayoke.tv

/** Media3's playlist has a separate silence item only when there is a positive pad. */
internal class PlayerClock(private val padMs: Long, val durationMs: Long) {
    fun positionMs(item: Int, elapsedMs: Long) =
        (elapsedMs + if (item == 0) 0L else padMs).coerceIn(0L, durationMs)

    fun locate(positionMs: Long): Pair<Int, Long> {
        val target = positionMs.coerceIn(0, durationMs)
        return if (padMs == 0L || target < padMs) 0 to target else 1 to target - padMs
    }
}

/** A held arrow previews positions but commits only one seek on key-up. */
internal class ScrubState(private val durationMs: Long) {
    var target: Long? = null
        private set
    var resume = false
        private set

    fun begin(atMs: Long, playing: Boolean) {
        if (target != null) return
        target = atMs
        resume = playing
    }

    fun move(positionMs: Long) {
        if (target != null) target = positionMs.coerceIn(0, durationMs)
    }

    fun pause() { resume = false }

    fun end(): Boolean {
        target = null
        val shouldPlay = resume
        resume = false
        return shouldPlay
    }
}

internal class PlayerSound {
    class Adjustment(val limits: IntRange, private val initial: Int) {
        var value = initial
            private set
        fun change(step: Int) { value = (value + step).coerceIn(limits) }
        fun reset() { value = initial }
    }

    val speed = Adjustment(10..30, 20)
    val pitch = Adjustment(-6..6, 0)
    val vocalLevel = Adjustment(0..10, 0)
    val vocals get() = vocalLevel.value != 0
    val vocalPercent get() = vocalLevel.value * 100 / vocalLevel.limits.last
    private var remembered = vocalLevel.limits.last

    fun toggleVocals() {
        if (vocals) {
            remembered = vocalLevel.value
            vocalLevel.reset()
        } else vocalLevel.change(remembered)
    }

    fun reset() {
        speed.reset()
        pitch.reset()
        remembered = vocalLevel.limits.last
        if (vocals) vocalLevel.change(remembered)
    }
}
