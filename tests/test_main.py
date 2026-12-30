import json
import queue
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main


class FakePhotoImage:
    def __init__(self, master=None, width=64, height=64, file=None):
        self._width = width
        self._height = height

    def width(self):
        return self._width

    def height(self):
        return self._height

    def put(self, _colour, to=None):
        pass

    def write(self, filename, format=None):
        png = (
            b"\x89PNG\r\n\x1a\n"
            + b"\x00\x00\x00\x0dIHDR"
            + struct.pack(">II", self._width, self._height)
            + b"\x08\x06\x00\x00\x00"
            + b"\x00\x00\x00\x00IEND"
        )
        Path(filename).write_bytes(png)


class FakeProcess:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


class UpgradeTests(unittest.TestCase):
    def test_new_settings_defaults_preserve_personal_values(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            personal = {
                "profile_picture": r"C:\Users\David\kim.png",
                "ollama_api": "http://127.0.0.1:11434",
            }
            settings_path.write_text(json.dumps(personal), encoding="utf-8")
            with patch.object(main, "SETTINGS_FILE", settings_path):
                settings = main.load_settings()
            self.assertEqual(settings["profile_picture"], personal["profile_picture"])
            self.assertEqual(settings["ollama_api"], personal["ollama_api"])
            self.assertFalse(settings["start_with_windows"])
            self.assertFalse(settings["start_minimised_to_tray"])
            self.assertFalse(settings["auto_start_servers"])
            self.assertFalse(settings["tray_on_close"])
            self.assertEqual(settings["accent_colour"], "Cyan")
            self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8")), personal)

    def test_chat_profile_uses_dedicated_per_user_app_data(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(main.os.environ, {"LOCALAPPDATA": directory}):
                profile = main.chat_browser_profile_directory()
        self.assertEqual(profile, Path(directory) / "KimControlCentre" / "WebView2")
        self.assertNotEqual(profile, main.APP_DIR)

    def test_startup_shortcut_keeps_existing_v130_link_and_uses_v140_for_new_links(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            main.os.environ, {"APPDATA": directory}
        ):
            startup = (
                Path(directory) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
            )
            current = startup / "Kim Control Centre V1.4.0.lnk"
            self.assertEqual(main.startup_shortcut_path(), current)
            legacy = startup / main.LEGACY_STARTUP_SHORTCUT
            legacy.parent.mkdir(parents=True)
            legacy.touch()
            self.assertEqual(main.startup_shortcut_path(), legacy)

    def test_chat_status_poll_does_not_reload_an_existing_conversation(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.current_page = "chat"
        app.chat_connection_status = "Checking"
        app.chat_host_process = FakeProcess()
        app.chat_host_start_blocked = False
        app.chat_restart_pending = False
        app._start_chat_host = Mock()
        app._refresh_chat_page = Mock()
        app._set_chat_host_visible = Mock()
        app._on_chat_service_status("Online")
        app._start_chat_host.assert_not_called()
        app._refresh_chat_page.assert_called_once()

    def test_unexpected_host_exit_keeps_error_state_after_navigation_error(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        process = FakeProcess()
        app.chat_queue = queue.Queue()
        app.chat_queue.put({"type": "host_exited", "returncode": 1, "process": process})
        app.chat_host_process = process
        app.chat_host_hwnd = 101
        app.chat_host_visible = True
        app.chat_host_state = "ready"
        app.chat_host_error = "Navigation failed"
        app.chat_host_start_blocked = False
        app.chat_restart_pending = False
        app.current_page = "chat"
        app.chat_connection_status = "Online"
        app._refresh_chat_page = Mock()
        app.after = Mock()
        app._poll_chat_queue()
        self.assertEqual(app.chat_host_state, "error")
        self.assertEqual(app.chat_host_error, "Navigation failed")
        self.assertTrue(app.chat_host_start_blocked)
        self.assertIsNone(app.chat_host_process)

    def test_chat_server_requiring_sign_in_is_still_available(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.settings = {"kim_chat_url": "http://127.0.0.1:8080"}
        auth_response = main.urllib.error.HTTPError(
            "http://127.0.0.1:8080", 401, "Sign in required", {}, None
        )
        with patch.object(main.urllib.request, "urlopen", side_effect=auth_response):
            self.assertTrue(app._service_is_online("webui"))

    def test_chat_start_does_not_open_external_browser_after_service_start(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.operation_queue = queue.Queue()
        app._start_services = Mock()
        app._service_action_worker("start", open_chat_when_ready=False)
        event_types = []
        while not app.operation_queue.empty():
            event_types.append(app.operation_queue.get_nowait()["type"])
        self.assertEqual(event_types, ["finished"])

        app.operation_queue = queue.Queue()
        app._service_action_worker("start")
        event_types = []
        while not app.operation_queue.empty():
            event_types.append(app.operation_queue.get_nowait()["type"])
        self.assertEqual(event_types, ["open_chat", "finished"])

    def test_ico_wraps_scaled_png_without_modifying_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            profile_path = Path(directory) / "original.png"
            profile_path.write_bytes(b"the original image remains unchanged")
            profile_before = profile_path.read_bytes()
            icon_directory = Path(directory) / "app-data"
            with patch.dict(main.os.environ, {"LOCALAPPDATA": str(icon_directory)}), patch.object(
                main.tk, "PhotoImage", FakePhotoImage
            ):
                icon_path = main.create_application_icon(object(), str(profile_path))
            data = icon_path.read_bytes()
            self.assertEqual(data[:6], b"\x00\x00\x01\x00\x01\x00")
            self.assertEqual(struct.unpack("<II", data[14:22]), (len(data) - 22, 22))
            self.assertEqual(profile_path.read_bytes(), profile_before)

    def test_tray_failure_is_reported_and_hidden_window_is_restored(self):
        events = queue.Queue()
        tray = main.WindowsTray(Path("mock.ico"), events)
        with patch.object(tray, "_run_windows", side_effect=OSError("mock tray failure")):
            tray._run()
        self.assertEqual(events.get_nowait()["type"], "failed")

        app = main.ControlCentre.__new__(main.ControlCentre)
        app.tray_queue = queue.Queue()
        app.tray_queue.put({"type": "failed", "error": "mock tray failure"})
        app.tray_ready = True
        app.minimise_after_tray_ready = True
        app.tray_failure_reported = False
        app.winfo_viewable = Mock(return_value=False)
        app.deiconify = Mock()
        app.lift = Mock()
        app.after = Mock()
        with patch.object(main.messagebox, "showerror") as showerror:
            app._poll_tray_queue()
        self.assertFalse(app.tray_ready)
        self.assertFalse(app.minimise_after_tray_ready)
        app.deiconify.assert_called_once()
        app.lift.assert_called_once()
        showerror.assert_called_once()

    def test_close_does_not_hide_or_exit_when_enabled_tray_is_unavailable(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.settings = {"tray_on_close": True}
        app.tray_ready = False
        app.destroy = Mock()
        with patch.object(main.messagebox, "showwarning") as showwarning:
            app._on_window_close()
        app.destroy.assert_not_called()
        showwarning.assert_called_once()

    @unittest.skipUnless(main.os.name == "nt", "Windows tray APIs are Windows-only")
    def test_native_tray_initialisation_with_mocked_windows_api(self):
        events = queue.Queue()
        tray = main.WindowsTray(Path("mock.ico"), events)
        fake_windows = Mock()
        fake_windows.user32.RegisterClassW.return_value = 1
        fake_windows.user32.CreateWindowExW.return_value = 101
        fake_windows.user32.LoadImageW.return_value = 202
        fake_windows.user32.GetMessageW.return_value = 0
        fake_windows.shell32.Shell_NotifyIconW.return_value = True
        fake_windows.kernel32.GetModuleHandleW.return_value = 303
        fake_windows.kernel32.GetCurrentThreadId.return_value = 404
        with patch.object(main.ctypes, "windll", fake_windows):
            tray._run_windows()
        self.assertEqual(events.get_nowait()["type"], "ready")
        self.assertEqual(tray.window_handle, 0)
        self.assertGreaterEqual(fake_windows.shell32.Shell_NotifyIconW.call_count, 3)

    def test_resources_collect_ram_process_gpu_and_models(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.settings = {"ollama_api": "http://127.0.0.1:11434"}
        with patch.object(main, "get_ram_availability", return_value=(16.0, 8.0, 8.0)), patch.object(
            main, "get_top_process_memory", return_value=[("app.exe", 42, 512.0)]
        ), patch.object(main, "get_gpu_metrics", return_value=(5.0, 40.0, 1024.0, 12288.0)), patch.object(
            main, "get_json", return_value={"models": [{"name": "local-model"}]}
        ):
            resources = app._collect_resources()
        self.assertEqual(resources["ram"], (16.0, 8.0, 8.0))
        self.assertEqual(resources["processes"][0], ("app.exe", 42, 512.0))
        self.assertEqual(resources["gpu"], (1024.0, 12288.0))
        self.assertEqual(resources["models"][0]["name"], "local-model")

    def test_top_process_memory_parser_sorts_and_limits(self):
        output = "\n".join(
            f'"app{index}.exe","{index}","Console","1","{index * 1024:,} K"'
            for index in range(1, 13)
        )
        result = Mock(returncode=0, stdout=output, stderr="")
        with patch.object(main.os, "name", "nt"), patch.object(
            main.subprocess, "run", return_value=result
        ):
            processes = main.get_top_process_memory(10)
        self.assertEqual(len(processes), 10)
        self.assertEqual(processes[0][0], "app12.exe")
        self.assertEqual(processes[0][2], 12.0)

    def test_start_skips_services_that_are_already_online(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.settings = {}
        app.operation_queue = queue.Queue()
        app.process_lock = threading.Lock()
        app.managed_processes = {}
        app._service_is_online = lambda _service: True
        app._is_process_image_running = lambda _name: self.fail("must not scan processes")
        app._resolve_server_executable = lambda _service: self.fail("must not resolve executables")
        app._start_services()
        events = []
        while not app.operation_queue.empty():
            events.append(app.operation_queue.get_nowait())
        self.assertEqual(
            [event["status"] for event in events if event["status"] == "Online"],
            ["Online", "Online"],
        )

    def test_unload_posts_only_local_ollama_keep_alive_zero(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.settings = {"ollama_api": "http://127.0.0.1:11434"}
        app.operation_queue = queue.Queue()
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.object(main.urllib.request, "urlopen", return_value=response) as urlopen:
            app._unload_model_worker("local model")
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/generate")
        self.assertEqual(payload["model"], "local model")
        self.assertEqual(payload["keep_alive"], 0)
        self.assertEqual(app.operation_queue.get_nowait()["type"], "model_unloaded")

    def test_stop_only_terminates_process_handle_owned_by_control_centre(self):
        app = main.ControlCentre.__new__(main.ControlCentre)
        app.process_lock = threading.Lock()
        owned = FakeProcess()
        unrelated = FakeProcess()
        app.managed_processes = {"ollama": owned, "unrelated": unrelated}
        app._write_service_log = Mock()
        self.assertTrue(app._stop_owned_process("ollama"))
        self.assertTrue(owned.terminated)
        self.assertFalse(unrelated.terminated)
        self.assertIn("unrelated", app.managed_processes)


if __name__ == "__main__":
    unittest.main()
