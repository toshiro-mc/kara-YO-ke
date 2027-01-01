package app.karayoke.tv

import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.roundToInt
import kotlin.math.roundToLong

/**
 * Both decoders run on ExoPlayer's playback thread. The original is the full recording.
 * Linear interpolation preserves the accompaniment shared between the two versions.
 * Mixing happens before Sonic, so both versions share speed, pitch, clock and AudioTrack.
 */
internal class VocalMixer {
    @Volatile var percent = 0

    // A fixed number of decoder buffers limits read-ahead and avoids per-frame allocations.
    private class Packet {
        var samples = ShortArray(0)
        var start = 0L
        var end = 0L
    }

    private val queue = Array(16) { Packet() }
    private var head = 0
    private var count = 0
    private val first get() = queue[head]
    private val last get() = queue[(head + count - 1) % queue.size]
    private var output = ByteBuffer.allocateDirect(0)
    private var gain = 0f
    private var target = 0f
    private var ramp = 0

    var active = false
    var backingEnded = false
    var originalEnded = false
    val hasOriginalData get() = count != 0 && !backingEnded
    private var rate = 0
    private var channels = 0

    fun configureOriginal(sampleRate: Int, channelCount: Int) {
        rate = sampleRate
        channels = channelCount
        clearOriginal()
    }

    fun clearOriginal() {
        head = 0
        count = 0
        originalEnded = false
    }

    fun clearBacking() {
        backingEnded = false
        gain = percent / 100f
        target = gain
        ramp = 0
    }

    fun queueOriginal(input: ByteBuffer, ptsUs: Long): Boolean {
        if (backingEnded || channels <= 0 || rate <= 0) {
            input.position(input.limit())
            return true
        }
        if (!input.hasRemaining()) return true
        if (count == queue.size) return false
        val packet = queue[(head + count) % queue.size]
        val samples = input.remaining() / 2
        if (packet.samples.size < samples) packet.samples = ShortArray(samples)
        input.asShortBuffer().get(packet.samples, 0, samples)
        input.position(input.limit())
        packet.start = (ptsUs * (rate / 1_000_000.0)).roundToLong()
        packet.end = packet.start + samples / channels
        count++
        return true
    }

    private fun discardBefore(frame: Long) {
        while (count > 0 && first.end <= frame) {
            head = (head + 1) % queue.size
            count--
        }
    }

    private fun originalAt(index: Int, channel: Int, backingChannels: Int, fallback: Int): Int {
        val data = first.samples
        return when {
            channels == 1 -> data[index].toInt()
            backingChannels == 1 -> (data[index] + data[index + 1]) / 2
            channel < channels -> data[index + channel].toInt()
            else -> fallback
        }
    }

    /** Null applies non-blocking backpressure until the other decoder has reached this timestamp. */
    fun mix(input: ByteBuffer, ptsUs: Long, backingRate: Int, backingChannels: Int): ByteBuffer? {
        if (!active || !input.hasRemaining() || backingRate <= 0 || backingChannels <= 0) return input
        if (count == 0) return if (originalEnded) input else null
        val start = (ptsUs * (rate / 1_000_000.0)).roundToLong()
        val frames = input.remaining() / (2 * backingChannels)
        val end = start + frames.toLong() * rate / backingRate
        discardBefore(start)
        if (!originalEnded && count < queue.size && (count == 0 || last.end < end)) return null

        val requested = percent / 100f
        if (requested != target) {
            target = requested
            ramp = (backingRate / 50).coerceAtLeast(1) // 20 ms, even on a mid-ramp reversal.
        }
        if (count == 0 || target == 0f && gain == 0f) return input

        if (output.capacity() < input.remaining()) {
            output = ByteBuffer.allocateDirect(input.remaining()).order(ByteOrder.nativeOrder())
        }
        output.clear()
        var offset = input.position()
        for (frame in 0 until frames) {
            val position = start + if (rate == backingRate) frame.toLong() else frame.toLong() * rate / backingRate
            discardBefore(position)
            val paired = if (count != 0 && position >= first.start) {
                (position - first.start).toInt() * channels
            } else -1
            if (ramp > 0) {
                gain += (target - gain) / ramp
                ramp--
            }
            for (channel in 0 until backingChannels) {
                val backing = input.getShort(offset).toInt()
                offset += 2
                val sample = if (paired >= 0) {
                    val original = originalAt(paired, channel, backingChannels, backing)
                    (backing + gain * (original - backing)).roundToInt()
                } else backing
                output.putShort(sample.toShort())
            }
        }
        output.flip()
        return output
    }
}
