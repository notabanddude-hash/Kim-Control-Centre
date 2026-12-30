"""Kim Control Centre - local AI services dashboard."""

from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from ctypes import wintypes
from datetime import datetime, timedelta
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
    "vscode_exe_path": "",
    "ace_step_path": "",
    "not_a_band_radio_path": "",
    "project_directory": str(APP_DIR),
    "profile_picture": "",
    "refresh_interval": 5,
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
PURPLE = "#b69cff"


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def load_settings() -> dict[str, str | int]:
    settings = DEFAULT_SETTINGS.copy()
    try:
        with SETTINGS_FILE.open("r", encoding="utf-8") as file:
            stored = json.load(file)
        if not isinstance(stored, dict):
            raise ValueError("Settings file must contain a JSON object.")
        for key in settings:
            value = stored.get(key)
            if key == "refresh_interval":
                if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 60:
                    settings[key] = value
            elif isinstance(value, str):
                cleaned = value.strip()
                if cleaned or key in {"ace_step_path", "not_a_band_radio_path", "profile_picture"}:
                    settings[key] = cleaned
    except FileNotFoundError:
        save_settings(settings)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise RuntimeError(f"Could not read {SETTINGS_FILE}: {error}") from error
    return settings


def save_settings(settings: dict[str, str | int]) -> None:
    try:
        with SETTINGS_FILE.open("w", encoding="utf-8") as file:
            json.dump(settings, file, indent=2)
            file.write("\n")
    except OSError as error:
        raise RuntimeError(f"Could not save {SETTINGS_FILE}: {error}") from error


def find_vscode_executable(configured_path: str = "") -> Path | None:
    if configured_path.strip():
        executable = Path(configured_path).expanduser()
        if executable.name.casefold() != "code.exe":
            raise ValueError("Select the VS Code Code.exe file.")
        if not executable.is_file():
            raise FileNotFoundError(f"Configured VS Code executable was not found:\n{executable}")
        return executable.resolve()

    install_locations = (
        (os.environ.get("LOCALAPPDATA"), Path("Programs") / "Microsoft VS Code" / "Code.exe"),
        (os.environ.get("ProgramFiles"), Path("Microsoft VS Code") / "Code.exe"),
        (os.environ.get("ProgramFiles(x86)"), Path("Microsoft VS Code") / "Code.exe"),
    )
    for root, relative_executable in install_locations:
        if root:
            executable = Path(root) / relative_executable
            if executable.is_file():
                return executable.resolve()

    command = shutil.which("code.cmd")
    if command:
        command_path = Path(command).resolve()
        for executable in (
            command_path.parent.parent / "Code.exe",
            command_path.parent / "Code.exe",
        ):
            if executable.is_file():
                return executable.resolve()
    return None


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


def get_ram_metrics() -> tuple[float, float, float]:
    if os.name != "nt":
        raise OSError("Windows memory monitoring is unavailable on this platform.")
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows could not read memory status.")
    used_gb = (status.ullTotalPhys - status.ullAvailPhys) / (1024**3)
    total_gb = status.ullTotalPhys / (1024**3)
    return float(status.dwMemoryLoad), used_gb, total_gb


def get_ram_usage() -> str:
    percent, used_gb, total_gb = get_ram_metrics()
    return f"{used_gb:.1f} / {total_gb:.1f} GB ({percent:.0f}%)"


def get_gpu_metrics() -> tuple[float, float, float, float]:
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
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
    rows = result.stdout.strip().splitlines()
    if not rows:
        raise RuntimeError("nvidia-smi did not return GPU metrics.")
    parts = [part.strip() for part in rows[0].split(",")]
    if len(parts) != 4:
        raise RuntimeError("nvidia-smi returned an unexpected GPU metrics format.")
    try:
        gpu_percent, temperature, used_mb, total_mb = (float(part) for part in parts)
    except ValueError as error:
        raise RuntimeError(f"GPU metrics are unavailable: {error}") from error
    return gpu_percent, temperature, used_mb, total_mb


def get_gpu_usage() -> tuple[str, str]:
    _, temperature, used_mb, total_mb = get_gpu_metrics()
    return f"{temperature:.0f} °C", f"{used_mb:.0f} / {total_mb:.0f} MiB"


def _read_cpu_times() -> tuple[int, int]:
    if os.name != "nt":
        raise OSError("Windows CPU monitoring is unavailable on this platform.")
    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    kernel32 = ctypes.windll.kernel32
    get_system_times = kernel32.GetSystemTimes
    get_system_times.argtypes = [
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    ]
    get_system_times.restype = wintypes.BOOL
    if not get_system_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise OSError("Windows could not read CPU times.")

    def filetime_value(value: FILETIME) -> int:
        return (value.dwHighDateTime << 32) | value.dwLowDateTime

    idle_time = filetime_value(idle)
    total_time = filetime_value(kernel) + filetime_value(user)
    return idle_time, total_time


def get_cpu_utilization(previous: tuple[int, int] | None) -> tuple[float | None, tuple[int, int]]:
    current = _read_cpu_times()
    if previous is None:
        return None, current
    idle_delta = current[0] - previous[0]
    total_delta = current[1] - previous[1]
    if total_delta <= 0 or idle_delta < 0:
        return None, current
    utilization = 100.0 * (1.0 - min(idle_delta, total_delta) / total_delta)
    return max(0.0, min(100.0, utilization)), current


def get_system_uptime() -> float:
    if os.name != "nt":
        raise OSError("Windows uptime monitoring is unavailable on this platform.")
    get_tick_count = ctypes.windll.kernel32.GetTickCount64
    get_tick_count.restype = ctypes.c_ulonglong
    return get_tick_count() / 1000.0


def format_uptime(seconds: float) -> str:
    elapsed = timedelta(seconds=max(0, int(seconds)))
    days = elapsed.days
    hours, remainder = divmod(elapsed.seconds, 3600)
    minutes = remainder // 60
    return f"{days}d {hours:02}h {minutes:02}m"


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


MAX_READINGS = 60
GRAPH_SERIES = {
    "cpu": ("CPU", CYAN),
    "gpu": ("GPU", PURPLE),
    "gpu_memory": ("VRAM", AMBER),
    "ram": ("RAM", GREEN),
}


class ControlCentre(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self.status_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.refresh_lock = threading.Lock()
        self.cpu_previous: tuple[int, int] | None = None
        self.readings: deque[dict[str, float | None]] = deque(maxlen=MAX_READINGS)
        self.latest_services: dict[str, tuple[str, str]] = {}
        self.latest_metrics: dict[str, tuple[str, str, float | None]] = {}
        self.metric_widgets: dict[str, tuple[ttk.Label, ttk.Label, ttk.Progressbar | None]] = {}
        self.service_widgets: dict[str, tuple[ttk.Label, ttk.Label]] = {}
        self.setting_vars: dict[str, tk.StringVar] = {}
        self.page: ttk.Frame | None = None
        self.current_page = "dashboard"
        self.profile_photo: tk.PhotoImage | None = None

        self.title("Kim Control Centre V1.1.1")
        self.geometry("1200x750")
        self.minsize(980, 680)
        self.configure(background=BG)
        self._configure_styles()
        self._build_shell()
        self.show_dashboard()
        self._load_profile_image()
        self._update_clock()
        self._poll_status_queue()
        self.refresh_status()
        self._schedule_status_refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("Sidebar.TFrame", background=SIDEBAR)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Header.TLabel", font=("Segoe UI Semibold", 17), foreground=TEXT)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 21), foreground=TEXT)
        style.configure("Card.TFrame", background=CARD, borderwidth=1, relief="solid")
        style.configure("CardTitle.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("CardValue.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 15))
        style.configure(
            "Accent.TButton",
            background=CYAN,
            foreground="#06111c",
            padding=(12, 8),
            borderwidth=0,
            font=("Segoe UI Semibold", 9),
        )
        style.map("Accent.TButton", background=[("active", "#5bdcf3"), ("disabled", "#426477")])
        style.configure(
            "Action.TButton",
            background="#1a2c43",
            foreground=TEXT,
            padding=(10, 8),
            borderwidth=0,
        )
        style.map("Action.TButton", background=[("active", "#263d59")])
        style.configure(
            "Nav.TButton",
            background=SIDEBAR,
            foreground=MUTED,
            padding=(12, 9),
            anchor="w",
            borderwidth=0,
        )
        style.map("Nav.TButton", background=[("active", "#1a2c43")], foreground=[("active", TEXT)])
        style.configure("TEntry", fieldbackground="#0e1929", foreground=TEXT, insertcolor=TEXT, padding=7)
        style.configure("TSpinbox", fieldbackground="#0e1929", foreground=TEXT, arrowcolor=CYAN, padding=6)
        style.configure(
            "Performance.Horizontal.TProgressbar",
            background=CYAN,
            troughcolor="#0b1727",
            bordercolor="#0b1727",
            lightcolor=CYAN,
            darkcolor=CYAN,
        )

    def _build_shell(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        sidebar = ttk.Frame(self, style="Sidebar.TFrame", padding=(18, 21))
        sidebar.grid(row=0, column=0, sticky="ns")
        sidebar.configure(width=215)
        sidebar.grid_propagate(False)
        ttk.Label(sidebar, text="KIM", background=SIDEBAR, foreground=CYAN,
                  font=("Segoe UI Semibold", 23)).pack(anchor="w", pady=(0, 2))
        ttk.Label(sidebar, text="CONTROL CENTRE  •  V1.1", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 15))

        self.profile_canvas = tk.Canvas(
            sidebar, width=100, height=100, background=SIDEBAR, highlightthickness=0
        )
        self.profile_canvas.pack(anchor="center", pady=(0, 5))
        self.profile_hint = ttk.Label(
            sidebar, text="Choose a PNG in Settings", background=SIDEBAR, foreground=MUTED,
            font=("Segoe UI", 8),
        )
        self.profile_hint.pack(anchor="center", pady=(0, 17))

        ttk.Button(sidebar, text="⌂   Dashboard", style="Nav.TButton",
                   command=self.show_dashboard).pack(fill="x", pady=3)
        ttk.Button(sidebar, text="⚙   Settings", style="Nav.TButton",
                   command=self.show_settings).pack(fill="x", pady=3)
        ttk.Button(sidebar, text="Exit", style="Nav.TButton",
                   command=self.destroy).pack(side="bottom", fill="x", pady=(4, 14))
        ttk.Label(sidebar, text="LOCAL AI WORKSPACE", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI", 8)).pack(side="bottom", anchor="w", pady=(0, 8))

        main = ttk.Frame(self, padding=(25, 19, 25, 18))
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)

        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        header.grid_columnconfigure(0, weight=1)
        ttk.Label(header, text="Kim Control Centre V1.1.1", style="Header.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.clock_label = ttk.Label(header, text="", style="Muted.TLabel")
        self.clock_label.grid(row=0, column=1, sticky="e")
        self.content = ttk.Frame(main)
        self.content.grid(row=1, column=0, sticky="nsew")
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

    def _clear_page(self, name: str) -> ttk.Frame:
        if self.page is not None:
            self.page.destroy()
        self.current_page = name
        self.page = ttk.Frame(self.content)
        self.page.grid(row=0, column=0, sticky="nsew")
        self.page.grid_columnconfigure(0, weight=1)
        return self.page

    def show_dashboard(self) -> None:
        page = self._clear_page("dashboard")
        page.grid_rowconfigure(7, weight=1)
        ttk.Label(page, text="Local AI workspace", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(page, text="Service health and live system performance.",
                  style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 10))

        services = ttk.Frame(page)
        services.grid(row=2, column=0, sticky="ew")
        for column in range(2):
            services.grid_columnconfigure(column, weight=1, uniform="services")
        self.service_widgets.clear()
        for column, (key, title) in enumerate((("ollama", "OLLAMA SERVER"), ("webui", "OPEN WEBUI"))):
            card = ttk.Frame(services, style="Card.TFrame", padding=(12, 8))
            card.grid(row=0, column=column, sticky="ew", padx=4, pady=3)
            top_line = ttk.Frame(card, style="Card.TFrame")
            top_line.pack(fill="x")
            ttk.Label(top_line, text=title, style="CardTitle.TLabel").pack(side="left")
            value = ttk.Label(card, text="Checking…", style="CardValue.TLabel")
            value.pack(in_=top_line, side="right")
            detail = ttk.Label(card, text="", style="CardTitle.TLabel")
            detail.pack(anchor="w", pady=(2, 0))
            self.service_widgets[key] = (value, detail)

        ttk.Label(page, text="LIVE PERFORMANCE", foreground=MUTED,
                  font=("Segoe UI Semibold", 9)).grid(row=3, column=0, sticky="w", pady=(9, 4))
        metric_frame = ttk.Frame(page)
        metric_frame.grid(row=4, column=0, sticky="ew")
        for column in range(3):
            metric_frame.grid_columnconfigure(column, weight=1, uniform="metrics")
        definitions = [
            ("cpu", "CPU UTILISATION", True),
            ("gpu", "GPU UTILISATION", True),
            ("gpu_temp", "GPU TEMPERATURE", False),
            ("gpu_memory", "GPU MEMORY", True),
            ("ram", "SYSTEM RAM", True),
            ("uptime", "SYSTEM UPTIME", False),
        ]
        self.metric_widgets.clear()
        for index, (key, title, has_bar) in enumerate(definitions):
            row, column = divmod(index, 3)
            card = ttk.Frame(metric_frame, style="Card.TFrame", padding=(12, 8))
            card.grid(row=row, column=column, sticky="nsew", padx=4, pady=3)
            ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
            value = ttk.Label(card, text="--", style="CardValue.TLabel")
            value.pack(anchor="w", pady=(3, 0))
            detail = ttk.Label(card, text="Waiting for sample", style="CardTitle.TLabel")
            detail.pack(anchor="w", pady=(0, 3))
            progress = None
            if has_bar:
                progress = ttk.Progressbar(
                    card, maximum=100, mode="determinate",
                    style="Performance.Horizontal.TProgressbar",
                )
                progress.pack(fill="x", pady=(2, 0))
            self.metric_widgets[key] = (value, detail, progress)

        graph_panel = ttk.Frame(page, style="Card.TFrame", padding=(10, 7))
        graph_panel.grid(row=5, column=0, sticky="nsew", padx=4, pady=(8, 4))
        graph_panel.grid_columnconfigure(0, weight=1)
        graph_panel.grid_rowconfigure(1, weight=1)
        graph_header = ttk.Frame(graph_panel, style="Card.TFrame")
        graph_header.grid(row=0, column=0, sticky="ew")
        ttk.Label(graph_header, text="PERFORMANCE HISTORY  ·  LAST 60 SAMPLES",
                  style="CardTitle.TLabel").pack(side="left")
        self.refresh_label = ttk.Label(graph_header, text="Collecting…", style="CardTitle.TLabel")
        self.refresh_label.pack(side="right")
        self.graph = tk.Canvas(
            graph_panel, height=128, background=CARD, highlightthickness=0
        )
        self.graph.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        self.graph.bind("<Configure>", lambda _event: self._draw_graph())

        ttk.Label(page, text="QUICK ACTIONS", foreground=MUTED,
                  font=("Segoe UI Semibold", 9)).grid(row=6, column=0, sticky="w", pady=(8, 3))
        actions = ttk.Frame(page)
        actions.grid(row=7, column=0, sticky="new")
        for column in range(4):
            actions.grid_columnconfigure(column, weight=1, uniform="actions")
        launchers = [
            ("Start Kim", self.start_kim, "start_kim_cmd", True),
            ("Open Kim Chat", self.open_chat, None, False),
            ("Open VS Code", self.open_vscode, None, False),
            ("Open AI Projects", lambda: self.open_folder("projects_directory"), None, False),
            ("Open Ollama Folder", lambda: self.open_folder("ollama_directory"), None, False),
            ("Refresh System Information", self.refresh_status, None, False),
            ("Launch ACE-Step", lambda: self.launch_configured_app("ace_step_path", "ACE-Step"),
             "ace_step_path", False),
            ("Launch Not A Band Radio",
             lambda: self.launch_configured_app("not_a_band_radio_path", "Not A Band Radio"),
             "not_a_band_radio_path", False),
            ("Open GitHub Repository", self.open_repository, None, False),
            ("Open Project Directory", lambda: self.open_folder("project_directory"), None, False),
        ]
        self.launcher_notes: dict[str, ttk.Label] = {}
        for index, (text, command, setting_key, accent) in enumerate(launchers):
            row, column = divmod(index, 4)
            cell = ttk.Frame(actions)
            cell.grid(row=row, column=column, sticky="ew", padx=3, pady=3)
            cell.grid_columnconfigure(0, weight=1)
            button = ttk.Button(
                cell,
                text=text,
                command=command,
                style="Accent.TButton" if accent else "Action.TButton",
            )
            if setting_key in {"ace_step_path", "not_a_band_radio_path"}:
                configured = bool(str(self.settings[setting_key]).strip())
                button.configure(state="normal" if configured else "disabled")
                note = ttk.Label(
                    cell,
                    text="Path configured" if configured else "Set path in Settings to enable",
                    style="Muted.TLabel",
                    font=("Segoe UI", 8),
                )
                note.grid(row=1, column=0, sticky="w", padx=3)
                self.launcher_notes[setting_key] = note
            button.grid(row=0, column=0, sticky="ew")

        self._render_dashboard()
        self.after_idle(self._draw_graph)

    def show_settings(self) -> None:
        page = self._clear_page("settings")
        ttk.Label(page, text="Settings", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            page,
            text="Configure launch targets and dashboard monitoring. Service checks remain local.",
            style="Muted.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 12))

        panel = ttk.Frame(page, style="Card.TFrame", padding=15)
        panel.grid(row=2, column=0, sticky="new")
        panel.grid_columnconfigure(1, weight=1)
        self.setting_vars = {
            key: tk.StringVar(value=str(self.settings[key]))
            for key in (
                "start_kim_cmd",
                "vscode_exe_path",
                "ace_step_path",
                "not_a_band_radio_path",
                "project_directory",
                "profile_picture",
            )
        }
        entries = [
            ("Start-Kim.cmd", "start_kim_cmd", "file"),
            ("VS Code executable (Code.exe)", "vscode_exe_path", "vscode"),
            ("ACE-Step launch file", "ace_step_path", "file"),
            ("Not A Band Radio launch file", "not_a_band_radio_path", "file"),
            ("Project directory", "project_directory", "directory"),
            ("Profile picture (PNG)", "profile_picture", "image"),
        ]
        for row, (title, key, browse_type) in enumerate(entries):
            ttk.Label(panel, text=title, style="CardTitle.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, 12), pady=5
            )
            ttk.Entry(panel, textvariable=self.setting_vars[key]).grid(
                row=row, column=1, sticky="ew", pady=5
            )
            ttk.Button(
                panel,
                text="Browse…",
                style="Action.TButton",
                command=lambda selected_key=key, selected_type=browse_type:
                    self._browse_setting(selected_key, selected_type),
            ).grid(row=row, column=2, padx=(8, 0), pady=5)

        ttk.Label(panel, text="Refresh interval (seconds)", style="CardTitle.TLabel").grid(
            row=len(entries), column=0, sticky="w", padx=(0, 12), pady=5
        )
        self.refresh_interval_var = tk.StringVar(value=str(self.settings["refresh_interval"]))
        ttk.Spinbox(
            panel, from_=1, to=60, increment=1, textvariable=self.refresh_interval_var, width=8
        ).grid(row=len(entries), column=1, sticky="w", pady=5)
        ttk.Label(
            page,
            text="Application launch paths must point to a .exe, .cmd, .bat, .py or .lnk file. "
                 "Leave a launcher path empty to keep its button disabled.",
            style="Muted.TLabel",
            wraplength=760,
        ).grid(row=3, column=0, sticky="w", pady=(10, 0))
        ttk.Button(page, text="Save Settings", style="Accent.TButton",
                   command=self._save_settings).grid(row=4, column=0, sticky="w", pady=13)

    def _browse_setting(self, key: str, browse_type: str) -> None:
        current = self.setting_vars[key].get().strip()
        initial_dir = str(Path(current).parent) if current else str(APP_DIR)
        if browse_type == "directory":
            selected = filedialog.askdirectory(title="Select project directory", initialdir=initial_dir)
        else:
            if browse_type == "image":
                filetypes = [("PNG images", "*.png"), ("All files", "*.*")]
                title = "Select a PNG profile picture"
            elif browse_type == "vscode":
                filetypes = [("Visual Studio Code executable", "Code.exe"), ("Executable files", "*.exe")]
                title = "Select VS Code Code.exe"
            else:
                filetypes = [
                    ("Launch files", "*.exe *.cmd *.bat *.py *.lnk"),
                    ("All files", "*.*"),
                ]
                title = "Select a launch file"
            selected = filedialog.askopenfilename(
                title=title, initialdir=initial_dir, filetypes=filetypes
            )
        if selected:
            self.setting_vars[key].set(selected)

    def _save_settings(self) -> None:
        start_path = self.setting_vars["start_kim_cmd"].get().strip()
        if not start_path:
            messagebox.showerror("Invalid setting", "Please choose a Start-Kim.cmd path.")
            return
        try:
            interval = int(self.refresh_interval_var.get())
        except ValueError:
            messagebox.showerror("Invalid setting", "Refresh interval must be a whole number from 1 to 60.")
            return
        if not 1 <= interval <= 60:
            messagebox.showerror("Invalid setting", "Refresh interval must be between 1 and 60 seconds.")
            return

        updated = self.settings.copy()
        for key, variable in self.setting_vars.items():
            updated[key] = variable.get().strip()
        updated["refresh_interval"] = interval
        try:
            save_settings(updated)
        except RuntimeError as error:
            messagebox.showerror("Settings not saved", str(error))
            return
        self.settings = updated
        self._load_profile_image()
        messagebox.showinfo("Settings saved", "Your settings have been saved locally.")

    def _load_profile_image(self) -> None:
        self.profile_canvas.delete("all")
        self.profile_canvas.create_oval(
            10, 10, 90, 90, fill="#1a2c43", outline=CYAN, width=2
        )
        self.profile_canvas.create_text(
            50, 50, text="K", fill=CYAN, font=("Segoe UI Semibold", 32)
        )
        self.profile_photo = None
        picture_path = str(self.settings.get("profile_picture", "")).strip()
        if not picture_path:
            self.profile_hint.configure(text="Choose a PNG in Settings")
            return
        try:
            if Path(picture_path).suffix.casefold() != ".png":
                raise ValueError("The selected profile picture must be a PNG file.")
            image = tk.PhotoImage(file=picture_path)
            scale = max(1, (max(image.width(), image.height()) + 95) // 96)
            if scale > 1:
                image = image.subsample(scale, scale)
            self.profile_photo = image
            self.profile_canvas.delete("all")
            self.profile_canvas.create_image(50, 50, image=image)
            self.profile_hint.configure(text="Profile picture")
        except (OSError, tk.TclError, ValueError) as error:
            self.profile_hint.configure(text="Profile image unavailable")
            self.profile_canvas.create_text(
                50, 92, text=str(error)[:24], fill=MUTED, font=("Segoe UI", 7)
            )

    def _update_clock(self) -> None:
        self.clock_label.configure(text=datetime.now().strftime("%A, %d %B %Y  |  %H:%M:%S"))
        self.after(1000, self._update_clock)

    def _schedule_status_refresh(self) -> None:
        self.refresh_status()
        interval = int(self.settings["refresh_interval"])
        self.after(interval * 1000, self._schedule_status_refresh)

    def refresh_status(self) -> None:
        if not self.refresh_lock.acquire(blocking=False):
            return
        if self.current_page == "dashboard":
            self.refresh_label.configure(text="Updating…")
        worker = threading.Thread(target=self._monitoring_worker, daemon=True)
        try:
            worker.start()
        except RuntimeError as error:
            self.refresh_lock.release()
            if self.current_page == "dashboard":
                self.refresh_label.configure(text=f"Could not start monitor: {error}")

    def _monitoring_worker(self) -> None:
        try:
            self.status_queue.put(self._collect_status())
        except Exception as error:
            self.status_queue.put({"error": self._short_error(error)})
        finally:
            self.refresh_lock.release()

    def _collect_status(self) -> dict[str, object]:
        services: dict[str, tuple[str, str]] = {}
        metrics: dict[str, tuple[str, str, float | None]] = {}
        reading: dict[str, float | None] = {
            "cpu": None, "gpu": None, "gpu_memory": None, "ram": None,
        }
        ollama_api = str(self.settings["ollama_api"]).rstrip("/")
        try:
            get_json(f"{ollama_api}/api/version")
            services["ollama"] = ("Online", "Local API responding")
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            services["ollama"] = ("Offline", self._short_error(error))
        try:
            webui_url = str(self.settings["kim_chat_url"]).rstrip("/")
            _require_local_url(webui_url)
            with urllib.request.urlopen(webui_url, timeout=2.5) as response:
                services["webui"] = ("Online", f"HTTP {response.status}")
        except (OSError, urllib.error.URLError, ValueError) as error:
            services["webui"] = ("Offline", self._short_error(error))
        try:
            payload = get_json(f"{ollama_api}/api/ps")
            models = payload.get("models", [])
            name = models[0].get("name", "Unknown") if models else "None running"
            services["model"] = (str(name), f"{len(models)} model(s) loaded")
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError, AttributeError) as error:
            services["model"] = ("Unavailable", self._short_error(error))

        try:
            cpu_percent, self.cpu_previous = get_cpu_utilization(self.cpu_previous)
            reading["cpu"] = cpu_percent
            cpu_value = f"{cpu_percent:.0f}%" if cpu_percent is not None else "Sampling…"
            cpu_detail = "Current utilisation" if cpu_percent is not None else "Next sample in a few seconds"
            metrics["cpu"] = (cpu_value, cpu_detail, cpu_percent)
        except OSError as error:
            metrics["cpu"] = ("Unavailable", self._short_error(error), None)

        try:
            gpu_percent, temperature, used_mb, total_mb = get_gpu_metrics()
            gpu_mem_percent = 100.0 * used_mb / total_mb if total_mb > 0 else None
            reading["gpu"] = gpu_percent
            reading["gpu_memory"] = gpu_mem_percent
            metrics["gpu"] = (f"{gpu_percent:.0f}%", "GPU utilisation", gpu_percent)
            metrics["gpu_temp"] = (f"{temperature:.0f} °C", "NVIDIA GPU temperature", None)
            metrics["gpu_memory"] = (
                f"{used_mb:.0f} / {total_mb:.0f} MiB",
                "Used / total video memory",
                gpu_mem_percent,
            )
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
            unavailable = self._short_error(error)
            metrics["gpu"] = ("Unavailable", unavailable, None)
            metrics["gpu_temp"] = ("Unavailable", unavailable, None)
            metrics["gpu_memory"] = ("Unavailable", unavailable, None)

        try:
            ram_percent, used_gb, total_gb = get_ram_metrics()
            reading["ram"] = ram_percent
            metrics["ram"] = (
                f"{ram_percent:.0f}%",
                f"{used_gb:.1f} / {total_gb:.1f} GB used",
                ram_percent,
            )
        except OSError as error:
            metrics["ram"] = ("Unavailable", self._short_error(error), None)

        try:
            uptime = get_system_uptime()
            metrics["uptime"] = (format_uptime(uptime), "Since Windows started", None)
        except OSError as error:
            metrics["uptime"] = ("Unavailable", self._short_error(error), None)

        return {
            "services": services,
            "metrics": metrics,
            "reading": reading,
            "updated": datetime.now().strftime("%H:%M:%S"),
        }

    @staticmethod
    def _short_error(error: Exception) -> str:
        message = str(error).strip()
        return message[:75] if message else "Service not responding"

    def _poll_status_queue(self) -> None:
        try:
            while True:
                payload = self.status_queue.get_nowait()
                if "error" in payload:
                    if self.current_page == "dashboard":
                        self.refresh_label.configure(text=f"Monitor error: {payload['error']}")
                    continue
                services = payload.get("services", {})
                metrics = payload.get("metrics", {})
                reading = payload.get("reading", {})
                if isinstance(services, dict):
                    self.latest_services = services
                if isinstance(metrics, dict):
                    self.latest_metrics = metrics
                if isinstance(reading, dict):
                    self.readings.append(reading)
                if self.current_page == "dashboard":
                    self._render_dashboard()
                    self._draw_graph()
                    self.refresh_label.configure(text=f"Updated {payload.get('updated', '')}")
        except queue.Empty:
            pass
        self.after(150, self._poll_status_queue)

    def _render_dashboard(self) -> None:
        for key, widgets in self.service_widgets.items():
            value_widget, detail_widget = widgets
            value_text, detail_text = self.latest_services.get(
                key, ("Checking…", "Waiting for status check")
            )
            colour = GREEN if value_text == "Online" else RED if value_text == "Offline" else TEXT
            value_widget.configure(text=value_text, foreground=colour)
            detail_widget.configure(text=detail_text)

        for key, widgets in self.metric_widgets.items():
            value_widget, detail_widget, progress = widgets
            value_text, detail_text, percent = self.latest_metrics.get(
                key, ("--", "Waiting for sample", None)
            )
            value_widget.configure(text=value_text)
            detail_widget.configure(text=detail_text)
            if progress is not None:
                progress.configure(value=percent or 0)
                colour = RED if percent is not None and percent >= 85 else (
                    AMBER if percent is not None and percent >= 65 else GREEN
                )
                ttk.Style(self).configure(
                    f"{key}.Horizontal.TProgressbar",
                    background=colour,
                    troughcolor="#0b1727",
                    bordercolor="#0b1727",
                    lightcolor=colour,
                    darkcolor=colour,
                )
                progress.configure(style=f"{key}.Horizontal.TProgressbar")

    def _draw_graph(self) -> None:
        graph = getattr(self, "graph", None)
        if graph is None or not graph.winfo_exists():
            return
        graph.delete("all")
        width = max(graph.winfo_width(), 320)
        height = max(graph.winfo_height(), 100)
        left, right, top, bottom = 34, width - 12, 12, height - 23
        plot_height = bottom - top
        plot_width = right - left
        for value in (0, 25, 50, 75, 100):
            y = bottom - plot_height * value / 100
            graph.create_line(left, y, right, y, fill=CARD_BORDER)
            graph.create_text(4, y, text=str(value), anchor="w", fill=MUTED,
                              font=("Segoe UI", 7))
        legend_x = left + 6
        for key, (label, colour) in GRAPH_SERIES.items():
            graph.create_line(legend_x, 7, legend_x + 12, 7, fill=colour, width=2)
            graph.create_text(legend_x + 16, 7, text=label, anchor="w", fill=MUTED,
                              font=("Segoe UI", 8))
            legend_x += 73
            values = [sample.get(key) for sample in self.readings]
            points: list[float] = []
            for index, sample_value in enumerate(values):
                if sample_value is None:
                    continue
                x = left + plot_width * index / max(1, MAX_READINGS - 1)
                y = bottom - plot_height * max(0, min(100, sample_value)) / 100
                points.extend((x, y))
            if len(points) >= 4:
                graph.create_line(*points, fill=colour, width=2, smooth=True)

    def start_kim(self) -> None:
        path = Path(str(self.settings["start_kim_cmd"]))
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
        self._open_target(str(self.settings["kim_chat_url"]))

    def open_vscode(self) -> None:
        configured_path = str(self.settings.get("vscode_exe_path", ""))
        try:
            executable = find_vscode_executable(configured_path)
        except (OSError, ValueError) as error:
            messagebox.showerror(
                "VS Code path unavailable",
                f"{error}\n\nChoose Code.exe in Settings, or clear the path to use automatic detection.",
            )
            return
        if executable is None:
            messagebox.showerror(
                "VS Code not found",
                "Kim Control Centre could not find Code.exe in the standard Windows "
                "install locations or by locating code.cmd on PATH.\n\n"
                "Use Settings → Browse beside VS Code executable to select Code.exe.",
            )
            return
        try:
            subprocess.Popen(
                [str(executable), str(self.settings["projects_directory"])],
                cwd=str(executable.parent),
            )
        except OSError as error:
            messagebox.showerror("Could not open VS Code", f"Could not start {executable}:\n{error}")

    def open_folder(self, setting_key: str) -> None:
        self._open_target(str(self.settings[setting_key]))

    @staticmethod
    def _open_target(target: str) -> None:
        try:
            if target.startswith(("http://", "https://")):
                _require_local_url(target)
                if not webbrowser.open(target):
                    raise OSError("Windows could not open the local address.")
            elif os.name == "nt":
                os.startfile(target)
            else:
                raise OSError("Opening Windows folders is available on Windows only.")
        except (OSError, ValueError) as error:
            messagebox.showerror("Could not open location", f"{target}\n\n{error}")

    def launch_configured_app(self, setting_key: str, app_name: str) -> None:
        target = str(self.settings.get(setting_key, "")).strip()
        if not target:
            messagebox.showinfo(
                f"{app_name} not configured",
                f"Choose its launch file in Settings to enable this button.",
            )
            return
        path = Path(target)
        if not path.is_file():
            messagebox.showerror(
                f"Could not launch {app_name}",
                f"The configured launch file does not exist:\n{path}\n\nUpdate it in Settings.",
            )
            return
        suffix = path.suffix.casefold()
        try:
            if suffix in {".cmd", ".bat"}:
                subprocess.Popen(["cmd.exe", "/c", "call", str(path)], cwd=str(path.parent))
            elif suffix == ".py":
                subprocess.Popen([sys.executable, str(path)], cwd=str(path.parent))
            elif suffix == ".exe":
                subprocess.Popen([str(path)], cwd=str(path.parent))
            elif suffix == ".lnk" and os.name == "nt":
                os.startfile(str(path))
            else:
                raise ValueError("Choose a .exe, .cmd, .bat, .py or .lnk launch file.")
        except (OSError, ValueError) as error:
            messagebox.showerror(f"Could not launch {app_name}", str(error))

    @staticmethod
    def open_repository() -> None:
        repository_url = "https://github.com/notabanddude-hash/Kim-Control-Centre"
        try:
            if not webbrowser.open(repository_url):
                raise OSError("Windows could not open the repository page.")
        except OSError as error:
            messagebox.showerror("Could not open GitHub", str(error))


if __name__ == "__main__":
    try:
        app = ControlCentre()
    except RuntimeError as error:
        messagebox.showerror("Kim Control Centre", str(error))
        raise
    app.mainloop()
