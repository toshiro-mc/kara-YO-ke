package app.karayoke.tv

import android.app.Activity
import android.app.Dialog
import android.net.Uri
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.media3.datasource.ByteArrayDataSource
import androidx.media3.datasource.DataSource
import com.google.zxing.BinaryBitmap
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowAlertDialog
import org.robolectric.shadows.ShadowDialog
import org.robolectric.util.ReflectionHelpers
import java.io.Closeable
import java.io.IOException
import java.net.Inet4Address
import java.net.InetAddress
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "ru-rRU-w1280dp-h720dp-land-television-mdpi")
class PartyTest {
    private val ui get() = shadowOf(Looper.getMainLooper())
    private val client = OkHttpClient.Builder().callTimeout(5, TimeUnit.SECONDS).build()
    private lateinit var base: String
    private val song = Song("pc1", "Song", "Artist", "private stem", 45678, "mp4", false, version = "v1")

    private fun host(activity: Activity, pc: String?, beforeBind: () -> Unit = {}, changed: () -> Unit = {}) =
        Party(activity, pc, changed) { context, api, onGuests ->
            GuestServer(api, onGuests, { context.assets.open("remote/$it").use { file -> file.readBytes() } },
                {
                    beforeBind()
                    GuestNetwork(InetAddress.getByName("127.0.0.1") as Inet4Address, 32) {}
                },
                SystemClock::elapsedRealtime)
        }

    private fun waitFor(condition: () -> Boolean) {
        repeat(400) {
            ui.idle()
            if (condition()) return
            Thread.sleep(10)
        }
        fail("No UI response")
    }

    private fun call(path: String, token: String? = null, data: JSONObject? = null, status: Int = 200): JSONObject {
        val request = Request.Builder().url("$base/guest/v1/$path").header("Origin", base)
            .header("X-KYO-Client", "web")
        if (token != null) request.header("Authorization", "Bearer $token")
        if (data != null) request.post(data.toString().toRequestBody("application/json".toMediaType()))
        return client.newCall(request.build()).execute().use {
            assertEquals(status, it.code)
            JSONObject(it.body!!.string())
        }
    }

    private fun join(url: String): String {
        base = url.substringBefore("/#")
        return call("join", data = JSONObject().put("invite", url.substringAfter("#join="))
            .put("name", "GuestName")).getString("token")
    }

    private fun append(id: String, revision: String) = JSONObject().put("requestId", UUID.randomUUID().toString())
        .put("action", "append").put("songId", id).put("catalogRevision", revision)

    private fun View.texts(): Sequence<TextView> = sequence {
        if (this@texts is TextView) yield(this@texts)
        if (this@texts is ViewGroup) for (i in 0 until childCount) yieldAll(getChildAt(i).texts())
    }

    private fun Dialog.button(value: String) = window!!.decorView.texts().first { it.text == value }

    // Publishing a new list drains earlier work on Party's serial IO executor.
    private fun Party.refreshLibrary() {
        val rows = listOf(song)
        update(rows)
        waitFor { songs() === rows }
    }

    @Test fun rememberedAccessIssuesFreshCredentialsOnlyOncePerForegroundSession() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val binds = AtomicInteger()
            val party = host(controller.get(), "pc", beforeBind = { binds.incrementAndGet() })
            try {
                party.refreshLibrary()
                party.enterLibrary()
                party.refreshLibrary()
                assertEquals(0, binds.get())
                party.enable { assertTrue(it) }
                waitFor { party.invitation != null }
                val oldInvite = party.invitation!!.url
                val oldToken = join(oldInvite)
                party.hideQr()
                party.enterLibrary()
                party.refreshLibrary()
                assertNull(party.invitation)
                assertEquals(1, binds.get())

                party.background()
                assertNull(party.server)
                repeat(2) { party.enterLibrary() }
                waitFor { party.invitation != null }
                assertEquals(2, binds.get())
                val fresh = party.invitation!!.url
                val newToken = join(fresh)
                assertNotEquals(oldToken, newToken)
                call("queue", oldToken, status = 401)
                call("join", data = JSONObject().put("invite", oldInvite.substringAfter("#join=")), status = 401)
                party.enterLibrary()
                assertEquals(fresh, party.invitation!!.url)
                assertEquals(2, binds.get())
            } finally { party.close(false) }
        }
    }

    @Test fun endingTheEveningStopsThisSessionButExplicitDisableAlsoStopsFutureSessions() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val first = host(controller.get(), "pc")
            try {
                first.refreshLibrary()
                first.enable { assertTrue(it) }
                waitFor { first.invitation != null }
                first.end()
                first.enterLibrary()
                first.refreshLibrary()
                assertNull(first.server)
            } finally { first.close(false) }

            val reopened = host(controller.get(), "pc")
            try {
                reopened.refreshLibrary()
                reopened.enterLibrary()
                waitFor { reopened.invitation != null }
                reopened.disable()
                reopened.background()
                reopened.enterLibrary()
                reopened.refreshLibrary()
                assertNull(reopened.server)
            } finally { reopened.close(true) }

            val last = host(controller.get(), "pc")
            try {
                last.refreshLibrary()
                last.enterLibrary()
                last.refreshLibrary()
                assertNull(last.server)
                assertNull(last.invitation)
            } finally { last.close(true) }
        }
    }

    @Test fun searchShowsNewQrOnEntryAndReturnWithoutOpeningQueuePanel() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val previous = host(activity, "pc")
            try {
                previous.enable { assertTrue(it) }
                waitFor { previous.invitation != null }
            } finally { previous.close(false) }

            // Open a USB library with the actual activity. Substitute only the
            // loopback network adapter before the next UI event commits the screen.
            activity.javaClass.getDeclaredMethod("accept", List::class.java, Uri::class.java,
                Integer.TYPE, Integer.TYPE).apply { isAccessible = true }
                .invoke(activity, listOf(song), Uri.parse("content://private/test"), 0, 0)
            val party = ReflectionHelpers.getField<Party>(activity, "party")
            ReflectionHelpers.setField(party, "createServer", ReflectionHelpers.getField<Any>(previous, "createServer"))
            fun qrShown() = activity.window.decorView.texts().any {
                it.text == "Наведите камеру" && it.isShown
            }
            waitFor { qrShown() }
            val first = requireNotNull(party.invitation).url
            assertNull(party.panel)
            controller.pause().stop()
            ui.idle()
            assertNull(party.server)
            controller.restart().start().resume().visible()
            waitFor { party.invitation != null && qrShown() }
            assertNotEquals(first, party.invitation!!.url)
            party.disable()
            waitFor { !qrShown() }
            controller.pause().stop().restart().start().resume().visible()
            party.refreshLibrary()
            assertNull(party.server)
            assertFalse(qrShown())
        }
    }

    @Test fun failedManualStartDoesNotEnableAutomaticAccess() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val offline = host(controller.get(), null, beforeBind = { throw IOException("offline") })
            try {
                offline.refreshLibrary()
                var result: Boolean? = null
                offline.enable { result = it }
                waitFor { result != null }
                assertEquals(false, result)
            } finally { offline.close(false) }
            val next = host(controller.get(), null)
            try {
                next.refreshLibrary()
                next.enterLibrary()
                next.refreshLibrary()
                assertNull(next.server)
            } finally { next.close(true) }
        }
    }

    @Test fun offlinePcKeepsGuestSearchAndOrdersAndRestartsOnlyTheHeldTurn() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val activity = controller.get()
            val party = host(activity, "pc")
            try {
                party.refreshLibrary()
                party.enable { assertTrue(it) }
                waitFor { party.invitation != null }
                val token = join(party.invitation!!.url)
                party.sourceAvailable(false)
                val revision = call("songs", token).getString("catalogRevision")
                val order = append(song.id, revision)
                val receipt = call("commands", token, order)
                assertTrue(receipt.getBoolean("waitingForSource"))
                val held = call("queue", token)
                assertFalse(held.getBoolean("sourceOnline"))
                assertEquals("waiting_source", held.getString("status"))
                assertTrue(held.getJSONObject("current").getBoolean("waitingForSource"))
                QueuePanel(activity, party).show()
                ui.idle()
                ShadowDialog.getLatestDialog().button("Ожидание источника")

                party.sourceAvailable(true)
                val run = party.state().launch
                assertEquals("loading", party.state().status)
                party.playing(run, false)
                party.sourceAvailable(true)
                call("commands", token, order)
                val resumed = call("queue", token)
                assertTrue(resumed.getBoolean("sourceOnline"))
                assertEquals("playing", resumed.getString("status"))
                assertEquals(receipt.getString("entryId"), resumed.getJSONObject("current").getString("entryId"))
                assertFalse(resumed.getJSONObject("current").getBoolean("waitingForSource"))
                assertEquals(0, resumed.getJSONArray("waiting").length())
                assertEquals(run, party.state().launch)
            } finally { party.close(true) }
        }
    }

    @Test fun libraryToMobileInvitationToTwoPhonesAndTv() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val activity = controller.get()
            val uri = "content://private/path/song.mp4"
            val usb = song.copy(id = uri, uri = uri, fileStem = "Artist_Жёлтый-диск_Song")
            val starts = mutableSetOf<Long>()
            lateinit var party: Party
            party = host(activity, null) {
                val state = party.state()
                if (state.status == "loading") starts.add(state.launch)
            }
            val screen = LibraryScreen(activity, true, {}, {}, {}, { QueuePanel(activity, party).show() })
            try {
                activity.setContentView(screen.body)
                party.update(listOf(usb)) { screen.update(party.songs()) }
                waitFor { party.songs().isNotEmpty() }
                party.sourceAvailable(false)
                assertTrue(party.sourceOnline)
                assertNull(party.server)
                screen.body.texts().single { it.text == "Очередь и QR" }.performClick()
                ui.idle()
                ShadowDialog.getLatestDialog().button("Открыть доступ").performClick()
                ShadowAlertDialog.getLatestAlertDialog().getButton(-1).performClick()
                waitFor { party.invitation != null }
                val qr = requireNotNull(party.invitation)
                screen.showQr(qr, 0)
                val image = qr.bitmap(activity.unit(154))
                val size = image.width
                val pixels = IntArray(size * size)
                image.getPixels(pixels, 0, size, 0, 0, size, size)
                val decoded = QRCodeReader().decode(BinaryBitmap(HybridBinarizer(RGBLuminanceSource(size, size, pixels))))
                assertEquals(qr.url, decoded.text)
                val a = join(decoded.text)
                val shared = call("invite", a)
                assertEquals(qr.url, shared.getString("url"))
                assertTrue(qr.url.substringAfter("#join=").validId())
                assertTrue(shared.getString("qr").startsWith("data:image/png;base64,"))
                assertFalse(shared.toString().contains(a))
                val b = join(shared.getString("url"))
                assertNotEquals(a, b)
                val catalog = call("songs", a)
                assertFalse(catalog.toString().contains("private"))
                assertEquals("диск желтый", catalog.getJSONArray("items").getJSONObject(0).getString("searchHints"))
                assertFalse(catalog.toString().contains(usb.fileStem))
                val id = catalog.getJSONArray("items").getJSONObject(0).getString("songId")
                assertNotEquals(usb.id, id)
                val revision = catalog.getString("catalogRevision")
                val first = append(id, revision)
                repeat(2) { call("commands", a, first) }
                ui.idle()
                assertEquals(1, starts.size)
                val turn = party.state().launch
                assertEquals("GuestName · 1", party.requester(turn))
                assertNull(party.requester(null))
                party.playing(turn, false)
                call("commands", a, append(id, revision))
                call("commands", b, append(id, revision))
                assertNull(party.append(usb))
                ui.idle()
                assertEquals(1, starts.size)
                val queue = call("queue", a)
                assertFalse(queue.toString().contains("private"))
                assertFalse(queue.toString().contains("searchHints"))
                assertTrue(queue.getJSONObject("current").getBoolean("mine"))
                val waiting = queue.getJSONArray("waiting")
                assertEquals(3, waiting.length())
                assertFalse(waiting.getJSONObject(0).getBoolean("mine"))
                assertTrue(waiting.getJSONObject(2).getBoolean("mine"))
                party.skip(turn)
                party.skip(turn)
                ui.idle()
                assertEquals(2, starts.size)
                assertNull(party.requester(turn))
                val second = party.state().launch
                assertEquals("GuestName · 2", party.requester(second))
                assertTrue(call("queue", b).getJSONObject("current").getBoolean("mine"))
                party.hideQr()
                assertEquals(0, call("queue", a).getInt("inviteRevision"))
                call("invite", a, status = 403)
                call("join", data = JSONObject().put("code", qr.code), status = 401)
                party.disconnected()
                waitFor { !party.songs().single().available }
                assertFalse(call("queue", a).getJSONArray("waiting").getJSONObject(0).getBoolean("available"))
                party.background()
                assertNull(party.server)
                assertNull(party.invitation)
                assertEquals(2, party.state().waiting.size)
                assertFalse(requireNotNull(party.requester(second)).contains("GuestName"))
            } finally {
                party.close(true)
                screen.close()
            }
        }
    }

    @Test fun requesterAppearsOnlyOnTheTitleAndFollowsTheAudioClock() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val caption = RequestCaption(controller.get())
            controller.get().setContentView(caption.body)
            caption.position(0, StageTimeline.TITLE_MS)
            assertEquals(View.INVISIBLE, caption.body.visibility)
            caption.requester("Анна · 2")
            caption.position(0, StageTimeline.TITLE_MS)
            assertEquals(View.VISIBLE, caption.body.visibility)
            assertEquals(listOf("Заказ", "Анна · 2"), caption.body.texts().map { it.text.toString() }.toList())
            caption.position(4850, StageTimeline.TITLE_MS)
            assertEquals(.5f, caption.body.alpha, .001f)
            caption.position(5000, StageTimeline.TITLE_MS)
            assertEquals(View.INVISIBLE, caption.body.visibility)
            val kyo = StageTimeline(listOf(Word("тест", 9999L, 10400L, true)), 0, 60_000L) { 40f }
            val end = kyo.sections.first().startMs
            caption.position(5200, end)
            assertEquals(View.VISIBLE, caption.body.visibility)
            assertEquals(1f, caption.body.alpha, .001f)
            caption.position(end, end)
            assertEquals(View.INVISIBLE, caption.body.visibility)
            caption.position(1000, end)
            assertEquals(View.VISIBLE, caption.body.visibility)
            caption.requester(null)
            assertEquals(View.INVISIBLE, caption.body.visibility)
        }
    }

    @Test fun firstTurnStartsFromLibraryAndSecondWaitsForRelease() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val tracks = listOf(song.copy(sizeBytes = 512), song.copy(id = "pc2", sizeBytes = 256))
            // Replace pairing only. MP4 preparation constructs a lazy DataSource and
            // should not touch a network socket until the player opens it.
            val desktop = ReflectionHelpers.getField<Lazy<DesktopSource>>(activity, "desktop\$delegate").value
            val binding = Binding(Pc.manual("127.0.0.1:8080"), "0".repeat(64), "test", "test")
            ReflectionHelpers.setField(desktop, "current", binding)
            activity.javaClass.getDeclaredMethod("accept", List::class.java, Uri::class.java,
                Integer.TYPE, Integer.TYPE).apply { isAccessible = true }.invoke(activity, tracks, null, 0, 0)
            val party = ReflectionHelpers.getField<Party>(activity, "party")
            try {
                waitFor { party.songs() == tracks }
                party.append(tracks.first())
                waitFor { PlayerSession.current != null }
                assertEquals(tracks.first(), PlayerSession.current!!.song)
                assertEquals(PlayerActivity::class.java.name, shadowOf(activity).nextStartedActivity.component!!.className)
                val first = requireNotNull(PlayerSession.launch)
                assertNull(party.requester(first))
                party.playing(first, false)
                party.append(tracks.last())
                ui.idle()
                assertNull(shadowOf(activity).nextStartedActivity)
                var released = false
                val media = Playable(tracks.first(), Uri.parse("memory://fixture.mp4"),
                    video = DataSource.Factory { ByteArrayDataSource(ByteArray(256)) }, source = Closeable {
                        assertEquals(first, party.state().launch)
                        released = true
                    })
                PlayerSession.open(media, party, first)
                val player = Robolectric.buildActivity(PlayerActivity::class.java).create()
                assertTrue(player.get().window.decorView.texts().any { it.text == "ТВ" })
                val finish = PlayerActivity::class.java.getDeclaredMethod("complete").apply { isAccessible = true }
                finish.invoke(player.get())
                finish.invoke(player.get())
                assertEquals(first, party.state().launch)
                player.destroy()
                assertNull(party.onRequesterChanged)
                assertTrue(released)
                waitFor { PlayerSession.current?.song == tracks.last() }
                assertNotNull(shadowOf(activity).nextStartedActivity)
                assertTrue(party.state().waiting.isEmpty())
                assertNotEquals(first, PlayerSession.launch)
            } finally { PlayerSession.clear() }
        }
    }

    @Test fun lostPcDuringPlaybackHoldsTheNextTurnUntilCatalogVerification() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val tracks = listOf(song.copy(format = "kyo"), song.copy(id = "pc2", sizeBytes = 256))
            val desktop = ReflectionHelpers.getField<Lazy<DesktopSource>>(activity, "desktop\$delegate").value
            val saved = ReflectionHelpers.getField<PairingStore>(desktop, "saved")
            ReflectionHelpers.setField(saved, "libraryId", "pc")
            // A closed loopback port simulates a stopped PC. The playing KYO
            // already has its file. Opening a subsequent MP4 is lazy.
            val port = java.net.ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { it.localPort }
            val binding = Binding(Pc.manual("127.0.0.1:$port"), "0".repeat(64), "test", "test")
            ReflectionHelpers.setField(desktop, "current", binding)
            activity.javaClass.getDeclaredMethod("accept", List::class.java, Uri::class.java,
                Integer.TYPE, Integer.TYPE).apply { isAccessible = true }.invoke(activity, tracks, null, 0, 0)
            val party = ReflectionHelpers.getField<Party>(activity, "party")
            try {
                waitFor { party.songs() === tracks }
                party.append(tracks.first())
                val first = party.state().launch
                val media = Playable(tracks.first(), Uri.parse("memory://local.kyo"))
                PlayerSession.open(media, party, first)
                party.playing(first, false)
                party.playerVisible = true
                assertFalse(party.needsProbe)
                party.append(tracks.last())
                waitFor { !party.sourceOnline }
                assertSame(media, PlayerSession.current)
                assertEquals("playing", party.state().status)
                val pending = party.state().waiting.single()
                party.playerVisible = false
                PlayerSession.clear()
                party.skip(first)
                ui.idle()
                assertEquals("waiting_source", party.state().status)
                assertNull(shadowOf(activity).nextStartedActivity)
                val publish = activity.javaClass.getDeclaredMethod("publishSongs", List::class.java,
                    Integer.TYPE, Integer.TYPE, java.lang.Boolean.TYPE).apply { isAccessible = true }
                publish.invoke(activity, tracks, 0, 0, false)
                ui.idle()
                assertNull(PlayerSession.current)
                // The PC can confirm the cached snapshot before the new index is ready.
                val rows = tracks.toList()
                publish.invoke(activity, rows, 0, 0, false)
                publish.invoke(activity, rows, 0, 0, true)
                waitFor { PlayerSession.current?.song == tracks.last() }
                assertEquals(pending, party.state().current)
                assertNotNull(shadowOf(activity).nextStartedActivity)
                assertNull(shadowOf(activity).nextStartedActivity)
            } finally { PlayerSession.clear() }
        }
    }

    @Test fun desktopRestoresAnonymouslyWithoutPlaybackAfterRestart() {
        Robolectric.buildActivity(Activity::class.java).setup().use { controller ->
            val first = host(controller.get(), "pc")
            first.update(listOf(song))
            first.enable { assertTrue(it) }
            waitFor { first.invitation != null }
            val token = join(first.invitation!!.url)
            call("commands", token, append(song.id, call("songs", token).getString("catalogRevision")))
            assertNull(first.append(song))
            assertEquals(1, first.state().waiting.size)
            first.close(false)
            val next = host(controller.get(), "pc")
            try {
                next.update(listOf(song))
                waitFor { next.songs().isNotEmpty() }
                assertTrue(next.reviewPending)
                assertEquals("interrupted", next.state().status)
                assertFalse(next.state().current!!.name.contains("GuestName"))
                assertEquals(1, next.state().waiting.size)
                assertNull(next.server)
                next.retry()
                assertEquals("loading", next.state().status)
                next.end()
                assertEquals("idle", next.state().status)
            } finally { next.close(true) }
        }
    }
}
