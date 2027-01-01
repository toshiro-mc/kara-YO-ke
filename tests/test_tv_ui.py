"""Headless desktop settings. All publishing in this test is on loopback."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from karaoke import gui, i18n, tv_ui


class TVSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(i18n, "SETTINGS", self.home / "state/settings.json"))
        self.enterContext(patch.object(tv_ui, "interfaces", return_value={"127.0.0.1": "Loopback"}))
        self.folder = self.home / "Test"
        self.folder.mkdir()

    def open(self):
        window = gui.Window()
        self.addCleanup(window.close)
        window.library.folder = self.folder
        dialog = tv_ui.TVDialog(window.tv, window)
        self.addCleanup(dialog.close)
        dialog.show()
        return window.tv, dialog

    def wait(self, access, dialog):
        deadline = time.monotonic() + 5
        while access.scanning and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.02)
        self.assertFalse(access.scanning)
        self.assertFalse(access.error)
        dialog.update_status()

    def test_enable_pair_revoke_auto_restart_and_disable(self):
        access, dialog = self.open()
        self.wait(access, dialog)
        self.assertIsNone(access.server)
        self.assertEqual(access.roots, [(self.folder, False)])
        dialog.recurse.click()
        self.wait(access, dialog)
        dialog.toggle.click()
        self.assertTrue(access.enabled)
        self.assertFalse(dialog.add.isEnabled())
        access.server.discovery_error = "busy"
        dialog.update_status()
        self.assertIn("38443", dialog.status.toolTip())
        access.server.announcement_error = "unavailable"
        dialog.update_status()
        self.assertFalse(dialog.status.toolTip())
        self.assertIn(access.parent().t("Автопоиск недоступен. Введите адрес на ТВ вручную."), dialog.notice.text())
        access.server.announcement_error = access.server.discovery_error = ""
        ticket = access.server.request_pairing("Living room")
        self.assertTrue(access.prompt.isVisible())
        text = "".join(label.text() for label in access.prompt.findChildren(tv_ui.QLabel))
        self.assertIn(access.server.fingerprint, text)
        self.assertIn(ticket["pairingId"], text)
        access.prompt.approve.click()
        self.assertIsNone(access.prompt)
        status, _ = access.server.poll(ticket["pairingId"], ticket["pairingSecret"])
        self.assertEqual(status, 200)
        identifier = access.library_id
        access.close()

        access, dialog = self.open()
        self.wait(access, dialog)
        self.assertIsNotNone(access.server)
        self.assertEqual(access.library_id, identifier)
        self.assertEqual(access.roots, [(self.folder, True)])
        self.assertEqual(dialog.devices.count(), 1)
        dialog.revoke.click()
        self.assertEqual(dialog.devices.count(), 0)
        dialog.toggle.click()
        self.assertIsNone(access.server)
        self.assertFalse(access.enabled)
        access, dialog = self.open()
        self.wait(access, dialog)
        self.assertIsNone(access.server)

    def test_pin_without_settings_and_withdrawal(self):
        access, dialog = self.open()
        self.wait(access, dialog)
        dialog.toggle.click()
        dialog.close()
        self.addCleanup(access.close)
        server = access.server
        # The production request arrives from a listener thread.
        worker = threading.Thread(target=server.request_pairing, args=("TV", "pin"))
        worker.start()
        worker.join(timeout=3)
        self.app.processEvents()
        prompt = access.prompt
        self.assertIsNotNone(prompt)
        self.assertTrue(prompt.isVisible())
        self.assertFalse(prompt.approve.isEnabled())
        self.assertIsNone(server.pending.approved)
        self.assertFalse(server.devices)
        pin = server.pending.pin
        prompt.code.setText("12345")
        self.assertFalse(prompt.approve.isEnabled())
        prompt.code.setText("000000" if pin != "000000" else "111111")
        prompt.approve.click()
        self.assertIsNone(server.pending.approved)
        self.assertFalse(server.devices)
        self.assertFalse(prompt.approve.isEnabled())
        self.assertEqual(prompt.code.text(), "")
        self.assertIn("2", prompt.notice.text())
        prompt.code.setText(pin)
        self.assertTrue(prompt.approve.isEnabled())
        prompt.code.returnPressed.emit()
        self.assertTrue(server.pending.approved)
        self.assertIsNone(access.prompt)
        server.deadline = time.monotonic() - 1
        ticket = server.request_pairing("Another", "pin")
        server.poll(ticket["pairingId"], ticket["pairingSecret"], cancel=True)
        access.prompt.tick()
        self.assertIsNone(access.prompt)
        server.request_pairing("New", "pin")
        access.close()
        self.assertIsNone(access.prompt)

    def test_incoming_pin_activates_dialog_without_restoring_minimized_window(self):
        access, dialog = self.open()
        self.addCleanup(access.close)
        self.wait(access, dialog)
        dialog.toggle.click()
        dialog.close()
        window = access.parent()
        window.showMinimized()
        self.app.processEvents()
        activated = []

        def activate(prompt):
            activated.append((prompt.isVisible(), prompt.isMinimized()))
            tv_ui.QDialog.activateWindow(prompt)

        with (patch.object(tv_ui.PairingDialog, "raise_") as raised,
              patch.object(tv_ui.PairingDialog, "activateWindow", activate)):
            access.server.request_pairing("Living room", "pin")
            self.app.processEvents()
            prompt = access.prompt
            raised.assert_called_once()
            self.assertEqual(activated, [(True, False)])
            self.assertTrue(window.isMinimized())
            self.assertIsNone(prompt.parentWidget())
            self.assertFalse(prompt.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            self.assertIs(self.app.focusWidget(), prompt.code)
            QTest.keyClicks(self.app.focusWidget(), access.server.pending.pin)
            self.assertTrue(prompt.approve.isEnabled())
            QTest.keyClick(self.app.focusWidget(), Qt.Key.Key_Return)
            self.assertTrue(access.server.pending.approved)
            self.assertIsNone(access.prompt)
            self.assertTrue(window.isMinimized())

    def test_pin_is_not_hidden_by_minimized_modal_settings(self):
        access, dialog = self.open()
        self.addCleanup(access.close)
        self.wait(access, dialog)
        dialog.toggle.click()
        dialog.hide()
        dialog.setModal(True)
        dialog.showMinimized()
        self.app.processEvents()
        self.assertIs(self.app.activeModalWidget(), dialog)
        access.server.request_pairing("TV", "pin")
        self.app.processEvents()
        self.assertIs(self.app.activeModalWidget(), access.prompt)
        self.assertIsNone(access.prompt.parentWidget())
        self.assertIs(self.app.focusWidget(), access.prompt.code)
        self.assertTrue(dialog.isMinimized())

    def test_select_second_ipv4_and_follow_only_the_same_adapter(self):
        addresses = {"192.168.10.2": "LAN", "192.168.20.2": "LAN"}
        self.enterContext(patch.object(tv_ui, "interfaces", return_value=addresses))

        def fake_server(directory, address, *args, **kwargs):
            return SimpleNamespace(server_address=(address, 8443), stop=lambda: None, has_clients=lambda: False,
                                   announcement_error="", discovery_error="", status=lambda: (0, None, []))

        self.enterContext(patch.object(tv_ui, "SharingServer", side_effect=fake_server))
        access, dialog = self.open()
        self.wait(access, dialog)
        dialog.network.setCurrentIndex(1)
        dialog.toggle.click()
        self.assertEqual(access.server.server_address[0], "192.168.20.2")
        access.close()

        access, dialog = self.open()
        self.wait(access, dialog)
        self.assertEqual(access.server.server_address[0], "192.168.20.2")
        self.assertEqual(dialog.network.currentIndex(), 1)
        addresses.clear()
        addresses.update({"192.168.20.2": "Other", "192.168.20.7": "LAN"})
        access.check()
        dialog.update_status()
        self.assertEqual(access.server.server_address[0], "192.168.20.7")
        self.assertIn("192.168.20.7", dialog.network.currentText())
        del addresses["192.168.20.7"]
        access.check()
        self.assertIsNone(access.server)
        access.close()

        old = json.loads(access.config.read_bytes())
        del old["preferredAddress"]
        access.config.write_text(json.dumps(old), encoding="utf-8")
        addresses["192.168.10.6"] = "LAN"
        access, dialog = self.open()
        self.wait(access, dialog)
        self.assertEqual(access.server.server_address[0], "192.168.10.6")
