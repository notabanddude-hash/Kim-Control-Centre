"""Kim Control Centre - local AI services dashboard."""

from __future__ import annotations

import ctypes
import base64
import csv
import ipaddress
import json
import os
import queue
import re
import shutil
import struct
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
APP_VERSION = "V1.9.0"
CHAT_HOST_EXECUTABLE = APP_DIR / "webview2_host" / "bin" / "Release" / "KimChatHost.exe"
LEGACY_STARTUP_SHORTCUT = "Kim Control Centre V1.3.0.lnk"
DEFAULT_SETTINGS = {
    "ai_directory": str(Path.home() / "AI"),
    "projects_directory": str(Path.home() / "AI" / "Projects"),
    "ollama_directory": str(Path.home() / "AI" / "Ollama"),
    "open_webui_directory": str(Path.home() / "AI" / "OpenWebUI"),
    "ollama_api": "http://127.0.0.1:11434",
    "kim_chat_url": "http://127.0.0.1:8080",
    "start_kim_cmd": str(Path.home() / "AI" / "Start-Kim.cmd"),
    "vscode_exe_path": "",
    "ace_step_path": "",
    "not_a_band_radio_path": "",
    "project_directory": str(APP_DIR),
    "profile_picture": "",
    "refresh_interval": 5,
    "tray_on_close": False,
    "start_with_windows": False,
    "start_minimised_to_tray": False,
    "auto_start_servers": False,
    "accent_colour": "Cyan",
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
NAVY = "#0b1220"
ACCENT_COLOURS = {
    "Cyan": CYAN,
    "Purple": "#b69cff",
    "Blue": "#58a6ff",
    "Green": "#3ddc97",
    "Pink": "#ff72b6",
    "Orange": "#ff9f43",
}
LOG_DIR = APP_DIR / "logs"
MAX_LOG_BYTES = 1_000_000
LOG_TAIL_BYTES = 750_000
SERVICE_STATES = {"Starting", "Restarting", "Stopping"}
SPINNER_FRAMES = ("◴", "◷", "◶", "◵")
LOG_LOCK = threading.Lock()


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def load_settings() -> dict[str, str | int | bool]:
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
            elif isinstance(settings[key], bool):
                if isinstance(value, bool):
                    settings[key] = value
            elif key == "accent_colour":
                if isinstance(value, str) and value in ACCENT_COLOURS:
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


def save_settings(settings: dict[str, str | int | bool]) -> None:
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


def get_ram_availability() -> tuple[float, float, float]:
    if os.name != "nt":
        raise OSError("Windows memory monitoring is unavailable on this platform.")
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows could not read memory status.")
    total_gb = status.ullTotalPhys / (1024**3)
    available_gb = status.ullAvailPhys / (1024**3)
    used_gb = total_gb - available_gb
    return total_gb, available_gb, used_gb


def get_top_process_memory(limit: int = 10) -> list[tuple[str, int, float]]:
    if os.name != "nt":
        raise OSError("Windows process memory monitoring is unavailable on this platform.")
    result = subprocess.run(
        ["tasklist.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "tasklist returned an error."
        raise RuntimeError(detail)
    processes: list[tuple[str, int, float]] = []
    for row in csv.reader(result.stdout.splitlines()):
        if len(row) < 5:
            continue
        match = re.search(r"([\d,]+)\s*K", row[-1], re.IGNORECASE)
        if not match:
            continue
        try:
            pid = int(row[1].replace(",", ""))
            memory_mb = int(match.group(1).replace(",", "")) / 1024
        except ValueError:
            continue
        processes.append((row[0], pid, memory_mb))
    return sorted(processes, key=lambda process: process[2], reverse=True)[:limit]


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


def chat_browser_profile_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise OSError("Windows did not provide the current user's local AppData directory.")
    return Path(local_app_data) / "KimControlCentre" / "WebView2"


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


def _write_ico_from_png(png_bytes: bytes, icon_path: Path) -> None:
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("The generated application icon is not a valid PNG.")
    width, height = struct.unpack(">II", png_bytes[16:24])
    if not 1 <= width <= 256 or not 1 <= height <= 256:
        raise ValueError("Application icon PNG dimensions must be at most 256 pixels.")
    directory = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack(
        "<BBBBHHII",
        width % 256,
        height % 256,
        0,
        0,
        1,
        32,
        len(png_bytes),
        22,
    )
    icon_path.write_bytes(directory + entry + png_bytes)


def _draw_fallback_icon(image: tk.PhotoImage) -> None:
    image.put(NAVY, to=(0, 0, image.width(), image.height()))
    for y in range(13, 52):
        for offset in range(-4, 5):
            image.put(CYAN, to=(13 + offset, y, 14 + offset, y + 1))
    for step in range(28):
        x = 20 + step
        upper_y = 33 - round(step * 0.68)
        lower_y = 31 + round(step * 0.68)
        for thickness in range(-3, 4):
            image.put(CYAN, to=(x, upper_y + thickness, x + 1, upper_y + thickness + 1))
            image.put(CYAN, to=(x, lower_y + thickness, x + 1, lower_y + thickness + 1))


def create_application_icon(root: tk.Misc, profile_picture: str) -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        icon_directory = Path(local_app_data) / "Kim Control Centre"
    else:
        icon_directory = Path.home() / "AppData" / "Local" / "Kim Control Centre"
    icon_directory.mkdir(parents=True, exist_ok=True)
    icon_path = icon_directory / "kim-control-centre.ico"
    png_path = icon_directory / "kim-control-centre.png"
    image: tk.PhotoImage | None = None
    try:
        if profile_picture:
            image = tk.PhotoImage(master=root, file=profile_picture)
            scale = max(1, (max(image.width(), image.height()) + 255) // 256)
            if scale > 1:
                image = image.subsample(scale, scale)
        if image is None:
            image = tk.PhotoImage(master=root, width=64, height=64)
            _draw_fallback_icon(image)
        image.write(str(png_path), format="png")
        _write_ico_from_png(png_path.read_bytes(), icon_path)
    except (OSError, tk.TclError, ValueError, struct.error):
        fallback = tk.PhotoImage(master=root, width=64, height=64)
        _draw_fallback_icon(fallback)
        fallback.write(str(png_path), format="png")
        _write_ico_from_png(png_path.read_bytes(), icon_path)
    finally:
        try:
            png_path.unlink()
        except FileNotFoundError:
            pass
    return icon_path


def _run_powershell(script: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("powershell.exe")
    if not executable:
        raise OSError("Windows PowerShell was not found; startup shortcuts are unavailable.")
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "Windows PowerShell returned an error."
        raise OSError(detail)
    return result


def startup_shortcut_path() -> Path:
    app_data = os.environ.get("APPDATA")
    if not app_data:
        raise OSError("Windows did not provide the current user's AppData directory.")
    startup_directory = (
        Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    )
    current_shortcut = startup_directory / f"Kim Control Centre {APP_VERSION}.lnk"
    legacy_shortcut = startup_directory / LEGACY_STARTUP_SHORTCUT
    return legacy_shortcut if legacy_shortcut.exists() else current_shortcut


def read_startup_shortcut(path: Path) -> tuple[str, str] | None:
    if not path.exists():
        return None
    quoted_path = str(path).replace("'", "''")
    script = (
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$link = $shell.CreateShortcut('{quoted_path}'); "
        "[pscustomobject]@{Target=$link.TargetPath;Arguments=$link.Arguments} "
        "| ConvertTo-Json -Compress"
    )
    result = _run_powershell(script)
    try:
        details = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise OSError("Windows returned an invalid startup shortcut response.") from error
    return str(details.get("Target", "")), str(details.get("Arguments", ""))


def startup_shortcut_is_ours(path: Path) -> bool:
    details = read_startup_shortcut(path)
    if details is None:
        return False
    target, arguments = details
    expected_target = Path(sys.executable).with_name("pythonw.exe")
    try:
        same_target = Path(target).resolve() == expected_target.resolve()
    except OSError:
        same_target = False
    return same_target and str(Path(__file__).resolve()) in arguments


def create_startup_shortcut(settings: dict[str, str | int | bool], icon_path: Path) -> Path:
    shortcut = startup_shortcut_path()
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    if shortcut.exists() and not startup_shortcut_is_ours(shortcut):
        raise FileExistsError(f"A different shortcut already exists at:\n{shortcut}")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise FileNotFoundError(f"Python's GUI executable was not found:\n{pythonw}")
    arguments = [str(Path(__file__).resolve()), "--startup"]
    if bool(settings.get("start_minimised_to_tray")):
        arguments.append("--minimised-to-tray")
    if bool(settings.get("auto_start_servers")):
        arguments.append("--auto-start-servers")
    ps_quote = lambda value: str(value).replace("'", "''")
    script = (
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$link = $shell.CreateShortcut('{ps_quote(shortcut)}'); "
        f"$link.TargetPath = '{ps_quote(pythonw)}'; "
        f"$link.Arguments = '{ps_quote(subprocess.list2cmdline(arguments))}'; "
        f"$link.WorkingDirectory = '{ps_quote(APP_DIR)}'; "
        f"$link.IconLocation = '{ps_quote(str(icon_path) + ',0')}'; "
        "$link.WindowStyle = 7; $link.Save()"
    )
    _run_powershell(script)
    return shortcut


class WindowsTray:
    WM_TRAY_CALLBACK = 0x8001
    WM_TRAY_COMMAND = 0x8002
    WM_TRAY_ICON_UPDATE = 0x8003
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_CONTEXTMENU = 0x007B
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONDBLCLK = 0x0203
    NIM_ADD = 0
    NIM_MODIFY = 1
    NIM_DELETE = 2
    NIM_SETVERSION = 4
    NIF_MESSAGE = 1
    NIF_ICON = 2
    NIF_TIP = 4
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    LR_DEFAULTSIZE = 0x0040
    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100

    def __init__(self, icon_path: Path, events: queue.Queue[dict[str, str]]) -> None:
        self.icon_path = icon_path
        self.events = events
        self.thread = threading.Thread(target=self._run, daemon=True, name="Kim-System-Tray")
        self.thread_id = 0
        self.window_handle = 0
        self.stop_requested = threading.Event()

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_requested.set()
        if self.window_handle:
            ctypes.windll.user32.PostMessageW(self.window_handle, self.WM_CLOSE, 0, 0)
        elif self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)

    def update_icon(self, icon_path: Path) -> None:
        self.icon_path = icon_path
        if self.window_handle:
            ctypes.windll.user32.PostMessageW(
                self.window_handle, self.WM_TRAY_ICON_UPDATE, 0, 0
            )

    def _run(self) -> None:
        if os.name != "nt":
            self.events.put({"type": "failed", "error": "The system tray is available on Windows only."})
            return
        if self.stop_requested.is_set():
            return
        try:
            self._run_windows()
        except Exception as error:
            self.events.put({"type": "failed", "error": str(error)})

    def _run_windows(self) -> None:
        from ctypes import wintypes as win_types

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        user32.RegisterClassW.restype = win_types.ATOM
        user32.RegisterClassW.argtypes = [ctypes.c_void_p]
        user32.CreateWindowExW.restype = win_types.HWND
        user32.CreateWindowExW.argtypes = [
            win_types.DWORD, win_types.LPCWSTR, win_types.LPCWSTR, win_types.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, win_types.HWND,
            win_types.HMENU, win_types.HINSTANCE, win_types.LPVOID,
        ]
        user32.LoadImageW.restype = win_types.HANDLE
        user32.LoadImageW.argtypes = [
            win_types.HANDLE, win_types.LPCWSTR, win_types.UINT,
            ctypes.c_int, ctypes.c_int, win_types.UINT,
        ]
        user32.CreatePopupMenu.restype = win_types.HMENU
        user32.AppendMenuW.argtypes = [
            win_types.HMENU, win_types.UINT, ctypes.c_size_t, win_types.LPCWSTR,
        ]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.DefWindowProcW.argtypes = [
            win_types.HWND, win_types.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        user32.DestroyWindow.argtypes = [win_types.HWND]
        user32.DestroyIcon.argtypes = [win_types.HICON]
        user32.DestroyMenu.argtypes = [win_types.HMENU]
        user32.PostMessageW.argtypes = [
            win_types.HWND, win_types.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        user32.GetCursorPos.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.argtypes = [win_types.HWND]
        user32.TrackPopupMenu.restype = win_types.UINT
        user32.TrackPopupMenu.argtypes = [
            win_types.HMENU, win_types.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, win_types.HWND, ctypes.c_void_p,
        ]
        shell32.Shell_NotifyIconW.argtypes = [win_types.DWORD, ctypes.c_void_p]
        shell32.Shell_NotifyIconW.restype = win_types.BOOL
        kernel32.GetModuleHandleW.restype = win_types.HMODULE
        kernel32.GetModuleHandleW.argtypes = [win_types.LPCWSTR]
        user32.GetMessageW.argtypes = [ctypes.c_void_p, win_types.HWND, win_types.UINT, win_types.UINT]
        user32.TranslateMessage.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
        self.thread_id = kernel32.GetCurrentThreadId()
        lresult = ctypes.c_ssize_t
        wparam = ctypes.c_size_t
        lparam = ctypes.c_ssize_t
        callback_type = ctypes.WINFUNCTYPE(lresult, win_types.HWND, win_types.UINT, wparam, lparam)

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NotifyIconData(ctypes.Structure):
            _fields_ = [
                ("cbSize", win_types.DWORD),
                ("hWnd", win_types.HWND),
                ("uID", win_types.UINT),
                ("uFlags", win_types.UINT),
                ("uCallbackMessage", win_types.UINT),
                ("hIcon", win_types.HICON),
                ("szTip", win_types.WCHAR * 128),
                ("dwState", win_types.DWORD),
                ("dwStateMask", win_types.DWORD),
                ("szInfo", win_types.WCHAR * 256),
                ("uVersion", win_types.UINT),
                ("szInfoTitle", win_types.WCHAR * 64),
                ("dwInfoFlags", win_types.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", win_types.HICON),
            ]

        class WindowClass(ctypes.Structure):
            _fields_ = [
                ("style", win_types.UINT),
                ("lpfnWndProc", callback_type),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", win_types.HINSTANCE),
                ("hIcon", win_types.HICON),
                ("hCursor", win_types.HANDLE),
                ("hbrBackground", win_types.HBRUSH),
                ("lpszMenuName", win_types.LPCWSTR),
                ("lpszClassName", win_types.LPCWSTR),
            ]

        class Message(ctypes.Structure):
            _fields_ = [
                ("hwnd", win_types.HWND),
                ("message", win_types.UINT),
                ("wParam", wparam),
                ("lParam", lparam),
                ("time", win_types.DWORD),
                ("pt_x", ctypes.c_long),
                ("pt_y", ctypes.c_long),
            ]

        notify = NotifyIconData()
        notify.cbSize = ctypes.sizeof(NotifyIconData)
        notify.uID = 1
        notify.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
        notify.uCallbackMessage = self.WM_TRAY_CALLBACK
        notify.szTip = "Kim Control Centre"

        def append_menu(menu: int, command_id: int, label: str) -> None:
            if not user32.AppendMenuW(menu, 0, command_id, label):
                raise OSError("Windows could not create the system-tray menu.")

        def show_context_menu(hwnd: int) -> None:
            menu = user32.CreatePopupMenu()
            if not menu:
                self.events.put({"type": "failed", "error": "Windows could not create the system-tray menu."})
                return
            try:
                append_menu(menu, 1, "Show Control Centre")
                append_menu(menu, 2, "Open Kim Chat")
                user32.AppendMenuW(menu, 0x0800, 0, None)
                append_menu(menu, 3, "Start Kim")
                append_menu(menu, 4, "Stop Kim")
                append_menu(menu, 5, "Restart Kim")
                user32.AppendMenuW(menu, 0x0800, 0, None)
                append_menu(menu, 6, "Settings")
                append_menu(menu, 7, "Exit Control Centre")
                point = wintypes.POINT()
                if not user32.GetCursorPos(ctypes.byref(point)):
                    raise OSError("Windows could not locate the pointer for the tray menu.")
                user32.SetForegroundWindow(hwnd)
                selected = user32.TrackPopupMenu(
                    menu,
                    self.TPM_RIGHTBUTTON | self.TPM_RETURNCMD,
                    point.x,
                    point.y,
                    0,
                    hwnd,
                    None,
                )
                if selected:
                    self.events.put({"type": "command", "command": str(selected)})
            finally:
                user32.DestroyMenu(menu)

        @callback_type
        def window_proc(hwnd: int, message: int, w_param: int, l_param: int) -> int:
            nonlocal notify, icon
            if message == self.WM_TRAY_CALLBACK:
                event = l_param & 0xFFFF
                if event == self.WM_LBUTTONDBLCLK:
                    self.events.put({"type": "command", "command": "1"})
                    return 0
                if event in {self.WM_CONTEXTMENU, self.WM_RBUTTONUP}:
                    try:
                        show_context_menu(hwnd)
                    except (OSError, ctypes.ArgumentError) as error:
                        self.events.put({"type": "failed", "error": str(error)})
                    return 0
            if message == self.WM_TRAY_COMMAND:
                self.events.put({"type": "command", "command": str(w_param)})
                return 0
            if message == self.WM_TRAY_ICON_UPDATE:
                updated_icon = user32.LoadImageW(
                    None,
                    str(self.icon_path),
                    self.IMAGE_ICON,
                    0,
                    0,
                    self.LR_LOADFROMFILE | self.LR_DEFAULTSIZE,
                )
                if updated_icon:
                    old_icon = icon
                    notify.hIcon = updated_icon
                    if shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(notify)):
                        icon = updated_icon
                        user32.DestroyIcon(old_icon)
                    else:
                        notify.hIcon = old_icon
                        user32.DestroyIcon(updated_icon)
                        self.events.put({
                            "type": "failed",
                            "error": "Windows could not update Kim's system-tray icon.",
                        })
                return 0
            if message == self.WM_CLOSE:
                shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(notify))
                user32.DestroyWindow(hwnd)
                return 0
            if message == self.WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, message, w_param, l_param)

        class_name = f"KimControlCentreTray_{os.getpid()}"
        instance = kernel32.GetModuleHandleW(None)
        window_class = WindowClass()
        window_class.lpfnWndProc = window_proc
        window_class.hInstance = instance
        window_class.lpszClassName = class_name
        atom = user32.RegisterClassW(ctypes.byref(window_class))
        if not atom:
            raise OSError("Windows could not register the system-tray message window.")
        hwnd = user32.CreateWindowExW(
            0, class_name, class_name, 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not hwnd:
            raise OSError("Windows could not create the system-tray message window.")
        self.window_handle = hwnd
        icon = user32.LoadImageW(
            None,
            str(self.icon_path),
            self.IMAGE_ICON,
            0,
            0,
            self.LR_LOADFROMFILE | self.LR_DEFAULTSIZE,
        )
        if not icon:
            user32.DestroyWindow(hwnd)
            raise OSError("Windows could not load Kim's ICO system-tray icon.")
        notify.hWnd = hwnd
        notify.hIcon = icon
        if not shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(notify)):
            user32.DestroyIcon(icon)
            user32.DestroyWindow(hwnd)
            raise OSError("Windows could not initialise Kim's system-tray icon.")
        notify.uVersion = 4
        shell32.Shell_NotifyIconW(self.NIM_SETVERSION, ctypes.byref(notify))
        self.events.put({"type": "ready"})
        message = Message()
        try:
            while True:
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(notify))
            user32.DestroyIcon(icon)
            self.window_handle = 0
            self.thread_id = 0


MAX_READINGS = 60
GRAPH_SERIES = {
    "cpu": ("CPU", CYAN),
    "gpu": ("GPU", PURPLE),
    "gpu_memory": ("VRAM", AMBER),
    "ram": ("RAM", GREEN),
}


import http.client
import socket

ACE_ROOT = Path(os.getenv("KIM_ACE_ROOT", Path.home() / "Music" / "ACE-Step-1.5"))
STUDIO_ROOT = ACE_ROOT / "Kim-Music-Studio"
STUDIO_URL = "http://127.0.0.1:8765"


def music_port_free(port):
    # A timeout alone cannot distinguish an unused port from a busy server.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def music_probe(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        if port == 8765:
            conn.request("GET", "/")
            response = conn.getresponse()
            return "Online" if response.status == 200 and response.read(65536) == (STUDIO_ROOT / "index.html").read_bytes() else "Port occupied"
        token = os.environ.get("ACESTEP_API_KEY")
        headers = {"Authorization": "Bearer " + token} if token else {}
        conn.request("GET", "/v1/models", headers=headers)
        response = conn.getresponse()
        if response.status in (401, 403):
            return "Key required"
        if response.status == 200 and isinstance(json.loads(response.read(262144)), (dict, list)):
            return "Online"
        return "Check server"
    except (ConnectionRefusedError, TimeoutError):
        return "Offline" if music_port_free(port) else "Busy or blocked"
    except (OSError, ValueError, http.client.HTTPException):
        return "Connection error"
    finally:
        conn.close()


class MusicStudio:
    def __init__(self, app, page):
        self.app, self.page = app, page
        self.events = queue.Queue()
        self.viewer = self.dashboard = self.api = None
        self.auto_pending = True
        self.checking = self.failed = self.shown = False
        self.last_size = None
        self.next_check = 0
        self.state = ("Checking", "Checking")
        page.grid_rowconfigure(2, weight=1)
        bar = ttk.Frame(page)
        bar.grid(row=0, column=0, sticky="ew", pady=5)
        ttk.Label(bar, text="Music Studio", style="Title.TLabel").pack(side="left")
        for title, action in (("Resources", app.show_resources), ("Music folder", self.outputs),
                              ("Open in Browser", self.browser), ("Retry view", self.retry)):
            ttk.Button(bar, text=title, command=action, style="Action.TButton").pack(side="right", padx=2)
        line = ttk.Frame(page)
        line.grid(row=1, column=0, sticky="ew", pady=6)
        self.start = ttk.Button(line, text="Start ACE-Step API", command=self.launch, style="Action.TButton", state="disabled")
        self.start.pack(side="left")
        self.label = ttk.Label(line, style="Muted.TLabel")
        self.label.pack(side="left", padx=12)
        self.frame = ttk.Frame(page, style="Card.TFrame")
        self.frame.grid(row=2, column=0, sticky="nsew")
        self.note = ttk.Label(page, text="Checking Music Studio…", style="Muted.TLabel")
        self.note.grid(row=2, column=0)
        self.tick()

    def outputs(self):
        try:
            library = ACE_ROOT.parent / "Kim-Music-Library"
            library.mkdir(parents=True, exist_ok=True)
            os.startfile(str(library))
        except OSError as error:
            messagebox.showerror("Music folder", str(error))

    def browser(self):
        if self.state[0] == "Online":
            webbrowser.open(STUDIO_URL)
        else:
            messagebox.showinfo("Music Studio", "Wait for Studio to come online or select Retry view.")

    def launch(self):
        if self.state[1] != "Offline" or (self.api and self.api.poll() is None):
            return
        self.auto_pending = False
        try:
            with socket.socket() as probe:
                probe.settimeout(.3)
                if probe.connect_ex(("127.0.0.1", 8001)) == 0:
                    return
            if not music_port_free(8001):
                self.next_check = 0
                return
            if not (ACE_ROOT / "start_api_server.bat").is_file():
                raise FileNotFoundError("Missing ACE-Step launcher")
            # Keep cmd syntax intact, including the space in the installation path.
            shell = os.environ.get("COMSPEC") or "cmd.exe"
            command = f'"{shell}" /d /c title Kim ACE-Step API 8001 && cd /d "{ACE_ROOT}" && call start_api_server.bat || pause'
            self.api = subprocess.Popen(command, executable=shell, cwd=str(ACE_ROOT),
                                        creationflags=subprocess.CREATE_NEW_CONSOLE)
            self.start.configure(state="disabled")
            self.next_check = 0
        except (OSError, KeyError) as error:
            messagebox.showerror("ACE-Step", str(error))

    def check(self):
        try:
            studio = music_probe(8765)
        except Exception as error:
            studio = type(error).__name__
        try:
            api = music_probe(8001)
        except Exception as error:
            api = type(error).__name__
        result = studio, api
        self.events.put(("status", result))

    def handle(self, studio, api):
        self.state = studio, api
        if self.auto_pending and api in ("Online", "Offline", "Key required"):
            self.auto_pending = False
            if api == "Offline":
                self.launch()
        if studio == "Offline" and self.dashboard is None and not self.failed:
            try:
                if not all((STUDIO_ROOT / name).is_file() for name in ("dashboard.py", "index.html", "style.css", "app.js")):
                    raise FileNotFoundError("Missing dashboard files in " + str(STUDIO_ROOT))
                if not music_port_free(8765):
                    self.note.configure(text="Port 8765 busy. Rechecking…")
                    return
                self.dashboard = subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "dashboard.py", "--no-browser", "--port", "8765", "--ace-port", "8001"],
                    cwd=str(STUDIO_ROOT), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            except OSError as error:
                self.problem(str(error))
        if studio != "Online" and self.dashboard and self.dashboard.poll() is not None:
            self.problem("Dashboard exited. Check port 8765 and select Retry view.")
        if studio == "Online" and not self.viewer and not self.failed and self.frame.winfo_ismapped():
            self.attach()
        elif not self.viewer and not self.failed:
            self.note.configure(text="Starting Music Studio…" if studio == "Offline" else "Studio • " + studio)

    def attach(self):
        try:
            exe = self.app._chat_host_executable()
            profile = self.app._chat_profile_directory()
            profile.mkdir(parents=True, exist_ok=True)
            self.viewer = subprocess.Popen([str(exe), f"--parent={self.frame.winfo_id()}", "--url=" + STUDIO_URL,
                "--profile=" + str(profile)], cwd=str(exe.parent), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            threading.Thread(target=self.read, args=(self.viewer,), daemon=True).start()
            self.note.configure(text="Opening the music interface…")
            self.deadline = time.monotonic() + 30
        except OSError as error:
            self.problem(str(error))

    def read(self, proc):
        try:
            for line in proc.stdout:
                try:
                    self.events.put((proc, json.loads(line)["type"]))
                except (ValueError, TypeError, KeyError):
                    continue
        finally:
            self.events.put((proc, "exit"))

    def send(self, line):
        if self.viewer:
            try:
                self.viewer.stdin.write(line + "\n")
                self.viewer.stdin.flush()
            except (OSError, ValueError):
                self.problem("Browser disconnected. Select Retry view.")

    def hide(self):
        if self.shown:
            self.send("hide")
        self.shown = False
        self.last_size = None

    def close_view(self):
        proc, self.viewer = self.viewer, None
        self.shown = False
        self.last_size = None
        if proc and proc.poll() is None:
            try:
                proc.stdin.write("close\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def problem(self, text):
        self.failed = True
        self.close_view()
        self.note.configure(text=text)
        self.note.grid()

    def retry(self):
        if self.viewer and not messagebox.askyesno("Reopen Studio?", "Unsaved text or audio in this view may be lost. Continue?"):
            return
        self.close_view()
        if self.dashboard and self.dashboard.poll() is not None:
            self.dashboard = None
        self.failed = False
        self.next_check = 0
        self.note.configure(text="Checking Music Studio…")
        self.note.grid()

    def tick(self):
        active = self.app.current_page == "music" and not self.app.tray_hidden
        now = time.monotonic()
        while not self.events.empty():
            source, value = self.events.get_nowait()
            if source == "status":
                self.checking = False
                if active:
                    self.handle(*value)
            elif source is self.viewer:
                if value == "ready":
                    self.deadline = None
                    self.note.grid_remove()
                elif value in ("exit", "error", "navigation_error"):
                    self.problem("Music view unavailable. Select Retry view or Open in Browser.")
        if not active:
            self.hide()
        else:
            if now >= self.next_check and not self.checking:
                self.checking = True
                self.next_check = now + 4
                threading.Thread(target=self.check, daemon=True).start()
            studio, api = self.state
            if api == "Offline" and self.api and self.api.poll() is None:
                api = "Starting • check console"
            self.start.configure(state="normal" if api == "Offline" else "disabled")
            vram = self.app.latest_metrics.get("gpu_memory", ("—",))[0]
            self.label.configure(text=f"Studio  {studio}     API  {api}     VRAM  {vram}")
            if self.viewer and self.deadline and now > self.deadline:
                self.problem("View timed out. Select Retry view.")
            if self.viewer and not self.deadline and self.frame.winfo_ismapped():
                size = self.frame.winfo_width(), self.frame.winfo_height()
                if min(size) > 1 and size != self.last_size:
                    self.last_size = size
                    self.send(f"resize|0|0|{size[0]}|{size[1]}")
                    if self.viewer and not self.shown:
                        self.send("show")
                        self.shown = self.viewer is not None
        self.app.after(180 if active else 450, self.tick)


class ControlCentre(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self.status_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.operation_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.tray_queue: queue.Queue[dict[str, str]] = queue.Queue()
        self.resource_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.chat_queue: queue.Queue[dict[str, object]] = queue.Queue()
        self.refresh_lock = threading.Lock()
        self.resource_lock = threading.Lock()
        self.process_lock = threading.Lock()
        self.chat_host_lock = threading.Lock()
        self.managed_processes: dict[str, subprocess.Popen[str]] = {}
        self.chat_host_process: subprocess.Popen[str] | None = None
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
        self.music = None
        self._chat_page: ttk.Frame | None = None
        self.current_page = "dashboard"
        self.sidebar: ttk.Frame | None = None
        self.main_area: ttk.Frame | None = None
        self.header: ttk.Frame | None = None
        self.scroll_host: ttk.Frame | None = None
        self.chat_browser_frame: ttk.Frame | None = None
        self.chat_notice: ttk.Frame | None = None
        self.chat_notice_label: ttk.Label | None = None
        self.chat_start_button: ttk.Button | None = None
        self.chat_status_label: ttk.Label | None = None
        self.chat_status_indicator: tk.Canvas | None = None
        self.chat_expand_button: ttk.Button | None = None
        self.chat_host_state = "stopped"
        self.chat_connection_status = "Checking"
        self.chat_host_error = ""
        self.chat_host_hwnd = 0
        self.chat_host_visible = False
        self.chat_host_start_blocked = False
        self.chat_restart_pending = False
        self.chat_resize_after_id: str | None = None
        self.chat_expanded = False
        self.chat_restore_state = "normal"
        self.chat_restore_geometry = ""
        self.tray_hidden = False
        self.profile_photo: tk.PhotoImage | None = None
        self.model_widgets: tuple[ttk.Label, ttk.Label] | None = None
        self.log_text: tk.Text | None = None
        self.control_buttons: list[ttk.Button] = []
        self.resource_ram_widgets: dict[str, ttk.Label] = {}
        self.resource_process_widgets: list[tuple[ttk.Label, ttk.Label, ttk.Label]] = []
        self.resource_model_list: tk.Listbox | None = None
        self.resource_status_label: ttk.Label | None = None
        self.resource_model_var: tk.StringVar | None = None
        self.resource_model_select: ttk.Combobox | None = None
        self.unload_model_button: ttk.Button | None = None
        self.resource_refresh_after_id: str | None = None
        self.logo_label: ttk.Label | None = None
        self.boolean_vars: dict[str, tk.BooleanVar] = {}
        self.accent_var: tk.StringVar | None = None
        self.resource_models: list[str] = []
        self.unload_active = False
        self.tray: WindowsTray | None = None
        self.tray_ready = False
        self.tray_failure_reported = False
        self.startup_launch = "--startup" in sys.argv
        self.minimise_after_tray_ready = (
            self.startup_launch and bool(self.settings["start_minimised_to_tray"])
        )
        self.accent_colour = str(self.settings["accent_colour"])
        self.accent_color = ACCENT_COLOURS[self.accent_colour]

        self.title(f"Kim Control Centre {APP_VERSION}")
        self.geometry("1200x750")
        self.minsize(780, 520)
        self.configure(background=BG)
        self.icon_path = create_application_icon(
            self, str(self.settings.get("profile_picture", "")).strip()
        )
        try:
            self.iconbitmap(default=str(self.icon_path))
        except tk.TclError:
            pass
        self._configure_styles()
        self._build_shell()
        self.show_dashboard()
        self._load_profile_image()
        self._update_clock()
        self._poll_status_queue()
        self._poll_operation_queue()
        self._poll_tray_queue()
        self._poll_resource_queue()
        self._poll_chat_queue()
        self._animate_status()
        self.refresh_status()
        self._schedule_status_refresh()
        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        if os.name == "nt":
            self.tray = WindowsTray(self.icon_path, self.tray_queue)
            try:
                self.tray.start()
            except RuntimeError as error:
                self.tray_queue.put({"type": "failed", "error": str(error)})
        if self.startup_launch and bool(self.settings["auto_start_servers"]):
            self.after(500, self.start_kim)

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
            background=self.accent_color,
            foreground="#06111c",
            padding=(12, 8),
            borderwidth=0,
            font=("Segoe UI Semibold", 9),
        )
        style.map(
            "Accent.TButton",
            background=[("active", self.accent_color), ("disabled", "#426477")],
        )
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

        self.sidebar = ttk.Frame(self, style="Sidebar.TFrame", padding=(18, 21))
        self.sidebar.grid(row=0, column=0, sticky="ns")
        self.sidebar.configure(width=215)
        self.sidebar.grid_propagate(False)
        self.logo_label = ttk.Label(
            self.sidebar, text="KIM", background=SIDEBAR, foreground=self.accent_color,
            font=("Segoe UI Semibold", 23),
        )
        self.logo_label.pack(anchor="w", pady=(0, 2))
        ttk.Label(self.sidebar, text=f"CONTROL CENTRE  •  {APP_VERSION}", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI Semibold", 8)).pack(anchor="w", pady=(0, 15))

        self.profile_canvas = tk.Canvas(
            self.sidebar, width=100, height=100, background=SIDEBAR, highlightthickness=0
        )
        self.profile_canvas.pack(anchor="center", pady=(0, 5))
        self.profile_hint = ttk.Label(
            self.sidebar, text="Choose a PNG in Settings", background=SIDEBAR, foreground=MUTED,
            font=("Segoe UI", 8),
        )
        self.profile_hint.pack(anchor="center", pady=(0, 17))

        ttk.Button(self.sidebar, text="⌂   Dashboard", style="Nav.TButton",
                   command=self.show_dashboard).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="▣   Chat", style="Nav.TButton",
                   command=self.show_chat).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="♫   Music Studio", style="Nav.TButton",
                   command=self.show_music).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="▤   Logs", style="Nav.TButton",
                   command=self.show_logs).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="▣   Resources", style="Nav.TButton",
                   command=self.show_resources).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="⚙   Settings", style="Nav.TButton",
                   command=self.show_settings).pack(fill="x", pady=3)
        ttk.Button(self.sidebar, text="Exit", style="Nav.TButton",
                   command=self.destroy).pack(side="bottom", fill="x", pady=(4, 14))
        ttk.Label(self.sidebar, text="LOCAL AI WORKSPACE", background=SIDEBAR, foreground=MUTED,
                  font=("Segoe UI", 8)).pack(side="bottom", anchor="w", pady=(0, 8))

        self.main_area = ttk.Frame(self, padding=(25, 19, 25, 18))
        self.main_area.grid(row=0, column=1, sticky="nsew")
        self.main_area.grid_columnconfigure(0, weight=1)
        self.main_area.grid_rowconfigure(1, weight=1)

        self.header = ttk.Frame(self.main_area)
        self.header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self.header.grid_columnconfigure(0, weight=1)
        ttk.Label(self.header, text=f"Kim Control Centre {APP_VERSION}", style="Header.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.clock_label = ttk.Label(self.header, text="", style="Muted.TLabel")
        self.clock_label.grid(row=0, column=1, sticky="e")
        self.scroll_host = ttk.Frame(self.main_area)
        self.scroll_host.grid(row=1, column=0, sticky="nsew")
        self.scroll_host.grid_rowconfigure(0, weight=1)
        self.scroll_host.grid_columnconfigure(0, weight=1)
        self.page_canvas = tk.Canvas(self.scroll_host, background=BG, highlightthickness=0)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")
        page_scrollbar = ttk.Scrollbar(
            self.scroll_host, orient="vertical", command=self.page_canvas.yview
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
            "<Configure>", self._resize_page_canvas,
        )
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

    def _clear_page(self, name: str) -> ttk.Frame:
        if self.current_page == "chat" and name != "chat":
            self._set_chat_expanded(False)
            self._set_chat_host_visible(False)
            if self.chat_resize_after_id is not None:
                self.after_cancel(self.chat_resize_after_id)
                self.chat_resize_after_id = None
        if self.current_page == "resources" and name != "resources":
            if self.resource_refresh_after_id is not None:
                self.after_cancel(self.resource_refresh_after_id)
                self.resource_refresh_after_id = None
        if self.page is not None:
            if self.current_page == "music" and self.music:
                self.music.hide()
                self.page.grid_remove()
            elif self.page is self._chat_page:
                self.page.grid_remove()
            else:
                self.page.destroy()
        self.current_page = name
        self.page_canvas.yview_moveto(0)
        self.page_canvas.itemconfigure(
            self.page_canvas_window,
            height=self.page_canvas.winfo_height() if name in ("chat", "music") else 0,
        )
        if name == "music" and self.music:
            self.page = self.music.page
            self.page.grid()
            return self.page
        if name == "chat" and self._chat_page is not None:
            self.page = self._chat_page
            self.page.grid()
            return self.page
        self.page = ttk.Frame(self.content)
        if name == "chat":
            self._chat_page = self.page
        self.page.grid(row=0, column=0, sticky="nsew")
        self.page.grid_columnconfigure(0, weight=1)
        return self.page

    def _resize_page_canvas(self, event: tk.Event) -> None:
        self.page_canvas.itemconfigure(self.page_canvas_window, width=event.width)
        if self.current_page in ("chat", "music"):
            self.page_canvas.itemconfigure(
                self.page_canvas_window, height=max(1, event.height)
            )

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

    def show_music(self) -> None:
        if self.current_page == "music":
            return
        page = self._clear_page("music")
        if self.music is None:
            self.music = MusicStudio(self, page)
        self.music.auto_pending = True
        self.music.next_check = 0

    def show_chat(self) -> None:
        if self.current_page == "chat" and self.page is not None:
            self.refresh_status()
            return

        reuse = self._chat_page is not None
        page = self._clear_page("chat")
        if reuse:
            self._refresh_chat_page()
            self.refresh_status()
            self.after_idle(self._schedule_chat_host_resize)
            return
        page.grid_rowconfigure(2, weight=1)
        ttk.Label(page, text="Chat", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        controls = ttk.Frame(page)
        controls.grid(row=1, column=0, sticky="ew", pady=(6, 8))
        self.chat_status_indicator = tk.Canvas(
            controls, width=12, height=12, background=BG, highlightthickness=0
        )
        self.chat_status_indicator.pack(side="left", padx=(2, 6))
        self.chat_status_label = ttk.Label(
            controls, text="Checking Open WebUI…", style="Muted.TLabel"
        )
        self.chat_status_label.pack(side="left", padx=(0, 10))
        ttk.Button(
            controls, text="Refresh Chat", style="Action.TButton",
            command=self._refresh_chat,
        ).pack(side="right", padx=(5, 0))
        ttk.Button(
            controls, text="Open in Browser", style="Action.TButton",
            command=self.open_chat,
        ).pack(side="right", padx=5)
        ttk.Button(
            controls, text="Reconnect", style="Action.TButton",
            command=self._reconnect_chat,
        ).pack(side="right", padx=5)
        self.chat_expand_button = ttk.Button(
            controls, text="Expand Chat", style="Action.TButton",
            command=self._toggle_chat_expanded,
        )
        self.chat_expand_button.pack(side="right", padx=5)
        ttk.Button(
            controls, text="Restart Chat Engine", style="Action.TButton",
            command=self._restart_chat_engine,
        ).pack(side="right", padx=5)

        stage = ttk.Frame(page, style="Card.TFrame")
        stage.grid(row=2, column=0, sticky="nsew", padx=2, pady=(0, 4))
        stage.grid_columnconfigure(0, weight=1)
        stage.grid_rowconfigure(0, weight=1)
        
        self.chat_browser_frame = ttk.Frame(stage, style="Card.TFrame")
        self.chat_browser_frame.grid(row=0, column=0, sticky="nsew")
        self.chat_notice = ttk.Frame(stage, style="Card.TFrame", padding=(20, 18))
        self.chat_notice.grid(row=0, column=0, sticky="nsew")
        self.chat_notice.grid_columnconfigure(0, weight=1)
        self.chat_notice.grid_rowconfigure(0, weight=1)
        self.chat_notice_label = ttk.Label(
            self.chat_notice,
            text="Checking the local Open WebUI service…",
            style="CardValue.TLabel",
            justify="center",
            wraplength=680,
        )
        self.chat_notice_label.grid(row=0, column=0, sticky="s", pady=(0, 10))
        self.chat_start_button = ttk.Button(
            self.chat_notice,
            text="Start Kim",
            style="Accent.TButton",
            command=self._start_chat_service,
        )
        self.chat_start_button.grid(row=1, column=0, sticky="n", pady=(0, 12))
        
        self.chat_browser_frame.bind("<Configure>", lambda _event: self._schedule_chat_host_resize())
        self.chat_browser_frame.bind("<Map>", lambda _event: self._schedule_chat_host_resize())
        self.chat_connection_status = "Checking"
        self.chat_host_start_blocked = False
        self._refresh_chat_page()
        self.refresh_status()
        self.after_idle(self._schedule_chat_host_resize)

    def _chat_profile_directory(self) -> Path:
        return chat_browser_profile_directory()

    def _chat_host_executable(self) -> Path:
        return CHAT_HOST_EXECUTABLE

    def _on_chat_service_status(self, status: str) -> None:
        self.chat_connection_status = status
        if status == "Online" and self.current_page == "chat":
            process = self.chat_host_process
            if (
                (process is None or process.poll() is not None)
                and not self.chat_host_start_blocked
                and not self.chat_restart_pending
            ):
                self._start_chat_host()
        elif status != "Online":
            self._set_chat_host_visible(False)
        self._refresh_chat_page()

    def _refresh_chat_page(self) -> None:
        if self.current_page != "chat":
            return
        status_label = getattr(self, "chat_status_label", None)
        indicator = getattr(self, "chat_status_indicator", None)
        if status_label is None or not status_label.winfo_exists():
            return

        colours = {
            "Online": GREEN,
            "Starting": AMBER,
            "Restarting": BLUE,
            "Stopping": GREY,
            "Offline": RED,
            "Checking": AMBER,
        }
        status = self.chat_connection_status
        if status == "Online" and self.chat_host_state != "ready":
            colours["Online"] = RED if self.chat_host_state == "error" else AMBER
        status_label.configure(
            text=("Browser error" if self.chat_host_state == "error"
                  else "Restarting browser…" if self.chat_restart_pending
                  else "Chat ready" if self.chat_host_state == "ready"
                  else "Server online · loading…") if status == "Online"
            else "Kim is starting…" if status in {"Starting", "Restarting"}
            else "Checking Open WebUI…" if status == "Checking"
            else "Disconnected from Open WebUI",
            foreground=colours.get(status, GREY),
        )

        if indicator is not None and indicator.winfo_exists():
            indicator.delete("all")
            indicator.create_oval(
                2, 2, 10, 10, fill=colours.get(status, GREY), outline=""
            )

        if status == "Offline":
            self._show_chat_notice("Kim is currently offline.", show_start=True)
            self._set_chat_host_visible(False)
        elif status in {"Starting", "Restarting", "Stopping"}:
            self._show_chat_notice("Kim is starting. Chat will connect when the service is ready.")
            self._set_chat_host_visible(False)
        elif status != "Online":
            self._show_chat_notice("Checking the local Open WebUI service…")
            self._set_chat_host_visible(False)
        elif self.chat_host_state == "error":
            detail = self.chat_host_error or "The embedded browser could not start."
            self._show_chat_notice(
                f"Embedded Chat is unavailable.\n\n{detail}\n\n"
                "Use Open in Browser as a fallback."
            )
            self._set_chat_host_visible(False)
        elif self.chat_host_state != "ready":
            self._show_chat_notice("Connecting to Kim's Open WebUI…")
            self._set_chat_host_visible(False)
        else:
            if self.chat_notice is not None:
                self.chat_notice.grid_remove()
            # Show only after Tk has mapped and measured the browser area.
            if self.tray_hidden:
                self._set_chat_host_visible(False)
            self._schedule_chat_host_resize()

        if self.chat_start_button is not None and self.chat_start_button.winfo_exists():
            self.chat_start_button.configure(
                state="disabled" if status in {"Starting", "Restarting", "Stopping"} else "normal"
            )

    def _show_chat_notice(self, message: str, show_start: bool = False) -> None:
        if self.chat_notice is not None:
            self.chat_notice.grid()
            self.chat_notice.lift()
        if self.chat_notice_label is not None:
            self.chat_notice_label.configure(text=message)
        if self.chat_start_button is not None:
            if show_start:
                self.chat_start_button.grid()
            else:
                self.chat_start_button.grid_remove()

    def _set_chat_host_visible(self, visible: bool) -> None:
        if visible == getattr(self, "chat_host_visible", False):
            return
        command = "show" if visible else "hide"
        if self._send_chat_host_command(command):
            self.chat_host_visible = visible
            self._write_service_log("chat", "Browser visibility: " + command)

    def _schedule_chat_host_resize(self) -> None:
        if self.current_page != "chat" or self.chat_browser_frame is None:
            return
        if self.chat_resize_after_id is not None:
            try:
                self.after_cancel(self.chat_resize_after_id)
            except tk.TclError:
                pass
        self.chat_resize_after_id = self.after(30, self._resize_chat_host)

    def _resize_chat_host(self) -> None:
        self.chat_resize_after_id = None
        if (
            self.current_page != "chat"
            or self.chat_browser_frame is None
            or not self.chat_browser_frame.winfo_exists()
        ):
            return
        width = self.chat_browser_frame.winfo_width()
        height = self.chat_browser_frame.winfo_height()
        if width <= 1 or height <= 1:
            return
        if (self.chat_host_state != "ready" or self.tray_hidden
                or self.chat_connection_status != "Online"
                or not self.chat_browser_frame.winfo_ismapped()):
            return
        # The native panel is the sole child of the dedicated browser frame.
        if not self._send_chat_host_command("resize", 0, 0, width, height):
            if not self.chat_host_visible:
                self._write_service_log("chat", "Browser resize command failed")
            return
        if not self.chat_host_visible:
            self._write_service_log("chat", f"Mapped browser frame {width}x{height}")
        self._set_chat_host_visible(True)

    def _start_chat_host(self) -> None:
        process = self.chat_host_process
        if process is not None and process.poll() is None:
            return
        host_executable = self._chat_host_executable()
        if not host_executable.is_file():
            self.chat_host_state = "error"
            self.chat_host_error = (
                f"Run {APP_DIR / 'Build-ChatHost.cmd'} to build the embedded browser component."
            )
            self.chat_host_start_blocked = True
            self._refresh_chat_page()
            return

        try:
            url = str(self.settings["kim_chat_url"]).rstrip("/")
            _require_local_url(url)
            profile_directory = self._chat_profile_directory()
            profile_directory.mkdir(parents=True, exist_ok=True)
            arguments = [
                str(host_executable),
                f"--parent={int(self.chat_browser_frame.winfo_id())}",
                f"--url={url}",
                f"--profile={profile_directory}",
            ]
            process = subprocess.Popen(
                arguments,
                cwd=str(host_executable.parent),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError, KeyError) as error:
            self.chat_host_state = "error"
            self.chat_host_error = str(error)
            self.chat_host_start_blocked = True
            self._refresh_chat_page()
            return

        self._write_service_log("chat", "Started embedded browser process")
        self.chat_host_process = process
        self.chat_host_state = "starting"
        self.chat_host_error = ""
        self.chat_host_hwnd = 0
        self.chat_host_visible = False
        self._refresh_chat_page()
        try:
            threading.Thread(
                target=self._read_chat_host_output,
                args=(process,),
                daemon=True,
                name="Kim-Chat-WebView2",
            ).start()
        except RuntimeError as error:
            self.chat_host_error = f"Could not monitor the embedded browser: {error}"
            self.chat_host_state = "error"
            self.chat_host_start_blocked = True
            self._send_chat_host_command("close")
            self._refresh_chat_page()

    def _read_chat_host_output(self, process: subprocess.Popen[str]) -> None:
        stream = process.stdout
        if stream is None:
            self.chat_queue.put({
                "type": "host_error", "message": "The embedded browser did not provide a status stream.",
                "process": process,
            })
            return
        try:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    event = {"type": "host_error", "message": line.strip()}
                if isinstance(event, dict):
                    event["process"] = process
                    self.chat_queue.put(event)
        except OSError as error:
            self.chat_queue.put({
                "type": "host_error", "message": str(error), "process": process,
            })
        finally:
            stream.close()
            return_code = process.wait()
            self.chat_queue.put({
                "type": "host_exited", "returncode": return_code, "process": process,
            })

    def _poll_chat_queue(self) -> None:
        try:
            while True:
                event = self.chat_queue.get_nowait()
                process = event.get("process")
                if process is not self.chat_host_process:
                    continue
                event_type = event.get("type")
                if event_type in ("attached", "ready", "navigation_error", "error", "host_error", "host_exited"):
                    self._write_service_log("chat", "Browser event: " + event_type)
                if event_type == "attached":
                    try:
                        self.chat_host_hwnd = int(event.get("hwnd", 0))
                    except (TypeError, ValueError):
                        self.chat_host_hwnd = 0
                    self._schedule_chat_host_resize()
                    if self.current_page != "chat" or self.tray_hidden:
                        self._set_chat_host_visible(False)
                elif event_type == "ready":
                    self.chat_host_state = "ready"
                    self.chat_host_error = ""
                    self.chat_host_start_blocked = False
                    self._refresh_chat_page()
                elif event_type == "navigation_error":
                    self.chat_host_state = "error"
                    self.chat_host_error = str(
                        event.get("message", "The local chat page could not be loaded.")
                    )
                    self._refresh_chat_page()
                elif event_type in {"error", "host_error"}:
                    self.chat_host_state = "error"
                    self.chat_host_error = str(event.get("message", "The browser host failed."))
                    self.chat_host_start_blocked = True
                    self._refresh_chat_page()
                elif event_type == "host_exited":
                    unexpected = not self.chat_restart_pending
                    self.chat_host_process = None
                    self.chat_host_hwnd = 0
                    self.chat_host_visible = False
                    if unexpected:
                        self.chat_host_state = "error"
                        if not self.chat_host_error:
                            self.chat_host_error = (
                                "The embedded browser closed unexpectedly "
                                f"(exit code {event.get('returncode')})."
                            )
                        self.chat_host_start_blocked = True
                    else:
                        self.chat_host_state = "stopped"
                    restart = self.chat_restart_pending
                    self.chat_restart_pending = False
                    if restart:
                        self.chat_host_start_blocked = False
                    self._refresh_chat_page()
                    if restart and self.current_page == "chat":
                        self._on_chat_service_status(self.chat_connection_status)
        except queue.Empty:
            pass
        self.after(100, self._poll_chat_queue)

    def _send_chat_host_command(self, command: str, *values: int) -> bool:
        process = getattr(self, "chat_host_process", None)
        if process is None or process.poll() is not None or process.stdin is None:
            return False
        line = "|".join((command,) + tuple(str(value) for value in values))
        try:
            with self.chat_host_lock:
                process.stdin.write(line + "\n")
                process.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def _restart_chat_engine(self) -> None:
        """Restart only the owned WebView2 helper, keeping its profile and both servers."""
        self._write_service_log("chat", "Requested browser restart")
        self._set_chat_host_visible(False)
        self.chat_restart_pending = False
        try:
            self._close_chat_host()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            self.chat_host_state = "error"
            self.chat_host_error = "Could not close the embedded browser. Please try again."
            self.chat_host_start_blocked = True
            self._refresh_chat_page()
            return
        self.chat_host_hwnd = 0
        self.chat_host_state = "stopped"
        self.chat_host_error = ""
        self.chat_host_start_blocked = False
        self._on_chat_service_status(self.chat_connection_status)
        self.refresh_status()

    def _refresh_chat(self) -> None:
        if self.chat_connection_status != "Online":
            self.refresh_status()
            return
        if self.chat_host_state == "ready" and self._send_chat_host_command("reload"):
            return
        self._start_chat_host()

    def _reconnect_chat(self) -> None:
        self.chat_host_start_blocked = False
        if self.chat_connection_status != "Online":
            process = self.chat_host_process
            if process is not None and process.poll() is None and self.chat_host_state == "error":
                self.chat_restart_pending = True
                if not self._send_chat_host_command("close"):
                    self.chat_restart_pending = False
                    self.chat_host_start_blocked = True
            self._begin_service_action("start", open_chat_when_ready=False)
            self.refresh_status()
            return
        process = self.chat_host_process
        if process is not None and process.poll() is None:
            if self.chat_host_state == "error":
                self.chat_restart_pending = True
                if not self._send_chat_host_command("close"):
                    self.chat_restart_pending = False
                    self.chat_host_start_blocked = True
                return
            if self.chat_host_state == "ready":
                self._send_chat_host_command("reload")
                return
        self._start_chat_host()

    def _start_chat_service(self) -> None:
        self._begin_service_action("start", open_chat_when_ready=False)

    def _toggle_chat_expanded(self) -> None:
        self._set_chat_expanded(not self.chat_expanded)

    def _set_chat_expanded(self, expanded: bool) -> None:
        if self.chat_expanded == expanded or self.current_page != "chat":
            return
        if self.sidebar is None or self.main_area is None or self.header is None:
            return
        self.chat_expanded = expanded
        if expanded:
            self.chat_restore_state = self.state()
            self.chat_restore_geometry = self.geometry()
            self.sidebar.grid_remove()
            self.header.grid_remove()
            self.main_area.configure(padding=8)
            self.main_area.grid_rowconfigure(0, weight=0)
            self.scroll_host.grid(row=0, column=0, sticky="nsew")
            self.chat_expand_button.configure(text="Restore Layout")
            if self.chat_restore_state != "zoomed":
                self.state("zoomed")
        else:
            self.sidebar.grid()
            self.header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
            self.main_area.configure(padding=(25, 19, 25, 18))
            self.main_area.grid_rowconfigure(0, weight=0)
            self.scroll_host.grid(row=1, column=0, sticky="nsew")
            self.chat_expand_button.configure(text="Expand Chat")
            if self.chat_restore_state == "normal":
                self.state("normal")
                if self.chat_restore_geometry:
                    self.geometry(self.chat_restore_geometry)
        self._schedule_chat_host_resize()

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
        self.boolean_vars = {
            key: tk.BooleanVar(value=bool(self.settings[key]))
            for key in (
                "tray_on_close",
                "start_with_windows",
                "start_minimised_to_tray",
                "auto_start_servers",
            )
        }
        self.accent_var = tk.StringVar(value=str(self.settings["accent_colour"]))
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

        options = ttk.Frame(page, style="Card.TFrame", padding=(14, 10))
        options.grid(row=3, column=0, sticky="ew", padx=4, pady=(10, 4))
        ttk.Label(options, text="WINDOWS STARTUP AND WINDOW BEHAVIOUR",
                  style="CardTitle.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 5))
        checkboxes = (
            ("tray_on_close", "Minimise to the system tray when closing"),
            ("start_with_windows", "Start Control Centre when Windows starts"),
            ("start_minimised_to_tray", "Start minimised to tray (Windows startup only)"),
            ("auto_start_servers", "Automatically start Kim's servers (Windows startup only)"),
        )
        for row, (key, label) in enumerate(checkboxes, start=1):
            ttk.Checkbutton(
                options, text=label, variable=self.boolean_vars[key]
            ).grid(row=row, column=0, sticky="w", pady=2)
        ttk.Label(options, text="Accent colour", style="CardTitle.TLabel").grid(
            row=5, column=0, sticky="w", pady=(8, 3)
        )
        ttk.Combobox(
            options,
            textvariable=self.accent_var,
            values=tuple(ACCENT_COLOURS),
            state="readonly",
            width=16,
        ).grid(row=6, column=0, sticky="w")
        options.grid_columnconfigure(0, weight=1)
        ttk.Label(
            page,
            text="Application launch paths must point to a .exe, .cmd, .bat, .py or .lnk file. "
                 "Leave a launcher path empty to keep its button disabled. Startup shortcuts "
                 "are created only after you confirm the prompt.",
            style="Muted.TLabel",
            wraplength=760,
        ).grid(row=4, column=0, sticky="w", pady=(10, 0))
        ttk.Button(page, text="Save Settings", style="Accent.TButton",
                   command=self._save_settings).grid(row=5, column=0, sticky="w", pady=13)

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

    def show_resources(self) -> None:
        page = self._clear_page("resources")
        page.grid_rowconfigure(3, weight=1)
        ttk.Label(page, text="Resources", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.resource_status_label = ttk.Label(
            page, text="Updating resource information…", style="Muted.TLabel"
        )
        self.resource_status_label.grid(row=1, column=0, sticky="w", pady=(2, 10))

        memory_panel = ttk.Frame(page, style="Card.TFrame", padding=(12, 9))
        memory_panel.grid(row=2, column=0, sticky="ew", padx=4, pady=4)
        for column in range(3):
            memory_panel.grid_columnconfigure(column, weight=1)
        self.resource_ram_widgets = {}
        for column, (key, label) in enumerate((
            ("total", "TOTAL INSTALLED RAM"),
            ("available", "AVAILABLE RAM"),
            ("used", "USED RAM"),
        )):
            card = ttk.Frame(memory_panel, style="Card.TFrame")
            card.grid(row=0, column=column, sticky="ew", padx=5)
            ttk.Label(card, text=label, style="CardTitle.TLabel").pack(anchor="w")
            value = ttk.Label(card, text="--", style="CardValue.TLabel")
            value.pack(anchor="w", pady=(3, 0))
            self.resource_ram_widgets[key] = value

        panels = ttk.Frame(page)
        panels.grid(row=3, column=0, sticky="nsew", pady=(6, 0))
        panels.grid_columnconfigure(0, weight=3)
        panels.grid_columnconfigure(1, weight=2)
        panels.grid_rowconfigure(0, weight=1)
        process_panel = ttk.Frame(panels, style="Card.TFrame", padding=(10, 8))
        process_panel.grid(row=0, column=0, sticky="nsew", padx=4, pady=3)
        ttk.Label(process_panel, text="TOP 10 PROCESSES BY MEMORY", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 5)
        )
        for column, heading in enumerate(("Application", "PID", "Memory")):
            ttk.Label(process_panel, text=heading, style="CardTitle.TLabel").grid(
                row=1, column=column, sticky="w", padx=3
            )
        process_panel.grid_columnconfigure(0, weight=1)
        self.resource_process_widgets = []
        for row in range(10):
            name = ttk.Label(process_panel, text="--", style="TLabel")
            pid = ttk.Label(process_panel, text="--", style="Muted.TLabel")
            memory = ttk.Label(process_panel, text="--", style="Muted.TLabel")
            name.grid(row=row + 2, column=0, sticky="w", padx=3, pady=2)
            pid.grid(row=row + 2, column=1, sticky="e", padx=5, pady=2)
            memory.grid(row=row + 2, column=2, sticky="e", padx=5, pady=2)
            self.resource_process_widgets.append((name, pid, memory))

        right_panel = ttk.Frame(panels)
        right_panel.grid(row=0, column=1, sticky="nsew")
        gpu_panel = ttk.Frame(right_panel, style="Card.TFrame", padding=(10, 8))
        gpu_panel.pack(fill="x", padx=4, pady=3)
        ttk.Label(gpu_panel, text="GPU MEMORY", style="CardTitle.TLabel").pack(anchor="w")
        self.resource_gpu_label = ttk.Label(gpu_panel, text="--", style="CardValue.TLabel")
        self.resource_gpu_label.pack(anchor="w", pady=(3, 0))

        model_panel = ttk.Frame(right_panel, style="Card.TFrame", padding=(10, 8))
        model_panel.pack(fill="both", expand=True, padx=4, pady=3)
        ttk.Label(model_panel, text="ACTIVE OLLAMA MODELS", style="CardTitle.TLabel").pack(
            anchor="w", pady=(0, 5)
        )
        model_list_frame = ttk.Frame(model_panel)
        model_list_frame.pack(fill="both", expand=True)
        self.resource_model_list = tk.Listbox(
            model_list_frame,
            height=8,
            background="#0e1929",
            foreground=TEXT,
            selectbackground=self.accent_color,
            selectforeground="#06111c",
            relief="flat",
            highlightthickness=0,
            font=("Segoe UI", 9),
        )
        self.resource_model_list.pack(side="left", fill="both", expand=True)
        model_scrollbar = ttk.Scrollbar(
            model_list_frame, orient="vertical", command=self.resource_model_list.yview
        )
        model_scrollbar.pack(side="right", fill="y")
        self.resource_model_list.configure(yscrollcommand=model_scrollbar.set)
        self.resource_model_list.bind("<<ListboxSelect>>", self._select_resource_model_list)
        self.resource_model_var = tk.StringVar()
        self.resource_model_select = ttk.Combobox(
            model_panel, textvariable=self.resource_model_var, state="readonly"
        )
        self.resource_model_select.pack(fill="x", pady=(6, 4))
        self.resource_model_select.bind(
            "<<ComboboxSelected>>", self._select_resource_model
        )
        self.unload_model_button = ttk.Button(
            model_panel,
            text="Unload Selected Model",
            style="Action.TButton",
            command=self._unload_selected_model,
            state="disabled",
        )
        self.unload_model_button.pack(anchor="w")
        if self.resource_refresh_after_id is None:
            self._schedule_resource_refresh()

    def _schedule_resource_refresh(self) -> None:
        if self.current_page != "resources":
            self.resource_refresh_after_id = None
            return
        self._refresh_resources()
        self.resource_refresh_after_id = self.after(5000, self._schedule_resource_refresh)

    def _refresh_resources(self) -> None:
        if not self.resource_lock.acquire(blocking=False):
            return

        def worker() -> None:
            try:
                self.resource_queue.put(self._collect_resources())
            except Exception as error:
                self.resource_queue.put({"error": self._short_error(error)})
            finally:
                self.resource_lock.release()

        try:
            threading.Thread(target=worker, daemon=True, name="Kim-Resource-Monitor").start()
        except RuntimeError as error:
            self.resource_lock.release()
            if self.resource_status_label is not None:
                self.resource_status_label.configure(text=f"Could not start resource monitor: {error}")

    def _collect_resources(self) -> dict[str, object]:
        errors: dict[str, str] = {}
        data: dict[str, object] = {"errors": errors}
        try:
            total, available, used = get_ram_availability()
            data["ram"] = (total, available, used)
        except OSError as error:
            errors["ram"] = self._short_error(error)
        try:
            data["processes"] = get_top_process_memory(10)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            errors["processes"] = self._short_error(error)
        try:
            _, _, used_mb, total_mb = get_gpu_metrics()
            data["gpu"] = (used_mb, total_mb)
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
            errors["gpu"] = self._short_error(error)
        try:
            api = str(self.settings["ollama_api"]).rstrip("/")
            payload = get_json(f"{api}/api/ps")
            models = payload.get("models", [])
            if not isinstance(models, list):
                raise ValueError("Ollama returned an unexpected model list.")
            data["models"] = [
                model for model in models if isinstance(model, dict)
            ]
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            errors["models"] = self._short_error(error)
        return data

    def _poll_resource_queue(self) -> None:
        try:
            while True:
                data = self.resource_queue.get_nowait()
                if self.current_page != "resources":
                    continue
                if "error" in data:
                    if self.resource_status_label is not None:
                        self.resource_status_label.configure(text=f"Resource monitor error: {data['error']}")
                    continue
                errors = data.get("errors", {})
                if isinstance(data.get("ram"), tuple):
                    total, available, used = data["ram"]
                    self.resource_ram_widgets["total"].configure(text=f"{total:.1f} GB")
                    self.resource_ram_widgets["available"].configure(text=f"{available:.1f} GB")
                    self.resource_ram_widgets["used"].configure(text=f"{used:.1f} GB")
                elif isinstance(errors, dict) and "ram" in errors:
                    self.resource_ram_widgets["total"].configure(text="Unavailable")
                    self.resource_ram_widgets["available"].configure(text=str(errors["ram"]))
                    self.resource_ram_widgets["used"].configure(text="Unavailable")

                processes = data.get("processes", [])
                for index, widgets in enumerate(self.resource_process_widgets):
                    if index < len(processes):
                        name, pid, memory = processes[index]
                        widgets[0].configure(text=name)
                        widgets[1].configure(text=str(pid))
                        widgets[2].configure(text=f"{memory:.1f} MiB")
                    else:
                        for widget in widgets:
                            widget.configure(text="--")
                if isinstance(data.get("gpu"), tuple):
                    used_mb, total_mb = data["gpu"]
                    self.resource_gpu_label.configure(
                        text=f"{used_mb:.0f} / {total_mb:.0f} MiB"
                    )
                elif isinstance(errors, dict) and "gpu" in errors:
                    self.resource_gpu_label.configure(text=f"Unavailable · {errors['gpu']}")

                models = data.get("models", [])
                selected_model = (
                    self.resource_model_var.get()
                    if self.resource_model_var is not None
                    else ""
                )
                self.resource_models = [
                    str(model.get("name") or model.get("model") or "Unknown")
                    for model in models
                ]
                if self.resource_model_list is not None:
                    self.resource_model_list.delete(0, "end")
                for model in models:
                    name = str(model.get("name") or model.get("model") or "Unknown")
                    memory = model.get("size")
                    vram = model.get("size_vram")
                    context = model.get("context_length")
                    parts = [name]
                    if isinstance(memory, (int, float)):
                        parts.append(f"{memory / (1024**3):.2f} GiB")
                    if isinstance(vram, (int, float)):
                        parts.append(f"VRAM {vram / (1024**3):.2f} GiB")
                    if isinstance(context, int):
                        parts.append(f"{context:,} tokens")
                    if self.resource_model_list is not None:
                        self.resource_model_list.insert("end", " · ".join(parts))
                if not models and self.resource_model_list is not None:
                    self.resource_model_list.insert("end", "Idle — no models loaded")
                if self.resource_model_select is not None:
                    self.resource_model_select.configure(values=self.resource_models)
                if self.resource_model_var is not None:
                    self.resource_model_var.set(
                        selected_model if selected_model in self.resource_models
                        else self.resource_models[0] if self.resource_models else ""
                    )
                    self._select_resource_model()
                if self.unload_model_button is not None:
                    self.unload_model_button.configure(
                        state="normal" if self.resource_models and not self.unload_active
                        else "disabled"
                    )
                if self.resource_status_label is not None:
                    error_text = "; ".join(
                        f"{name}: {detail}" for name, detail in errors.items()
                    ) if isinstance(errors, dict) else ""
                    self.resource_status_label.configure(
                        text=f"Updated {datetime.now().strftime('%H:%M:%S')}"
                        + (f" · {error_text}" if error_text else "")
                    )
        except queue.Empty:
            pass
        self.after(150, self._poll_resource_queue)

    def _select_resource_model(self, _event: tk.Event | None = None) -> None:
        selected = self.resource_model_var.get() if self.resource_model_var is not None else ""
        if selected and self.resource_model_list is not None:
            try:
                index = self.resource_models.index(selected)
                self.resource_model_list.selection_clear(0, "end")
                self.resource_model_list.selection_set(index)
                self.resource_model_list.see(index)
            except ValueError:
                return

    def _select_resource_model_list(self, _event: tk.Event | None = None) -> None:
        if self.resource_model_list is None or self.resource_model_var is None:
            return
        selected = self.resource_model_list.curselection()
        if selected and selected[0] < len(self.resource_models):
            self.resource_model_var.set(self.resource_models[selected[0]])

    def _unload_selected_model(self) -> None:
        model = self.resource_model_var.get().strip() if self.resource_model_var is not None else ""
        if not model or self.unload_active:
            return
        if not messagebox.askyesno(
            "Unload Ollama model?",
            f"Unload {model} from memory without stopping Ollama?\n\n"
            "This may interrupt active chats or VS Code requests using this model.",
        ):
            return
        self.unload_active = True
        if self.unload_model_button is not None:
            self.unload_model_button.configure(state="disabled")
        try:
            threading.Thread(
                target=self._unload_model_worker,
                args=(model,),
                daemon=True,
                name="Kim-Unload-Model",
            ).start()
        except RuntimeError as error:
            self.unload_active = False
            if self.unload_model_button is not None:
                self.unload_model_button.configure(state="normal")
            messagebox.showerror("Could not unload model", str(error))

    def _unload_model_worker(self, model: str) -> None:
        try:
            api = str(self.settings["ollama_api"]).rstrip("/")
            _require_local_url(api)
            body = json.dumps({
                "model": model,
                "prompt": "",
                "keep_alive": 0,
                "stream": False,
            }).encode("utf-8")
            request = urllib.request.Request(
                f"{api}/api/generate",
                data=body,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                response.read()
            self.operation_queue.put({"type": "model_unloaded", "model": model})
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            self.operation_queue.put({"type": "model_unload_error", "error": str(error)})

    def _refresh_log_display(self) -> None:
        if self.log_text is None or not self.log_text.winfo_exists():
            return
        sections: list[str] = []
        for service, title in (("chat", "CHAT ENGINE"), ("ollama", "OLLAMA"), ("webui", "OPEN WEBUI")):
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
        updated["accent_colour"] = self.accent_var.get()
        for key, variable in self.boolean_vars.items():
            updated[key] = variable.get()

        old_startup = bool(self.settings.get("start_with_windows", False))
        new_startup = bool(updated["start_with_windows"])
        startup_action = ""
        if new_startup:
            try:
                shortcut = startup_shortcut_path()
                exists = shortcut.exists()
                if exists and not startup_shortcut_is_ours(shortcut):
                    raise FileExistsError(
                        f"A different shortcut already exists at:\n{shortcut}"
                    )
                needs_approval = not old_startup or not exists
                if needs_approval and not messagebox.askyesno(
                    "Approve Windows startup shortcut?",
                    "Create a shortcut in your current user's Windows Startup folder?\n\n"
                    "This does not require administrator privileges.",
                ):
                    updated["start_with_windows"] = False
                    self.boolean_vars["start_with_windows"].set(False)
                    new_startup = False
                else:
                    startup_action = "create"
            except (OSError, FileNotFoundError, subprocess.SubprocessError) as error:
                updated["start_with_windows"] = old_startup
                self.boolean_vars["start_with_windows"].set(old_startup)
                new_startup = old_startup
                messagebox.showerror("Could not configure Windows startup", str(error))

        if old_startup and not new_startup:
            try:
                shortcut = startup_shortcut_path()
                if shortcut.exists():
                    if not startup_shortcut_is_ours(shortcut):
                        messagebox.showerror(
                            "Startup shortcut not changed",
                            f"The shortcut is not owned by Kim Control Centre and was left untouched:\n{shortcut}",
                        )
                        updated["start_with_windows"] = True
                        self.boolean_vars["start_with_windows"].set(True)
                    elif messagebox.askyesno(
                        "Remove startup shortcut?",
                        "Remove the Kim Control Centre shortcut from your current user's Startup folder?",
                    ):
                        startup_action = "remove"
                    else:
                        updated["start_with_windows"] = True
                        self.boolean_vars["start_with_windows"].set(True)
            except (OSError, subprocess.SubprocessError) as error:
                updated["start_with_windows"] = True
                self.boolean_vars["start_with_windows"].set(True)
                messagebox.showerror("Could not update Windows startup", str(error))

        try:
            save_settings(updated)
        except RuntimeError as error:
            messagebox.showerror("Settings not saved", str(error))
            return
        self.settings = updated

        if startup_action == "create":
            try:
                create_startup_shortcut(updated, self.icon_path)
            except (OSError, FileNotFoundError, subprocess.SubprocessError) as error:
                self.settings["start_with_windows"] = old_startup
                self.boolean_vars["start_with_windows"].set(old_startup)
                try:
                    save_settings(self.settings)
                except RuntimeError as save_error:
                    messagebox.showerror(
                        "Startup shortcut and settings failed",
                        f"{error}\n\nCould not restore the previous setting: {save_error}",
                    )
                else:
                    messagebox.showerror("Could not configure Windows startup", str(error))
        elif startup_action == "remove":
            try:
                shortcut.unlink()
            except OSError as error:
                self.settings["start_with_windows"] = True
                self.boolean_vars["start_with_windows"].set(True)
                try:
                    save_settings(self.settings)
                except RuntimeError as save_error:
                    messagebox.showerror(
                        "Startup shortcut and settings failed",
                        f"{error}\n\nCould not restore the previous setting: {save_error}",
                    )
                else:
                    messagebox.showerror("Could not remove startup shortcut", str(error))

        self._apply_accent_colour(str(updated["accent_colour"]))
        self._refresh_application_icon()
        self._load_profile_image()
        messagebox.showinfo("Settings saved", "Your settings have been saved locally.")

    def _apply_accent_colour(self, colour_name: str) -> None:
        if colour_name not in ACCENT_COLOURS:
            raise ValueError(f"Unknown accent colour: {colour_name}")
        self.accent_colour = colour_name
        self.accent_color = ACCENT_COLOURS[colour_name]
        style = ttk.Style(self)
        style.configure("Accent.TButton", background=self.accent_color)
        style.map(
            "Accent.TButton",
            background=[("active", self.accent_color), ("disabled", "#426477")],
        )
        style.configure("Performance.Horizontal.TProgressbar", background=self.accent_color)
        if self.logo_label is not None:
            self.logo_label.configure(foreground=self.accent_color)
        if self.resource_model_list is not None and self.resource_model_list.winfo_exists():
            self.resource_model_list.configure(selectbackground=self.accent_color)

    def _refresh_application_icon(self) -> None:
        try:
            self.icon_path = create_application_icon(
                self, str(self.settings.get("profile_picture", "")).strip()
            )
            self.iconbitmap(default=str(self.icon_path))
            if self.tray is not None and self.tray_ready:
                self.tray.update_icon(self.icon_path)
        except (OSError, tk.TclError, ValueError) as error:
            messagebox.showwarning(
                "Application icon not updated",
                f"The dashboard will keep its previous icon:\n{error}",
            )

    def _load_profile_image(self) -> None:
        self.profile_canvas.delete("all")
        self.profile_canvas.create_oval(
            10, 10, 90, 90, fill="#1a2c43", outline=self.accent_color, width=2
        )
        self.profile_canvas.create_text(
            50, 50, text="K", fill=self.accent_color, font=("Segoe UI Semibold", 32)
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
        except urllib.error.HTTPError as error:
            services["webui"] = ("Online", f"HTTP {error.code}")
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
                    webui_status = services.get("webui")
                    if isinstance(webui_status, tuple) and len(webui_status) == 2:
                        self._on_chat_service_status(str(webui_status[0]))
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
                    if service == "webui":
                        self._on_chat_service_status(status)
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
                elif event_type == "model_unloaded":
                    self.unload_active = False
                    if self.unload_model_button is not None and self.unload_model_button.winfo_exists():
                        self.unload_model_button.configure(
                            state="normal" if self.resource_models else "disabled"
                        )
                    messagebox.showinfo(
                        "Model unloaded",
                        f"{event['model']} was unloaded from Ollama memory.",
                    )
                    if self.current_page == "resources":
                        self._refresh_resources()
                elif event_type == "model_unload_error":
                    self.unload_active = False
                    if self.unload_model_button is not None and self.unload_model_button.winfo_exists():
                        self.unload_model_button.configure(state="normal")
                    messagebox.showerror("Could not unload model", str(event["error"]))
                elif event_type == "info":
                    messagebox.showinfo("Kim service status", str(event["message"]))
                elif event_type == "warning":
                    messagebox.showwarning("Kim Control Centre", str(event["message"]))
                elif event_type == "open_chat":
                    self.open_chat()
        except queue.Empty:
            pass
        self.after(100, self._poll_operation_queue)

    def _poll_tray_queue(self) -> None:
        try:
            while True:
                event = self.tray_queue.get_nowait()
                if event["type"] == "ready":
                    self.tray_ready = True
                    if self.minimise_after_tray_ready:
                        self.withdraw()
                elif event["type"] == "failed":
                    self.tray_ready = False
                    self.minimise_after_tray_ready = False
                    if not self.winfo_viewable():
                        self.deiconify()
                        self.lift()
                    if not self.tray_failure_reported:
                        self.tray_failure_reported = True
                        messagebox.showerror(
                            "System tray unavailable",
                            f"Kim Control Centre could not initialise its tray icon:\n\n"
                            f"{event.get('error', 'Unknown tray error')}\n\n"
                            "The dashboard will remain visible when minimising to tray is requested.",
                        )
                elif event["type"] == "command":
                    self._handle_tray_command(event.get("command", ""))
        except queue.Empty:
            pass
        self.after(100, self._poll_tray_queue)

    def _handle_tray_command(self, command: str) -> None:
        if command == "1":
            self._show_control_centre()
        elif command == "2":
            self.open_chat()
        elif command == "3":
            self.start_kim()
        elif command == "4":
            self.stop_kim()
        elif command == "5":
            self.restart_kim()
        elif command == "6":
            self.show_settings()
            self._show_control_centre(show_dashboard=False)
        elif command == "7":
            self.destroy()

    def _show_control_centre(self, show_dashboard: bool = True) -> None:
        if show_dashboard:
            self.show_dashboard()
        self.tray_hidden = False
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        if self.current_page == "chat":
            self._refresh_chat_page()

    def _on_window_close(self) -> None:
        if not bool(self.settings.get("tray_on_close", False)):
            self.destroy()
            return
        if self.tray_ready:
            self.tray_hidden = True
            self._set_chat_host_visible(False)
            self.withdraw()
            return
        messagebox.showwarning(
            "System tray unavailable",
            "The dashboard cannot be minimised because the system tray icon is not ready. "
            "It will remain visible; use Exit to close Control Centre.",
        )

    def destroy(self) -> None:
        if getattr(self, "music", None):
            self.music.close_view()
        try:
            self._close_chat_host()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            self._write_service_log("chat", "Browser shutdown failed")
        tray = getattr(self, "tray", None)
        if tray is not None:
            tray.stop()
        super().destroy()

    def _close_chat_host(self) -> None:
        process = getattr(self, "chat_host_process", None)
        if process is None:
            return
        self.chat_host_visible = False
        if process.poll() is None:
            try:
                if process.stdin is not None:
                    process.stdin.write("close\n")
                    process.stdin.flush()
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
            except (OSError, ValueError):
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=2)
        self.chat_host_process = None
        if process.stdin is not None:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass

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

    def _begin_service_action(self, action: str, open_chat_when_ready: bool = True) -> None:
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
                args=(action, open_chat_when_ready),
                daemon=True,
                name=f"Kim-{action}",
            ).start()
        except RuntimeError as error:
            self.operation_active = False
            for button in self.control_buttons:
                if button.winfo_exists():
                    button.configure(state="normal")
            messagebox.showerror("Could not start service operation", str(error))

    def _service_action_worker(self, action: str, open_chat_when_ready: bool = True) -> None:
        try:
            if action in {"stop", "restart"}:
                self._stop_managed_services()
            if action in {"start", "restart"}:
                self._start_services(restarting=action == "restart")
                if open_chat_when_ready:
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
            except urllib.error.HTTPError:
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
        env["OLLAMA_MODELS"] = str(Path(str(self.settings["ai_directory"])) / "Models")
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
        env["OLLAMA_MODELS"] = str(Path(str(self.settings["ai_directory"])) / "Models")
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
