package app.karayoke.tv

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.ApplicationInfo
import android.content.pm.PackageInfo
import android.content.pm.ResolveInfo
import android.content.pm.Signature
import android.content.pm.SigningInfo
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import androidx.core.content.FileProvider
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.File

@Suppress("DEPRECATION")
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ApkInstallerTest {
    private val context = RuntimeEnvironment.getApplication()
    private val manager = shadowOf(context.packageManager)
    private val apk = File(context.cacheDir, "tv-update/update.apk")
    private val update = TvUpdate(3L, "0.3.0", 1, "0".repeat(64))
    private val installed = manager.getInternalMutablePackageInfo(context.packageName)
    private val candidate = PackageInfo()
    private val key = Signature(byteArrayOf(1))
    private val other = Signature(byteArrayOf(2))

    private fun signedBy(vararg keys: Signature) = SigningInfo().also {
        shadowOf(it).setSignatures(arrayOf(*keys))
    }

    @Before fun arrange() {
        apk.parentFile!!.mkdirs()
        apk.writeBytes(byteArrayOf(0))
        installed.longVersionCode = 2L
        installed.signingInfo = signedBy(key)
        candidate.packageName = context.packageName
        candidate.applicationInfo = ApplicationInfo().apply { minSdkVersion = 28 }
        candidate.longVersionCode = update.versionCode
        candidate.versionName = update.versionName
        candidate.signingInfo = signedBy(key)
        manager.setPackageArchiveInfo(apk.absolutePath, candidate)
    }

    private fun rejected(descriptor: TvUpdate = update) {
        assertThrows(IllegalArgumentException::class.java) { ApkInstaller.verify(context, apk, descriptor) }
    }

    @Test fun requiresSamePackageAndExactlyTheAdvertisedNewerVersion() {
        ApkInstaller.verify(context, apk, update)
        rejected(update.copy(versionCode = 4L))
        rejected(update.copy(versionName = "0.4.0"))
        installed.longVersionCode = 3L
        rejected()
        installed.longVersionCode = 4L
        rejected()
        installed.longVersionCode = 2L
        candidate.packageName = "other.app"
        rejected()
    }

    @Test fun checksCurrentSignersIncludingOnDebugBuilds() {
        candidate.signingInfo = null
        rejected()
        candidate.signingInfo = signedBy(other).also {
            shadowOf(it).setPastSigningCertificates(arrayOf(key, other))
        }
        rejected()
        candidate.signingInfo = signedBy(other, key)
        rejected()
        installed.signingInfo = signedBy(key, other)
        ApkInstaller.verify(context, apk, update)
        candidate.signingInfo = null
        installed.signingInfo = null
        rejected()
    }

    @Test fun requiresCompatibleStandaloneApkInPrivateUpdateFolder() {
        val outside = context.cacheDir.resolve("another.apk").apply { writeBytes(apk.readBytes()) }
        manager.setPackageArchiveInfo(outside.absolutePath, candidate)
        assertThrows(IllegalArgumentException::class.java) { ApkInstaller.verify(context, outside, update) }
        val app = candidate.applicationInfo!!
        app.minSdkVersion = 36
        rejected()
        app.minSdkVersion = 28
        candidate.splitNames = arrayOf("config.x86")
        rejected()
        candidate.splitNames = emptyArray()
        app.metaData = Bundle().apply { putBoolean("com.android.vending.splits.required", true) }
        rejected()
    }

    private fun handler(intent: Intent, system: Boolean = true) {
        manager.addResolveInfoForIntent(intent, ResolveInfo().apply {
            isDefault = true
            activityInfo = ActivityInfo().apply {
                name = "tv.installer.Main"
                packageName = "tv.installer"
                exported = true
                applicationInfo = ApplicationInfo().apply {
                    packageName = "tv.installer"
                    flags = ApplicationInfo.FLAG_INSTALLED
                    if (system) flags = flags or ApplicationInfo.FLAG_SYSTEM
                }
            }
        })
    }

    @Test fun requestsAccessSpecificallyForThisAppAndRechecksBeforeInstall() {
        Robolectric.buildActivity(Activity::class.java).setup().use {
            val activity = it.get()
            manager.setCanRequestPackageInstalls(false)
            assertFalse(ApkInstaller.allowed(activity))
            assertThrows(SecurityException::class.java) { ApkInstaller.install(activity, apk, 7) }
            val pkg = Uri.fromParts("package", context.packageName, null)
            handler(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, pkg))
            ApkInstaller.requestAccess(activity, 8)
            val sent = shadowOf(activity).nextStartedActivityForResult
            assertEquals(8, sent.requestCode)
            assertEquals(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, sent.intent.action)
            assertEquals(pkg, sent.intent.data)
        }
    }

    @Test fun handsOnlyATemporaryReadGrantToTheSystemInstaller() {
        Robolectric.buildActivity(Activity::class.java).setup().use {
            val activity = it.get()
            manager.setCanRequestPackageInstalls(true)
            // AndroidX caches roots by authority, while Robolectric uses a fresh
            // cache directory per test. Exercise both paths in the same context.
            val outside = context.cacheDir.resolve("another.apk").apply { writeBytes(apk.readBytes()) }
            assertThrows(IllegalArgumentException::class.java) {
                FileProvider.getUriForFile(context, context.packageName + ".updates", outside)
            }
            val uri = FileProvider.getUriForFile(activity, context.packageName + ".updates", apk)
            val type = "application/vnd.android.package-archive"
            handler(Intent(Intent.ACTION_VIEW).setDataAndType(uri, type), system = false)
            assertThrows(ActivityNotFoundException::class.java) { ApkInstaller.install(activity, apk, 7) }
            handler(Intent(Intent.ACTION_INSTALL_PACKAGE).setDataAndType(uri, type))
            ApkInstaller.install(activity, apk, 7)
            val sent = shadowOf(activity).nextStartedActivityForResult
            assertEquals(7, sent.requestCode)
            with(sent.intent) {
                assertEquals(Intent.ACTION_INSTALL_PACKAGE, action)
                assertEquals("tv.installer", component?.packageName)
                assertEquals("content", data?.scheme)
                assertEquals(uri, data)
                assertEquals(type, this.type)
                assertEquals(Intent.FLAG_GRANT_READ_URI_PERMISSION, flags)
                assertTrue(getBooleanExtra(Intent.EXTRA_RETURN_RESULT, false))
            }
        }
    }
}
