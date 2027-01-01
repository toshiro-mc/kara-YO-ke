package app.karayoke.tv

import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.storage.StorageManager
import android.os.storage.StorageVolume
import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption

internal data class UsbDrive(val name: String, val root: File)

internal fun removableDrives(context: Context): List<UsbDrive> {
    val manager = context.getSystemService(StorageManager::class.java) ?: return emptyList()
    return manager.storageVolumes.mapNotNull { volume ->
        if (!volume.isRemovable ||
            (volume.state != Environment.MEDIA_MOUNTED && volume.state != Environment.MEDIA_MOUNTED_READ_ONLY)
        ) return@mapNotNull null
        val directory = if (Build.VERSION.SDK_INT >= 30) volume.directory else legacyRoot(manager, volume)
        val root = directory?.canonicalFile?.takeIf { it.isDirectory } ?: return@mapNotNull null
        UsbDrive(volume.getDescription(context), root)
    }.distinctBy { it.root }
}

// StorageVolume.directory is public from API 30. On older TVs verify the volume for
// each candidate instead of deriving roots from app-specific directories (which writes to USB).
private fun legacyRoot(manager: StorageManager, volume: StorageVolume): File? {
    val storage = File("/storage")
    val uuid = volume.uuid
    val known = uuid?.takeIf { it != "." && it != ".." && '/' !in it }?.let { File(storage, it) }
    return (listOfNotNull(known) + storage.listFiles().orEmpty()).firstOrNull {
        it.isDirectory && manager.getStorageVolume(it) == volume
    }
}

internal fun usbDirectoryName(name: String): Boolean =
    !name.equals("Android", true) && !name.equals("System Volume Information", true) &&
        !name.equals("\$RECYCLE.BIN", true) && !name.endsWith(".karaoke", true)

internal fun usbDirectory(file: File): Boolean =
    usbDirectoryName(file.name) &&
        Files.isDirectory(file.toPath(), LinkOption.NOFOLLOW_LINKS)

internal fun usbSong(file: File): Boolean =
    supportedSongName(file.name) && Files.isRegularFile(file.toPath(), LinkOption.NOFOLLOW_LINKS)

// Only internally selected file URIs reach this path. Resolve the volume again on open,
// even if Android did not send a broadcast when the previous drive was unplugged.
internal fun UsbSource.mounted(path: File): UsbDrive {
    val actual = path.canonicalFile
    if (path.absoluteFile != actual || !actual.exists()) noDisk()
    return drives().firstOrNull { actual.startsWith(it.root) } ?: noDisk()
}

internal fun UsbSource.directFile(uri: Uri): File {
    val file = File(uri.path ?: noDisk())
    mounted(file)
    return file
}

internal fun File.visibleChildren(): Array<File> {
    if (absoluteFile != canonicalFile) noDisk()
    return listFiles { _, name -> !name.startsWith('.') && !name.startsWith('~') } ?: throw LocalError(
        "Не удалось прочитать папку. Проверьте доступ к ней на накопителе.",
        "Cannot read this folder. Check access to it on the drive."
    )
}

internal fun UsbSource.walkDisk(
    tree: Uri, recursive: Boolean, list: (File) -> Array<File> = File::visibleChildren, song: (File) -> Unit
): Int {
    val selected = directFile(tree)
    val folders = ArrayDeque<File>()
    folders.add(selected)
    var skipped = 0
    while (folders.isNotEmpty()) {
        checkCancelled()
        val folder = folders.removeFirst()
        val entries = readUsbFolder(folder == selected) { list(folder) }
        if (entries == null) {
            skipped++
            continue
        }
        for (file in entries) {
            checkCancelled()
            val isSong = try {
                if (recursive && usbDirectory(file)) {
                    folders.add(file)
                    continue
                }
                usbSong(file)
            } catch (_: SecurityException) {
                skipped++
                continue
            }
            if (isSong) song(file)
        }
    }
    checkCancelled()
    mounted(selected)
    if (!selected.isDirectory || !selected.canRead()) noDisk()
    if (skipped > 0) list(selected) // A revoked root must not look like a partial success.
    return skipped
}
