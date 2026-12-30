# Kim Control Centre

Version 1.0 is a local Windows dashboard for launching Kim and viewing the
status of Ollama, Open WebUI, GPU temperature and memory, and system RAM.

## Requirements

- Windows 10 or later
- Python 3.12 (with Tkinter, included in the standard Windows installer)
- NVIDIA drivers and `nvidia-smi` for GPU monitoring
- Ollama and Open WebUI running locally for their live status to show as online

No additional Python packages are required.

## Start the application

Double-click `Start-Control-Centre.cmd`, or run this in Command Prompt from
the project folder:

```cmd
py -3.12 main.py
```

The window opens at 1200 x 750 and can be resized. Status checks run in the
background and refresh automatically; use **Refresh Information** to request
an immediate update.

## Configure Start Kim

Select **Settings** in the sidebar, browse to your `Start-Kim.cmd` file, then
save. The default path is `E:\AI stuff\Start-Kim.cmd`. This file is only started
when you click **Start Kim**.

Default service addresses are `http://127.0.0.1:11434` for Ollama and
`http://127.0.0.1:8080` for Kim Chat. Server status checks are restricted to
these local addresses.