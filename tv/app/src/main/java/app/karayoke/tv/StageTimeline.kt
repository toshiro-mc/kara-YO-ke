package app.karayoke.tv

/**
 * Word times are relative to the recording. Only section boundaries and the player's
 * position include the lead-in. Derive a frame from the audio clock, including on seeks.
 */
internal class StageTimeline(
    words: List<Word>,
    val padMs: Long,
    durationMs: Long,
    measure: (String) -> Float
) {
    class Line(val words: List<Word>, val offsets: FloatArray, val widths: FloatArray) {
        val width = offsets.last() + widths.last()
        val startMs get() = words.first().startMs

        fun fillEdge(timeMs: Long): Float {
            for (i in words.indices) {
                val word = words[i]
                if (timeMs < word.startMs) return if (i == 0) 0f else offsets[i - 1] + widths[i - 1]
                if (timeMs < word.endMs) {
                    val part = (timeMs - word.startMs).toFloat() / (word.endMs - word.startMs)
                    return offsets[i] + widths[i] * part
                }
            }
            return width
        }
    }

    class Section(val startMs: Long, val firstMs: Long, val finishMs: Long, val lines: List<Line>) {
        val countdownMs = firstMs - COUNTDOWN_MS
        private val pairStarts = LongArray((lines.size + 1) / 2) { lines[it * 2].startMs }

        fun pairAt(recordingMs: Long): Int = pairStarts.upperBound(recordingMs).minus(1).coerceAtLeast(0)
    }

    val totalMs = durationMs + padMs
    val sections: List<Section>
    private val ends: LongArray

    init {
        val result = mutableListOf<Section>()
        var begin = 0
        for (i in words.indices) {
            if (i != words.lastIndex && words[i + 1].startMs - words[i].endMs <= BREAK_MS) continue
            val first = words[begin].startMs + padMs
            val count = first - COUNTDOWN_MS
            val start = when {
                begin != 0 -> words[begin - 1].endMs + padMs
                count - TITLE_MS >= 1000 -> TITLE_MS
                else -> count
            }
            val finish = words[i].endMs + padMs + if (i == words.lastIndex) 2000L else 0L
            result += Section(start, first, minOf(finish, totalMs), lines(words.subList(begin, i + 1), measure))
            begin = i + 1
        }
        sections = result
        ends = LongArray(result.size) { result[it].finishMs }
    }

    fun sectionAt(positionMs: Long): Section? = sections.getOrNull(ends.upperBound(positionMs))

    companion object {
        const val LINE_WIDTH = 1570f
        const val COUNTDOWN_MS = 4000L
        const val TITLE_MS = 5000L
        private const val BREAK_MS = 15000L

        private fun LongArray.upperBound(value: Long): Int {
            val index = binarySearch(value)
            return if (index >= 0) index + 1 else index.inv()
        }

        // Match karaoke/subtitles.py. Compute optimal line ends within each section,
        // never allowing a preview to span an instrumental break.
        private fun lines(words: List<Word>, measure: (String) -> Float): List<Line> {
            val n = words.size
            val widths = FloatArray(n) { measure(words[it].text) }
            val space = measure(" ")
            val spaces = FloatArray(n)
            for (i in 1 until n) {
                val prev = words[i - 1].text.last { !it.isWhitespace() }
                val next = words[i].text.first { !it.isWhitespace() }
                if (prev !in '\u3000'..'\u9fff' || next !in '\u3000'..'\u9fff') spaces[i] = space
            }
            val costs = DoubleArray(n + 1)
            val cuts = IntArray(n)
            for (i in words.indices.reversed()) {
                var width = 0f
                costs[i] = Double.POSITIVE_INFINITY
                for (j in i until minOf(i + 12, n)) {
                    width += widths[j] + if (j > i) spaces[j] else 0f
                    val word = words[j]
                    if (j > i && (width > LINE_WIDTH || word.startMs - words[i].startMs > 6500)) break
                    val next = words.getOrNull(j + 1)
                    val gap = (next?.startMs ?: word.endMs) - word.endMs
                    val remaining = 1.0 - width / LINE_WIDTH
                    var score = costs[j + 1] + 1 + 2.5 * remaining * remaining
                    if (gap > 270 || word.text.trimEnd().last() in ".,?!…;:。！？") score -= 0.9
                    else if (!word.lineEnd && next?.text?.first()?.isUpperCase() == true) score -= 0.75
                    if (score < costs[i]) {
                        costs[i] = score
                        cuts[i] = j + 1
                    }
                    if (word.lineEnd || gap >= 850) break
                }
            }
            val result = mutableListOf<Line>()
            var i = 0
            while (i < n) {
                val end = cuts[i]
                val offsets = FloatArray(end - i)
                for (j in 1 until offsets.size) {
                    offsets[j] = offsets[j - 1] + widths[i + j - 1] + spaces[i + j]
                }
                result += Line(words.subList(i, end), offsets, widths.copyOfRange(i, end))
                i = end
            }
            return result
        }
    }
}
