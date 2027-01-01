package app.karayoke.tv

import org.junit.Assert.*
import org.junit.Test

class PlayerTimelineTest {
    private fun word(start: Long, end: Long, text: String = "слово", lineEnd: Boolean = false) =
        Word(text, start, end, lineEnd)

    private fun stage(vararg words: Word): StageTimeline {
        val pad = (9000L - words.first().startMs).coerceAtLeast(0)
        return StageTimeline(words.toList(), pad, 60_000L) { it.length * 38f }
    }

    @Test fun padAndCountdownUseTheSameSongPosition() {
        val short = stage(word(1500, 1700))
        assertEquals(7500L, short.padMs)
        assertEquals(67500L, short.totalMs)
        val s = short.sections.single()
        assertEquals(5000L, s.startMs)
        assertEquals(5000L, s.countdownMs)
        assertEquals(9000L, s.firstMs)
        val long = stage(word(12000, 12700))
        assertEquals(0L, long.padMs)
        val l = long.sections.single()
        assertEquals(5000L, l.startMs)
        assertEquals(8000L, l.countdownMs)
        assertEquals(12000L, l.firstMs)
        assertEquals(5999L, stage(word(9999, 10200)).sections.single().startMs)
        assertEquals(5000L, stage(word(10000, 10200)).sections.single().startMs)
    }

    @Test fun breakThresholdAndReverseSeek() {
        assertEquals(1, stage(word(9000, 9500), word(24500, 25200)).sections.size)
        val timeline = stage(word(9000, 9500), word(24501, 25200))
        val first = timeline.sections[0]
        val next = timeline.sections[1]
        assertEquals(1, first.lines.size)
        assertEquals(9500L, next.startMs)
        assertEquals(20501L, next.countdownMs)
        assertSame(next, timeline.sectionAt(9500L))
        assertNull(timeline.sectionAt(27200L))
        assertSame(first, timeline.sectionAt(9499L))
    }

    @Test fun holdAtTheLastSungWordAndRecoverOnSeek() {
        val line = stage(word(0, 700), word(1200, 3200)).sections.single().lines.single()
        assertEquals(0f, line.fillEdge(-100), 0f)
        assertEquals(95f, line.fillEdge(350), 0f)
        assertEquals(line.fillEdge(700), line.fillEdge(1199), 0f)
        assertEquals(line.width, line.fillEdge(3200), 0f)
        assertEquals(190f, line.fillEdge(900), 0f)
    }

    @Test fun preserveHardBreaksAndAlternatePairs() {
        val words = Array(6) { word(it * 1000L, it * 1000L + 800, lineEnd = true) }
        val s = stage(*words).sections.single()
        assertEquals(6, s.lines.size)
        assertEquals(0, s.pairAt(-4000))
        assertEquals(1, s.pairAt(2000))
        assertEquals(2, s.pairAt(4900))
        assertEquals(0, s.pairAt(1999))
        val spaced = stage(word(0, 300), word(1150, 1300))
        assertEquals(2, spaced.sections.single().lines.size)
    }

    @Test fun cjkHasNoSpacingAndVeryLongWordHasItsOwnLine() {
        val s = stage(word(0, 350, "你"), word(400, 900, "好"), word(1000, 1500, "а".repeat(80)))
        val lines = s.sections.single().lines
        assertEquals(2, lines.size)
        assertEquals(76f, lines[0].width, 0f)
        assertTrue(lines[1].width > StageTimeline.LINE_WIDTH)
    }
}
