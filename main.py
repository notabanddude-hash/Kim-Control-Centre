"""Kim Control Centre - local AI services dashboard."""

from __future__ import annotations

import ctypes
import csv
import ipaddress
import json
import os
import queue
import re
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
BLUE = "#58a6ff"
GREY = "#8391a3"
LOG_DIR = APP_DIR / "logs"
MAX_LOG_BYTES = 1_000_000
LOG_TAIL_BYTES = 750_000
SERVICE_STATES = {"Starting", "Restarting", "Stopping"}
SPINNER_FRAMES = ("◴", "◷", "◶", "◵")
LOG_LOCK = threading.Lock()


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


def redact_log_line(line: str) -> str:
    line = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", line)
    line = re.sub(
        r"(?i)\b(password|passwd|token|access[_-]?token|refresh[_-]?token|secret|"
        r"client[_-]?secret|credential|authorization|api[_-]?key)\b"
        r"(\s*[:=]\s*|\s+)([^,\r\n;]+)",
        r"\1\2[REDACTED]",
        line,
    )
    return re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|"
        r"xox[baprs]-[A-Za-z0-9-]{10,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)\b",
        "[REDACTED]",
        line,
    )


def append_service_log(service: str, line: str) -> None:
    record = f"{datetime.now().astimezone().isoformat(timespec='seconds')}  {redact_log_line(line.rstrip())}\n"
    with LOG_LOCK:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"{service}.log"
        with path.open("ab") as log_file:
            log_file.write(record.encode("utf-8", errors="replace"))
        if path.stat().st_size > MAX_LOG_BYTES:
            with path.open("rb") as log_file:
                log_file.seek(-LOG_TAIL_BYTES, os.SEEK_END)
                tail = log_file.read()
            with path.open("wb") as log_file:
                log_file.write(tail[tail.find(b"\n") + 1:])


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
        self.operation_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.refresh_lock = threading.Lock()
        self.process_lock = threading.Lock()
        self.managed_processes: dict[str, subprocess.Popen[str]] = {}
        self.log_warning_services: set[str] = set()
        self.operation_active = False
        self.service_states = {"ollama": "Offline", "webui": "Offline"}
        self.animation_frame = 0
        self.cpu_previous: tuple[int, int] | None = None
        self.readings: deque[dict[str, float | None]] = deque(maxlen=MAX_READINGS)
        self.latest_services: dict[str, tuple[str, str]] = {}
        self.latest_metrics: dict[str, tuple[str, str, float | None]] = {}
        self.metric_widgets: dict[str, tuple[ttk.Label, ttk.Label, ttk.Progressbar | None]] = {}
        self.service_widgets: dict[str, tuple[ttk.Label, ttk.Label]] = {}
        self.service_indicators: dict[str, tk.Canvas] = {}
        self.setting_vars: dict[str, tk.StringVar] = {}
        self.page: ttk.Frame | None = None
        self.current_page = "dashboard"
        self.profile_photo: tk.PhotoImage | None = None
        self.model_widgets: tuple[ttk.Label, ttk.Label] | None = None
        self.log_text: tk.Text | None = None
        self.control_buttons: list[ttk.Button] = []

        self.title("Kim Control Centre V1.2.0")
        self.geometry("1200x750")
        self.minsize(780, 520)
        self.configure(background=BG)
        self._configure_styles()
        self._build_shell()
        self.show_dashboard()
        self._load_profile_image()
        self._update_clock()
        self._poll_status_queue()
        self._poll_operation_queue()
        self._animate_status()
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
        ttk.Label(sidebar, text="CONTROL CENTRE  •  V1.2.0", background=SIDEBAR, foreground=MUTED,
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
        ttk.Button(sidebar, text="▤   Logs", style="Nav.TButton",
                   command=self.show_logs).pack(fill="x", pady=3)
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
        ttk.Label(header, text="Kim Control Centre V1.2.0", style="Header.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.clock_label = ttk.Label(header, text="", style="Muted.TLabel")
        self.clock_label.grid(row=0, column=1, sticky="e")
        scroll_host = ttk.Frame(main)
        scroll_host.grid(row=1, column=0, sticky="nsew")
        scroll_host.grid_rowconfigure(0, weight=1)
        scroll_host.grid_columnconfigure(0, weight=1)
        self.page_canvas = tk.Canvas(scroll_host, background=BG, highlightthickness=0)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")
        page_scrollbar = ttk.Scrollbar(
            scroll_host, orient="vertical", command=self.page_canvas.yview
        )
        page_scrollbar.grid(row=0, column=1, sticky="ns")
        self.page_canvas.configure(yscrollcommand=page_scrollbar.set)
        self.content = ttk.Frame(self.page_canvas)
        self.page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.content, anchor="nw"
        )
        self.content.bind(
            "<Configure>",
            lambda _event: self.page_canvas.configure(
                scrollregion=self.page_canvas.bbox("all")
            ),
        )
        self.page_canvas.bind(
            "<Configure>",
            lambda event: self.page_canvas.itemconfigure(
                self.page_canvas_window, width=event.width
            ),
        )
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

    def _clear_page(self, name: str) -> ttk.Frame:
        if self.page is not None:
            self.page.destroy()
        self.current_page = name
        self.page_canvas.yview_moveto(0)
        self.page = ttk.Frame(self.content)
        self.page.grid(row=0, column=0, sticky="nsew")
        self.page.grid_columnconfigure(0, weight=1)
        return self.page

    def show_dashboard(self) -> None:
        page = self._clear_page("dashboard")
        self.control_buttons.clear()
        self.service_indicators.clear()
        page.grid_rowconfigure(8, weight=1)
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
            indicator = tk.Canvas(
                top_line, width=12, height=12, background=CARD, highlightthickness=0
            )
            indicator.pack(side="left", padx=(0, 5))
            indicator.create_oval(2, 2, 10, 10, fill=GREY, outline="")
            self.service_indicators[key] = indicator
            ttk.Label(top_line, text=title, style="CardTitle.TLabel").pack(side="left")
            value = ttk.Label(card, text="Checking…", style="CardValue.TLabel")
            value.pack(in_=top_line, side="right")
            detail = ttk.Label(card, text="", style="CardTitle.TLabel")
            detail.pack(anchor="w", pady=(2, 0))
            self.service_widgets[key] = (value, detail)

        model_panel = ttk.Frame(page, style="Card.TFrame", padding=(12, 8))
        model_panel.grid(row=3, column=0, sticky="ew", padx=4, pady=(4, 2))
        ttk.Label(model_panel, text="ACTIVE AI MODEL", style="CardTitle.TLabel").pack(anchor="w")
        model_name = ttk.Label(model_panel, text="Checking…", style="CardValue.TLabel")
        model_name.pack(anchor="w", pady=(2, 0))
        model_detail = ttk.Label(
            model_panel, text="", style="CardTitle.TLabel", wraplength=760, justify="left"
        )
        model_detail.pack(anchor="w", pady=(2, 0))
        model_panel.bind(
            "<Configure>",
            lambda event: model_detail.configure(wraplength=max(240, event.width - 30)),
        )
        self.model_widgets = (model_name, model_detail)

        ttk.Label(page, text="LIVE PERFORMANCE", foreground=MUTED,
                  font=("Segoe UI Semibold", 9)).grid(row=4, column=0, sticky="w", pady=(9, 4))
        metric_frame = ttk.Frame(page)
        metric_frame.grid(row=5, column=0, sticky="ew")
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
        graph_panel.grid(row=6, column=0, sticky="nsew", padx=4, pady=(8, 4))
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
                  font=("Segoe UI Semibold", 9)).grid(row=7, column=0, sticky="w", pady=(8, 3))
        actions = ttk.Frame(page)
        actions.grid(row=8, column=0, sticky="new")
        launchers = [
            ("Start Kim", self.start_kim, "start_kim_cmd", True),
            ("Stop Kim", self.stop_kim, None, False),
            ("Restart Kim", self.restart_kim, None, False),
            ("Open Kim Chat", self.open_chat, None, False),
            ("View Server Logs", self.show_logs, None, False),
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
        self.action_cells: list[ttk.Frame] = []
        for index, (text, command, setting_key, accent) in enumerate(launchers):
            cell = ttk.Frame(actions)
            self.action_cells.append(cell)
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
            cell.grid_columnconfigure(0, weight=1)
            if text in {"Start Kim", "Stop Kim", "Restart Kim"}:
                self.control_buttons.append(button)
        actions.bind("<Configure>", lambda _event: self._layout_action_cells())
        self.after_idle(self._layout_action_cells)

        self._render_dashboard()
        self.after_idle(self._draw_graph)

    def _layout_action_cells(self) -> None:
        if not self.action_cells or not self.page:
            return
        width = self.page.winfo_width()
        columns = 2 if width < 680 else 3 if width < 1080 else 4
        actions = self.action_cells[0].master
        for column in range(4):
            actions.grid_columnconfigure(column, weight=0, uniform="")
        for column in range(columns):
            actions.grid_columnconfigure(column, weight=1, uniform="actions")
        for index, cell in enumerate(self.action_cells):
            cell.grid(
                row=index // columns, column=index % columns, sticky="ew", padx=3, pady=3
            )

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

    def show_logs(self) -> None:
        page = self._clear_page("logs")
        ttk.Label(page, text="Server Logs", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            page,
            text="Local Ollama and Open WebUI output. Log files are size-limited and credentials are redacted.",
            style="Muted.TLabel",
            wraplength=760,
        ).grid(row=1, column=0, sticky="w", pady=(2, 10))
        controls = ttk.Frame(page)
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 7))
        ttk.Button(controls, text="Refresh", style="Action.TButton",
                   command=self._refresh_log_display).pack(side="left", padx=(0, 5))
        ttk.Button(controls, text="Clear Display", style="Action.TButton",
                   command=self._clear_log_display).pack(side="left", padx=5)
        ttk.Button(controls, text="Copy", style="Action.TButton",
                   command=self._copy_log_display).pack(side="left", padx=5)
        log_panel = ttk.Frame(page, style="Card.TFrame", padding=5)
        log_panel.grid(row=3, column=0, sticky="nsew")
        page.grid_rowconfigure(3, weight=1)
        log_panel.grid_rowconfigure(0, weight=1)
        log_panel.grid_columnconfigure(0, weight=1)
        self.log_text = tk.Text(
            log_panel,
            background="#0e1929",
            foreground=TEXT,
            insertbackground=TEXT,
            wrap="none",
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(log_panel, orient="vertical", command=self.log_text.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(log_panel, orient="horizontal", command=self.log_text.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.log_text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self._refresh_log_display()

    def _refresh_log_display(self) -> None:
        if self.log_text is None or not self.log_text.winfo_exists():
            return
        sections: list[str] = []
        for service, title in (("ollama", "OLLAMA"), ("webui", "OPEN WEBUI")):
            path = LOG_DIR / f"{service}.log"
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                content = "(No log output captured yet.)"
            except OSError as error:
                content = f"(Could not read log file: {error})"
            sections.append(f"===== {title} =====\n{redact_log_line(content)}")
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", "\n\n".join(sections))
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def _clear_log_display(self) -> None:
        if self.log_text is not None and self.log_text.winfo_exists():
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")

    def _copy_log_display(self) -> None:
        if self.log_text is None or not self.log_text.winfo_exists():
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.log_text.get("1.0", "end-1c"))
        except tk.TclError as error:
            messagebox.showerror("Could not copy logs", str(error))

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
        model_status = ("Idle", "No model is loaded")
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
            if not isinstance(models, list):
                raise ValueError("Ollama returned an unexpected model list.")
            if models:
                model = models[0]
                if not isinstance(model, dict):
                    raise ValueError("Ollama returned unexpected model details.")
                name = str(model.get("name") or model.get("model") or "Unknown")
                memory = model.get("size")
                memory_text = (
                    f"{float(memory) / (1024**3):.2f} GiB"
                    if isinstance(memory, (int, float)) and not isinstance(memory, bool) and memory >= 0
                    else "Loaded memory unavailable"
                )
                context = model.get("context_length")
                context_text = (
                    f"{context:,} context tokens"
                    if isinstance(context, int) and not isinstance(context, bool)
                    else "Context length unavailable"
                )
                vram = model.get("size_vram")
                gpu_text = (
                    f"GPU allocation: {float(vram) / (1024**3):.2f} GiB"
                    if isinstance(vram, (int, float)) and not isinstance(vram, bool) and vram >= 0
                    else "GPU allocation: None reported"
                )
                model_status = (
                    name,
                    f"Loaded model memory: {memory_text}  ·  {context_text}  ·  {gpu_text}",
                )
            else:
                model_status = ("Idle", "No model is loaded")
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError, AttributeError) as error:
            model_status = ("Unavailable", self._short_error(error))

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
            "model": model_status,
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
                model = payload.get("model", ("Unavailable", "Model status not available"))
                metrics = payload.get("metrics", {})
                reading = payload.get("reading", {})
                if isinstance(services, dict):
                    self.latest_services = services
                    for service, (status, _detail) in services.items():
                        if service in self.service_states and self.service_states[service] not in SERVICE_STATES:
                            self.service_states[service] = status
                if isinstance(model, tuple) and len(model) == 2:
                    self.latest_services["model"] = model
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

    def _poll_operation_queue(self) -> None:
        try:
            while True:
                event = self.operation_queue.get_nowait()
                event_type = event.get("type")
                if event_type == "status":
                    service = str(event["service"])
                    status = str(event["status"])
                    self.service_states[service] = status
                    self.latest_services[service] = (status, str(event.get("detail", "")))
                    if self.current_page == "dashboard":
                        self._render_dashboard()
                elif event_type == "finished":
                    self.operation_active = False
                    for button in self.control_buttons:
                        if button.winfo_exists():
                            button.configure(state="normal")
                    if self.current_page == "dashboard":
                        self._render_dashboard()
                elif event_type == "error":
                    self.operation_active = False
                    for button in self.control_buttons:
                        if button.winfo_exists():
                            button.configure(state="normal")
                    if self.current_page == "dashboard":
                        self._render_dashboard()
                    messagebox.showerror("Kim service operation failed", str(event["message"]))
                elif event_type == "info":
                    messagebox.showinfo("Kim service status", str(event["message"]))
                elif event_type == "warning":
                    messagebox.showwarning("Kim Control Centre", str(event["message"]))
                elif event_type == "open_chat":
                    self.open_chat()
        except queue.Empty:
            pass
        self.after(100, self._poll_operation_queue)

    def _animate_status(self) -> None:
        if any(state in SERVICE_STATES for state in self.service_states.values()):
            self.animation_frame += 1
            if self.current_page == "dashboard":
                self._render_dashboard()
        self.after(180, self._animate_status)

    def _render_dashboard(self) -> None:
        for key, widgets in self.service_widgets.items():
            value_widget, detail_widget = widgets
            value_text, detail_text = self.latest_services.get(
                key, ("Checking…", "Waiting for status check")
            )
            if self.service_states[key] in SERVICE_STATES:
                value_text = self.service_states[key]
                detail_text = "Control Centre operation in progress"
            colours = {
                "Online": GREEN,
                "Starting": AMBER,
                "Restarting": BLUE,
                "Stopping": GREY,
                "Offline": RED,
            }
            colour = colours.get(value_text, GREY)
            value_widget.configure(
                text=f"{SPINNER_FRAMES[self.animation_frame % len(SPINNER_FRAMES)]} {value_text}"
                if value_text in SERVICE_STATES else value_text,
                foreground=colour,
            )
            detail_widget.configure(text=detail_text)
            indicator = self.service_indicators.get(key)
            if indicator is not None and indicator.winfo_exists():
                indicator.delete("all")
                indicator.create_oval(2, 2, 10, 10, fill=colour, outline="")

        if self.model_widgets is not None:
            model_name, model_detail = self.latest_services.get(
                "model", ("Checking…", "Waiting for model status")
            )
            self.model_widgets[0].configure(text=model_name)
            self.model_widgets[1].configure(text=model_detail)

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
        self._begin_service_action("start")

    def stop_kim(self) -> None:
        self._begin_service_action("stop")

    def restart_kim(self) -> None:
        self._begin_service_action("restart")

    def _begin_service_action(self, action: str) -> None:
        if self.operation_active:
            return
        if action in {"stop", "restart"}:
            with self.process_lock:
                ollama_process = self.managed_processes.get("ollama")
                owns_ollama = ollama_process is not None and ollama_process.poll() is None
            message = (
                "Only service processes started directly by this Control Centre will be stopped. "
                "An independently running Ollama server will be left alone."
            )
            if owns_ollama:
                message += "\n\nStopping Ollama may interrupt requests or connections from VS Code."
            if action == "restart":
                message += "\n\nRestart Kim now?"
            else:
                message += "\n\nStop Kim now?"
            if not messagebox.askyesno("Confirm service operation", message):
                return

        self.operation_active = True
        for button in self.control_buttons:
            if button.winfo_exists():
                button.configure(state="disabled")
        try:
            threading.Thread(
                target=self._service_action_worker,
                args=(action,),
                daemon=True,
                name=f"Kim-{action}",
            ).start()
        except RuntimeError as error:
            self.operation_active = False
            for button in self.control_buttons:
                if button.winfo_exists():
                    button.configure(state="normal")
            messagebox.showerror("Could not start service operation", str(error))

    def _service_action_worker(self, action: str) -> None:
        try:
            if action in {"stop", "restart"}:
                self._stop_managed_services()
            if action in {"start", "restart"}:
                self._start_services(restarting=action == "restart")
                self.operation_queue.put({"type": "open_chat"})
            if action == "stop":
                self.operation_queue.put({
                    "type": "info",
                    "message": (
                        "Stopped processes owned by Control Centre. Any independent or "
                        "fallback-launched server processes were left running."
                    ),
                })
            self.operation_queue.put({"type": "finished"})
        except Exception as error:
            for service in ("ollama", "webui"):
                try:
                    status = self._service_action_worker_status(service)
                except (OSError, ValueError, urllib.error.URLError):
                    status = "Offline"
                self._queue_service_state(
                    service,
                    status,
                    "Local service is responding" if status == "Online" else "Service is not responding",
                )
            self.operation_queue.put({"type": "error", "message": str(error)})

    def _queue_service_state(self, service: str, status: str, detail: str) -> None:
        self.operation_queue.put({
            "type": "status", "service": service, "status": status, "detail": detail,
        })

    def _service_action_worker_status(self, service: str) -> str:
        if self._service_is_online(service):
            return "Online"
        return "Offline"

    def _stop_managed_services(self) -> None:
        errors: list[str] = []
        for service in ("webui", "ollama", "fallback"):
            if service != "fallback" and self._get_live_process(service) is not None:
                self._queue_service_state(service, "Stopping", "Stopping Control Centre-owned process")
            try:
                self._stop_owned_process(service)
            except (OSError, subprocess.SubprocessError) as error:
                errors.append(f"{service}: {error}")
        for service in ("ollama", "webui"):
            status = self._service_action_worker_status(service)
            detail = (
                "Service is still responding; it was not started directly by Control Centre"
                if status == "Online" and self._get_live_process(service) is None
                else "Service stopped"
                if status == "Offline"
                else "Service is responding"
            )
            self._queue_service_state(service, status, detail)
        if errors:
            raise RuntimeError("Could not stop one or more owned processes: " + "; ".join(errors))

    def _start_services(self, restarting: bool = False) -> None:
        progress_state = "Restarting" if restarting else "Starting"
        for service in ("ollama", "webui"):
            self._queue_service_state(
                service, progress_state, "Checking for an existing local server"
            )
        pending: list[tuple[str, Path | None, bool]] = []
        all_services_offline = True
        for service in ("ollama", "webui"):
            if self._service_is_online(service):
                all_services_offline = False
                self._queue_service_state(service, "Online", "Already running; not starting another instance")
                continue
            owned_process = self._get_live_process(service)
            image_name = "ollama.exe" if service == "ollama" else "open-webui.exe"
            existing_process = owned_process is not None or self._is_process_image_running(image_name)
            executable = None if existing_process else self._resolve_server_executable(service)
            pending.append((service, executable, existing_process))

        missing = [service for service, executable, existing in pending if executable is None and not existing]
        if missing:
            fallback_alive = self._get_live_process("fallback") is not None
            can_use_fallback = (
                all_services_offline
                and not any(existing for _service, _executable, existing in pending)
            )
            if fallback_alive:
                pending = [("ollama", None, True), ("webui", None, True)]
            elif can_use_fallback:
                self._start_fallback_launcher()
                pending = [("ollama", None, True), ("webui", None, True)]
            else:
                missing_names = ", ".join(missing)
                raise RuntimeError(
                    f"Could not locate the executable for {missing_names}. "
                    "The Start-Kim.cmd fallback is not safe here because a service is "
                    "already running or starting."
                )

        deadline = time.monotonic() + 180
        for service, executable, existing in pending:
            if executable is not None:
                self._queue_service_state(service, progress_state, "Launching server executable")
                self._launch_server(service, executable)
            else:
                self._queue_service_state(
                    service, progress_state,
                    "Waiting for existing server" if existing else "Waiting for fallback launcher",
                )
            self._wait_for_service(service, deadline)
            self._queue_service_state(service, "Online", "Local service is responding")

    def _service_is_online(self, service: str) -> bool:
        if service == "ollama":
            api = str(self.settings["ollama_api"]).rstrip("/")
            try:
                get_json(f"{api}/api/version")
                return True
            except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
                return False
        if service == "webui":
            url = str(self.settings["kim_chat_url"]).rstrip("/")
            try:
                _require_local_url(url)
                with urllib.request.urlopen(url, timeout=2.5):
                    return True
            except (OSError, ValueError, urllib.error.URLError):
                return False
        raise ValueError(f"Unknown service: {service}")

    def _is_process_image_running(self, image_name: str) -> bool:
        if os.name != "nt":
            return False
        result = subprocess.run(
            ["tasklist.exe", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "tasklist returned an error."
            raise RuntimeError(f"Could not check for existing {image_name} processes: {detail}")
        return any(
            row and row[0].strip().casefold() == image_name.casefold()
            for row in csv.reader(result.stdout.splitlines())
        )

    def _resolve_server_executable(self, service: str) -> Path | None:
        if service == "ollama":
            candidates = (
                Path(str(self.settings["ollama_directory"])) / "ollama.exe",
                Path(shutil.which("ollama.exe") or shutil.which("ollama") or ""),
            )
        elif service == "webui":
            root = Path(str(self.settings["open_webui_directory"]))
            candidates = (
                root / "Environment" / "Scripts" / "open-webui.exe",
                root / "open-webui.exe",
                Path(shutil.which("open-webui.exe") or shutil.which("open-webui") or ""),
            )
        else:
            raise ValueError(f"Unknown service: {service}")
        for candidate in candidates:
            if str(candidate) and candidate.is_file():
                return candidate.resolve()
        return None

    def _get_live_process(self, service: str) -> subprocess.Popen[str] | None:
        with self.process_lock:
            process = self.managed_processes.get(service)
            if process is not None and process.poll() is not None:
                self.managed_processes.pop(service, None)
                return None
            return process

    def _launch_server(self, service: str, executable: Path) -> None:
        env = os.environ.copy()
        ollama_api = str(self.settings["ollama_api"]).rstrip("/")
        _require_local_url(ollama_api)
        ollama_parsed = urlsplit(ollama_api)
        ollama_port = ollama_parsed.port or 11434
        env["OLLAMA_MODELS"] = r"E:\AI stuff\Models"
        env["OLLAMA_BASE_URL"] = ollama_api
        env["OLLAMA_HOST"] = f"127.0.0.1:{ollama_port}"
        if service == "ollama":
            command = [str(executable), "serve"]
        else:
            webui_url = str(self.settings["kim_chat_url"]).rstrip("/")
            _require_local_url(webui_url)
            webui_port = urlsplit(webui_url).port or 8080
            env["DATA_DIR"] = os.path.join(
                str(self.settings["open_webui_directory"]), "Data"
            )
            command = [
                str(executable), "serve", "--host", "127.0.0.1",
                "--port", str(webui_port),
            ]
        process = subprocess.Popen(
            command,
            cwd=str(executable.parent),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self.process_lock:
            self.managed_processes[service] = process
        self._write_service_log(service, f"Control Centre launched {executable.name}.")
        self._start_log_reader(service, process)

    def _start_fallback_launcher(self) -> None:
        path = Path(str(self.settings["start_kim_cmd"]))
        if not path.is_file():
            raise RuntimeError(
                f"Server executables were not found and the fallback command is missing:\n{path}"
            )
        env = os.environ.copy()
        env["OLLAMA_MODELS"] = r"E:\AI stuff\Models"
        env["DATA_DIR"] = os.path.join(
            str(self.settings["open_webui_directory"]), "Data"
        )
        env["OLLAMA_BASE_URL"] = str(self.settings["ollama_api"]).rstrip("/")
        process = subprocess.Popen(
            ["cmd.exe", "/c", str(path)],
            cwd=str(path.parent),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self.process_lock:
            self.managed_processes["fallback"] = process
        self._write_service_log(
            "webui",
            "Control Centre used Start-Kim.cmd as a hidden fallback; its detached servers "
            "are not eligible for dashboard stop.",
        )
        self._start_log_reader("webui", process)

    def _start_log_reader(self, service: str, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return

        def read_output() -> None:
            try:
                for line in process.stdout:
                    self._write_service_log(service, line)
            except OSError as error:
                self._write_service_log(service, f"Could not read server output: {error}")
            finally:
                process.stdout.close()

        threading.Thread(
            target=read_output, daemon=True, name=f"Kim-{service}-logs"
        ).start()

    def _wait_for_service(self, service: str, deadline: float) -> None:
        while time.monotonic() < deadline:
            with self.process_lock:
                process = self.managed_processes.get(service)
            if process is not None and process.poll() is not None:
                with self.process_lock:
                    if self.managed_processes.get(service) is process:
                        self.managed_processes.pop(service, None)
                raise RuntimeError(
                    f"{service} exited before becoming ready. Check the Server Logs section."
                )
            if self._service_is_online(service):
                return
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        raise TimeoutError(
            f"{service} did not become ready within 180 seconds. Check its executable, "
            "local port and Server Logs."
        )

    def _stop_owned_process(self, service: str) -> bool:
        with self.process_lock:
            process = self.managed_processes.get(service)
        if process is None:
            return False
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        with self.process_lock:
            if self.managed_processes.get(service) is process:
                self.managed_processes.pop(service, None)
        self._write_service_log(
            service if service != "fallback" else "webui",
            "Control Centre stopped its owned process.",
        )
        return True

    def _write_service_log(self, service: str, line: str) -> None:
        try:
            append_service_log(service, line)
        except OSError as error:
            if service not in self.log_warning_services:
                self.log_warning_services.add(service)
                self.operation_queue.put({
                    "type": "warning",
                    "message": f"Could not write {service} log: {error}",
                })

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
