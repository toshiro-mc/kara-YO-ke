"""First-run progress before the desktop application's dependencies exist."""

from functools import partial
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from . import APP_NAME, UI_FONT, i18n


def run(installer, variant: str) -> None:
    tr = partial(i18n.translate, language=i18n.load_language())
    root = tk.Tk()
    root.title(f"{APP_NAME} · {tr('Первый запуск')}")
    root.resizable(False, False)
    style = ttk.Style(root)
    style.theme_use("clam")
    mint, dark = "#68f6cc", "#101218"
    style.configure(".", background=dark, foreground="#f3f5fc", font=(UI_FONT, 10))
    style.configure("Horizontal.TProgressbar", background=mint, troughcolor="#292d3a",
                    borderwidth=0, lightcolor=mint, darkcolor=mint)
    style.configure("TButton", background="#20232d", bordercolor="#323644", padding=(12, 6))
    style.map("TButton", background=[("active", "#2b303c")])
    style.configure("Link.TButton", foreground=mint, background=dark, borderwidth=0,
                    padding=0, font=(UI_FONT, 10, "underline"))

    frame = ttk.Frame(root, padding=24)
    frame.pack()
    if variant == "cu126":
        device = "NVIDIA · CUDA 12.6"
    elif variant == "macos-arm64":
        device = "Apple Silicon"
    elif variant.startswith("rocm-"):
        device = f"AMD · ROCm ({variant.removeprefix('rocm-')})"
    else:
        device = tr("Процессор · CPU")
    ttk.Label(frame, text=tr("Подготовка к работе"), font=(UI_FONT, 17, "bold")).grid(sticky="w")
    ttk.Label(frame, text=device, foreground="#acb1c2").grid(row=0, column=1, sticky="e")
    stage = ttk.Label(frame, text=tr("Проверяю установку…"), wraplength="290p")
    stage.grid(row=1, column=0, sticky="w", pady=(22, 8))
    percent = ttk.Label(frame, text="0%", foreground=mint, font=(UI_FONT, 11, "bold"))
    percent.grid(row=1, column=1, sticky="e", pady=(22, 8))
    bar = ttk.Progressbar(frame, length="400p", maximum=100)
    bar.grid(row=2, columnspan=2, sticky="ew")
    note = tr("MMS можно использовать только в некоммерческих целях.")
    ttk.Label(frame, text=note, foreground="#acb1c2").grid(row=3, columnspan=2, sticky="w", pady=(20, 10))
    terms = Path(__file__).resolve().parents[1] / "THIRD_PARTY.md"
    ttk.Button(frame, text=tr("Условия использования · THIRD_PARTY.md"), style="Link.TButton",
               cursor="hand2", command=lambda: webbrowser.open(terms.as_uri())).grid(row=4, sticky="w")

    updates = SimpleQueue()
    cancelled = Event()
    error = None

    def cancel():
        cancelled.set()
        stage.config(text=tr("Отменяю установку… Жду завершения текущей операции."))
        button.state(["disabled"])

    def report(value: int, message: str):
        if cancelled.is_set():
            raise KeyboardInterrupt
        updates.put((value, message))

    def install():
        nonlocal error
        try:
            installer(report)
        except BaseException as exc:
            error = exc

    def poll():
        while not updates.empty() and not cancelled.is_set():
            value, message = updates.get()
            stage.config(text=tr(message))
            percent.config(text=f"{value}%")
            bar["value"] = value
        if worker.is_alive():
            root.after(75, poll)
        else:
            root.quit()

    button = ttk.Button(frame, text=tr("Отменить"), cursor="hand2", command=cancel)
    button.grid(row=4, column=1, sticky="e")
    root.protocol("WM_DELETE_WINDOW", cancel)
    worker = Thread(target=install)
    try:
        worker.start()
        root.after(75, poll)
        root.mainloop()
        if cancelled.is_set():
            raise KeyboardInterrupt
        if error is not None:
            if isinstance(error, Exception):
                messagebox.showerror(tr("Не удалось подготовить караоке"), tr(str(error)) or type(error).__name__,
                                     parent=root)
            raise error
    finally:
        cancelled.set()
        root.destroy()
