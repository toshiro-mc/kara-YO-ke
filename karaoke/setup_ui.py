"""First-run progress before the desktop application's dependencies exist."""

from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser


def run(installer, variant: str) -> None:
    root = tk.Tk()
    root.title("Караоке · первый запуск")
    root.resizable(False, False)
    style = ttk.Style(root)
    style.theme_use("clam")
    mint, dark = "#68f6cc", "#101218"
    style.configure(".", background=dark, foreground="#f3f5fc", font=("Segoe UI", 10))
    style.configure("Horizontal.TProgressbar", background=mint, troughcolor="#292d3a",
                    borderwidth=0, lightcolor=mint, darkcolor=mint)
    style.configure("TButton", background="#20232d", bordercolor="#323644", padding=(12, 6))
    style.map("TButton", background=[("active", "#2b303c")])
    style.configure("Link.TButton", foreground=mint, background=dark, borderwidth=0,
                    padding=0, font=("Segoe UI", 10, "underline"))

    frame = ttk.Frame(root, padding=24)
    frame.pack()
    device = "NVIDIA · CUDA 12.6" if variant == "cu126" else "Процессор · CPU"
    ttk.Label(frame, text="Подготовка к работе", font=("Segoe UI", 17, "bold")).grid(sticky="w")
    ttk.Label(frame, text=device, foreground="#acb1c2").grid(row=0, column=1, sticky="e")
    stage = ttk.Label(frame, text="Проверяю установку…", wraplength="290p")
    stage.grid(row=1, column=0, sticky="w", pady=(22, 8))
    percent = ttk.Label(frame, text="0%", foreground=mint, font=("Segoe UI", 11, "bold"))
    percent.grid(row=1, column=1, sticky="e", pady=(22, 8))
    bar = ttk.Progressbar(frame, length="400p", maximum=100)
    bar.grid(row=2, columnspan=2, sticky="ew")
    note = ("MMS можно использовать только в некоммерческих целях.\n"
            "Для Demucs автор указывает только научные цели.")
    ttk.Label(frame, text=note, foreground="#acb1c2").grid(row=3, columnspan=2, sticky="w", pady=(20, 10))
    terms = Path(__file__).resolve().parents[1] / "THIRD_PARTY.md"
    ttk.Button(frame, text="Условия использования · THIRD_PARTY.md", style="Link.TButton",
               cursor="hand2", command=lambda: webbrowser.open(terms.as_uri())).grid(row=4, sticky="w")

    updates = SimpleQueue()
    cancelled = Event()
    error = None

    def cancel():
        cancelled.set()
        stage.config(text="Отменяю установку… Жду завершения текущей операции.")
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
            stage.config(text=message)
            percent.config(text=f"{value}%")
            bar["value"] = value
        if worker.is_alive():
            root.after(75, poll)
        else:
            root.quit()

    button = ttk.Button(frame, text="Отменить", command=cancel)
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
                messagebox.showerror("Не удалось подготовить караоке", str(error) or type(error).__name__,
                                     parent=root)
            raise error
    finally:
        cancelled.set()
        root.destroy()
