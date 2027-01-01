package app.karayoke.tv

import android.app.Activity
import android.app.AlertDialog
import android.os.Handler
import android.os.Looper
import android.view.inputmethod.InputMethodManager
import android.widget.ProgressBar
import java.io.Closeable
import java.io.File
import java.util.concurrent.Executors

/** Main-thread owner of one update offer. It never uses the player's download queue. */
internal class UpdatePrompt(
    private val host: Activity,
    private val canOffer: (Binding) -> Boolean
) : Closeable {
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val apk by lazy { File(host.cacheDir, "tv-update/update.apk") }
    private var checked: String? = null
    private var calls: LanCalls? = null
    private var dialog: AlertDialog? = null
    private var waiting: Pair<Binding, TvUpdate>? = null
    private var installing = false

    val busy get() = dialog != null || waiting != null || installing

    fun cleanup() { worker.execute { apk.delete() } }

    fun check(source: Binding) {
        if (checked == source.deviceId || busy || calls != null || !canOffer(source)) return
        checked = source.deviceId
        val check = LanCalls()
        calls = check
        worker.execute {
            // An old or unreachable desktop must not interrupt karaoke.
            val update = runCatching { source.availableUpdate(check, BuildConfig.VERSION_CODE.toLong()) }.getOrNull()
            main.post {
                if (calls !== check) return@post
                calls = null
                if (update != null && canOffer(source) && host.hasWindowFocus()) offer(source, update)
            }
        }
    }

    private fun offer(source: Binding, update: TvUpdate) {
        val installed = BuildConfig.VERSION_NAME
        val version = update.versionName
        val mb = (update.sizeBytes + 1_048_575) / 1_048_576
        val details = tr(
            "Сейчас установлена версия $installed. Скачать обновление с привязанного ПК ($mb МБ)?",
            "Installed version $installed. Download the update from your paired PC ($mb MB)?"
        ) + if (ApkInstaller.allowed(host)) "" else tr(
            "\n\nПри первом обновлении разрешите установку из Kara-YO-ke в настройках ТВ и нажмите «Назад».",
            "\n\nFor the first update, allow installs from Kara-YO-ke in TV settings, then press Back."
        )
        host.currentFocus?.let {
            host.getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(it.windowToken, 0)
        }
        val prompt = AlertDialog.Builder(host)
            .setTitle(tr("Доступна версия $version", "Version $version available"))
            .setMessage(details)
            .setPositiveButton(tr("Обновить", "Update")) { _, _ -> prepare(source, update, download = true) }
            .setNegativeButton(tr("Позже", "Later"), null)
            .create()
        prompt.setOnDismissListener { if (dialog === prompt) dialog = null }
        dialog = prompt
        prompt.show()
        prompt.getButton(AlertDialog.BUTTON_POSITIVE).requestFocus()
    }

    private fun prepare(source: Binding, update: TvUpdate, download: Boolean) {
        if (!canOffer(source)) return discard()
        val operation = LanCalls()
        calls = operation
        val title = tr("Загрузка обновления", "Downloading update")
        val verifying = tr("Проверка обновления", "Verifying update")
        val bar = ProgressBar(host, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = !download
            max = 100
        }
        val progress = AlertDialog.Builder(host)
            .setTitle(if (download) title else verifying)
            .setView(bar)
            .setNegativeButton(tr("Отмена", "Cancel")) { d, _ -> d.cancel() }
            .setOnCancelListener { discard() }
            .show()
        dialog = progress
        worker.execute {
            val result = runCatching {
                if (download) source.downloadUpdate(operation, update, apk) { percent ->
                    main.post {
                        if (calls === operation) {
                            progress.setTitle(if (percent == 100) verifying else "$title · $percent%")
                            bar.progress = percent
                        }
                    }
                }
                operation.checkActive()
                ApkInstaller.verify(host, apk, update)
                operation.checkActive()
            }
            main.post {
                if (calls !== operation) return@post
                calls = null
                dialog = null
                progress.dismiss()
                if (!canOffer(source)) return@post discard()
                val error = result.exceptionOrNull()
                if (error != null) {
                    val reason = when (error) {
                        is LanException, is IllegalArgumentException -> error.message
                        else -> null
                    }
                    fail(reason ?: tr(
                        "Не удалось получить обновление. Проверьте подключение к ПК и свободное место на ТВ.",
                        "Update failed. Check your PC connection and free storage on the TV."
                    ))
                    return@post
                }
                try {
                    if (ApkInstaller.allowed(host)) {
                        installing = true
                        ApkInstaller.install(host, apk, INSTALL)
                    } else if (download) {
                        waiting = source to update
                        ApkInstaller.requestAccess(host, ACCESS)
                    } else discard()
                } catch (_: RuntimeException) {
                    installing = false
                    fail(tr("Не удалось открыть установщик. Проверьте разрешение на установку из Kara-YO-ke в настройках ТВ.",
                        "Cannot open the installer. Check the TV's permission to install from Kara-YO-ke."))
                }
            }
        }
    }

    // Settings can return RESULT_CANCELED even when permission was granted. Check
    // the actual permission after the Activity has resumed, then recheck the APK.
    fun resume() {
        val (source, update) = waiting ?: return
        waiting = null
        if (ApkInstaller.allowed(host)) prepare(source, update, download = false) else discard()
    }

    fun installed(request: Int, result: Int): Boolean {
        if (request == ACCESS) return true
        if (request != INSTALL) return false
        installing = false
        if (result == Activity.RESULT_OK || result == Activity.RESULT_CANCELED) discard()
        else fail(tr("Android не смог установить обновление.", "Android could not install this update."))
        return true
    }

    fun backgrounded() {
        if (!busy) {
            checked = null
            calls?.cancel()
            calls = null
        }
    }

    private fun fail(message: String) {
        discard()
        dialog = AlertDialog.Builder(host).setMessage(message).setPositiveButton(android.R.string.ok, null)
            .setOnDismissListener { if (dialog === it) dialog = null }.show()
    }

    fun discard() {
        calls?.cancel()
        calls = null
        waiting = null
        dialog?.dismiss()
        dialog = null
        if (!installing) cleanup()
    }

    override fun close() {
        discard()
        worker.shutdown()
    }

    private companion object {
        const val ACCESS = 50
        const val INSTALL = 51
    }
}
