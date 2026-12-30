# Kim Control Centre

Version **V1.2.0** is a local Windows dashboard for managing Kim's Ollama and
Open WebUI services, monitoring system performance and viewing server logs.

## Requirements

- Windows 10 or later
- Python 3.13 (preferred) or Python 3.12, with Tkinter
- NVIDIA drivers and `nvidia-smi` for GPU utilisation, temperature and memory
- Ollama and Open WebUI for local AI service controls

No additional Python packages are required.

## Start the application

Double-click `Start-Control-Centre.cmd`, or run this in Command Prompt from
the project folder. The launcher prefers Python 3.13 and falls back to 3.12:

```cmd
py -3.13 main.py
```

The resizable, scrollable window opens at 1200 x 750. The dashboard shows CPU
and GPU utilisation, GPU temperature and memory, system RAM, Windows uptime,
individual Ollama and Open WebUI status, active model details and a scrolling
graph of the last 60 performance samples. Monitoring runs every five seconds
by default; change the interval in **Settings** or use **Refresh System
Information**.

## Service controls

**Start Kim**, **Stop Kim** and **Restart Kim** manage local services without
blocking the interface. Service startup may take up to 180 seconds. When the
configured server executables are present, the dashboard launches them
directly without a command window and binds both services to localhost:

- Ollama: `ollama.exe serve`, with `OLLAMA_MODELS=E:\AI stuff\Models`
- Open WebUI: `open-webui.exe serve --host 127.0.0.1 --port 8080`, with
  `DATA_DIR=E:\AI stuff\OpenWebUI\Data`
- Both receive `OLLAMA_BASE_URL=http://127.0.0.1:11434`

The configured `Start-Kim.cmd` remains a hidden fallback when both services
are offline and a direct executable cannot be found. Processes created by
direct launches are tracked; stop and restart only terminate those exact
processes, never other Python processes or an independently running Ollama
server. Services launched indirectly by the fallback command are not stopped
by the dashboard, because it cannot safely identify their child processes.
Process ownership is tracked for the current Control Centre session; servers
left running after the dashboard closes are treated as independent next time.
Stopping an Ollama process started directly by the dashboard may interrupt
VS Code requests, and confirmation is requested before stopping or restarting.
Starting or restarting successfully opens Kim Chat in the browser.

## Server logs

Open **Logs** in the sidebar or choose **View Server Logs**. The page displays
timestamped Ollama and Open WebUI output, with refresh, clear-display and copy
actions. Log files are stored under the local `logs` folder, are size-limited,
and redact common token, password and API-key fields. This folder is excluded
from Git. **Clear Display** only clears the visible text; it does not delete
saved log files.

## Settings and launchers

Use **Settings** to choose the `Start-Kim.cmd` path, launch files for
ACE-Step and Not A Band Radio, a project directory, an optional PNG profile
picture, a VS Code `Code.exe` path, and the refresh interval. VS Code is
detected automatically when possible; use its Browse button if detection
fails. ACE-Step and Not A Band Radio launch buttons remain disabled until a
launch file is configured. Supported launch files are `.exe`, `.cmd`, `.bat`,
`.py` and `.lnk`.

The default Start Kim path is `E:\AI stuff\Start-Kim.cmd`. It is only run when
needed as a fallback. Profile pictures and settings remain local in
`settings.json`; do not put passwords or API tokens there. The dashboard
checks only HTTP loopback addresses on this computer and keeps all managed
servers bound to localhost.

**Open GitHub Repository** intentionally opens this project's GitHub page in
your browser.
