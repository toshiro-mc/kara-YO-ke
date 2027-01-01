@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.content.Context
import android.os.Handler
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Tracks
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlaybackException
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.MediaClock
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.audio.AudioRendererEventListener
import androidx.media3.exoplayer.audio.MediaCodecAudioRenderer
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector
import androidx.media3.exoplayer.audio.AudioOffloadSupport
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.DefaultAudioSink
import androidx.media3.exoplayer.audio.DefaultAudioTrackBufferSizeProvider
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.source.SilenceMediaSource
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.trackselection.ExoTrackSelection
import androidx.media3.exoplayer.trackselection.MappingTrackSelector.MappedTrackInfo
import java.nio.ByteBuffer
import kotlin.math.pow

internal class Playback(context: Context, private val media: Playable) {
    private val pad = media.kyo?.padMs ?: 0L
    private val mixer = VocalMixer()
    private val selector = VocalSelector(context, media)
    val player: ExoPlayer = ExoPlayer.Builder(context, PcmRenderers(context, mixer.takeIf { media.song.hasVocals }))
        .setTrackSelector(selector)
        .setLoadControl(DefaultLoadControl.Builder()
            .setBufferDurationsMs(6000, 20000, 350, 1000)
            .setTargetBufferBytes(32 * 1024 * 1024)
            .build())
        .build().apply {
            setAudioAttributes(androidx.media3.common.AudioAttributes.DEFAULT, false)
            setHandleAudioBecomingNoisy(true)
        }

    val durationMs = media.kyo?.let { it.durationMs + it.padMs } ?: media.song.durationMs
    private val clock = PlayerClock(pad, durationMs)
    val positionMs get() = clock.positionMs(player.currentMediaItemIndex, player.currentPosition)

    private fun source(): MediaSource {
        val kyo = media.kyo
        if (kyo == null) {
            val factory = ProgressiveMediaSource.Factory(requireNotNull(media.video))
            if (media.uri.scheme == "kyo" && media.uri.authority == "lan") {
                factory.setLoadErrorHandlingPolicy(LanLoadErrorHandlingPolicy())
            }
            return factory.createMediaSource(MediaItem.Builder()
                .setUri(media.uri).setMimeType(MimeTypes.VIDEO_MP4).build())
        }
        fun track(original: Boolean) = ProgressiveMediaSource.Factory(kyo.audio(original))
            .createMediaSource(MediaItem.Builder().setUri(media.uri)
                .setMimeType(MimeTypes.AUDIO_OGG).build())
        val minus = track(false)
        return if (kyo.hasOriginal) MergingMediaSource(minus, track(true)) else minus
    }

    fun prepare() {
        // Let the same renderer clock drive the leading silence, the song and all effects.
        // The pad is its own item so seeks never reapply it to the Opus samples.
        if (pad > 0) player.setMediaSources(listOf(SilenceMediaSource(pad * 1000), source()))
        else player.setMediaSource(source())
        player.prepare()
    }

    fun seek(positionMs: Long) {
        val (item, target) = clock.locate(positionMs)
        player.seekTo(item, target)
    }

    fun hasVocals(tracks: Tracks): Boolean {
        media.kyo?.let { return it.hasOriginal }
        val minus = media.song.instrumental ?: return false
        val original = media.song.original ?: return false
        val audio = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
        return minus != original && listOf(minus, original).all {
            audio.getOrNull(it)?.let { group -> group.length == 1 && group.isTrackSupported(0) } == true
        }
    }

    fun changeVocalLevel(percent: Int) {
        mixer.percent = percent.coerceIn(0, 100)
        if (selector.singleDecoder) selector.switchSingleTrack(mixer.percent > 0)
    }

    val canMix get() = !selector.singleDecoder

    // TVs may expose two supported formats but refuse to allocate two concurrent codecs.
    // On a decoder error retry once with the selected track. Do not mask I/O or video errors.
    fun fallBackToOneDecoder(error: PlaybackException): Boolean {
        if (!canMix || !media.song.hasVocals || error !is ExoPlaybackException ||
            error.type != ExoPlaybackException.TYPE_RENDERER ||
            error.rendererIndex !in 0 until player.rendererCount ||
            player.getRendererType(error.rendererIndex) != C.TRACK_TYPE_AUDIO) return false
        when (error.errorCode) {
            PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
            PlaybackException.ERROR_CODE_DECODING_RESOURCES_RECLAIMED,
            PlaybackException.ERROR_CODE_DECODING_FAILED -> selector.limitToOneTrack(mixer.percent > 0)
            else -> return false
        }
        return true
    }

    fun changeSound(speedSteps: Int, semitones: Int) {
        player.playbackParameters = PlaybackParameters(speedSteps / 20f, 2.0.pow(semitones / 12.0).toFloat())
    }
}

/** With identical codec capabilities Media3 maps both groups to the first audio renderer.
 * Select their streams once, sending the original group to our second decoder. */
internal class VocalSelector(context: Context, media: Playable) : DefaultTrackSelector(context) {
    private val minus = if (media.kyo?.hasOriginal == true) 0 else media.song.instrumental
    private val original = if (media.kyo?.hasOriginal == true) 1 else media.song.original
    @Volatile var singleDecoder = false
        private set
    @Volatile private var useOriginal = false

    fun limitToOneTrack(enabled: Boolean) {
        useOriginal = enabled
        singleDecoder = true
    }

    fun switchSingleTrack(enabled: Boolean) {
        if (enabled == useOriginal) return
        useOriginal = enabled
        invalidate()
    }

    override fun selectAllTracks(
        mapped: MappedTrackInfo,
        support: Array<Array<IntArray>>,
        mixed: IntArray,
        params: Parameters
    ): Array<ExoTrackSelection.Definition?> {
        val tracks = super.selectAllTracks(mapped, support, mixed, params)
        if (minus == null || original == null || minus == original) return tracks
        val audio = tracks.indices.filter { mapped.getRendererType(it) == C.TRACK_TYPE_AUDIO }
        if (audio.size != 2) return tracks
        val (main, second) = audio
        val groups = mapped.getTrackGroups(main)
        fun usable(i: Int) = i in 0 until groups.length && groups[i].length == 1 &&
            mapped.getTrackSupport(main, i, 0) == C.FORMAT_HANDLED
        // The leading silence item and ordinary single-track media keep the default selection.
        if (usable(minus) && usable(original)) {
            val chosen = if (singleDecoder && useOriginal) original else minus
            tracks[main] = ExoTrackSelection.Definition(groups[chosen], 0)
            tracks[second] = if (singleDecoder) null else ExoTrackSelection.Definition(groups[original], 0)
        }
        return tracks
    }
}

private class PcmRenderers(context: Context, private val mixer: VocalMixer?) : DefaultRenderersFactory(context) {
    init { setEnableDecoderFallback(true) }

    override fun buildAudioRenderers(
        context: Context, extensionRendererMode: Int, mediaCodecSelector: MediaCodecSelector,
        enableDecoderFallback: Boolean, audioSink: AudioSink, eventHandler: Handler,
        eventListener: AudioRendererEventListener, out: ArrayList<Renderer>
    ) {
        super.buildAudioRenderers(context, extensionRendererMode, mediaCodecSelector, enableDecoderFallback,
            audioSink, eventHandler, eventListener, out)
        val mix = mixer ?: return
        val original = OriginalSink(pcmSink(context), mix)
        out.add(object : MediaCodecAudioRenderer(context, mediaCodecSelector, enableDecoderFallback,
            null, null, original) {
            // ExoPlayer must only see the backing renderer's playback clock.
            override fun getMediaClock(): MediaClock? = null

            override fun onEnabled(joining: Boolean, mayRenderStartOfStream: Boolean) {
                super.onEnabled(joining, mayRenderStartOfStream)
                mix.active = true
            }

            override fun onDisabled() {
                mix.active = false
                super.onDisabled()
            }
        })
    }

    override fun buildAudioSink(
        context: Context, enableFloatOutput: Boolean, enableAudioTrackPlaybackParams: Boolean
    ): AudioSink {
        val sink = pcmSink(context)
        return mixer?.let { BackingSink(sink, it) } ?: sink
    }

    private fun pcmSink(context: Context): AudioSink {
        val sink = DefaultAudioSink.Builder(context)
            .setEnableFloatOutput(false)
            .setEnableAudioTrackPlaybackParams(false)
            .setAudioTrackBufferSizeProvider(DefaultAudioTrackBufferSizeProvider.Builder()
                .setMinPcmBufferDurationUs(70000)
                .setMaxPcmBufferDurationUs(120000)
                .build())
            .build()
        // HDMI passthrough and offload both bypass PCM processing.
        return object : ForwardingAudioSink(sink) {
            override fun supportsFormat(format: Format) =
                getFormatSupport(format) != AudioSink.SINK_FORMAT_UNSUPPORTED

            override fun getFormatSupport(format: Format) =
                if (format.sampleMimeType == MimeTypes.AUDIO_RAW &&
                    (mixer == null || format.pcmEncoding == C.ENCODING_PCM_16BIT)) super.getFormatSupport(format)
                else AudioSink.SINK_FORMAT_UNSUPPORTED

            override fun getFormatOffloadSupport(format: Format) = AudioOffloadSupport.DEFAULT_UNSUPPORTED
        }
    }
}

/** The secondary sink never writes to the device or owns an AudioTrack. */
private class OriginalSink(sink: AudioSink, private val mixer: VocalMixer) : ForwardingAudioSink(sink) {
    override fun configure(inputFormat: Format, specifiedBufferSize: Int, outputChannels: IntArray?) {
        mixer.configureOriginal(inputFormat.sampleRate, inputFormat.channelCount)
    }

    override fun handleBuffer(buffer: ByteBuffer, presentationTimeUs: Long, encodedAccessUnitCount: Int) =
        mixer.queueOriginal(buffer, presentationTimeUs)

    override fun hasPendingData() = mixer.hasOriginalData && !mixer.originalEnded
    override fun playToEndOfStream() { mixer.originalEnded = true }
    override fun isEnded() = mixer.originalEnded
    override fun flush() {
        mixer.clearOriginal()
        super.flush()
    }
}

private class BackingSink(sink: AudioSink, private val mixer: VocalMixer) : ForwardingAudioSink(sink) {
    private var sampleRate = 0
    private var channels = 0
    private var pending: ByteBuffer? = null

    override fun configure(inputFormat: Format, specifiedBufferSize: Int, outputChannels: IntArray?) {
        super.configure(inputFormat, specifiedBufferSize, outputChannels)
        mixer.clearBacking()
        sampleRate = inputFormat.sampleRate
        channels = inputFormat.channelCount
    }

    override fun handleBuffer(buffer: ByteBuffer, presentationTimeUs: Long, encodedAccessUnitCount: Int): Boolean {
        // DefaultAudioSink can consume only part of the buffer. Retry with exactly the same samples.
        val next = pending ?: mixer.mix(buffer, presentationTimeUs, sampleRate, channels) ?: return false
        if (!super.handleBuffer(next, presentationTimeUs, encodedAccessUnitCount)) {
            pending = next
            return false
        }
        pending = null
        buffer.position(buffer.limit())
        return true
    }

    override fun playToEndOfStream() {
        mixer.backingEnded = true
        super.playToEndOfStream()
    }

    override fun flush() {
        pending = null
        mixer.clearBacking()
        super.flush()
    }
}
