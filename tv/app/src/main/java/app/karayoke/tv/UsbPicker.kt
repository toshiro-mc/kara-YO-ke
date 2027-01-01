package app.karayoke.tv

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.Settings
import java.io.File

internal data class UsbEntry(val label: String, val file: File, val select: Boolean = false)
internal data class UsbPage(val title: String, val entries: List<UsbEntry>, val parent: File?)

internal fun UsbSource.page(location: File?, folder: Boolean): UsbPage {
    if (location == null) {
        return UsbPage(tr("Выберите накопитель", "Choose a drive"), drives().map {
            UsbEntry("${it.name}  ·  ${it.root.name}", it.root)
        }, null)
    }
    val drive = mounted(location)
    val root = location == drive.root
    val path = if (root) drive.name else drive.name + " / " + location.relativeTo(drive.root).path
    val directories = mutableListOf<File>()
    val tracks = mutableListOf<File>()
    for (child in location.visibleChildren()) {
        checkCancelled()
        if (usbDirectory(child)) directories.add(child)
        else if (!folder && usbSong(child)) tracks.add(child)
    }
    val entries = buildList {
        if (folder) add(UsbEntry(tr("Подключить эту папку", "Use this folder"), location, select = true))
        directories.sortedBy { it.name.lowercase() }.forEach { add(UsbEntry("›   " + it.name, it)) }
        tracks.sortedBy { it.name.lowercase() }.forEach { add(UsbEntry(it.name, it, select = true)) }
    }
    return UsbPage(path, entries, if (root) null else location.parentFile)
}

/** The system picker grants just one tree. TVs without it can opt into direct, read-only browsing. */
internal class UsbPicker(
    private val host: Activity,
    private val source: UsbSource,
    private val load: (String, () -> UsbPage, (UsbPage) -> Unit) -> Unit,
    private val chosen: (Uri, Boolean) -> Unit
) {
    private val cancel get() = tr("Отмена", "Cancel")
    private val title get() = tr("USB-накопитель", "USB drive")

    // A few TV builds have no mounted primary volume while USB is being attached.
    private fun allFiles() = Build.VERSION.SDK_INT >= 30 && try {
        Environment.isExternalStorageManager()
    } catch (_: IndexOutOfBoundsException) {
        false
    }

    // Google TV 11–12 may expose only the Files and media page. Permit a real
    // read attempt there. Scoped access alone can hide non-media files such as KYO.
    private fun canBrowse() = (Build.VERSION.SDK_INT <= 32 &&
        host.checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED) ||
        allFiles()

    fun show() {
        val system = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).resolveActivity(host.packageManager) != null
        val direct = canBrowse()
        val choices = mutableListOf(tr("Выбрать папку", "Choose folder"), tr("Открыть песню", "Open song"))
        if (system) choices += if (direct) tr("Системный выбор папки", "System folder picker")
            else tr("Обзор папок в приложении", "Browse folders in the app")
        val limited = direct && Build.VERSION.SDK_INT >= 30 && !allFiles()
        if (limited) choices += tr("Не видны файлы KYO?", "Missing KYO files?")
        AlertDialog.Builder(host).setTitle(title).setItems(choices.toTypedArray()) { _, index ->
            if (limited && index == choices.lastIndex) return@setItems requestAccess(true)
            when (index) {
                0 -> if (direct || !system) browse(true) else pickWithAndroid(true)
                1 -> if (direct || !system) browse(false) else pickWithAndroid(false)
                else -> if (direct) pickWithAndroid(true) else browse(true)
            }
        }.show()
    }

    private fun launch(intent: Intent, code: Int): Boolean = try {
        host.startActivityForResult(intent, code)
        true
    } catch (_: ActivityNotFoundException) {
        false
    } catch (_: SecurityException) {
        false
    }

    private fun pickWithAndroid(folder: Boolean) {
        val intent = Intent(if (folder) Intent.ACTION_OPEN_DOCUMENT_TREE else Intent.ACTION_OPEN_DOCUMENT).apply {
            if (!folder) { type = "*/*"; addCategory(Intent.CATEGORY_OPENABLE) }
            putExtra(Intent.EXTRA_LOCAL_ONLY, true)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        if (!launch(intent, if (folder) TREE else SONG)) browse(folder)
    }

    private fun requestAccess(folder: Boolean) {
        val request = if (folder) ACCESS_FOLDER else ACCESS_SONG
        val modern = Build.VERSION.SDK_INT >= 30
        val explanation = if (modern) tr(
            "Чтобы видеть KYO на USB, включите «Доступ ко всем файлам» или «Разрешения → Файлы и мультимедиа → Разрешить всегда». Android разрешит чтение и запись общих файлов на ТВ и дисках. Kara-YO-ke только читает выбранные песни и папки.",
            "To see KYO on USB, enable All files access or select Permissions → Files and media → Allow all the time. This allows reading and changing shared files on the TV and drives. Kara-YO-ke only reads the songs and folders you select."
        ) else tr(
            "Для обзора USB разрешите чтение файлов. Kara-YO-ke не изменяет песни на диске.",
            "Allow file reading to browse USB. Kara-YO-ke leaves your songs unchanged."
        )
        AlertDialog.Builder(host).setTitle(title).setMessage(explanation)
            .setPositiveButton(if (modern) tr("Настройки", "Settings") else tr("Далее", "Continue")) { _, _ ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val app = Uri.parse("package:" + host.packageName)
                    if (!launch(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, app), request) &&
                        !launch(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION), request) &&
                        !launch(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, app), request)) denied()
                } else {
                    host.requestPermissions(arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE), request)
                }
            }.setNegativeButton(cancel, null).show()
    }

    fun result(request: Int, result: Int, data: Intent?) {
        when (request) {
            TREE, SONG -> if (result == Activity.RESULT_OK) {
                val uri = data?.data?.takeIf { it.scheme == "content" } ?: return
                chosen(uri, request == TREE)
            }
            ACCESS_FOLDER, ACCESS_SONG -> returnedFromSettings(request)
        }
    }

    fun returnedFromSettings(request: Int) {
        if (request != ACCESS_FOLDER && request != ACCESS_SONG) return
        if (canBrowse()) browse(request == ACCESS_FOLDER) else denied()
    }

    private fun denied() {
        AlertDialog.Builder(host).setTitle(title).setMessage(tr(
            "Доступ к диску закрыт. Проверьте разрешения Kara-YO-ke в настройках ТВ. Если прошивка не поддерживает доступ к файлам, подключите диск к ПК и откройте его библиотеку.",
            "Drive access denied. Check Kara-YO-ke permissions in TV settings. If the TV does not support file access, connect the drive to your PC and use its library."
        )).setPositiveButton(android.R.string.ok, null).show()
    }

    private fun browse(folder: Boolean, location: File? = null) {
        if (!canBrowse()) return requestAccess(folder)
        load(title, { source.page(location, folder) }) { page ->
            val dialog = AlertDialog.Builder(host).setTitle(page.title)
            if (page.entries.isEmpty()) {
                if (location == null) {
                    dialog.setMessage(tr("Нет доступных дисков. Подключите USB как съёмный накопитель. Проверьте раздел «Хранилище» и разрешения Kara-YO-ke в настройках ТВ.",
                        "No drives available. Connect USB as removable storage. Check Storage and Kara-YO-ke permissions in TV settings."))
                        .setPositiveButton(tr("Обновить", "Refresh")) { _, _ -> browse(folder) }
                } else {
                    dialog.setMessage(tr("Нет песен или подпапок", "No songs or subfolders"))
                }
            } else {
                dialog.setItems(page.entries.map { it.label }.toTypedArray()) { _, index ->
                    val target = page.entries[index]
                    if (target.select) chosen(Uri.fromFile(target.file), folder) else browse(folder, target.file)
                }
            }
            if (location != null) {
                dialog.setOnCancelListener { browse(folder, page.parent) }
                    .setNegativeButton(tr("Назад", "Back")) { _, _ -> browse(folder, page.parent) }
            } else dialog.setNegativeButton(cancel, null)
            dialog.show()
        }
    }

    private companion object {
        const val TREE = 40
        const val SONG = 41
        const val ACCESS_FOLDER = 42
        const val ACCESS_SONG = 43
    }
}
