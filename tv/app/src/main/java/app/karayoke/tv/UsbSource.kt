@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.content.ContentResolver
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.OpenableColumns
import androidx.media3.datasource.DataSource
import java.io.FileInputStream
import java.io.IOException
import java.io.InterruptedIOException
import java.nio.ByteOrder
import java.util.ArrayDeque

class LocalError(ru: String, en: String) : IOException(tr(ru, en))

internal fun noDisk(): Nothing = throw LocalError(
    "Папка недоступна. Подключите накопитель и выберите папку заново.",
    "Folder unavailable. Reconnect the drive and select the folder again."
)
private fun unsupported(): Nothing = throw LocalError(
    "Нужен доступ к файлу KYO или MP4 с перемоткой.",
    "Choose a seekable KYO or MP4 file."
)

// A USB volume can contain inaccessible system directories even when the user
// has read access to the selected folder. Never suppress errors on that folder.
internal inline fun <T : Any> readUsbFolder(root: Boolean, read: () -> T): T? {
    try {
        return read()
    } catch (e: Exception) {
        checkCancelled()
        if (root || e is InterruptedIOException || e !is IOException && e !is SecurityException) throw e
        return null
    }
}

// Match the desktop catalog when an export includes album_artist but omits artist.
internal fun mp4Artist(fallback: String, tag: (Int) -> String): String =
    tag(MediaMetadataRetriever.METADATA_KEY_ARTIST)
        .ifBlank { tag(MediaMetadataRetriever.METADATA_KEY_ALBUMARTIST) }
        .ifBlank { fallback }

// Read just the ISO BMFF headers. Arbitrary language tracks never activate the vocal switch.
internal fun audioRoles(file: ReadAt): Pair<Int, Int>? {
    var budget = 8192
    val route = arrayOf("moov", "trak", "mdia", "hdlr")
    val labels = mutableListOf<String>()
    fun visit(start: Long, end: Long, depth: Int) {
        var at = start
        while (at + 8 <= end) {
            require(--budget > 0)
            val h = file.block(at, 8).order(ByteOrder.BIG_ENDIAN)
            val size = h.int.toLong() and 0xffffffffL
            val type = h.array().copyOfRange(4, 8).decodeToString()
            val length = when (size) {
                0L -> end - at
                1L -> file.block(at + 8, 8).order(ByteOrder.BIG_ENDIAN).long
                else -> size
            }
            val header = if (size == 1L) 16 else 8
            require(length in header.toLong()..end - at)
            val data = at + header
            if (type == route[depth]) {
                if (depth < 3) visit(data, at + length, depth + 1)
                else if (length - header >= 24) {
                    val bytes = file.block(data, minOf(256L, length - header).toInt()).array()
                    if (bytes.decodeToString(8, 12) == "soun") {
                        labels += bytes.decodeToString(24).trimEnd('\u0000')
                    }
                }
            }
            at += length
        }
    }
    visit(0, file.size, 0)
    val backing = labels.indices.singleOrNull { labels[it] == "KYO Instrumental" } ?: return null
    val vocals = labels.indices.singleOrNull { labels[it] == "KYO Original" } ?: return null
    return backing to vocals
}

private val incompleteFile = Regex("""\.(part|tmp|temp)\.(kyo|mp4)$""", RegexOption.IGNORE_CASE)

internal fun supportedSongName(name: String): Boolean =
    (name.endsWith(".kyo", true) || name.endsWith(".mp4", true)) && !incompleteFile.containsMatchIn(name)

internal class UsbSource(
    private val resolver: ContentResolver,
    val drives: () -> List<UsbDrive> = { emptyList() }
) {
    data class Scan(val songs: List<Song>, val rejected: Int, val skippedFolders: Int)
    private fun openDocument(uri: Uri): FileInputStream {
        require(uri.scheme == ContentResolver.SCHEME_CONTENT)
        val fd = resolver.openFileDescriptor(uri, "r") ?: noDisk()
        return ParcelFileDescriptor.AutoCloseInputStream(fd)
    }

    fun scan(tree: Uri, recursive: Boolean, progress: (Int) -> Unit): Scan {
        val songs = mutableListOf<Song>()
        var rejected = 0
        fun read(uri: Uri, name: String, open: () -> FileInputStream) {
            try {
                open().use { songs += inspect(uri, it, name) }
            } catch (e: Exception) {
                checkCancelled()
                if (e is InterruptedIOException || e is android.os.OperationCanceledException) throw e
                rejected++
            }
            if ((songs.size + rejected) % 20 == 0) progress(songs.size)
        }
        val skipped = if (tree.scheme == ContentResolver.SCHEME_FILE) {
            walkDisk(tree, recursive) { file ->
                read(Uri.fromFile(file), file.name) { file.inputStream() }
            }
        } else {
            val missed = walkDocuments(tree, recursive) { uri, name ->
                read(uri, name) { openDocument(uri) }
            }
            if (missed > 0 || rejected > 0) {
                // Distinguish an individual refusal from loss of the whole grant.
                documents(tree, DocumentsContract.getTreeDocumentId(tree), probe = true)
            }
            missed
        }
        checkCancelled()
        if (songs.isEmpty() && rejected != 0) unsupported()
        return Scan(songs, rejected, skipped)
    }

    private data class Entry(val id: String, val name: String, val directory: Boolean)

    private fun documents(tree: Uri, parent: String, probe: Boolean = false): List<Entry> {
        val fields = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE)
        val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, parent)
        val cursor = resolver.query(children, fields, null, null, null) ?: noDisk()
        return cursor.use {
            val entries = mutableListOf<Entry>()
            val idColumn = it.getColumnIndexOrThrow(fields[0])
            val nameColumn = it.getColumnIndexOrThrow(fields[1])
            val mimeColumn = it.getColumnIndexOrThrow(fields[2])
            while (it.moveToNext()) {
                checkCancelled()
                if (probe) break
                val id = it.getString(idColumn) ?: continue
                val name = it.getString(nameColumn) ?: continue
                if (name.startsWith('.') || name.startsWith('~')) continue
                val directory = it.getString(mimeColumn) == Document.MIME_TYPE_DIR
                val supported = if (directory) usbDirectoryName(name) else supportedSongName(name)
                if (supported) entries.add(Entry(id, name, directory))
            }
            if (it.extras.getBoolean(DocumentsContract.EXTRA_LOADING) ||
                it.extras.containsKey(DocumentsContract.EXTRA_ERROR)) throw LocalError(
                    "Не удалось получить содержимое папки. Повторите чтение.",
                    "Could not list this folder. Try again."
                )
            entries
        }
    }

    private fun walkDocuments(tree: Uri, recursive: Boolean, song: (Uri, String) -> Unit): Int {
        require(tree.scheme == ContentResolver.SCHEME_CONTENT)
        val root = DocumentsContract.getTreeDocumentId(tree)
        val folders = ArrayDeque<String>()
        val seen = hashSetOf(root)
        var skipped = 0
        folders.add(root)
        while (folders.isNotEmpty()) {
            checkCancelled()
            val parent = folders.removeFirst()
            val entries = readUsbFolder(parent == root) { documents(tree, parent) }
            if (entries == null) {
                skipped++
                continue
            }
            for ((id, name, directory) in entries) {
                checkCancelled()
                if (!seen.add(id)) continue
                if (directory) {
                    if (recursive) folders.add(id)
                } else song(DocumentsContract.buildDocumentUriUsingTree(tree, id), name)
            }
        }
        return skipped
    }

    private fun inspect(uri: Uri, input: FileInputStream, name: String, kyo: Kyo? = null): Song {
        val file = Descriptor(input)
        if (file.size < 12) unsupported()
        val stem = name.substringBeforeLast('.').take(512)
        val fallbackTitle = stem.substringAfter(" - ").trim().ifBlank { stem }
        val fallbackArtist = stem.substringBefore(" - ", "").trim()
        val id = uri.toString()
        val header = file.block(0, 12)
        if (header.getInt(0) == 0x04034b50) {
            val info = kyo ?: Kyo.read(file, metadataOnly = true)
            return Song(id, info.title.ifBlank { fallbackTitle }, info.artist.ifBlank { fallbackArtist },
                stem, info.durationMs + info.padMs,
                "kyo", info.hasOriginal, sizeBytes = file.size, version = info.version, uri = id)
        }
        if (header.array().decodeToString(4, 8) != "ftyp") unsupported()
        val tags = MediaMetadataRetriever()
        try {
            tags.setDataSource(input.fd)
            fun tag(key: Int) = tags.extractMetadata(key).orEmpty().trim().take(512)
            val duration = tag(MediaMetadataRetriever.METADATA_KEY_DURATION).toLong()
            require(duration > 0 && tag(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO) == "yes" &&
                tag(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == "yes")
            val title = tag(MediaMetadataRetriever.METADATA_KEY_TITLE).ifBlank { fallbackTitle }
            val artist = mp4Artist(fallbackArtist, ::tag)
            val roles = audioRoles(file)
            val stat = android.system.Os.fstat(input.fd)
            val modified = "${stat.st_dev}-${stat.st_ino}-${stat.st_mtim.tv_sec}-${stat.st_mtim.tv_nsec}"
            return Song(id, title, artist, stem, duration, "mp4", roles != null, sizeBytes = file.size,
                version = "$modified-$duration", instrumental = roles?.first, original = roles?.second, uri = id)
        } finally {
            tags.release()
        }
    }

    fun prepare(uri: Uri, expected: Song? = null): Playable {
        val disk = if (uri.scheme == ContentResolver.SCHEME_FILE) directFile(uri) else null
        if (disk != null && !usbSong(disk)) unsupported()
        val name = disk?.name ?: expected?.fileStem?.plus("." + expected.format) ?: resolver.query(
            uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null
        )?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "Karaoke"
        val stream = disk?.inputStream() ?: openDocument(uri)
        try {
            val file = Descriptor(stream)
            val kyo = if (file.size >= 4 && file.block(0, 4).getInt(0) == 0x04034b50) Kyo.read(file) else null
            val song = inspect(uri, stream, name, kyo)
            if (expected != null && song != expected) {
                throw LocalError("Файл изменился. Обновите папку.", "File changed. Refresh this folder.")
            }
            val video = if (kyo == null) DataSource.Factory { FileSlice(file, 0, file.size) } else null
            return Playable(song, uri, kyo, video, stream)
        } catch (error: Throwable) {
            stream.close()
            throw error
        }
    }
}

internal fun DesktopSource.prepare(song: Song, progress: (Int) -> Unit): Playable {
    if (song.format == "mp4") return Playable(song, Uri.parse("kyo://lan/video.mp4"), video = media(song))
    val packageFile = download(song, progress)
    try {
        val input = packageFile.inputStream()
        try {
            val kyo = Kyo.read(Descriptor(input))
            require(song.durationMs == kyo.durationMs + kyo.padMs && song.hasVocals == kyo.hasOriginal)
            return Playable(song, Uri.parse("kyo://lan/audio.ogg"), kyo, source = input, temporary = packageFile)
        } catch (error: Throwable) {
            input.close()
            throw error
        }
    } catch (error: Throwable) {
        packageFile.delete()
        throw error
    }
}
