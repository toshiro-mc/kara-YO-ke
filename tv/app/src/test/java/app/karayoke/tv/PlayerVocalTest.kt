package app.karayoke.tv

import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class PlayerVocalTest {
    private fun samples(vararg shorts: Int) =
        ByteBuffer.allocateDirect(shorts.size * 2).order(ByteOrder.nativeOrder()).apply {
            for (s in shorts) putShort(s.toShort())
            flip()
        }

    private fun ByteBuffer.values() = List(remaining() / 2) { short.toInt() }

    private fun mixer(level: Int, channels: Int = 1) = VocalMixer().apply {
        active = true
        percent = level
        clearBacking()
        configureOriginal(48000, channels)
    }

    @Test fun onlyTheDifferenceBetweenOriginalAndInstrumentalChanges() {
        for (level in listOf(0, 25, 50, 75, 100)) {
            val mix = mixer(level, 2)
            val backing = samples(1000, -2000, 1000, -2000)
            mix.queueOriginal(samples(1000, -2000, 9000, -6000), 0)
            val output = mix.mix(backing, 0, 48000, 2)!!
            assertEquals(listOf(1000, -2000, 1000 + level * 80, -2000 - level * 40), output.values())
        }
    }

    @Test fun toggleAndReverseAreSmoothedWithoutDroppingFrames() {
        val mix = mixer(0)
        var previous = 1000
        for ((i, target) in listOf(100, 0, 100, 100, 0, 0).withIndex()) {
            mix.percent = target
            val start = i * 10_000L
            mix.queueOriginal(samples(*IntArray(480) { 10600 }), start)
            val data = mix.mix(samples(*IntArray(480) { 1000 }), start, 48000, 1)!!.values()
            assertEquals(480, data.size)
            for (sample in data) {
                assertTrue(sample in 1000..10600)
                assertTrue(kotlin.math.abs(sample - previous) <= 11)
                previous = sample
            }
            if (i == 3) assertEquals(10600, previous)
        }
        assertEquals(1000, previous)
    }

    @Test fun packetsAreMatchedByTimestampEvenAfterSeek() {
        val mix = mixer(100)
        val input = samples(100, 100, 100, 100)
        assertNull(mix.mix(input, 0, 48000, 1))
        mix.queueOriginal(samples(20, 21), 0)
        assertNull(mix.mix(input, 0, 48000, 1))
        assertEquals(0, input.position())
        mix.queueOriginal(samples(22, 23), 42)
        assertEquals(listOf(20, 21, 22, 23), mix.mix(input, 0, 48000, 1)!!.values())
        mix.clearOriginal()
        mix.clearBacking()
        mix.queueOriginal(samples(111, 222), 12_000_000)
        mix.queueOriginal(samples(333, 444), 12_000_042)
        assertEquals(listOf(222, 333), mix.mix(samples(0, 0), 12_000_021, 48000, 1)!!.values())
    }

    @Test fun shorterTrackAndIntroDoNotBlockPlayer() {
        val mix = mixer(100)
        mix.active = false
        val input = samples(100, 200, 300, 400)
        assertSame(input, mix.mix(input, 0, 48000, 1))
        mix.active = true
        mix.queueOriginal(samples(111, 222), 21)
        mix.originalEnded = true
        assertEquals(listOf(100, 111, 222, 400), mix.mix(input, 0, 48000, 1)!!.values())
        mix.backingEnded = true
        assertTrue(mix.queueOriginal(samples(123), 123456))
        assertFalse(mix.hasOriginalData)
    }

    @Test fun originalQueueIsBoundedAndDrainsWhileMuted() {
        val mix = mixer(0)
        var blocked = false
        for (index in 0 until 50) {
            val part = samples(*IntArray(48) { 100 })
            if (!mix.queueOriginal(part, index * 1000L)) {
                assertEquals(0, part.position())
                blocked = true
                break
            }
        }
        assertTrue(blocked)
        val input = samples(111, 222)
        assertSame(input, mix.mix(input, 2000, 48000, 1))
        assertTrue(mix.queueOriginal(samples(123), 30_000))
    }
}
