package app.karayoke.tv

import android.app.Activity
import android.app.AlertDialog
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.ProgressBar
import android.widget.Toast
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.ui.PlayerView

class PlayerActivity : Activity() {
    private lateinit var playback: Playback
    private val player get() = playback.player
    private lateinit var controls: PlayerControls
    private lateinit var spinner: ProgressBar
    private var video: PlayerView? = null
    private var stage: StageView? = null
    private var requestCaption: RequestCaption? = null
    private lateinit var session: MediaSession
    private val main = Handler(Looper.getMainLooper())
    private var error: AlertDialog? = null
    private val party = PlayerSession.party
    private val runId = PlayerSession.launch
    private var advance = false
    private var foreground = false
    private var prepared = false
    private var startWhenPrepared = true
    private var lastSeekKey = 0
    private lateinit var scrub: ScrubState
    internal val scrubbing get() = scrub.target != null
    private var focusHeld = false
    private val audioManager by lazy { getSystemService(AudioManager::class.java) }
    private val focus by lazy {
        AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
            .setAudioAttributes(AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                .build())
            .setWillPauseWhenDucked(true)
            .setOnAudioFocusChangeListener({ change ->
                if (change < 0 && !isDestroyed) {
                    pause()
                }
            }, main)
            .build()
    }

    private val frame = object : Runnable {
        override fun run() {
            if (!foreground || isFinishing) return
            val position = scrub.target ?: playback.positionMs
            stage?.positionMs = position
            requestCaption?.let {
                // KYO has an exact title boundary. In MP4 the card is part of the video.
                val end = stage?.titleEndMs ?: if (player.playbackState == Player.STATE_READY)
                    StageTimeline.TITLE_MS else 0L
                it.position(position, end)
            }
            controls.position(position)
            if (player.isPlaying) controls.postOnAnimation(this)
        }
    }

    private fun updateFrame() {
        controls.removeCallbacks(frame)
        frame.run()
    }

    private val listener = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) {
            if (isFinishing || isDestroyed) return
            spinner.visibility = if (player.playbackState == Player.STATE_BUFFERING) View.VISIBLE else View.GONE
            if (player.playbackState == Player.STATE_ENDED && !scrubbing && error == null) {
                complete()
                return
            }
            if (events.contains(Player.EVENT_TRACKS_CHANGED)) controls.setVocalAvailable(
                playback.hasVocals(player.currentTracks)
            )
            if (player.playbackState == Player.STATE_READY && !player.currentTracks.isTypeSelected(C.TRACK_TYPE_AUDIO)) {
                pause()
                showFailure(tr("Звук не поддерживается.", "Unsupported audio track."), false)
                return
            }
            if (events.contains(Player.EVENT_PLAY_WHEN_READY_CHANGED) && !player.playWhenReady && !scrubbing) {
                controls.showPanel()
            } else if (controls.visibility == View.VISIBLE) controls.refresh()
            updateFrame()
            syncSession()
        }

        override fun onPlayerError(error: PlaybackException) {
            if (playback.fallBackToOneDecoder(error)) {
                controls.setVocalAvailable(playback.hasVocals(player.currentTracks))
                Toast.makeText(this@PlayerActivity, tr(
                    "ТВ не смог воспроизвести две дорожки одновременно. Вокал можно включать и выключать.",
                    "This TV could not play both tracks at once. Vocals can still be switched on or off."
                ), Toast.LENGTH_LONG).show()
                player.prepare()
                return
            }
            val lan = generateSequence<Throwable>(error) { it.cause }.filterIsInstance<LanException>().firstOrNull()
            // MP4 opens lazily in Media3. Retry automatically only if it never
            // started. A stream interrupted mid-song retains its manual controls.
            if (lan is LanOffline && party?.fromPc == true && runId != null) {
                if (party.state().status == "loading") {
                    party.waitForSource(runId)
                    finish()
                    return
                }
                party.sourceAvailable(false)
            }
            showFailure(lan?.message ?: tr(
                "Проверьте доступ к файлу и поддержку формата на телевизоре.",
                "Check the file connection and TV format support."
            ), lan !is LanKeyChanged && lan !is LanRevoked && lan !is LanVersionChanged)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val media = PlayerSession.current ?: run { finish(); return }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        playback = Playback(this, media)
        scrub = ScrubState(playback.durationMs)
        val root = FrameLayout(this)
        if (media.kyo == null) {
            video = PlayerView(this).also {
                it.useController = false
                it.player = player
                root.addView(it, FrameLayout.LayoutParams(-1, -1))
            }
        } else {
            stage = StageView(this, media.kyo, media.song).also {
                root.addView(it, FrameLayout.LayoutParams(-1, -1))
            }
        }
        if (party != null && runId != null) {
            val caption = RequestCaption(this)
            requestCaption = caption
            root.addView(caption.body)
            party.onRequesterChanged = { caption.requester(party.requester(runId)) }
            caption.requester(party.requester(runId))
        }
        spinner = ProgressBar(this)
        root.addView(spinner, FrameLayout.LayoutParams(-2, -2, Gravity.CENTER))
        controls = PlayerControls(this, playback)
        val display = resources.displayMetrics
        val scale = minOf(display.widthPixels / 1920f, display.heightPixels / 1080f)
        root.addView(controls, FrameLayout.LayoutParams((1696 * scale).toInt(), -2,
            Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL).apply { bottomMargin = (38 * scale).toInt() })
        setContentView(root)
        session = MediaSession(this, "Kara-YO-ke").apply {
            setCallback(object : MediaSession.Callback() {
                override fun onPlay() = play()
                override fun onPause() = pause()
                override fun onStop() = finish()
                override fun onSeekTo(pos: Long) {
                    if (foreground && prepared && !scrubbing && error == null) playback.seek(pos)
                }
            }, main)
        }
        player.addListener(listener)
        startWhenPrepared = savedInstanceState == null
        stage?.prepare(::prepareSong) ?: prepareSong()
    }

    private fun prepareSong() {
        if (isFinishing || isDestroyed) return
        prepared = true
        playback.prepare()
        if (foreground && startWhenPrepared) play()
    }

    override fun onResume() {
        super.onResume()
        if (!::playback.isInitialized) return
        foreground = true
        party?.playerVisible = true
        session.isActive = true
        if (startWhenPrepared) play() else controls.showPanel()
        updateFrame()
    }

    override fun onPause() {
        if (::playback.isInitialized) {
            foreground = false
            party?.playerVisible = false
            scrub.end()
            pause()
            session.isActive = false
            controls.removeCallbacks(frame)
        }
        super.onPause()
    }

    private fun complete() {
        if (isFinishing || isDestroyed) return
        advance = true
        finish()
    }

    internal fun showQueue() {
        party?.let { QueuePanel(this, it, ::complete).show() }
    }

    override fun onStop() {
        if (!isFinishing) party?.background()
        super.onStop()
    }

    override fun onDestroy() {
        if (::playback.isInitialized) {
            party?.onRequesterChanged = null
            party?.panel?.dismiss()
            error?.dismiss()
            main.removeCallbacksAndMessages(null)
            controls.release()
            stage?.release()
            session.release()
            video?.player = null
            player.removeListener(listener)
            player.release()
            if (isFinishing) {
                PlayerSession.clear()
                // This is the only handoff, even if a skip and the end arrive together.
                when {
                    runId == null -> party?.busy(false)
                    advance -> party?.skip(runId)
                    else -> party?.stopped(runId)
                }
            }
        }
        super.onDestroy()
    }

    private fun syncSession() {
        if (runId != null && !isFinishing && !scrubbing) {
            if (player.isPlaying) party?.playing(runId, false)
            else if (!player.playWhenReady && !startWhenPrepared) party?.playing(runId, true)
        }
        val state = when {
            player.playbackState == Player.STATE_BUFFERING -> PlaybackState.STATE_BUFFERING
            player.isPlaying -> PlaybackState.STATE_PLAYING
            else -> PlaybackState.STATE_PAUSED
        }
        val actions = PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or
            PlaybackState.ACTION_PLAY_PAUSE or PlaybackState.ACTION_STOP or PlaybackState.ACTION_SEEK_TO
        session.setPlaybackState(PlaybackState.Builder()
            .setActions(actions)
            .setState(state, playback.positionMs, player.playbackParameters.speed, SystemClock.elapsedRealtime())
            .build())
    }

    private fun showFailure(message: String, retryable: Boolean) {
        if (isFinishing || isDestroyed || error != null) return
        val dialog = AlertDialog.Builder(this)
            .setTitle(tr("Не удалось воспроизвести песню", "Could not play song"))
            .setMessage(message)
            .setNegativeButton(tr("Выйти", "Exit")) { _, _ -> finish() }
            .setOnCancelListener { finish() }
        if (retryable) dialog.setPositiveButton(tr("Повторить", "Retry")) { _, _ ->
            error = null
            player.prepare()
            play()
        }
        error = dialog.show()
    }

    private fun play() {
        if (!foreground || !prepared || error != null || isFinishing) return
        startWhenPrepared = false
        if (!focusHeld) focusHeld = audioManager.requestAudioFocus(focus) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        if (focusHeld) player.play() else controls.showPanel()
    }

    private fun pause() {
        scrub.pause()
        startWhenPrepared = false
        player.pause()
        if (focusHeld) {
            audioManager.abandonAudioFocusRequest(focus)
            focusHeld = false
        }
    }

    internal fun toggle() {
        if (scrubbing) return
        if (player.playWhenReady || startWhenPrepared) pause() else play()
        controls.showPanel()
    }

    internal fun beginScrub() {
        if (scrubbing || !prepared) return
        scrub.begin(playback.positionMs, player.playWhenReady)
        player.pause()
        controls.showPanel(seek = true)
    }

    internal fun showScrub(position: Long) {
        if (!scrubbing) return
        scrub.move(position)
        updateFrame()
        controls.keepVisible()
    }

    internal fun commitScrub() {
        val position = scrub.target ?: return
        playback.seek(position)
        if (scrub.end()) play()
        controls.keepVisible()
    }

    @Suppress("OVERRIDE_DEPRECATION")
    override fun onBackPressed() {
        when {
            !::controls.isInitialized -> finish()
            scrubbing -> {
                if (scrub.end()) play()
                updateFrame()
            }
            controls.visibility == View.VISIBLE -> controls.back()
            else -> finish()
        }
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (!::controls.isInitialized || error != null) return super.dispatchKeyEvent(event)
        val code = event.keyCode
        val down = event.action == KeyEvent.ACTION_DOWN
        val first = down && event.repeatCount == 0
        when (code) {
            KeyEvent.KEYCODE_BACK, KeyEvent.KEYCODE_ESCAPE -> if (first) onBackPressed()
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER ->
                if (first && !scrubbing) {
                    if (controls.visibility == View.VISIBLE) controls.activate() else toggle()
                }
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_SPACE,
            KeyEvent.KEYCODE_HEADSETHOOK -> if (first) toggle()
            KeyEvent.KEYCODE_MEDIA_PAUSE -> if (first) pause()
            KeyEvent.KEYCODE_MEDIA_PLAY -> if (first) play()
            KeyEvent.KEYCODE_MEDIA_STOP -> if (first) finish()
            KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN ->
                if (first && !scrubbing) controls.vertical(code == KeyEvent.KEYCODE_DPAD_UP)
            KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT,
            KeyEvent.KEYCODE_MEDIA_REWIND, KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> {
                val direction = if (code == KeyEvent.KEYCODE_DPAD_LEFT || code == KeyEvent.KEYCODE_MEDIA_REWIND) -1 else 1
                if (down) {
                    if (controls.visibility == View.VISIBLE && !controls.onTimeline && !scrubbing) {
                        controls.horizontal(direction)
                    } else {
                        beginScrub()
                        lastSeekKey = code
                        val step = if (event.repeatCount > 8) 15_000L else 5000L
                        showScrub((scrub.target ?: 0L) + direction * step)
                    }
                } else if (code == lastSeekKey && event.action == KeyEvent.ACTION_UP) {
                    commitScrub()
                    lastSeekKey = 0
                }
            }
            else -> return super.dispatchKeyEvent(event)
        }
        return true
    }
}
