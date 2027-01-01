package app.karayoke.tv

import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.widget.*

internal fun Activity.order(party: Party, song: Song) {
    val result = party.append(song)
    val state = party.state()
    val message = when (result) {
        "participant_limit" -> tr("От ТВ уже ждут 10 песен", "10 TV requests are already waiting")
        "queue_full" -> tr("В очереди уже 100 песен", "100 songs are already waiting")
        null -> if (!state.sourceOnline) tr("Ожидание источника", "Waiting for source") else {
            val position = 1 + state.waiting.indexOfLast { it.owner == "tv" }
            if (position == 0) return
            tr("В очереди  ·  $position", "In queue  ·  $position")
        }
        else -> tr("Песня недоступна", "Song unavailable")
    }
    Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
}

/** D-pad controls for the owner. Phones never receive player controls. */
internal class QueuePanel(
    private val host: Activity,
    private val party: Party,
    private val skipPlaying: (() -> Unit)? = null
) {
    private val dialog = Dialog(host)
    private var child: Dialog? = null
    private val heading = host.label("", 23, LIGHT, true)
    private val now = host.label("", 16, MINT, true)
    private val details = host.label("", 14, MUTED)
    private val list = ListView(host)
    private var browser: LibraryScreen? = null
    private val empty = host.label(tr("Пока нет заявок", "No requests yet"), 18, MUTED)
    private val guests = host.control("") { manageGuests() }
    private val toggle = host.control("") { toggleAccess() }
    private val invites = host.control("") {
        if (party.invitation == null) party.showQr() else party.hideQr()
    }
    private val address = host.label("", 14, MUTED)
    private val code = host.label("", 20, MINT, true)
    private val clear = host.control(tr("Очистить ожидание", "Clear waiting list")) {
        confirm(tr("Снять все ожидающие заявки?", "Remove all waiting songs?")) { party.clearWaiting() }
    }
    private val skip = host.control(tr("Пропустить", "Skip")) {
        val run = party.state().launch
        confirm(tr("Пропустить текущую песню?", "Skip current song?")) {
            if (party.state().launch == run) {
                dismiss()
                if (skipPlaying != null) skipPlaying.invoke() else party.skip(run)
            }
        }
    }
    private val retry = host.control(tr("Продолжить", "Resume queue")) {
        dismiss()
        party.retry()
    }
    // Recycle only visible rows, even when ten guests fill the queue during playback.
    private val requests = object : BaseAdapter() {
        var rows: List<QueueEntry> = emptyList()
        override fun getCount() = rows.size
        override fun getItem(position: Int) = rows[position]
        override fun getItemId(position: Int) = position.toLong()
        override fun getView(position: Int, view: View?, parent: ViewGroup): View {
            val label = view as? TextView ?: host.label("", 16).apply {
                layoutParams = AbsListView.LayoutParams(MATCH, host.unit(42))
                setPadding(host.unit(10), 0, host.unit(10), 0)
            }
            val entry = rows[position]
            val title = when {
                party.lookup(entry) == null -> tr("Недоступно", "Unavailable") + " · " + entry.title
                !party.sourceOnline -> tr("Ожидание источника", "Waiting for source") + " · " + entry.title
                else -> entry.title
            }
            label.text = listOf(position + 1, entry.name, title).joinToString("    ·    ")
            return label
        }
    }

    fun show() = with(host) {
        if (party.panel != null || isFinishing || isDestroyed) return@with
        val root = row().apply {
            background = shape(INK, SURFACE, 20)
            setPadding(unit(26), unit(22), unit(26), unit(22))
        }
        val left = LinearLayout(host).apply { orientation = LinearLayout.VERTICAL }
        val controls = LinearLayout(host).apply { orientation = LinearLayout.VERTICAL }
        left.put(heading, MATCH, 38)
        left.put(now, MATCH, 26, top = 7)
        left.put(details, MATCH, 24)
        left.put(empty, MATCH, 40, top = 11)
        list.adapter = requests
        list.selector = shape(0xff183c3b.toInt(), MINT)
        list.setOnItemClickListener { _, _, index, _ ->
            val entry = requests.getItem(index)
            confirm(tr("Снять заявку", "Remove request") + " «" + entry.title + "»?") {
                party.removeWaiting(entry)
            }
        }
        left.put(list, MATCH, 0, 1f, top = 10)
        val actions = row()
        actions.put(retry, height = 40)
        actions.put(skip, height = 40, left = 6)
        if (skipPlaying != null) {
            actions.put(control(tr("Добавить песню", "Add song")) { browse() }, height = 40, left = 6)
        }
        actions.put(control(tr("Назад", "Back")) { dismiss() }, height = 40, left = 6)
        left.put(actions, MATCH, 40, top = 10)
        root.put(left, 0, MATCH, 1f)
        controls.put(label(tr("Телефоны", "Phones"), 18, LIGHT, true), MATCH, 36)
        controls.put(toggle, MATCH, 41, top = 5)
        controls.put(invites, MATCH, 41, top = 6)
        controls.put(guests, MATCH, 41, top = 6)
        controls.put(address, MATCH, 23, top = 9)
        controls.put(code, MATCH, 28)
        controls.put(View(host), MATCH, 0, 1f)
        controls.put(clear, MATCH, 41, top = 6)
        controls.put(control(tr("Завершить вечер", "End session")) {
            confirm(tr("Остановить песню, очистить очередь и отключить телефоны?",
                "Stop playback, clear all requests and disconnect phones?")) {
                dismiss()
                party.end()
                if (skipPlaying != null) host.finish()
            }
        }, MATCH, 41, top = 6)
        root.put(controls, 234, MATCH, left = 25)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        dialog.setContentView(root)
        dialog.window?.apply {
            setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            setLayout(unit(846), unit(454))
        }
        dialog.setOnDismissListener {
            child?.dismiss()
            if (party.panel === this@QueuePanel) party.panel = null
        }
        party.panel = this@QueuePanel
        refresh()
        dialog.show()
        (if (retry.visibility == View.VISIBLE) retry else if (party.server == null) toggle else invites).requestFocus()
    }

    private fun browse() {
        val songs = party.songs()
        val picker = Dialog(host, android.R.style.Theme_Material_NoActionBar_Fullscreen)
        val screen = LibraryScreen(host, songs.firstOrNull()?.uri?.isNotEmpty() == true,
            picker::dismiss, null, { host.order(party, it) })
        picker.setContentView(screen.body)
        browser = screen
        screen.showQr(party.invitation, party.server?.guests()?.size ?: 0)
        picker.setOnDismissListener { screen.close(); browser = null }
        child = picker
        picker.show()
        screen.update(songs)
    }

    fun dismiss() {
        child?.dismiss()
        dialog.dismiss()
        if (party.panel === this) party.panel = null
    }

    private fun confirm(message: String, action: () -> Unit) {
        child = AlertDialog.Builder(host).setMessage(message)
            .setPositiveButton(android.R.string.ok) { _, _ -> action() }
            .setNegativeButton(android.R.string.cancel, null).show()
    }

    private fun manageGuests() {
        val server = party.server ?: return
        val people = server.guests()
        if (people.isEmpty()) return
        child = AlertDialog.Builder(host).setTitle(tr("Отключить телефон", "Disconnect phone"))
            .setItems(people.map { it.name }.toTypedArray()) { _, i ->
                confirm(tr("Отключить", "Disconnect") + " " + people[i].name + "?") {
                    server.revoke(people[i].id)
                }
            }.show()
    }

    private fun toggleAccess() {
        if (party.opening) return
        if (party.server != null) {
            confirm(tr("Отключить телефоны и выключить автоматический доступ при запуске? Музыка и очередь сохранятся.",
                "Disconnect phones and turn off automatic access at launch? Playback and requests will continue.")) { party.disable() }
            return
        }
        confirm(tr(
            "Открыть доступ с телефонов? При следующих запусках QR появится автоматически. Участники увидят каталог и смогут приглашать других. Соединение не зашифровано. Используйте только доверенную сеть.",
            "Allow phone requests? The QR code will appear automatically on future launches. Guests can see the catalog and invite others. Traffic is unencrypted. Use only a trusted network."
        )) {
            party.enable { success ->
                if (!host.isDestroyed && !host.isFinishing) {
                    if (success) dismiss()
                    else {
                        refresh()
                        Toast.makeText(host, tr("Проверьте подключение ТВ к домашней сети",
                            "Check your TV's home network connection"), Toast.LENGTH_LONG).show()
                    }
                }
            }
        }
    }

    fun refresh() = with(host) {
        val state = party.state()
        val row = state.current
        val interrupted = state.status == "interrupted"
        val count = state.waiting.size
        heading.text = tr("Очередь  ·  $count", "Queue  ·  $count")
        now.text = when {
            interrupted -> tr("Остановлено", "Stopped")
            state.status == "waiting_source" || (!state.sourceOnline && row == null) ->
                tr("Ожидание источника", "Waiting for source")
            state.status == "paused" -> tr("Пауза", "Paused")
            row != null -> tr("Сейчас", "Now playing")
            else -> tr("Первая песня запустится сразу", "The first request starts automatically")
        }
        details.text = if (row != null) row.title + "   ·   " + row.name
            else tr("По одной песне от каждого по кругу", "One song per person in turn")
        fun View.visible(show: Boolean) { visibility = if (show) View.VISIBLE else View.GONE }
        retry.visible(interrupted)
        skip.visible(row != null)
        clear.visible(state.waiting.isNotEmpty())
        empty.visible(state.waiting.isEmpty())
        val hostServer = party.server
        val invite = party.invitation
        toggle.text = when {
            party.opening -> tr("Открываем…", "Starting…")
            hostServer == null -> tr("Открыть доступ", "Enable requests")
            else -> tr("Закрыть доступ", "Close access")
        }
        guests.visible(hostServer != null)
        val people = hostServer?.guests()?.size ?: 0
        browser?.showQr(invite, people)
        guests.text = tr("Участники  ·  $people", "Participants  ·  $people")
        invites.visible(hostServer != null)
        invites.text = if (invite != null) tr("Скрыть QR", "Hide QR") else tr("Показать QR", "Show QR")
        address.text = invite?.url?.substringBefore('#').orEmpty()
        code.text = invite?.code?.chunked(3)?.joinToString(" ").orEmpty()
        if (requests.rows != state.waiting) {
            val selection = (list.selectedItem as? QueueEntry)?.entryId
            requests.rows = state.waiting
            requests.notifyDataSetChanged()
            val index = requests.rows.indexOfFirst { it.entryId == selection }
            if (index >= 0) list.setSelection(index)
        } else {
            list.invalidateViews()
        }
    }
}
