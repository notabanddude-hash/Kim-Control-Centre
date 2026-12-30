"""Kim Control Centre - local AI services dashboard."""

from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import queue
import subprocess
import threading
import tkinter as tk
import urllib.error
import urllib.request
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit


APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = APP_DIR / "settings.json"
DEFAULT_SETTINGS = {
    "ai_directory": r"E:\AI stuff",
    "projects_directory": r"E:\AI stuff\Projects",
    "ollama_directory": r"E:\AI stuff\Ollama",
    "open_webui_directory": r"E:\AI stuff\OpenWebUI",
    "ollama_api": "http://127.0.0.1:11434",
    "kim_chat_url": "http://127.0.0.1:8080",
    "start_kim_cmd": r"E:\AI stuff\Start-Kim.cmd",
}

BG = "#0b1220"
SIDEBAR = "#101a2b"
CARD = "#142238"
CARD_BORDER = "#243954"
TEXT = "#e7f0fb"
MUTED = "#91a4bb"
CYAN = "#24c8e8"
GREEN = "#3ddc97"
RED = "#ff6b78"
AMBER = "#ffc857"


def load_settings() -> dict[str, str]:
    settings = DEFAULT_SETTINGS.copy()
    try:
        with SETTINGS_FILE.open("r", encoding="utf-8") as file:
            stored = json.load(file)
        if not isinstance(stored, dict):
            raise ValueError("Settings file must contain a JSON object.")
        for key in settings:
            value = stored.get(key)
            if isinstance(value, str) and value.strip():
                settings[key] = value.strip()
    except FileNotFoundError:
        save_settings(settings)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise RuntimeError(f"Could not read {SETTINGS_FILE}: {error}") from error
    return settings


def save_settings(settings: dict[str, str]) -> None:
    try:
        with SETTINGS_FILE.open("w", encoding="utf-8") as file:
            json.dump(settings, file, indent=2)
            file.write("\n")
    except OSError as error:
        raise RuntimeError(f"Could not save {SETTINGS_FILE}: {error}") from error


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_ram_usage() -> str:
    if os.name != "nt":
        return "Unavailable (Windows only)"
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows could not read memory status.")
    used_gb = (status.ullTotalPhys - status.ullAvailPhys) / (1024**3)
    total_gb = status.ullTotalPhys / (1024**3)
    return f"{used_gb:.1f} / {total_gb:.1f} GB ({status.dwMemoryLoad}%)"


def get_gpu_usage() -> tuple[str, str]:
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=temperature.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ],
        capture_output=True,
        text=True,
        timeout=4,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "nvidia-smi returned an error."
        raise RuntimeError(detail)
    first_line = result.stdout.strip().splitlines()[0]
    temperature, used, total = (part.strip() for part in first_line.split(","))
    return f"{temperature} °C", f"{used} / {total} MiB"


def get_json(url: str) -> dict:
    _require_local_url(url)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=2.5) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("The service returned an unexpected response.")
    return payload


def _require_local_url(url: str) -> None:
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    is_localhost = hostname.casefold() == "localhost"
    try:
        is_loopback_ip = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        is_loopback_ip = False
    if parsed.scheme != "http" or not (is_localhost or is_loopback_ip):
        raise ValueError("Only HTTP addresses on this computer are allowed.")


class ControlCentre(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self.status_queue: queue.Queue[dict[str, tuple[str, str]]] = queue.Queue()
        self.refresh_lock = threading.Lock()
        self.cards: dict[str, tuple[ttk.Label, ttk.Label]] = {}
        self.page: ttk.Frame | None = None
        self.title("Kim Control Centre")
        self.geometry("1200x750")
        self.minsize(900, 600)
        self.configure(background=BG)
        self._configure_styles()
        self._build_shell()
        self.show_dashboard()
        self._update_clock()
        self._poll_status_queue()
        self.refresh_status()
        self.after(15000, self._schedule_status_refresh)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("Sidebar.TFrame", background=SIDEBAR)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Header.TLabel", font=("Segoe UI Semibold", 18), foreground=TEXT)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 22), foreground=TEXT)
        style.configure("Card.TFrame", background=CARD, borderwidth=1, relief="solid")
        style.configure("CardTitle.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 10))
        style.configure("CardValue.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 16))
        style.configure(
            "Accent.TButton",
            background=CYAN,
            foreground="#06111c",
            padding=(14, 10),
            borderwidth=0,
            font=("Segoe UI Semibold", 10),
        )
        style.map("Accent.TButton", background=[("active", "#5bdcf3"), ("disabled", "#426477")])
        style.configure(
            "Action.TButton",
            background="#1a2c43",
            foreground=TEXT,
            padding=(13, 10),
            borderwidth=0,
        )
        style.map("Action.TButton", background=[("active", "#263d59")])
        style.configure(
            "Nav.TButton",
            background=SIDEBAR,
            foreground=MUTED,
            padding=(14, 10),
            anchor="w",
            borderwidth=0,
        )
        style.map("Nav.TButton", background=[("active", "#1a2c43")], foreground=[("active", TEXT)])
        style.configure("TEntry", fieldbackground="#0e1929", foreground=TEXT, insertcolor=TEXT, padding=8)

    def _build_shell(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        sidebar = ttk.Frame(self, style="Sidebar.TFrame", padding=(18, 24))
        sidebar.grid(row=0, column=0, sticky="ns")
        sidebar.configure(width=220)
        sidebar.grid_propagate(False)
        ttk.Label(sidebar, text="KIM", background=SIDEBAR, foreground=CYAN,
                  font=("Segoe UI Semibold", 23)).pack(anchor="w", pady=(0, 3))
        ttk.Label(sidebar, text="CONTROL CENTRE", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 28))
        ttk.Button(sidebar, text="⌂   Dashboard", style="Nav.TButton",
                   command=self.show_dashboard).pack(fill="x", pady=3)
        ttk.Button(sidebar, text="⚙   Settings", style="Nav.TButton",
                   command=self.show_settings).pack(fill="x", pady=3)
        ttk.Label(sidebar, text="LOCAL AI WORKSPACE", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI", 8)).pack(side="bottom", anchor="w", pady=(0, 8))

        main = ttk.Frame(self, padding=(28, 22, 28, 24))
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)

        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 20))
        header.grid_columnconfigure(0, weight=1)
        ttk.Label(header, text="Kim Control Centre", style="Header.TLabel").grid(row=0, column=0, sticky="w")
        self.clock_label = ttk.Label(header, text="", style="Muted.TLabel")
        self.clock_label.grid(row=0, column=1, sticky="e")
        self.content = ttk.Frame(main)
        self.content.grid(row=1, column=0, sticky="nsew")
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

    def _clear_page(self) -> ttk.Frame:
        if self.page is not None:
            self.page.destroy()
        self.page = ttk.Frame(self.content)
        self.page.grid(row=0, column=0, sticky="nsew")
        self.page.grid_columnconfigure(0, weight=1)
        return self.page

    def show_dashboard(self) -> None:
        page = self._clear_page()
        ttk.Label(page, text="Your local AI workspace", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(page, text="A quick view of your services and system resources.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 20))

        cards_frame = ttk.Frame(page)
        cards_frame.grid(row=2, column=0, sticky="ew")
        for column in range(3):
            cards_frame.grid_columnconfigure(column, weight=1, uniform="cards")
        card_data = [
            ("ollama", "OLLAMA SERVER"),
            ("webui", "OPEN WEBUI"),
            ("model", "ACTIVE AI MODEL"),
            ("gpu_temp", "GPU TEMPERATURE"),
            ("gpu_memory", "GPU MEMORY"),
            ("ram", "SYSTEM RAM"),
        ]
        self.cards.clear()
        for index, (key, title) in enumerate(card_data):
            row, column = divmod(index, 3)
            card = ttk.Frame(cards_frame, style="Card.TFrame", padding=(16, 14))
            card.grid(row=row, column=column, sticky="nsew", padx=6, pady=6)
            ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
            value = ttk.Label(card, text="Checking…", style="CardValue.TLabel")
            value.pack(anchor="w", pady=(11, 3))
            detail = ttk.Label(card, text="Waiting for status check", style="CardTitle.TLabel")
            detail.pack(anchor="w")
            self.cards[key] = (value, detail)

        ttk.Label(page, text="QUICK ACTIONS", foreground=MUTED,
                  font=("Segoe UI Semibold", 9)).grid(row=3, column=0, sticky="w", pady=(22, 9))
        actions = ttk.Frame(page)
        actions.grid(row=4, column=0, sticky="ew")
        buttons = [
            ("Start Kim", self.start_kim, True),
            ("Open Kim Chat", self.open_chat, False),
            ("Open VS Code", self.open_vscode, False),
            ("AI Projects", lambda: self.open_folder("projects_directory"), False),
            ("Ollama Folder", lambda: self.open_folder("ollama_directory"), False),
            ("Refresh Information", self.refresh_status, False),
        ]
        for index, (text, command, accent) in enumerate(buttons):
            style = "Accent.TButton" if accent else "Action.TButton"
            ttk.Button(actions, text=text, command=command, style=style).grid(
                row=index // 3, column=index % 3, sticky="ew", padx=5, pady=5
            )
        for column in range(3):
            actions.grid_columnconfigure(column, weight=1)

    def show_settings(self) -> None:
        page = self._clear_page()
        ttk.Label(page, text="Settings", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(page, text="Choose the command file used by Start Kim.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 20))
        panel = ttk.Frame(page, style="Card.TFrame", padding=20)
        panel.grid(row=2, column=0, sticky="new")
        panel.grid_columnconfigure(0, weight=1)
        ttk.Label(panel, text="Start-Kim.cmd path", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        self.start_path_var = tk.StringVar(value=self.settings["start_kim_cmd"])
        entry = ttk.Entry(panel, textvariable=self.start_path_var)
        entry.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(panel, text="Browse…", style="Action.TButton",
                   command=self._browse_start_script).grid(row=1, column=1)
        ttk.Button(page, text="Save Settings", style="Accent.TButton",
                   command=self._save_settings).grid(row=3, column=0, sticky="w", pady=16)

    def _browse_start_script(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select Start-Kim.cmd",
            filetypes=[("Windows command files", "*.cmd"), ("All files", "*.*")],
            initialdir=str(Path(self.start_path_var.get()).parent),
        )
        if selected:
            self.start_path_var.set(selected)

    def _save_settings(self) -> None:
        path = self.start_path_var.get().strip()
        if not path:
            messagebox.showerror("Invalid setting", "Please choose a Start-Kim.cmd path.")
            return
        self.settings["start_kim_cmd"] = path
        try:
            save_settings(self.settings)
        except RuntimeError as error:
            messagebox.showerror("Settings not saved", str(error))
            return
        messagebox.showinfo("Settings saved", "The Start Kim command path has been saved.")

    def _update_clock(self) -> None:
        self.clock_label.configure(text=datetime.now().strftime("%A, %d %B %Y  |  %H:%M:%S"))
        self.after(1000, self._update_clock)

    def _schedule_status_refresh(self) -> None:
        self.refresh_status()
        self.after(15000, self._schedule_status_refresh)

    def refresh_status(self) -> None:
        if not self.refresh_lock.acquire(blocking=False):
            return
        for value, detail in self.cards.values():
            value.configure(text="Checking…", foreground=TEXT)
            detail.configure(text="Refreshing status")
        threading.Thread(target=self._collect_status, daemon=True).start()

    def _collect_status(self) -> None:
        results: dict[str, tuple[str, str]] = {}
        ollama_api = self.settings["ollama_api"].rstrip("/")
        try:
            get_json(f"{ollama_api}/api/version")
            results["ollama"] = ("Online", "Local API responding")
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            results["ollama"] = ("Offline", self._short_error(error))
        try:
            webui_url = self.settings["kim_chat_url"].rstrip("/")
            _require_local_url(webui_url)
            with urllib.request.urlopen(webui_url, timeout=2.5) as response:
                results["webui"] = ("Online", f"HTTP {response.status}")
        except (OSError, urllib.error.URLError, ValueError) as error:
            results["webui"] = ("Offline", self._short_error(error))
        try:
            payload = get_json(f"{ollama_api}/api/ps")
            models = payload.get("models", [])
            name = models[0].get("name", "Unknown") if models else "None running"
            results["model"] = (name, f"{len(models)} model(s) loaded")
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError, AttributeError) as error:
            results["model"] = ("Unavailable", self._short_error(error))
        try:
            temperature, memory = get_gpu_usage()
            results["gpu_temp"] = (temperature, "NVIDIA GPU")
            results["gpu_memory"] = (memory, "Used / total")
        except (OSError, RuntimeError, subprocess.SubprocessError, IndexError, ValueError) as error:
            unavailable = self._short_error(error)
            results["gpu_temp"] = ("Unavailable", unavailable)
            results["gpu_memory"] = ("Unavailable", unavailable)
        try:
            results["ram"] = (get_ram_usage(), "Physical memory")
        except OSError as error:
            results["ram"] = ("Unavailable", self._short_error(error))
        self.status_queue.put(results)

    @staticmethod
    def _short_error(error: Exception) -> str:
        message = str(error).strip()
        return message[:65] if message else "Service not responding"

    def _poll_status_queue(self) -> None:
        try:
            while True:
                results = self.status_queue.get_nowait()
                for key, (value_text, detail_text) in results.items():
                    if key not in self.cards:
                        continue
                    value, detail = self.cards[key]
                    colour = GREEN if value_text == "Online" else RED if value_text == "Offline" else TEXT
                    value.configure(text=value_text, foreground=colour)
                    detail.configure(text=detail_text)
                self.refresh_lock.release()
        except queue.Empty:
            pass
        self.after(150, self._poll_status_queue)

    def start_kim(self) -> None:
        path = Path(self.settings["start_kim_cmd"])
        if not path.is_file():
            messagebox.showerror(
                "Start Kim unavailable",
                f"Command file not found:\n{path}\n\nYou can set its location in Settings.",
            )
            return
        try:
            subprocess.Popen(["cmd.exe", "/c", str(path)], cwd=str(path.parent))
        except OSError as error:
            messagebox.showerror("Could not start Kim", str(error))

    def open_chat(self) -> None:
        self._open_target(self.settings["kim_chat_url"])

    def open_vscode(self) -> None:
        try:
            subprocess.Popen(["code", self.settings["projects_directory"]])
        except OSError as error:
            messagebox.showerror("Could not open VS Code", f"Could not run the 'code' command:\n{error}")

    def open_folder(self, setting_key: str) -> None:
        self._open_target(self.settings[setting_key])

    @staticmethod
    def _open_target(target: str) -> None:
        try:
            if target.startswith(("http://", "https://")):
                _require_local_url(target)
                import webbrowser

                if not webbrowser.open(target):
                    raise OSError("Windows could not open the local address.")
            elif os.name == "nt":
                os.startfile(target)
            else:
                raise OSError("Opening Windows folders is available on Windows only.")
        except OSError as error:
            messagebox.showerror("Could not open location", f"{target}\n\n{error}")


if __name__ == "__main__":
    try:
        app = ControlCentre()
    except RuntimeError as error:
        messagebox.showerror("Kim Control Centre", str(error))
        raise
    app.mainloop()
