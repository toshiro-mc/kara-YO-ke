package app.karayoke.tv

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import java.io.File
import java.io.IOException

class UpdateProvider : FileProvider()

/** The caller checks the download length and SHA-256, then verifies this private file off the UI thread. */
@Suppress("DEPRECATION")
internal object ApkInstaller {
    private const val APK = "application/vnd.android.package-archive"
    private const val FLAGS = PackageManager.GET_SIGNING_CERTIFICATES or PackageManager.GET_META_DATA

    private fun checkPath(context: Context, apk: File) {
        val valid = try {
            apk.isFile && apk.canonicalFile == File(context.cacheDir.canonicalFile, "tv-update/update.apk")
        } catch (_: IOException) {
            false
        }
        require(valid) {
            tr("Файл обновления недоступен.", "Update file unavailable.")
        }
    }

    // Require equality of the current signers, even on debug builds. An old key in the
    // certificate history alone does not authorize an update.
    private fun signers(info: PackageInfo) =
        info.signingInfo?.apkContentsSigners?.toSet().orEmpty()

    fun verify(context: Context, apk: File, update: TvUpdate) {
        checkPath(context, apk)
        val manager = context.packageManager
        val installed = manager.getPackageInfo(context.packageName, FLAGS)
        // Android 9 only calls collectCertificates for archives when GET_SIGNATURES
        // is set. Still compare current signers via SigningInfo on every version.
        val archiveFlags = FLAGS or PackageManager.GET_SIGNATURES
        val candidate = manager.getPackageArchiveInfo(apk.absolutePath, archiveFlags)
        val app = candidate?.applicationInfo
        require(candidate != null && app != null && candidate.packageName == context.packageName) {
            tr("Нужен APK приложения Kara-YO-ke для ТВ.", "Expected a Kara-YO-ke TV APK.")
        }
        require(candidate.splitNames.isNullOrEmpty() && app.splitNames.isNullOrEmpty() &&
            app.splitSourceDirs.isNullOrEmpty() && app.metaData?.getBoolean("com.android.vending.splits.required") != true) {
            tr("Нужен единый APK без дополнительных частей.", "A standalone APK without splits is required.")
        }
        require(candidate.longVersionCode == update.versionCode && candidate.versionName == update.versionName &&
            candidate.longVersionCode > installed.longVersionCode) {
            tr("Версия APK не соответствует обновлению.", "APK version does not match the update.")
        }
        require(app.minSdkVersion in 1..Build.VERSION.SDK_INT) {
            tr("Версия Android на ТВ не подходит для обновления.", "This update requires another Android version.")
        }
        val trusted = signers(installed)
        require(trusted.isNotEmpty() && signers(candidate) == trusted) {
            tr("Подпись APK отличается от установленного приложения.",
                "APK signature does not match the installed app.")
        }
    }

    fun allowed(context: Context): Boolean = try {
        context.packageManager.canRequestPackageInstalls()
    } catch (_: SecurityException) {
        false
    }

    // Resolve only system components. Never hand a grant to an arbitrary app registered for APKs.
    private fun launch(activity: Activity, requestCode: Int, vararg intents: Intent) {
        val flags = PackageManager.MATCH_DEFAULT_ONLY or PackageManager.MATCH_SYSTEM_ONLY
        for (intent in intents) {
            val handler = activity.packageManager.queryIntentActivities(intent, flags)
                .firstOrNull { it.activityInfo?.exported == true }?.activityInfo ?: continue
            intent.setClassName(handler.packageName, handler.name)
            activity.startActivityForResult(intent, requestCode)
            return
        }
        throw ActivityNotFoundException()
    }

    fun requestAccess(activity: Activity, requestCode: Int) {
        val pkg = Uri.fromParts("package", activity.packageName, null)
        launch(activity, requestCode, Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, pkg),
            Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES))
    }

    fun install(activity: Activity, apk: File, requestCode: Int) {
        checkPath(activity, apk)
        if (!allowed(activity)) throw SecurityException()
        val uri = FileProvider.getUriForFile(activity, activity.packageName + ".updates", apk)
        fun installer(action: String) = Intent(action).setDataAndType(uri, APK)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            .putExtra(Intent.EXTRA_RETURN_RESULT, true)
        launch(activity, requestCode, installer(Intent.ACTION_INSTALL_PACKAGE), installer(Intent.ACTION_VIEW))
    }
}
