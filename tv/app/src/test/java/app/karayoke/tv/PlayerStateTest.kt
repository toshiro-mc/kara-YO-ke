package app.karayoke.tv

import org.junit.Assert.*
import org.junit.Test

class PlayerStateTest {
    @Test fun seekCrossesTheLeadInWithoutReapplyingSilence() {
        val clock = PlayerClock(7500, 67500)
        assertEquals(0 to 0L, clock.locate(-5))
        assertEquals(0 to 7499L, clock.locate(7499))
        assertEquals(1 to 0L, clock.locate(7500))
        assertEquals(1 to 1500L, clock.locate(9000))
        assertEquals(1 to 60000L, clock.locate(75000))
        for (ms in listOf(20000L, 7499L, 7500L, 0L, 9000L, 67500L)) {
            val (item, position) = clock.locate(ms)
            assertEquals(ms, clock.positionMs(item, position))
        }
        assertEquals(0 to 5500L, PlayerClock(0, 60000).locate(5500))
    }

    @Test fun repeatedSeekKeepsInitialPauseAndHonorsLossOfAudioFocus() {
        val scrub = ScrubState(54000)
        scrub.begin(0, false)
        scrub.move(5000L)
        scrub.begin(0, true)
        scrub.move(10000L)
        assertEquals(10000L, scrub.target)
        assertFalse(scrub.end())
        assertNull(scrub.target)
        scrub.begin(10000L, true)
        scrub.move(90000L)
        assertEquals(54000L, scrub.target)
        scrub.pause()
        assertFalse(scrub.end())
        scrub.begin(54000L, true)
        scrub.move(-5000L)
        assertEquals(0L, scrub.target)
        assertTrue(scrub.end())
        assertFalse(scrub.end())
    }

    @Test fun tenVocalStepsCoverTheFullRangeInBothDirections() {
        val sound = PlayerSound()
        assertEquals(0, sound.vocalPercent)
        for (percent in 10..100 step 10) {
            sound.vocalLevel.change(1)
            assertEquals(percent, sound.vocalPercent)
            assertTrue(sound.vocals)
        }
        sound.vocalLevel.change(1)
        assertEquals(100, sound.vocalPercent)
        for (percent in 90 downTo 0 step 10) {
            sound.vocalLevel.change(-1)
            assertEquals(percent, sound.vocalPercent)
        }
        sound.vocalLevel.change(-1)
        assertEquals(0, sound.vocalPercent)
        assertFalse(sound.vocals)
    }

    @Test fun vocalSwitchKeepsSoundAndResetKeepsSelectedTrack() {
        val sound = PlayerSound()
        assertFalse(sound.vocals)
        sound.toggleVocals()
        assertEquals(100, sound.vocalPercent)
        repeat(30) {
            sound.speed.change(1)
            sound.pitch.change(-1)
        }
        sound.vocalLevel.change(-6)
        assertEquals(40, sound.vocalPercent)
        sound.toggleVocals()
        assertFalse(sound.vocals)
        assertEquals(0, sound.vocalPercent)
        sound.toggleVocals()
        assertEquals(40, sound.vocalPercent)
        assertEquals(30, sound.speed.value)
        assertEquals(-6, sound.pitch.value)
        sound.reset()
        assertTrue(sound.vocals)
        assertEquals(20, sound.speed.value)
        assertEquals(0, sound.pitch.value)
        assertEquals(100, sound.vocalPercent)
        sound.vocalLevel.change(-5)
        sound.toggleVocals()
        sound.reset()
        assertEquals(0, sound.vocalPercent)
        sound.toggleVocals()
        assertEquals(100, sound.vocalPercent)
    }
}
