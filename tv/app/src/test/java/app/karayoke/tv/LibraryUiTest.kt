package app.karayoke.tv

import android.app.AlertDialog
import android.app.AppOpsManager
import android.content.ComponentName
import android.content.Intent
import android.content.pm.ResolveInfo
import android.os.Environment
import android.os.Looper
import android.os.Process
import android.os.storage.StorageManager
import android.provider.Settings
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.ListView
import android.widget.TextView
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowAlertDialog
import org.robolectric.shadows.ShadowEnvironment
import org.robolectric.shadows.StorageVolumeBuilder
import java.io.File
import java.time.Duration

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "ru-rRU-w1280dp-h720dp-land-television-mdpi")
class LibraryUiTest {
    private val ui get() = shadowOf(Looper.getMainLooper())

    private fun View.allViews(): Sequence<View> = sequence {
        yield(this@allViews)
        if (this@allViews is ViewGroup) {
            for (i in 0 until childCount) yieldAll(getChildAt(i).allViews())
        }
    }

    private fun MainActivity.key(code: Int) {
        val handled = dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, code))
        // dispatchKeyEvent bypasses ViewRootImpl's fallback focus navigation.
        if (!handled && code == KeyEvent.KEYCODE_DPAD_RIGHT) {
            window.decorView.findFocus()?.focusSearch(View.FOCUS_RIGHT)?.requestFocus()
        }
        dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, code))
        ui.idleFor(Duration.ofMillis(120))
    }

    private fun waitFor(condition: () -> Boolean) {
        repeat(200) {
            ui.idle()
            if (condition()) return
            Thread.sleep(10)
        }
        fail("Library did not update")
    }

    @Suppress("DEPRECATION")
    @Test fun remoteSelectsUsbAndOpensLocalOnlyFolderPicker() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val pm = shadowOf(activity.packageManager)
            pm.addResolveInfoForIntent(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE), ResolveInfo().apply {
                activityInfo = pm.addActivityIfNotPresent(ComponentName("test.saf", "test.saf.Picker"))
                isDefault = true
            })
            ui.idle()
            val tiles = activity.window.decorView.allViews().filterIsInstance<SourceTile>().toList()
            assertEquals(2, tiles.size)
            assertTrue(tiles.first().isFocused)
            activity.key(KeyEvent.KEYCODE_DPAD_RIGHT)
            assertTrue(tiles.last().isFocused)
            activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
            val dialog = ShadowAlertDialog.getLatestAlertDialog()
            assertTrue(dialog.isShowing)
            shadowOf(dialog).clickOnItem(0)
            ui.idle()
            val picker = shadowOf(activity).nextStartedActivityForResult.intent
            assertEquals(Intent.ACTION_OPEN_DOCUMENT_TREE, picker.action)
            assertTrue(picker.getBooleanExtra(Intent.EXTRA_LOCAL_ONLY, false))
            assertEquals(0, picker.flags and Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
        }
    }

    @Test fun tvWithoutTreePickerOffersDirectAccessOnlyAfterConsent() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            ui.idle()
            activity.key(KeyEvent.KEYCODE_DPAD_RIGHT)
            activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
            shadowOf(ShadowAlertDialog.getLatestAlertDialog()).clickOnItem(0)
            ui.idle()
            val consent = ShadowAlertDialog.getLatestAlertDialog()
            assertTrue(shadowOf(consent).message.contains("Доступ ко всем файлам"))
            assertNull(shadowOf(activity).nextStartedActivityForResult)
            consent.getButton(AlertDialog.BUTTON_POSITIVE).performClick()
            ui.idle()
            val settings = shadowOf(activity).nextStartedActivityForResult.intent
            assertEquals(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, settings.action)
            assertEquals("package:" + activity.packageName, settings.dataString)
        }
    }

    @Test fun tvWithoutTreePickerCanBrowseMountedUsbAndConnectFolder() = connectUsb(false)

    @Test fun tvWithoutTreePickerCanSearchNestedFolders() = connectUsb(true)

    private fun connectUsb(recursive: Boolean) {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val usb = File(activity.cacheDir, "USB").apply { mkdir() }
            val folder = File(usb, "Concerts").apply { mkdir() }
            File(folder, "Example.kyo").writeBytes(TestKyo.pack())
            File(folder, "Songs/Live").apply { mkdirs() }.resolve("Nested.kyo").writeBytes(TestKyo.pack())
            File(folder, "Android/data").apply { mkdirs() }.resolve("Ignored.kyo").writeBytes(TestKyo.pack())
            ShadowEnvironment.addExternalDir("primary")
            val storage = shadowOf(activity.getSystemService(StorageManager::class.java)!!)
            storage.addStorageVolume(StorageVolumeBuilder("usb", usb, "Flash", Process.myUserHandle(),
                Environment.MEDIA_MOUNTED_READ_ONLY).setIsRemovable(true).setIsPrimary(false).build())
            shadowOf(activity.getSystemService(AppOpsManager::class.java)!!).setMode(
                "android:manage_external_storage", activity.applicationInfo.uid, activity.packageName,
                AppOpsManager.MODE_ALLOWED
            )
            assertTrue(Environment.isExternalStorageManager())
            assertEquals(usb.canonicalFile, removableDrives(activity).single().root)
            ui.idle()
            activity.key(KeyEvent.KEYCODE_DPAD_RIGHT)
            activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
            fun choose(text: String) {
                var index = -1
                waitFor {
                    val dialog = ShadowAlertDialog.getLatestAlertDialog()
                    // The disk scan shows a progress dialog with no ListView.
                    val adapter = dialog.listView?.adapter ?: return@waitFor false
                    index = (0 until adapter.count).firstOrNull { adapter.getItem(it).toString().contains(text) } ?: -1
                    dialog.isShowing && index >= 0
                }
                shadowOf(ShadowAlertDialog.getLatestAlertDialog()).clickOnItem(index)
                ui.idle()
            }
            choose("Выбрать папку")
            choose("Flash")
            choose("Concerts")
            choose("Подключить эту папку")
            val button = if (recursive) AlertDialog.BUTTON_POSITIVE else AlertDialog.BUTTON_NEGATIVE
            ShadowAlertDialog.getLatestAlertDialog().getButton(button).performClick()
            val expected = if (recursive) 2 else 1
            waitFor { activity.window.decorView.allViews().filterIsInstance<ListView>().any { it.count == expected } }
            if (recursive) {
                activity.window.decorView.allViews().filterIsInstance<EditText>().single().setText("Nested")
                waitFor { activity.window.decorView.allViews().filterIsInstance<ListView>().any { it.count == 1 } }
            }
            assertNull(shadowOf(activity).nextStartedActivityForResult)
        }
    }

    @Test fun computerOpensDiscoveryAndOffersManualAddress() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            ui.idle()
            activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
            val address = activity.window.decorView.findFocus() as TextView
            assertEquals("Ввести адрес", address.text.toString())
            activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
            val dialog = ShadowAlertDialog.getLatestAlertDialog()
            assertTrue(dialog.window!!.decorView.findFocus() is EditText)
            dialog.cancel()
            ui.idle()
            activity.key(KeyEvent.KEYCODE_BACK)
            assertTrue(activity.window.decorView.findFocus() is SourceTile)
        }
    }

    @Test fun searchAndRemotePlayUseOnlyTheSelectedResult() {
        Robolectric.buildActivity(MainActivity::class.java).setup().use { controller ->
            val activity = controller.get()
            val first = Song("one", "А", "Дуэт", "a", 10000, "kyo", true)
            val second = Song("two", "Б", "Ёж", "b", 15000, "mp4", false)
            var selected: Song? = null
            LibraryScreen(activity, true, {}, {}, { selected = it }).use { screen ->
                activity.setContentView(screen.body)
                val list = screen.body.allViews().filterIsInstance<ListView>().single()
                val search = screen.body.allViews().filterIsInstance<EditText>().single()
                screen.update(listOf(first, second))
                waitFor { list.count == 2 }
                search.setText("еж")
                waitFor { list.count == 1 }
                assertTrue(search.isFocused)
                activity.key(KeyEvent.KEYCODE_DPAD_DOWN)
                assertTrue(list.isFocused)
                activity.key(KeyEvent.KEYCODE_DPAD_CENTER)
                assertEquals(second, selected)
                screen.update(listOf(first))
                waitFor { list.count == 0 }
                assertEquals("еж", search.text.toString())
            }
        }
    }
}
