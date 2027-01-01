package app.karayoke.tv

import android.net.Uri
import androidx.media3.datasource.DataSource
import java.io.Closeable
import java.io.File
import java.lang.ref.WeakReference
import java.text.Normalizer
import java.util.Locale

fun tr(ru: String, en: String): String = if (Locale.getDefault().language == "ru") ru else en

data class Song(
    val id: String,
    val title: String,
    val artist: String,
    val fileStem: String,
    val durationMs: Long,
    val format: String,
    val hasVocals: Boolean,
    val available: Boolean = true,
    val sizeBytes: Long = 0,
    val version: String = "",
    val instrumental: Int? = null,
    val original: Int? = null,
    val uri: String = "",
)

data class Word(val text: String, val startMs: Long, val endMs: Long, val lineEnd: Boolean)

class Playable(
    val song: Song,
    val uri: Uri,
    val kyo: Kyo? = null,
    val video: DataSource.Factory? = null,
    private val source: Closeable? = null,
    private val temporary: File? = null,
) : Closeable {
    override fun close() {
        try {
            source?.close()
        } finally {
            temporary?.delete()
        }
    }
}

// One open descriptor belongs to the player. Never serialize a URI grant or a media token.
object PlayerSession {
    private var queueRef: WeakReference<Party>? = null
    internal val party get() = queueRef?.get()
    internal var launch: Long? = null
        private set
    @Volatile var current: Playable? = null
        private set

    @Synchronized fun open(media: Playable) {
        clear()
        current = media
    }

    @Synchronized internal fun open(media: Playable, queue: Party?, runId: Long?) {
        open(media)
        queueRef = queue?.let { WeakReference(it) }
        launch = runId
    }

    @Synchronized fun clear() {
        queueRef = null
        launch = null
        val media = current
        current = null
        runCatching { media?.close() }
    }
}

private val separators = Regex("[\\p{P}\\s]+")
private fun searchKey(text: String): String =
    Normalizer.normalize(text, Normalizer.Form.NFC).lowercase(Locale.ROOT)
        .replace('ё', 'е').replace(separators, " ").trim()

// Query words match independently and in any order. Keep only the extra terms,
// never a parent directory, extension or the original filename field.
internal fun Song.searchHints(artistKey: String = searchKey(artist), titleKey: String = searchKey(title)): String =
    searchKey(fileStem.substringAfterLast('/').substringAfterLast('\\'))
        .split(' ').filter { it.isNotEmpty() && it !in artistKey && it !in titleKey }
        .distinct().sorted().joinToString(" ")

class Catalog(songs: List<Song>) {
    private class Row(val song: Song) {
        val artist = searchKey(song.artist)
        val title = searchKey(song.title)
        val id = song.publicId()
        val key = "$artist $title " + song.searchHints(artist, title)
    }

    private val rows = songs.map(::Row).sortedWith(compareBy({ it.artist }, { it.title }, { it.id }))
    fun search(query: String, format: String?, vocals: Boolean): List<Song> {
        val words = searchKey(query).split(' ')
        return rows.mapNotNull { row ->
            row.song.takeIf { (format == null || format == it.format) &&
                (!vocals || it.hasVocals) && words.all(row.key::contains) }
        }
    }
}
