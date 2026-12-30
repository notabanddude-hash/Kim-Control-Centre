# Kim Control Centre

Version 1.1.1 is a local Windows dashboard for launching Kim and monitoring
services and system performance.

## Requirements

- Windows 10 or later
- Python 3.13 (preferred) or Python 3.12, with Tkinter
- NVIDIA drivers and `nvidia-smi` for GPU utilisation, temperature, and memory
- Ollama and Open WebUI running locally for their live status to show as online

No additional Python packages are required.

## Start the application

Double-click `Start-Control-Centre.cmd`, or run this in Command Prompt from
the project folder. The launcher prefers Python 3.13 and falls back to 3.12:

```cmd
py -3.13 main.py
```

The resizable window opens at 1200 x 750. The dashboard shows CPU and GPU
utilisation, GPU temperature and memory, system RAM, Windows uptime, Ollama
and Open WebUI status, plus a scrolling graph of the last 60 performance
samples. Monitoring runs in the background every five seconds by default;
change the interval in **Settings** or use **Refresh System Information**.

## Settings and launchers

Use **Settings** to choose the `Start-Kim.cmd` path, launch files for
ACE-Step and Not A Band Radio, a project directory, an optional PNG profile
picture, a VS Code `Code.exe` path, and the refresh interval. VS Code is
detected automatically when possible; use its Browse button if detection
fails. ACE-Step and Not A Band Radio launch
buttons remain disabled until a launch file is configured. Supported launch
files are `.exe`, `.cmd`, `.bat`, `.py`, and `.lnk`.

The default Start Kim path is `E:\AI stuff\Start-Kim.cmd`. It is only run when
you click **Start Kim**. Profile pictures and settings are stored locally in
`settings.json`; do not put passwords or API tokens there.

Ollama and Kim Chat use `http://127.0.0.1:11434` and
`http://127.0.0.1:8080`. Status checks only accept HTTP loopback addresses on
this computer. **Open GitHub Repository** intentionally opens this project's
GitHub page in your browser.