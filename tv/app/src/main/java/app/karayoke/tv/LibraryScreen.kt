package app.karayoke.tv

import android.app.AlertDialog
import android.content.Context
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.*
import java.io.Closeable
import java.util.concurrent.Executors
import java.util.concurrent.Future

internal fun Context.column() = LinearLayout(this).apply {
    orientation = LinearLayout.VERTICAL
    setPadding(unit(53), unit(30), unit(53), unit(24))
}
internal fun Context.row() = LinearLayout(this).apply { gravity = Gravity.CENTER_VERTICAL }

internal class LibraryScreen(
    context: Context,
    usb: Boolean,
    sources: () -> Unit,
    refresh: (() -> Unit)?,
    play: (Song) -> Unit,
    queue: (() -> Unit)? = null
) : Closeable {
    val body = context.column()
    private val count = context.label("", 14, MUTED)
    private val empty = context.label(tr("Подготовка списка…", "Preparing list…"), 20, MUTED)
    private val search = EditText(context)
    private val list = ListView(context)
    private val songs = Songs(context)
    private val invitation = ImageView(context)
    private val phoneCount = context.label("", 14, MINT, true)
    private val guestCard = LinearLayout(context)
    private var lastInvite: Invitation? = null
    private val filters = Executors.newSingleThreadExecutor()
    private var pending: Future<*>? = null
    private var catalog: Catalog? = null
    private var rows: List<Song>? = null
    private var format: String? = null
    private var vocals = false
    private var latest = 0
    private var alert = ""

    init {
        with(context) {
            val header = row()
            header.put(control(if (refresh == null) tr("Назад", "Back") else tr("Источник", "Source"), sources), height = 40)
            header.put(label(if (!usb) tr("Библиотека ПК", "PC library") else tr("Папка USB", "USB folder"), 24, LIGHT, true), left = 16)
            count.gravity = Gravity.END or Gravity.CENTER_VERTICAL
            header.put(count, 0, MATCH, 1f, left = 10)
            if (refresh != null) header.put(control(tr("Обновить", "Refresh"), refresh), height = 40, left = 12)
            if (queue != null) header.put(control(tr("Очередь и QR", "Queue & QR"), queue), height = 40, left = 10)
            body.put(header, MATCH, 45)
            val tools = row()
            search.apply {
                hint = tr("Поиск по песне или исполнителю", "Search title or artist")
                setTextSize(TypedValue.COMPLEX_UNIT_PX, unit(18).toFloat())
                setTextColor(LIGHT)
                setHintTextColor(MUTED)
                background = shape(SURFACE, MINT)
                setPadding(unit(15), 0, unit(15), 0)
                setSingleLine()
                inputType = InputType.TYPE_CLASS_TEXT
                imeOptions = EditorInfo.IME_ACTION_SEARCH
                setOnFocusChangeListener { _, focused -> background = shape(SURFACE, if (focused) MINT else Color.TRANSPARENT) }
                fun focusResults(): Boolean {
                    getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(windowToken, 0)
                    return songs.count > 0 && list.requestFocus()
                }
                setOnEditorActionListener { _, _, _ ->
                    focusResults()
                    true
                }
                setOnKeyListener { _, code, event ->
                    if (code == KeyEvent.KEYCODE_DPAD_DOWN && event.action == KeyEvent.ACTION_DOWN && songs.count > 0) {
                        focusResults()
                    } else false
                }
                addTextChangedListener(object : TextWatcher {
                    override fun afterTextChanged(s: Editable?) = applySearch(false)
                    override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
                    override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
                })
            }
            tools.put(search, 0, 46, 1f)
            val formats = arrayOf(tr("Все форматы", "All formats"), "KYO", "MP4")
            val kind = control(formats.first()) {
                AlertDialog.Builder(context).setTitle(tr("Формат", "Format")).setItems(formats) { _, selected ->
                    format = listOf(null, "kyo", "mp4")[selected]
                    (tools.getChildAt(1) as TextView).text = formats[selected]
                    applySearch(false)
                }.show()
            }
            tools.put(kind, 150, 46, left = 10)
            fun vocalTitle() = (if (vocals) "✓  " else "") + tr("С вокалом", "Vocals")
            val voice = control(vocalTitle()) {
                vocals = !vocals
                (tools.getChildAt(2) as TextView).text = vocalTitle()
                applySearch(false)
            }
            tools.put(voice, 143, 46, left = 10)
            body.put(tools, MATCH, 52, top = 12)
            val content = FrameLayout(context)
            list.apply {
                divider = ColorDrawable(Color.TRANSPARENT)
                dividerHeight = unit(5)
                selector = ColorDrawable(Color.TRANSPARENT)
                adapter = songs
                setOnItemClickListener { _, _, i, _ -> play(songs.getItem(i)) }
            }
            empty.gravity = Gravity.CENTER
            content.addView(list, MATCH, MATCH)
            content.addView(empty, MATCH, MATCH)
            val results = row()
            results.gravity = Gravity.TOP
            results.put(content, 0, MATCH, 1f)
            guestCard.apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                background = shape(SURFACE)
                put(label(tr("Заказать песню", "Request a song"), 18, LIGHT, true), top = 17)
                put(invitation, 154, 154, top = 17)
                put(label(tr("Наведите камеру", "Scan with camera"), 15), top = 14)
                put(phoneCount, top = 9)
                visibility = View.GONE
            }
            results.put(guestCard, 199, 300, left = 15)
            body.put(results, MATCH, 0, 1f, top = 15)
            search.requestFocus()
        }
    }

    fun showQr(invite: Invitation?, phones: Int) {
        if (lastInvite !== invite) {
            lastInvite = invite
            guestCard.visibility = if (invite != null) View.VISIBLE else View.GONE
            invitation.display(invite, 154)
        }
        phoneCount.text = tr("Телефонов  ·  $phones", "Phones  ·  $phones")
    }

    fun status(text: String) {
        alert = text
        count.text = text.ifBlank { "${songs.count} / ${rows?.size ?: 0}" }
    }

    fun disconnected() {
        update(rows.orEmpty().map { it.copy(available = false) })
        status(tr("Накопитель отключён", "Drive disconnected"))
    }

    fun update(items: List<Song>, missed: Int = 0, skippedFolders: Int = 0) {
        status(when {
            skippedFolders > 0 && missed > 0 -> tr("Пропущено папок: $skippedFolders, файлов: $missed",
                "Skipped folders: $skippedFolders, files: $missed")
            skippedFolders > 0 -> tr("Пропущено папок: $skippedFolders", "Skipped folders: $skippedFolders")
            missed > 0 -> tr("Пропущено файлов: $missed", "Skipped files: $missed")
            else -> ""
        })
        if (rows === items) return
        rows = items
        catalog = null
        applySearch(true)
    }

    private fun applySearch(restore: Boolean) {
        val all = rows ?: return
        pending?.cancel(true)
        val request = ++latest
        val original = catalog
        val text = search.text.toString()
        val kind = format
        val voice = vocals
        val anchor = if (restore) (list.selectedItem as? Song)?.id else null
        val top = if (restore) list.selectedView?.top ?: 0 else 0
        pending = filters.submit {
            val index = original ?: Catalog(all)
            val hits = index.search(text, kind, voice)
            if (Thread.currentThread().isInterrupted) return@submit
            body.post {
                if (request != latest) return@post
                catalog = index
                songs.replace(hits)
                status(alert)
                empty.text = if (all.isEmpty()) tr("В библиотеке пока нет песен", "This library is empty")
                    else tr("Ничего не найдено", "No matches")
                empty.visibility = if (hits.isEmpty()) View.VISIBLE else View.GONE
                if (hits.isNotEmpty()) list.setSelectionFromTop(hits.indexOfFirst { it.id == anchor }.coerceAtLeast(0), top)
            }
        }
    }

    override fun close() {
        ++latest
        filters.shutdownNow()
    }
}
