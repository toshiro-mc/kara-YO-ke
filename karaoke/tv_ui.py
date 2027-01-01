"""TV publication settings, independent from the visible desktop library."""

from copy import copy
import json
from pathlib import Path
import socket
import threading
import time
from uuid import uuid4

from PySide6.QtCore import QFileSystemWatcher, QObject, QRegularExpression, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)

from . import i18n
from .tv_catalog import Catalog, atomic_write, encode
from .tv_server import SharingServer, interfaces
from .widgets import button


class TVAccess(QObject):
    scanned = Signal(object, object)
    requested = Signal(object, object)

    def __init__(self, owner):
        super().__init__(owner)
        self.directory = i18n.SETTINGS.parent / "tv"
        self.config = self.directory / "sharing.json"
        self.name = f"Kara-YO-ke · {socket.gethostname().split('.')[0][:36]}"
        self.library_id = uuid4().hex
        self.roots = []
        self.interface = ""
        self.preferred_address = ""
        self.enabled = False
        self.error = ""
        self.server = self.catalog = None
        self.prompt = None
        self.requested.connect(self.show_request)
        self.scanning = self.again = self.closed = False
        self.scanned_at = ""
        self.watcher = QFileSystemWatcher(self)
        self.debounce = QTimer(self, interval=800, singleShot=True)
        self.debounce.timeout.connect(self.scan)
        self.watcher.directoryChanged.connect(self.refresh)
        self.timer = QTimer(self, interval=10000)
        self.timer.timeout.connect(self.check)
        self.last_check = self.last_scan = time.monotonic()
        self.scanned.connect(self.finished)
        try:
            settings = json.loads(self.config.read_bytes())
            self.interface = settings["interface"]
            self.preferred_address = settings.get("preferredAddress", "")
            self.library_id = settings["libraryId"]
            self.roots = [(Path(folder), recursive) for folder, recursive in settings["folders"]]
            self.enabled = bool(self.roots and settings["enabled"] is True)
        except (OSError, KeyError, TypeError, ValueError):
            return
        if self.enabled:
            self.timer.start()
            self.scan()

    def save(self):
        atomic_write(self.config, encode(dict(enabled=self.enabled, interface=self.interface,
                                              preferredAddress=self.preferred_address,
                                              libraryId=self.library_id,
                                              folders=[[str(p), recursive] for p, recursive in self.roots])))

    def refresh(self):
        if self.enabled:
            self.debounce.start()

    def scan(self):
        if self.closed:
            return
        if self.scanning:
            self.again = True
            return
        self.scanning = True
        roots = self.roots.copy()
        catalog = copy(self.catalog)  # Share the previous immutable snapshot with the scan worker.
        directory, library_id, name = self.directory, self.library_id, self.name

        def run():
            try:
                result = catalog or Catalog(directory, library_id, name)
                result.scan(roots)
            except Exception as error:
                result = error
            try:
                self.scanned.emit(roots, result)
            except RuntimeError:
                pass  # The window closed while a network volume was busy.

        threading.Thread(target=run, daemon=True).start()

    @Slot(object, object)
    def finished(self, roots, result):
        self.scanning = False
        if self.closed:
            return
        if roots == self.roots:
            self.last_scan = time.monotonic()
            self.scanned_at = time.strftime("%H:%M:%S")
            if isinstance(result, Exception):
                self.error = str(result) or type(result).__name__
            else:
                self.catalog = result
                self.error = ""
                if self.enabled:
                    if self.server:
                        self.server.snapshot = result.snapshot
                    self.connect_server()
                    self.update_watches()
        if self.again:
            self.again = False
            self.scan()

    def update_watches(self):
        old = set(self.watcher.directories())
        new = self.catalog.directories if self.enabled and self.catalog else set()
        if old - new:
            self.watcher.removePaths(list(old - new))
        if new - old:
            self.watcher.addPaths(list(new - old))

    def selected_address(self, addresses):
        # A saved address distinguishes aliases of the same adapter. DHCP may
        # replace it or assign that address to a different network entirely.
        if self.preferred_address and addresses.get(self.preferred_address) == self.interface:
            return self.preferred_address
        if self.server and addresses.get(self.server.server_address[0]) == self.interface:
            return self.server.server_address[0]
        return next((ip for ip, name in addresses.items() if name == self.interface), None)

    def connect_server(self):
        if not self.enabled or self.server or self.catalog is None:
            return
        try:
            address = self.selected_address(interfaces())
            if not address:
                self.error = self.parent().t("Выбранная сеть недоступна.")
                return
            self.server = SharingServer(self.directory, address, self.library_id, self.name, self.catalog.snapshot,
                                        on_pairing=self.requested.emit)
            self.error = ""
        except (OSError, ValueError) as error:
            self.error = str(error)

    def check(self):
        now = time.monotonic()
        if self.server:
            address = self.server.server_address[0]
            if self.selected_address(interfaces()) != address or now - self.last_check > 30:
                self.disconnect_server()  # IP change or wake from sleep.
        self.last_check = now
        self.connect_server()
        if now - self.last_scan >= 60:
            self.scan()

    def disconnect_server(self):
        if self.server:
            self.server.stop()
            self.server = None
        if self.prompt:
            self.prompt.reject()

    @Slot(object, object)
    def show_request(self, server, candidate):
        if self.closed or self.server is not server or server.status()[1] is not candidate:
            return
        if self.prompt:
            self.prompt.reject()
        # Windows hides owned dialogs with a minimized owner. Keep a separate
        # taskbar entry unless an open modal dialog needs to host the request.
        modal = QApplication.activeModalWidget()
        detached = modal is not None and modal.isMinimized()
        prompt = PairingDialog(server, candidate, self.parent().t, None if detached else modal)
        if detached:
            prompt.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.prompt = prompt
        prompt.finished.connect(self.clear_prompt)
        prompt.present()

    @Slot()
    def clear_prompt(self):
        if self.prompt is self.sender():
            self.prompt.deleteLater()
            self.prompt = None

    def toggle(self, interface, address=""):
        self.enabled = not self.enabled
        if self.enabled:
            self.interface = interface
            self.preferred_address = address
            try:
                self.save()
            except OSError:
                self.enabled = False
                raise
            self.last_check = time.monotonic()
            self.timer.start()
            self.connect_server()
        else:
            self.disconnect_server()
            self.timer.stop()
            self.error = ""
            self.save()
        self.update_watches()

    def close(self):
        self.closed = True
        self.timer.stop()
        self.debounce.stop()
        self.disconnect_server()

    def configure(self, parent):
        dialog = TVDialog(self, parent)
        dialog.exec()
        dialog.deleteLater()


def label(text="", style=""):
    result = QLabel(text, objectName=style, wordWrap=True)
    result.setTextFormat(Qt.TextFormat.PlainText)
    return result


class PairingDialog(QDialog):
    """Only this exact request may be approved, even if a different TV connects."""

    def __init__(self, server, candidate, t, parent):
        super().__init__(parent, windowTitle="Kara-YO-ke · " + t("Подключить ТВ"))
        self.server = server
        self.candidate = candidate
        self.t = t
        if parent:
            self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 20)
        box.setSpacing(12)
        self.heading = label(candidate.name, "heading")
        box.addWidget(self.heading)
        self.code = QLineEdit(self, objectName="search")
        if candidate.pin:
            box.addWidget(label(t("Введите шесть цифр с экрана телевизора.")))
            self.code.setMaxLength(6)
            self.code.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]{6}"), self.code))
            self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.code.setPlaceholderText("• • • • • •")
            self.code.returnPressed.connect(self.confirm)
            box.addWidget(self.code)
        else:
            self.code.hide()
            box.addWidget(label(t("Сверьте с экраном ТВ и разрешите подключение только при совпадении.")))
            box.addWidget(label(f"{candidate.pairing_id}  ·  {server.fingerprint}", "heading"))
        self.notice = label("", "muted")
        box.addWidget(self.notice)
        row = QHBoxLayout()
        self.decline = button(t("Отклонить"), self.reject)
        self.approve = button(t("Разрешить"), self.confirm, primary=True)
        for btn in (self.decline, self.approve):
            btn.setAutoDefault(False)
            row.addWidget(btn)
        if candidate.pin:
            self.approve.setEnabled(False)
            self.code.textChanged.connect(lambda: self.approve.setEnabled(self.code.hasAcceptableInput()))
        box.addLayout(row)
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tick()

    def present(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        target = self.code if self.candidate.pin else self.decline
        target.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        # Windows may refuse foreground activation while another app is active.
        QApplication.alert(self)

    def tick(self):
        seconds, pending, _ = self.server.status()
        if pending is not self.candidate:
            self.done(QDialog.DialogCode.Rejected)
            return
        message = self.t("Если вы не подключаете ТВ, отклоните запрос.")
        if self.server.pin_errors:
            message = self.t("Неверный код. Осталось попыток — {}.").format(3 - self.server.pin_errors)
        self.notice.setText(f"{message}  ·  {seconds // 60}:{seconds % 60:02d}")

    def confirm(self):
        if self.server.decide(self.candidate, True, self.code.text()):
            self.accept()
        else:
            self.code.clear()
            self.code.setFocus()
            self.tick()

    def reject(self):
        self.server.decide(self.candidate, False)
        super().reject()


class TVDialog(QDialog):
    address_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self, access, parent):
        self.access = access
        self.t = t = access.parent().t
        super().__init__(parent, windowTitle=t("Доступ с телевизора"))
        self.setMinimumWidth(620)
        self.resize(690, 650)
        self.previous_devices = None
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 18, 22, 18)
        box.setSpacing(10)
        box.addWidget(label(access.name, "heading"))
        box.addWidget(label(t("Только чтение в домашней сети. Песни могут содержать оригиналы записей и фотографии."),
                            "muted"))
        self.network = QComboBox()
        addresses = interfaces()
        selected = access.selected_address(addresses)
        for address, name in addresses.items():
            self.network.addItem(f"{address}  ·  {name}", name)
            index = self.network.count() - 1
            self.network.setItemData(index, address, self.address_role)
            if address == selected:
                self.network.setCurrentIndex(index)
        if not selected and access.enabled and access.interface:
            self.network.addItem(access.interface, access.interface)
            self.network.setCurrentIndex(self.network.count() - 1)
        if not self.network.count():
            self.network.addItem(t("Выбранная сеть недоступна."), None)
        box.addWidget(self.network)
        self.folders = QListWidget()
        self.folders.setMinimumHeight(66)
        box.addWidget(self.folders)
        if not access.roots and not access.enabled:
            access.roots = [(access.parent().library.folder, False)]
        self.draw_folders()
        row = QHBoxLayout()
        self.add = button(t("Добавить"), self.add_folder, "folder")
        self.remove = button(t("Убрать"), self.remove_folder, "minus")
        self.recurse = QCheckBox(t("Включая подпапки"))
        self.recurse.clicked.connect(self.recursive)
        self.folders.currentRowChanged.connect(self.select_folder)
        self.select_folder(self.folders.currentRow())
        row.addWidget(self.add)
        row.addWidget(self.remove)
        row.addWidget(self.recurse)
        row.addStretch()
        self.refresh = button(t("Обновить"), lambda: access.scan(), "reset")
        row.addWidget(self.refresh)
        box.addLayout(row)
        row = QHBoxLayout()
        self.summary = label("", "muted")
        self.preview = button(t("Список песен"), self.details, "library")
        row.addWidget(self.summary, 1)
        row.addWidget(self.preview)
        box.addLayout(row)

        self.status = label("", "heading")
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.status)
        self.toggle = button("", self.toggle_server, primary=True)
        box.addWidget(self.toggle)
        self.notice = label("", "muted")
        box.addWidget(self.notice)
        box.addWidget(label(t("Подключённые телевизоры"), "heading"))
        self.devices = QComboBox()
        self.revoke = button(t("Отозвать доступ"), self.revoke_device)
        row = QHBoxLayout()
        row.addWidget(self.devices, 1)
        row.addWidget(self.revoke)
        box.addLayout(row)
        done = button(t("Готово"), self.accept)
        box.addWidget(done)
        for btn in self.findChildren(type(done)):
            btn.setAutoDefault(False)
        if not access.enabled:
            access.scan()
        self.timer = QTimer(self, interval=400)
        self.timer.timeout.connect(self.update_status)
        self.timer.start()
        self.update_status()

    def draw_folders(self):
        self.folders.clear()
        for path, recursive in self.access.roots:
            self.folders.addItem(QListWidgetItem(str(path) + ("   + " + self.t("Подпапки") if recursive else "")))
        self.folders.setCurrentRow(len(self.access.roots) - 1)

    def select_folder(self, index):
        self.recurse.setChecked(index >= 0 and self.access.roots[index][1])

    def change_folders(self):
        self.access.catalog = None
        self.draw_folders()
        self.access.scan()
        self.update_status()

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, self.t("Папка библиотеки"))
        if folder and Path(folder) not in [path for path, _ in self.access.roots]:
            self.access.roots.append((Path(folder), False))
            self.change_folders()

    def remove_folder(self):
        index = self.folders.currentRow()
        if index >= 0:
            self.access.roots.pop(index)
            self.change_folders()

    def recursive(self, checked):
        index = self.folders.currentRow()
        if index >= 0:
            self.access.roots[index] = self.access.roots[index][0], checked
            self.change_folders()
            self.folders.setCurrentRow(index)

    def details(self):
        dialog = QDialog(self, windowTitle=self.t("Список песен"))
        dialog.resize(640, 430)
        layout = QVBoxLayout(dialog)
        songs = QListWidget()
        catalog = self.access.catalog
        songs.addItems([f"{path}  ·  {reason}" for path, reason in catalog.errors])
        songs.addItems(sorted(str(e.path) for e in catalog.snapshot.entries.values() if e.public["available"]))
        layout.addWidget(songs)
        layout.addWidget(button(self.t("Готово"), dialog.accept))
        dialog.exec()
        dialog.deleteLater()

    def toggle_server(self):
        try:
            self.access.toggle(self.network.currentData(), self.network.currentData(self.address_role) or "")
        except OSError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
        self.update_status()

    def revoke_device(self):
        if self.access.server and self.devices.currentData():
            try:
                self.access.server.revoke(self.devices.currentData())
            except OSError as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))
            self.update_status()

    def update_status(self):
        access, t = self.access, self.t
        server = access.server
        editing = not access.enabled
        self.network.setEnabled(editing and self.network.currentData() is not None)
        self.add.setEnabled(editing)
        for item in (self.remove, self.recurse):
            item.setEnabled(editing and self.folders.currentRow() >= 0)
        self.refresh.setEnabled(not access.scanning)
        self.preview.setEnabled(access.catalog is not None)
        self.toggle.setText(t("Включить доступ" if editing else "Выключить сервер"))
        self.toggle.setEnabled(not editing or bool(access.roots and self.network.currentData()
                                                   and access.catalog and not access.scanning))
        if access.scanning:
            self.summary.setText(t("Проверяю файлы"))
        elif access.catalog:
            count = access.catalog.snapshot.available
            self.summary.setText(t("Песен {}  ·  Пропущено {}  ·  {}").format(
                count, len(access.catalog.errors), access.scanned_at))
        if server:
            self.status.setText("https://{}:{}".format(*server.server_address))
            address = server.server_address[0]
            if self.network.currentData(self.address_role) != address:
                index = self.network.findData(address, self.address_role)
                if index < 0:
                    self.network.addItem(f"{address}  ·  {access.interface}", access.interface)
                    index = self.network.count() - 1
                    self.network.setItemData(index, address, self.address_role)
                self.network.setCurrentIndex(index)
            devices = server.status()[2]
        else:
            self.status.setText(access.error or t("Доступ выключен"))
            devices = []
        message = t("Чтобы изменить папки или сеть, выключите сервер.") if access.enabled else ""
        if server:
            message = t("Выберите этот ПК на ТВ. Запрос появится здесь, даже если закрыть настройки.") + "\n" + message
        hint = ""
        if server and server.announcement_error and server.discovery_error:
            message += "\n" + t("Автопоиск недоступен. Введите адрес на ТВ вручную.")
        elif server and server.announcement_error:
            hint = t("mDNS недоступен. Для поиска используется UDP 38443.")
        elif server and server.discovery_error:
            hint = t("Резервный поиск по UDP 38443 недоступен. Для поиска используется mDNS.")
        self.status.setToolTip(hint)
        self.notice.setText(message)
        if devices != self.previous_devices:
            self.previous_devices = devices
            self.devices.clear()
            for device_id, name in devices:
                self.devices.addItem(f"{name}  ·  {device_id[:6]}", device_id)
        self.revoke.setEnabled(bool(devices))
