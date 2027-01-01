@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Timeline
import androidx.media3.common.TrackGroup
import androidx.media3.common.Tracks
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.exoplayer.ExoPlaybackException
import androidx.media3.exoplayer.RendererCapabilities
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.TrackGroupArray
import androidx.media3.exoplayer.upstream.DefaultBandwidthMeter
import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "ru-rRU-w1280dp-h720dp-land-television-mdpi")
class PlayerMediaTest {
    @Test fun realSelectorBindsBothDecodersInRoleOrderAndOnlyOneForSilence() {
        val context = RuntimeEnvironment.getApplication()
        val song = Song("test", "Sound check", "", "check", 60_000, "mp4", true,
            instrumental = 1, original = 0)
        val selector = VocalSelector(context, Playable(song, Uri.EMPTY))
        val renderers = Array<RendererCapabilities>(2) {
            object : RendererCapabilities {
                override fun getName() = "Audio $it"
                override fun getTrackType() = C.TRACK_TYPE_AUDIO
                override fun supportsFormat(format: Format) = RendererCapabilities.create(C.FORMAT_HANDLED)
                override fun supportsMixedMimeTypeAdaptation() = RendererCapabilities.ADAPTIVE_NOT_SUPPORTED
            }
        }
        selector.init({}, DefaultBandwidthMeter.getSingletonInstance(context))
        try {
            fun group(id: String) = TrackGroup(id, Format.Builder().setSampleMimeType(MimeTypes.AUDIO_AAC)
                .setChannelCount(2).setSampleRate(48000).build())
            val backing = group("backing")
            val original = group("original")
            fun select(vararg groups: TrackGroup) = selector.selectTracks(renderers,
                TrackGroupArray(*groups), MediaSource.MediaPeriodId("song"), Timeline.EMPTY)
            val pair = select(original, backing)
            assertEquals(backing, pair.selections[0]!!.trackGroup)
            assertEquals(original, pair.selections[1]!!.trackGroup)
            assertEquals(2, pair.tracks.groups.size)
            val intro = select(group("silence"))
            assertNotNull(intro.selections[0])
            assertNull(intro.selections[1])
            selector.limitToOneTrack(true)
            val limited = select(original, backing)
            assertEquals(original, limited.selections[0]!!.trackGroup)
            assertNull(limited.selections[1])
            selector.switchSingleTrack(false)
            assertEquals(backing, select(original, backing).selections[0]!!.trackGroup)
        } finally {
            selector.release()
        }
    }

    @Test fun pollingBeforeFirstAudioFrameIsHarmless() {
        val mixer = VocalMixer()
        mixer.clearBacking()
        assertTrue(mixer.queueOriginal(AudioProcessor.EMPTY_BUFFER, 0))
        assertFalse(mixer.mix(AudioProcessor.EMPTY_BUFFER, 0, 48000, 2)!!.hasRemaining())
        val frame = ByteBuffer.allocateDirect(4).order(ByteOrder.nativeOrder())
        frame.putShort(123).putShort(-456).flip()
        val result = mixer.mix(frame, 0, 48000, 2)!!
        assertEquals(123, result.short.toInt())
        assertEquals(-456, result.short.toInt())
    }

    @Test fun changingSoundKeepsPlayerPausedAndRequiresBothMp4Tracks() {
        val song = Song("test", "Sound check", "", "check", 60_000, "mp4", true,
            instrumental = 1, original = 0)
        val engine = Playback(RuntimeEnvironment.getApplication(), Playable(song, Uri.EMPTY))
        val player = engine.player
        try {
            fun group(id: String, support: Int) = Tracks.Group(
                TrackGroup(id, Format.Builder().setSampleMimeType(MimeTypes.AUDIO_AAC).build()),
                false, intArrayOf(support), booleanArrayOf(id == "minus")
            )
            val minus = group("minus", C.FORMAT_HANDLED)
            assertFalse(engine.hasVocals(Tracks(listOf(minus))))
            assertFalse(engine.hasVocals(Tracks(listOf(group("voice", C.FORMAT_UNSUPPORTED_TYPE), minus))))
            assertTrue(engine.hasVocals(Tracks(listOf(group("voice", C.FORMAT_HANDLED), minus))))

            engine.changeVocalLevel(60)
            engine.changeSound(22, 6)
            assertFalse(player.playWhenReady)
            assertEquals(1.1f, player.playbackParameters.speed, 0.0001f)
            assertEquals(1.4142f, player.playbackParameters.pitch, 0.0001f)
            engine.changeVocalLevel(0)
            engine.changeSound(20, 0)
            assertFalse(player.playWhenReady)
            assertEquals(1f, player.playbackParameters.speed, 0f)
            assertEquals(1f, player.playbackParameters.pitch, 0f)
        } finally {
            player.release()
        }
    }

    @Test fun onlyAnAudioDecoderFailureEnablesFallbackOnce() {
        val song = Song("test", "Sound check", "", "check", 60_000, "mp4", true,
            instrumental = 0, original = 1)
        val engine = Playback(RuntimeEnvironment.getApplication(), Playable(song, Uri.EMPTY))
        val player = engine.player
        try {
            val audio = (0 until player.rendererCount).filter { player.getRendererType(it) == C.TRACK_TYPE_AUDIO }
            val video = (0 until player.rendererCount).first { player.getRendererType(it) == C.TRACK_TYPE_VIDEO }
            assertEquals(2, audio.size)
            fun unavailable(index: Int) = ExoPlaybackException.createForRenderer(
                IllegalStateException(), "Codec", index, null, C.FORMAT_HANDLED, false,
                PlaybackException.ERROR_CODE_DECODER_INIT_FAILED)
            assertFalse(engine.fallBackToOneDecoder(unavailable(video)))
            assertTrue(engine.canMix)
            assertTrue(engine.fallBackToOneDecoder(unavailable(audio.last())))
            assertFalse(engine.canMix)
            assertFalse(engine.fallBackToOneDecoder(unavailable(audio.first())))
        } finally {
            player.release()
        }
    }
}
