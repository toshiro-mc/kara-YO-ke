@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)

package app.karayoke.tv

import android.content.ContentProvider
import android.content.ContentValues
import android.database.MatrixCursor
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import androidx.media3.datasource.DataSpec
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import java.io.InterruptedIOException

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class UsbSourceTest {
    @Test fun mp4SearchUsesTrackArtistThenAlbumArtistThenFilename() {
        val tags = mutableMapOf(
            MediaMetadataRetriever.METADATA_KEY_ARTIST to "Исполнитель",
            MediaMetadataRetriever.METADATA_KEY_ALBUMARTIST to "Группа",
        )
        fun artist() = mp4Artist("Из имени файла") { tags[it].orEmpty() }
        assertEquals("Исполнитель", artist())
        tags.remove(MediaMetadataRetriever.METADATA_KEY_ARTIST)
        assertEquals("Группа", artist())
        tags.clear()
        assertEquals("Из имени файла", artist())
    }

    @Test fun directBrowserFindsOnlySelectedFilesAndRechecksMountOnPlay() {
        val context = RuntimeEnvironment.getApplication()
        val root = File(context.cacheDir, "USB").canonicalFile.apply { mkdirs() }
        val folder = File(root, "Мои песни").apply { mkdir() }
        val file = File(folder, "Artist - Song.kyo")
        val data = TestKyo.pack()
        file.writeBytes(data)
        File(folder, "hidden.tmp.KYO").writeBytes(data)
        File(folder, "private.karaoke").apply { mkdir() }.resolve("secret.kyo").writeBytes(data)
        File(folder, ".hidden").apply { mkdir() }.resolve("secret.kyo").writeBytes(data)
        File(root, "Android").apply { mkdir() }
        var mounted = listOf(UsbDrive("Flash", root))
        val usb = UsbSource(context.contentResolver) { mounted }
        assertEquals(root, usb.page(null, true).entries.single().file)
        assertEquals(listOf(root, folder), usb.page(root, true).entries.map { it.file })
        assertEquals(root, usb.page(folder, true).parent)
        assertEquals(file, usb.page(folder, false).entries.single().file)
        assertTrue(usb.scan(Uri.fromFile(root), false) {}.songs.isEmpty())
        val song = usb.scan(Uri.fromFile(folder), false) {}.songs.single()
        assertEquals(song, usb.scan(Uri.fromFile(root), true) {}.songs.single())
        val uri = Uri.parse(song.uri)
        usb.prepare(uri, song).use { assertEquals("Artist", it.song.artist) }
        usb.prepare(uri).use { assertEquals(song, it.song) }
        assertArrayEquals(data, file.readBytes())
        val outside = File(context.cacheDir, "USB-other").apply { mkdir() }
        assertThrows(LocalError::class.java) { usb.scan(Uri.fromFile(outside), true) {} }
        val outsideSong = outside.resolve("song.kyo").apply { writeBytes(data) }
        assertThrows(LocalError::class.java) { usb.prepare(Uri.fromFile(outsideSong)).close() }
        mounted = emptyList()
        assertThrows(LocalError::class.java) { usb.prepare(uri, song).close() }
    }

    class Drive : ContentProvider() {
        val file by lazy { File(requireNotNull(context).cacheDir, "example.kyo") }
        val opened = mutableListOf<String>()
        var partial = false
        var revoked = false
        var revokeWhileScanning = false
        override fun onCreate() = true
        override fun getType(uri: Uri) = "application/octet-stream"

        override fun query(uri: Uri, projection: Array<out String>?, selection: String?,
                           selectionArgs: Array<out String>?, sortOrder: String?): MatrixCursor {
            val cursor = MatrixCursor(projection)
            when (DocumentsContract.getDocumentId(uri)) {
                "drive" -> {
                    if (revoked) throw SecurityException()
                    if (partial) {
                        cursor.addRow(arrayOf("restricted", "Private", Document.MIME_TYPE_DIR))
                        cursor.addRow(arrayOf("error", "Unavailable", Document.MIME_TYPE_DIR))
                        cursor.addRow(arrayOf("protected", "ANDROID", Document.MIME_TYPE_DIR))
                        cursor.addRow(arrayOf("deniedSong", "locked.kyo", getType(uri)))
                    }
                    cursor.addRow(arrayOf("folder", "Songs", Document.MIME_TYPE_DIR))
                    cursor.addRow(arrayOf("project", "work.karaoke", Document.MIME_TYPE_DIR))
                    cursor.addRow(arrayOf("temp", "example.part.kyo", getType(uri)))
                    cursor.addRow(arrayOf("other", "unrelated.mp3", "audio/mpeg"))
                }
                "restricted" -> {
                    if (revokeWhileScanning) revoked = true
                    throw SecurityException()
                }
                "error" -> cursor.extras = Bundle().apply { putString(DocumentsContract.EXTRA_ERROR, "missing") }
                "folder" -> {
                    cursor.addRow(arrayOf("drive", "Circular reference", Document.MIME_TYPE_DIR))
                    cursor.addRow(arrayOf("song", "Artist - Title.KYO", getType(uri)))
                }
                else -> error("Unexpected directory")
            }
            return cursor
        }

        override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
            check(mode == "r")
            if (DocumentsContract.getDocumentId(uri) == "deniedSong") throw SecurityException()
            opened += DocumentsContract.getDocumentId(uri)
            return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
        }
        override fun delete(uri: Uri, selection: String?, args: Array<out String>?) = error("Read only")
        override fun insert(uri: Uri, values: ContentValues?) = error("Read only")
        override fun update(uri: Uri, values: ContentValues?, selection: String?, args: Array<out String>?) = error("Read only")
    }

    @Test fun deniedChildrenDoNotHideReadableSongsOrMaskRevocation() {
        val drive = Robolectric.setupContentProvider(Drive::class.java, "test.partial")
        drive.file.writeBytes(TestKyo.pack())
        drive.partial = true
        val usb = UsbSource(drive.context!!.contentResolver)
        val tree = DocumentsContract.buildTreeDocumentUri("test.partial", "drive")
        val result = usb.scan(tree, true) {}
        assertEquals(2, result.skippedFolders)
        assertEquals(1, result.rejected)
        assertEquals("Artist - Title", result.songs.single().fileStem)
        assertEquals(listOf("song"), drive.opened)
        drive.revokeWhileScanning = true
        assertThrows(SecurityException::class.java) { usb.scan(tree, true) {} }
        assertThrows(SecurityException::class.java) { usb.scan(tree, false) {} }
    }

    @Test fun directScanSkipsOnlyUnreadableSubtreesAndChecksTheDriveAgain() {
        val context = RuntimeEnvironment.getApplication()
        val root = File(context.cacheDir, "USB").canonicalFile.apply { mkdirs() }
        val denied = File(root, "Denied").apply { mkdir() }
        val gone = File(root, "Gone").apply { mkdir() }
        val folder = File(root, "A/B").apply { mkdirs() }
        val track = File(folder, "Title.KYO").apply { writeBytes(TestKyo.pack()) }
        for (name in listOf("AndroiD", "System Volume Information", "\$RECYCLE.BIN")) {
            File(root, name).apply { mkdir() }.resolve("Ignored.kyo").writeBytes(TestKyo.pack())
        }
        val tree = Uri.fromFile(root)
        var mounted = listOf(UsbDrive("Flash", root))
        val usb = UsbSource(context.contentResolver) { mounted }
        val found = mutableListOf<File>()
        val skipped = usb.walkDisk(tree, true, list = { dir ->
            when (dir) {
                denied -> throw SecurityException()
                gone -> noDisk()
                else -> dir.visibleChildren()
            }
        }) { found.add(it) }
        assertEquals(2, skipped)
        assertEquals(listOf(track), found)
        assertThrows(SecurityException::class.java) {
            usb.walkDisk(tree, true, list = { throw SecurityException() }) {}
        }
        assertThrows(InterruptedIOException::class.java) {
            usb.walkDisk(tree, true, list = { dir ->
                if (dir == root) dir.visibleChildren() else throw InterruptedIOException()
            }) {}
        }
        assertThrows(LocalError::class.java) {
            usb.walkDisk(tree, true) { mounted = emptyList() }
        }
    }

    @Test fun folderSearchReadSeekAndRecheckVersion() {
        val drive = Robolectric.setupContentProvider(Drive::class.java, "test.usb")
        val data = TestKyo.pack()
        drive.file.writeBytes(data)
        val usb = UsbSource(drive.context!!.contentResolver)
        val tree = DocumentsContract.buildTreeDocumentUri("test.usb", "drive")
        assertTrue(usb.scan(tree, false) {}.songs.isEmpty())
        assertTrue(drive.opened.isEmpty())
        val index = usb.scan(tree, true) {}
        val song = Catalog(index.songs).search("artist test", null, false).single()
        assertEquals(listOf("song"), drive.opened)
        val uri = Uri.parse(song.uri)
        usb.prepare(uri, song).use { playable ->
            val audio = playable.kyo!!.audio(false).createDataSource()
            try {
                audio.open(DataSpec.Builder().setUri(uri).setPosition(28).setLength(8).build())
                val bytes = ByteArray(8)
                assertEquals(8, audio.read(bytes, 0, bytes.size))
                assertEquals("OpusHead", bytes.decodeToString())
                assertEquals(-1, audio.read(bytes, 0, bytes.size))
            } finally { audio.close() }
        }
        assertArrayEquals(data, drive.file.readBytes())
        val replacement = TestKyo.pack(second = 2200)
        assertEquals(data.size, replacement.size)
        drive.file.writeBytes(replacement)
        assertThrows(LocalError::class.java) { usb.prepare(uri, song).close() }
    }
}
