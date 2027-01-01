package app.karayoke.tv

import android.app.Activity
import android.app.AlertDialog
import android.content.*
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.*
import java.io.Closeable
import java.util.concurrent.Executors
import java.util.concurrent.Future

@Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
class MainActivity : Activity() {
    private val desktop by lazy { DesktopSource(this) }
    private val usb by lazy { UsbSource(contentResolver) { removableDrives(this) } }
    private val usbPicker by lazy { UsbPicker(this, usb, ::task, ::usbChosen) }
    private val main = Handler(Looper.getMainLooper())
    private val work = Executors.newSingleThreadExecutor()
    private var running: Future<*>? = null
    private var sequence = 0
    private var discovery: Closeable? = null
    private var home = true
    private var active = false
    private var pendingPair: Pairing? = null
    private var preferredPc: Pc? = null
    private var tree: Uri? = null
    private var scanningTree: Uri? = null
    private var recursive = false
    private var library: LibraryScreen? = null
    private var party: Party? = null
    private var preparing: Long? = null
    private var singleFile = false
    private val browsing get() = library?.body?.isAttachedToWindow == true
    private var progress: AlertDialog? = null
    private var refreshRunning = false
    private var refreshOnReturn = false
    private val updates = UpdatePrompt(this) { pc ->
        active && !isDestroyed && !isFinishing && browsing && tree == null &&
            progress == null && PlayerSession.current == null && party?.server?.guests().isNullOrEmpty() &&
            party?.panel == null && desktop.connectedPc?.deviceId == pc.deviceId
    }
    private val cancelLabel get() = tr("Отмена", "Cancel")

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        if (PlayerSession.current != null) {
            finish()
            return
        }
        updates.cleanup()
        work.execute { desktop.cleanup() }
        val events = IntentFilter().apply {
            addAction(Intent.ACTION_MEDIA_EJECT)
            addAction(Intent.ACTION_MEDIA_UNMOUNTED)
            addAction(Intent.ACTION_MEDIA_REMOVED)
            addDataScheme("file")
        }
        registerReceiver(storage, events)
        showHome()
        val file = intent.data
        if (intent.action == Intent.ACTION_VIEW && file?.scheme == "content") {
            confirm(tr("Открыть файл?", "Open this file?"),
                tr("Воспроизвести песню из файлового менеджера?", "Play the song from your file manager?"),
                tr("Открыть", "Open")) { play(null, file) }
        } else if (desktop.paired) openDesktop()
    }

    private val storage = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val volume = intent.data?.lastPathSegment
            fun affected(folder: Uri?) = folder != null && (volume == null || folder.toString().contains(volume, true))
            val scanLost = affected(scanningTree)
            val libraryLost = affected(tree)
            if (scanLost || (libraryLost && browsing && scanningTree == null)) cancelWork()
            if (libraryLost) {
                library?.disconnected()
                party?.disconnected()
            }
            else if (scanLost) notice(tr("Накопитель отключён", "Drive disconnected"))
        }
    }

    override fun onResume() {
        super.onResume()
        active = true
        updates.resume()
        if (browsing && tree == null && !desktop.paired) {
            clearPc()
            notice(LanRevoked().message!!)
        } else if (refreshOnReturn && !updates.busy) updateCatalog() else schedule()
        refreshOnReturn = false
        main.post { advance() }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        // A phone can order while the desktop update prompt is on screen.
        if (hasFocus) main.post { advance() }
    }

    override fun onStop() {
        if (PlayerSession.current == null) party?.background()
        // Returning from Home counts as a new launch. A song, Android's installer
        // and the permission screen must not cause another update offer.
        if (browsing && tree == null && PlayerSession.current == null && !updates.busy) {
            updates.backgrounded()
            refreshOnReturn = true
        }
        super.onStop()
    }

    override fun onPause() {
        active = false
        main.removeCallbacks(timer)
        super.onPause()
    }

    override fun onDestroy() {
        stopProbe()
        updates.close()
        cancelWork()
        releasePairing()
        closeDiscovery()
        party?.close(discard = false)
        party = null
        library?.close()
        runCatching { unregisterReceiver(storage) }
        work.shutdown()
        super.onDestroy()
    }

    private fun closeDiscovery() {
        discovery?.close()
        discovery = null
    }

    private fun cancelWork() {
        interrupted()
        ++sequence
        scanningTree = null
        running?.cancel(true)
        running = null
        desktop.cancel()
        refreshRunning = false
        progress?.dismiss()
        progress = null
        main.removeCallbacks(timer)
    }

    private fun releasePairing() {
        val pairing = pendingPair ?: return
        pendingPair = null
        work.execute { runCatching { desktop.cancelPairing(pairing) } }
    }

    private fun message(e: Throwable): String = when (e) {
        is LanException, is LocalError -> e.message.orEmpty()
        is SecurityException -> tr("Доступ закрыт. Выберите папку заново.", "Permission lost. Choose the folder again.")
        else -> tr("Не удалось прочитать файл. Проверьте формат и подключение.", "Cannot read this file. Check its format and connection.")
    }

    private fun <T> task(title: String, load: () -> T, done: (T) -> Unit) =
        task(title, load, null, done)

    private fun <T> task(title: String, load: () -> T, content: View?, done: (T) -> Unit) {
        cancelWork()
        val id = sequence
        progress = AlertDialog.Builder(this).setTitle(title)
            .setView(content ?: ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
                isIndeterminate = true
                setPadding(unit(18), 0, unit(18), 0)
            }).setNegativeButton(cancelLabel) { dialog, _ -> dialog.cancel() }
            .setOnCancelListener { cancelWork(); releasePairing(); schedule() }.show()
        running = work.submit {
            val result = runCatching(load)
            main.post {
                if (id != sequence || isFinishing || isDestroyed) {
                    when (val value = result.getOrNull()) {
                        is Playable -> value.close()
                        is Pairing -> if (!work.isShutdown) work.execute { runCatching { desktop.cancelPairing(value) } }
                    }
                    return@post
                }
                progress?.dismiss()
                progress = null
                running = null
                scanningTree = null
                result.fold(done) { e ->
                    val turn = preparing
                    if (e is LanOffline && turn != null && party?.fromPc == true) {
                        preparing = null
                        party?.waitForSource(turn)
                        return@fold
                    }
                    interrupted()
                    // Report the failing operation without logging URLs, song names or credentials.
                    val causes = generateSequence(e) { it.cause }.take(5).joinToString(" / ") {
                        "${it.javaClass.simpleName} at ${it.stackTrace.firstOrNull()}"
                    }
                    android.util.Log.w("KaraYOke", causes)
                    releasePairing()
                    if (e is LanRevoked && tree == null) clearPc()
                    if (e is LanVersionChanged) updateCatalog()
                    notice(message(e))
                }
                schedule()
                advance()
            }
        }
    }

    private fun notice(text: String) {
        AlertDialog.Builder(this).setMessage(text).setPositiveButton(android.R.string.ok, null).show()
    }

    private fun confirm(title: String, explanation: String, yes: String, action: () -> Unit) {
        AlertDialog.Builder(this).setTitle(title).setMessage(explanation)
            .setPositiveButton(yes) { _, _ -> action() }.setNegativeButton(cancelLabel, null).show()
    }

    private fun frame(view: LinearLayout) {
        (view.parent as? FrameLayout)?.removeView(view)
        setContentView(FrameLayout(this).apply {
            addView(Backdrop(context), MATCH, MATCH)
            addView(view, MATCH, MATCH)
        })
    }

    private fun brand() = row().apply {
        put(ImageView(context).apply { setImageResource(R.drawable.icon) }, 39, 39)
        put(label("Kara-YO-ke", 21, LIGHT, true), left = 5)
    }

    private fun showHome() {
        cancelWork()
        closeDiscovery()
        party?.busy(true)
        home = true
        val body = column()
        val head = brand()
        head.put(View(this), 0, 1, 1f)
        if (desktop.paired) {
            head.put(control(tr("Забыть ПК", "Forget PC")) {
                confirm(tr("Забыть компьютер?", "Forget computer?"),
                    tr("Привязка и каталог ПК будут удалены с ТВ.", "Remove the pairing and PC catalog from this TV?"),
                    tr("Забыть", "Forget")) {
                    task(tr("Отключение", "Disconnecting"), { desktop.forget() }) { clearPc() }
                }
            }, height = 37)
        }
        body.put(head, MATCH, 44)
        body.put(label(tr("Где ваши песни?", "Where are your songs?"), 39, LIGHT, true), top = 60)
        body.put(label(tr("Выберите источник музыки", "Choose a music source"), 18, MUTED), top = 10)
        val devices = row()
        val pc = SourceTile(this, false, tr("Компьютер", "Computer"),
            if (desktop.paired) tr("Открыть библиотеку", "Open library") else tr("Поиск в локальной сети", "Find on local network")) {
            if (desktop.paired) openDesktop() else findComputers()
        }
        val drive = SourceTile(this, true, tr("USB-накопитель", "USB drive"),
            tr("Флешка или внешний диск", "Flash drive or external disk")) { usbPicker.show() }
        devices.put(pc, 0, 176, 1f)
        devices.put(drive, 0, 176, 1f, 20)
        body.put(devices, MATCH, 178, top = 32)
        val foot = row()
        if (library != null) foot.put(control(tr("К песням", "Back to songs")) { showSongs() }, height = 39)
        if (desktop.paired) foot.put(control(tr("Найти ПК", "Find PC")) { findComputers() }, height = 39, left = 10)
        foot.put(View(this), 0, 1, 1f)
        foot.put(label("KYO   /   MP4", 14, MUTED, true))
        body.put(foot, MATCH, 44, top = 27)
        frame(body)
        val first = if (tree == null) pc else drive
        // A launcher triggered by a pointer can leave the window in touch mode.
        if (!first.requestFocus()) first.requestFocusFromTouch()
    }

    private fun findComputers() {
        cancelWork()
        closeDiscovery()
        home = false
        val body = column()
        body.put(brand(), MATCH, 44)
        body.put(label(tr("Компьютеры в сети", "Computers on your network"), 30, LIGHT, true), top = 19)
        val status = label(tr("Ищем компьютеры в сети. На ПК один раз включите доступ в настройках Kara-YO-ke.",
            "Looking for computers. Enable TV access once in Kara-YO-ke settings on the PC."), 16, MUTED)
        status.setSingleLine(false)
        status.maxLines = 2
        body.put(status, MATCH, 54)
        val actions = row()
        val address = control(tr("Ввести адрес", "Enter address")) { manual() }
        actions.put(address, height = 43)
        actions.put(control(tr("Повторить", "Retry")) { findComputers() }, height = 43, left = 10)
        actions.put(control(tr("Назад", "Back")) { showHome() }, height = 43, left = 10)
        body.put(actions, MATCH, 48)
        val devices = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.put(ScrollView(this).apply { addView(devices) }, MATCH, 0, 1f, top = 12)
        frame(body)
        address.requestFocus()
        val found = mutableSetOf<String>()
        val help = tr("ПК не найден. Проверьте общую сеть, доступ с ТВ и брандмауэр. Можно ввести адрес вручную.",
            "No PC found. Check your network, TV access and firewall, or enter an address.")
        discovery = desktop.discover({ pc ->
            if (found.size < 50 && found.add(pc.address)) {
                val item = control(pc.name.take(65) + "     " + pc.address) { selectPc(pc) }
                item.gravity = Gravity.CENTER_VERTICAL
                devices.put(item, MATCH, 48, top = 6)
                if (found.size == 1) {
                    status.text = tr("Выберите компьютер и нажмите OK для подключения.", "Choose a computer and press OK to connect.")
                    item.requestFocus()
                }
            }
        }, { if (found.isEmpty()) status.text = tr("Проверяем локальную сеть…", "Checking the local network…") })
        val current = discovery
        main.postDelayed({ if (current === discovery && found.isEmpty()) status.text = help }, 5000)
    }

    private fun manual() {
        val input = EditText(this).apply {
            hint = "192.168.1.5:8443"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
        }
        AlertDialog.Builder(this).setTitle(tr("Адрес компьютера", "Computer address")).setView(input)
            .setPositiveButton(tr("Подключить", "Connect")) { _, _ ->
                try { selectPc(Pc.manual(input.text.toString())) }
                catch (e: LanException) { notice(message(e)) }
            }.setNegativeButton(cancelLabel, null).show()
        input.requestFocus()
    }

    private fun selectPc(pc: Pc) {
        if (desktop.paired && (pc.libraryId.isEmpty() || pc.libraryId == desktop.libraryId)) {
            task(tr("Обновление библиотеки", "Updating library"), { desktop.catalog(pc) }) {
                preferredPc = pc
                accept(it, null)
            }
        } else if (desktop.paired) {
            notice(tr("Сначала выберите «Забыть ПК» на экране источников.", "Choose Forget PC on the source screen first."))
        } else {
            task(tr("Подключение", "Connecting"), { desktop.beginPairing(pc) }) { pairing ->
                pendingPair = pairing
                if (pairing.pin != null) {
                    awaitComputer(pc, pairing, pinView(pairing))
                    return@task
                }
                // Older desktop versions only allow a two-screen fingerprint check.
                AlertDialog.Builder(this).setTitle(tr("Сверьте код на ПК", "Compare the code on the PC"))
                    .setMessage(pc.name + "\n" + pairing.tvName + "  ·  " + pairing.id + "\n\n" + pairing.fingerprint +
                        "\n\n" + tr("Разрешите подключение на ПК, если данные совпадают.", "Approve on the PC if the details match."))
                    .setNegativeButton(cancelLabel) { _, _ -> releasePairing() }
                    .setOnCancelListener { releasePairing() }
                    .setPositiveButton(tr("Совпадает", "Matches")) { _, _ ->
                        awaitComputer(pc, pairing, null)
                    }.show()
            }
        }
    }

    private fun pinView(pairing: Pairing): View = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER_HORIZONTAL
        keepScreenOn = true
        setPadding(unit(18), 0, unit(18), 0)
        val code = requireNotNull(pairing.pin).chunked(3).joinToString(" ")
        put(label(code, 46, MINT, true).apply { letterSpacing = .09f }, top = 12)
        put(label(tr("Введите код в окне Kara-YO-ke на компьютере. Библиотека откроется автоматически.",
            "Enter this code in Kara-YO-ke on the computer. The library will open automatically."), 16).apply {
            setSingleLine(false)
            gravity = Gravity.CENTER
        }, MATCH, top = 8)
        val timerLabel = label("", 14, MUTED)
        put(timerLabel, top = 14)
        timerLabel.post(object : Runnable {
            override fun run() {
                if (!timerLabel.isAttachedToWindow || pendingPair !== pairing) return
                val remaining = pairing.secondsLeft
                val clock = "${remaining / 60}:${(remaining % 60).toString().padStart(2, '0')}"
                timerLabel.text = tr("Код действует ещё $clock", "Code expires in $clock")
                if (remaining > 0) timerLabel.postDelayed(this, 1000)
            }
        })
    }

    private fun awaitComputer(pc: Pc, pairing: Pairing, content: View?) {
        task(pc.name.take(65), { desktop.confirmPairing(pairing) }, content) {
            pendingPair = null
            preferredPc = pc
            openDesktop()
        }
    }

    private fun clearPc() {
        updates.discard()
        if (tree == null) {
            party?.close(discard = true)
            party = null
            library?.close()
            library = null
        }
        preferredPc = null
        showHome()
    }

    private fun openDesktop() {
        closeDiscovery()
        task(tr("Открытие библиотеки", "Opening library"), {
            desktop.cached() ?: desktop.catalog(preferredPc)
        }) {
            accept(it, null)
            if (tree == null) updateCatalog()
        }
    }

    private fun watchPc() {
        closeDiscovery()
        discovery = desktop.discover({ pc ->
            if (desktop.libraryId == pc.libraryId && preferredPc?.address != pc.address) {
                preferredPc = pc
                updateCatalog()
            }
        }, {})
    }

    private val timer = Runnable { updateCatalog() }
    private fun schedule() {
        main.removeCallbacks(timer)
        if (active && browsing && tree == null && progress == null) {
            main.postDelayed(timer, if (party?.sourceOnline == false) 5_000L else 30_000L)
        }
    }

    // The catalog timer stops while the player is visible. Check only for queued
    // requests, using a separate cancellation scope that cannot touch the stream.
    private var probe: LanCalls? = null
    private val probeTimer = Runnable {
        probe = null
        party?.let { watchPlayback(it) }
    }

    private fun stopProbe() {
        main.removeCallbacks(probeTimer)
        probe?.cancel()
        probe = null
    }

    private fun watchPlayback(session: Party) {
        if (isDestroyed || isFinishing || !session.needsProbe || PlayerSession.party !== session) {
            stopProbe()
            return
        }
        if (probe != null) return
        val binding = desktop.connectedPc ?: return
        val calls = LanCalls()
        probe = calls
        work.execute {
            val error = runCatching { binding.checkCatalogAccess(calls) }.exceptionOrNull()
            main.post {
                if (probe !== calls) return@post
                if (party !== session || desktop.connectedPc !== binding || !session.needsProbe) {
                    stopProbe()
                    return@post
                }
                when (error) {
                    null -> session.sourceAvailable(true)
                    is LanOffline -> session.sourceAvailable(false)
                    is LanRevoked -> {
                        stopProbe()
                        // End guest access now. onResume handles revocation after
                        // the current local song, unless the library is already back.
                        session.end()
                        work.execute {
                            if (desktop.connectedPc === binding) desktop.forget()
                            main.post {
                                if (active && party === session && !desktop.paired) {
                                    clearPc()
                                    notice(message(error))
                                }
                            }
                        }
                        return@post
                    }
                }
                main.postDelayed(probeTimer, 10_000L)
            }
        }
    }

    private fun updateCatalog() {
        if (!active || !browsing || refreshRunning || progress != null) return
        if (updates.busy) {
            schedule()
            return
        }
        val folder = tree
        if (folder != null) {
            scan(folder, recursive)
            return
        }
        val id = sequence
        val pc = preferredPc
        refreshRunning = true
        work.execute {
            val result = runCatching { desktop.catalog(pc) }
            main.post {
                if (id != sequence || isDestroyed || isFinishing) return@post
                refreshRunning = false
                result.fold({ songs ->
                    publishSongs(songs, verified = true)
                    desktop.connectedPc?.let(updates::check)
                }, {
                    if (it is LanRevoked) {
                        clearPc()
                        notice(message(it))
                        return@post
                    }
                    if (pc != preferredPc) updateCatalog() else {
                        if (it is LanOffline) party?.sourceAvailable(false)
                        if (it is LanKeyChanged) {
                            val state = party?.state()
                            if (state?.status == "waiting_source") party?.interrupt(state.launch)
                        }
                        library?.status(if (it is LanOffline) waitingText() else message(it))
                    }
                })
                schedule()
            }
        }
    }

    private fun usbChosen(uri: Uri, folder: Boolean) {
        if (!folder) return play(null, uri)
        AlertDialog.Builder(this).setTitle(tr("Включить подпапки?", "Include subfolders?"))
            .setPositiveButton(tr("Да", "Yes")) { _, _ -> scan(uri, true) }
            .setNegativeButton(tr("Только папка", "This folder only")) { _, _ -> scan(uri, false) }.show()
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, permissions, results)
        usbPicker.returnedFromSettings(code)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (updates.installed(requestCode, resultCode)) return
        if (requestCode == PLAY) {
            // The next turn is dispatched only after the old decoder and file are released.
            return
        }
        usbPicker.result(requestCode, resultCode, data)
    }

    private fun scan(uri: Uri, recursive: Boolean) {
        val title = tr("Чтение папки", "Reading folder")
        task(title, {
            usb.scan(uri, recursive) { n -> main.post { progress?.setTitle("$title · $n") } }
        }) {
            this.recursive = recursive
            accept(it.songs, uri, it.rejected, it.skippedFolders)
        }
        scanningTree = uri
    }

    private fun accept(songs: List<Song>, folder: Uri?, missed: Int = 0, skippedFolders: Int = 0) {
        val session = party
        if (session != null && tree != folder) {
            val queue = session.state()
            if (session.server != null || queue.current != null || queue.waiting.isNotEmpty()) {
                confirm(tr("Сменить источник?", "Switch source?"),
                    tr("Старая очередь будет очищена, телефоны отключатся.",
                        "Changing the library clears the queue and disconnects phones."),
                    tr("Сменить", "Switch")) {
                    useCatalog(songs, folder, missed, skippedFolders)
                    if (folder == null) updateCatalog()
                }
                return
            }
        }
        useCatalog(songs, folder, missed, skippedFolders)
    }

    private fun useCatalog(songs: List<Song>, folder: Uri?, missed: Int, skippedFolders: Int) {
        if (library == null || tree != folder) {
            party?.close(discard = true)
            library?.close()
            tree = folder
            val session = Party(this, if (folder == null) desktop.libraryId else null, ::advance)
            party = session
            session.onEnd = {
                if (tree != null) {
                    session.close(discard = false)
                    party = null
                    library?.close()
                    library = null
                    tree = null
                    showHome()
                }
            }
            library = LibraryScreen(this, folder != null, ::showHome, ::updateCatalog, {
                if (it.available) order(session, it) else notice(tr("Песня недоступна", "Song unavailable"))
            }, { QueuePanel(this, session).show() })
        }
        if (!browsing) showSongs()
        publishSongs(songs, missed, skippedFolders)
    }

    private fun publishSongs(songs: List<Song>, missed: Int = 0, skippedFolders: Int = 0, verified: Boolean = false) {
        val session = party ?: return
        session.update(songs) {
            library?.update(songs, missed, skippedFolders)
            if (verified) session.sourceAvailable(true)
        }
    }

    private fun waitingText() = if (party?.state()?.status == "waiting_source")
        tr("Ожидание источника", "Waiting for source") else tr("Нет связи с ПК", "PC offline")

    private fun showSongs() {
        closeDiscovery()
        val screen = library ?: return
        home = false
        frame(screen.body)
        party?.returnToLibrary()
        if (tree == null) watchPc()
        schedule()
        main.post { advance() }
    }

    private fun advance() {
        val session = party ?: return
        watchPlayback(session)
        if (!active || isFinishing || isDestroyed || !browsing || progress != null ||
            updates.busy || PlayerSession.current != null) return
        session.enterLibrary()
        library?.showQr(session.invitation, session.server?.guests()?.size ?: 0)
        val state = session.state()
        if (!state.sourceOnline && state.status != "interrupted") library?.status(waitingText())
        if (state.status == "interrupted" && session.reviewPending) {
            session.consumeReview()
            QueuePanel(this, session).show()
        }
        if (state.status != "loading") return
        val entry = state.current ?: return
        val song = session.lookup(entry)
        if (song == null) {
            session.interrupt(state.launch)
            notice(tr("Песня недоступна или изменилась. Проверьте очередь.",
                "The song is unavailable or has changed. Check the queue."))
            return
        }
        session.panel?.dismiss()
        play(song, runId = state.launch)
    }

    private fun interrupted() {
        preparing?.let { party?.interrupt(it) }
        if (singleFile) party?.busy(false)
        preparing = null
        singleFile = false
    }

    private fun play(song: Song?, local: Uri? = null, runId: Long? = null) {
        val title = tr("Подготовка песни", "Preparing song")
        task(title, {
            when {
                local != null -> usb.prepare(local)
                song == null -> error("No song")
                song.uri.isNotEmpty() -> usb.prepare(Uri.parse(song.uri), song)
                else -> desktop.prepare(song) { percent -> main.post { progress?.setTitle("$title · $percent%") } }
            }
        }) { media ->
            if (!active || PlayerSession.current != null) {
                media.close()
                interrupted()
                return@task
            }
            preparing = null
            singleFile = false
            PlayerSession.open(media, party, runId)
            startActivityForResult(Intent(this, PlayerActivity::class.java), PLAY)
        }
        preparing = runId
        singleFile = local != null
        if (singleFile) party?.busy(true)
    }

    override fun onBackPressed() {
        if (home) super.onBackPressed() else showHome()
    }

    private companion object {
        const val PLAY = 12
    }
}
