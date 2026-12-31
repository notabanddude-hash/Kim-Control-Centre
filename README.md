# Kim Control Centre

Version **V1.4.0** is a local Windows dashboard for managing Kim's Ollama and
Open WebUI services, monitoring system performance and memory, and viewing
server logs. It also embeds the existing local Open WebUI chat in a Chat page.

## Requirements

- Windows 10 or later
- Python 3.13 (preferred) or Python 3.12 with Tkinter
- Ollama and Open WebUI for local AI service controls
- NVIDIA drivers and `nvidia-smi` for GPU measurements
- Microsoft Edge WebView2 Runtime for embedded Chat (the installed Evergreen
  runtime is used)
- .NET Framework 4.8 for the optional WinForms WebView2 host

The dashboard and Chat integration do not add packages to the Control Centre
Python environment or Open WebUI's Python environment. The separate browser
host uses Microsoft's pinned WebView2 NuGet package.

## Embedded Chat

Run `Build-ChatHost.cmd` once to build the separate .NET Framework 4.8
WebView2 host. It uses the installed .NET Framework compiler and MSBuild,
downloads the pinned Microsoft.Web.WebView2 package into the ignored
`webview2_host\.packages` build cache if needed, verifies its SHA-512 hash,
and builds the host under `webview2_host\bin\Release`. No .NET 10 SDK or
Python package is installed. On this computer, MSBuild warns that the .NET
Framework 4.8 targeting pack is absent, then successfully compiles using
framework assemblies from the installed runtime's GAC; no targeting pack was
installed. If the host has not been built, the dashboard still starts and
Chat explains how to build it; **Open in Browser** remains available as a
fallback.

The embedded browser is created on first entry to Chat and reused rather than
duplicated. It displays the existing Open WebUI at the configured local
`kim_chat_url`; it does not create or alter Open WebUI data, models,
personalities, memories, profile pictures or conversations. Sign in within
the embedded page if requested. WebView2 profile data, including its
browser-managed sign-in state, is stored under
`%LOCALAPPDATA%\KimControlCentre\WebView2`, outside the project and
`settings.json`.

The compact toolbar shows connection status and offers Refresh Chat, Open in
Browser, Reconnect and Expand Chat. Offline Chat shows **“Kim is currently
offline.”** and a Start Kim action that uses the existing service manager.
Routine status checks do not reload an open conversation. The embedded host
allows top-level navigation only to the configured local Open WebUI origin;
external HTTP(S) links open in the system browser. It exposes no Python API
to page content. WebView2 handles microphone permissions using its normal
browser permission flow; the host does not grant device permissions
automatically. Microphone, speech and file features depend on the Open WebUI
version and WebView2 support.

The helper stays hidden while another dashboard page is selected so returning
to Chat can reuse its active browser session. It closes when the Control
Centre exits. Minimise-to-tray keeps the dashboard and helper alive; the
embedded browser is not started merely by launching the dashboard.

## Start the application

Double-click `Start-Control-Centre.cmd`. The launcher creates and uses the
project-local `.venv` with Python 3.13, falling back to Python 3.12 if
necessary. It installs no packages. To start it from Command Prompt:

```cmd
Start-Control-Centre.cmd
```

The resizable, scrollable window opens at 1200 x 750. The dashboard shows CPU
and GPU utilisation, GPU temperature and memory, system RAM, Windows uptime,
individual Ollama and Open WebUI status, active model details and a scrolling
graph of the last 60 performance samples. Dashboard monitoring uses the
configured refresh interval.

## Tray and application icon

On Windows, Kim adds a system-tray icon with Show Control Centre, Open Kim
Chat, Start Kim, Stop Kim, Restart Kim, Settings and Exit actions. Double-click
the tray icon to restore the dashboard. **Minimise to the system tray when
closing** is an optional setting and is off by default. If tray setup fails,
the dashboard remains visible rather than being hidden.

The configured profile picture is copied into a local ICO for the window,
taskbar and tray; the original photo is not modified. If it cannot be used,
the app generates a dark-navy icon with a cyan K. Generated icon files are
stored in the current user's local application data folder.

## Service controls

**Start Kim**, **Stop Kim** and **Restart Kim** work in the background so the
interface stays responsive. Startup may take up to 180 seconds. When the
configured executables are present, the dashboard launches them directly
without a command window and binds both services to localhost:

- Ollama: `ollama.exe serve`, with `OLLAMA_MODELS=<AI directory>\Models`
- Open WebUI: `open-webui.exe serve --host 127.0.0.1 --port 8080`, with
  `DATA_DIR=<Open WebUI directory>\Data`
- Both receive `OLLAMA_BASE_URL=http://127.0.0.1:11434`

The configured `Start-Kim.cmd` remains a hidden fallback when both services
are offline and a direct executable cannot be found. Stop and restart only
terminate exact process handles created by this Control Centre; independently
started services and fallback-launched child processes are not terminated.
Process ownership lasts for the current Control Centre session. Confirmation
is requested before stopping or restarting. Stopping a managed Ollama process
may interrupt active VS Code requests.

## Resources and model management

The **Resources** page refreshes every five seconds without blocking the
interface. It displays installed, available and used RAM, the top ten
processes by memory consumption, GPU memory and active Ollama models. The
dashboard never terminates applications. Select an active model and choose
**Unload Selected Model** to unload it without stopping Ollama; confirmation
warns that active chats or VS Code requests may be interrupted.

## Optional Windows startup

In **Settings**, these options are off by default:

- Start Control Centre when Windows starts
- Start minimised to tray
- Automatically start Kim's servers

The app uses only the current user's Startup folder and requires no
administrator privileges. Enabling Windows startup prompts before creating
the shortcut. The other two startup options take effect when launched through
that shortcut.

## Logs, settings and launchers

The **Logs** page displays timestamped Ollama and Open WebUI output with
refresh, clear-display and copy actions. Log files are local, size-limited,
redact common credentials and tokens, and are excluded from Git.

Settings and the profile-picture path remain local in `settings.json`.
Settings include the launch paths for `Start-Kim.cmd`, VS Code, ACE-Step and
Not A Band Radio, a project directory, refresh interval, tray behaviour,
startup options and one of six accent colours. Dark navy remains the
background. Do not put passwords or API tokens in settings.

An existing V1.3.0 Windows Startup shortcut is reused in place to preserve
the configured startup behaviour; new shortcuts use the V1.4.0 name.

**Open GitHub Repository** intentionally opens this project's GitHub page in
your browser.

## Local settings

Keep your existing settings.json backed up outside Git before updating an older checkout. Local settings are now ignored. Configure your own folders in Settings. Set KIM_ACE_ROOT to the ACE-Step installation folder before starting the app.
