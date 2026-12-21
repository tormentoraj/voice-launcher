"""CLI entry point for Voice Launcher."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

# Ensure local imports work when run as `python main.py ...`
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from brain import Brain  # noqa: E402
from core import Pipeline  # noqa: E402
from index import AppIndex  # noqa: E402


def _bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return _HERE


def _user_dir() -> Path:
    """Writable dir for logs/config."""
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        p = Path(base) / "VoiceLauncher" if base else _bundle_dir()
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except Exception:
            return Path.home()
    return _HERE


APP_DIR = _user_dir()
BUNDLE_DIR = _bundle_dir()
LOG_PATH = APP_DIR / "voice_launcher.log"
CONFIG_PATH = APP_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "hotkey": "ctrl+alt+space",
    "ui_hotkey": "ctrl+space",
    "energy_threshold": 250,
    "silence_seconds": 0.7,
    "max_seconds": 9,
    "search_engine": "https://www.google.com/search?q=",
    "app_aliases": {"chrome": "Google Chrome", "edge": "Microsoft Edge"},
    # Recognition tuning
    "audio_mode": True,          # Native Cactus audio->tool pass (used only when stt_backend=cactus)
    "transcription_language": "en",
    "whistle_weights": None,     # optional tuned whistle.cact path (cactus backend)
    "stt_backend": "faster-whisper",  # faster-whisper | moonshine | cactus
    "stt_model": "base.en",           # e.g. base.en / small.en / moonshine/base
    "stt_compute_type": "int8",       # faster-whisper compute type
    "stt_device": "cpu",
    "max_keywords": 40,
    "recognition_keywords": [],  # extra phrases to bias toward
    # Once artifacts are cached, point Cactus at local files and forbid HF calls.
    "offline_mode": True,
}


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def setup_logging() -> None:
    handlers: list[logging.Handler] = []
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(LOG_PATH, encoding="utf-8"))
    except Exception:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers or [logging.NullHandler()],
    )

    # Keep third-party download chatter out of the terminal. Set these before
    # Cactus/Whistle imports huggingface_hub on first use.
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    # huggingface_hub installs its own stderr handler when imported, so import
    # it here first and then silence it (otherwise its first-use setup overwrites
    # these settings later and the HF warning leaks into the terminal).
    try:
        import huggingface_hub  # noqa: F401
    except Exception:
        pass
    for name in ("huggingface_hub", "huggingface_hub.utils._http", "huggingface_hub.file_download"):
        hf_log = logging.getLogger(name)
        hf_log.setLevel(logging.ERROR)
        for handler in hf_log.handlers:
            handler.setLevel(logging.ERROR)
        hf_log.propagate = False


def configure_offline_mode(config: dict[str, Any]) -> bool:
    """Use only cached Cactus artifacts, never the HF Hub, at runtime.

    Cactus normally calls huggingface_hub even when weights are cached (its
    download-registration step forces a refresh). Pointing its environment at
    local files bypasses that entirely. Returns True when fully offline-ready.
    """
    if not bool(config.get("offline_mode", True)):
        logging.info("offline_mode disabled in config")
        return False
    try:
        from cactus.agent import fetch  # type: ignore

        lib = os.environ.get("CACTUS_LIB_PATH") or os.path.join(
            fetch.engine_cache_dir(), fetch.lib_name()
        )
        needle = os.environ.get("CACTUS_NEEDLE_WEIGHTS") or os.path.join(
            fetch.cache_dir(3), fetch.base_weights(3)
        )
        whistle = os.environ.get("CACTUS_WHISTLE_WEIGHTS") or os.path.join(
            fetch.cache_dir(fetch.WHISTLE), fetch.base_weights(fetch.WHISTLE)
        )
        if os.path.isfile(lib) and os.path.isfile(needle) and os.path.isfile(whistle):
            os.environ["CACTUS_LIB_PATH"] = lib
            os.environ["CACTUS_NEEDLE_WEIGHTS"] = needle
            os.environ["CACTUS_WHISTLE_WEIGHTS"] = whistle
            os.environ["HF_HUB_OFFLINE"] = "1"
            logging.info("Offline mode active: engine and weights are local files")
            return True
        logging.info(
            "Offline artifacts not complete (lib=%s needle=%s whistle=%s); first run may download",
            os.path.isfile(lib), os.path.isfile(needle), os.path.isfile(whistle),
        )
    except Exception as exc:
        logging.info("Could not configure offline mode: %s", exc)
    return False


def cmd_prepare(config: dict[str, Any]) -> int:
    """Download Cactus engine + weights once, then switch to offline mode."""
    # Allow downloads during explicit prepare, even if offline mode was pre-set.
    prev_hf_offline = os.environ.pop("HF_HUB_OFFLINE", None)
    try:
        from cactus.agent import fetch  # type: ignore

        fetch.fetch_library(dest_dir=fetch.engine_cache_dir())
        fetch.fetch_weights(3)
        fetch.fetch_weights(fetch.WHISTLE)
    except Exception as exc:
        logging.exception("Failed to prepare offline artifacts")
        if prev_hf_offline is not None:
            os.environ["HF_HUB_OFFLINE"] = prev_hf_offline
        _print(f"âťŚ Could not prepare offline files: {exc}")
        return 1

    # Pre-download STT model for the configured backend.
    stt_backend = str(config.get("stt_backend") or "faster-whisper").strip().lower()
    stt_model = str(config.get("stt_model") or "base.en").strip()
    stt_compute = str(config.get("stt_compute_type") or "int8").strip()
    stt_device = str(config.get("stt_device") or "cpu").strip()
    if stt_backend in ("faster-whisper", "whisper", "fw"):
        try:
            from faster_whisper import WhisperModel  # type: ignore

            _print(f"â¬‡ď¸Ź  Downloading speech model ({stt_model})â€¦")
            WhisperModel(stt_model, device=stt_device, compute_type=stt_compute)
            _print("âś… Speech model cached.")
        except Exception as exc:
            logging.exception("Failed to prepare STT model")
            _print(f"âš ď¸Ź  Cactus cached, but speech model download failed: {exc}")
    elif stt_backend in ("moonshine", "moonshine-onnx"):
        _print("â„ąď¸Ź  Moonshine selected: make sure moonshine-onnx and its model are installed/cached.")
    else:
        _print("â„ąď¸Ź  Cactus STT selected: using cached Cactus/Whistle weights.")

    if configure_offline_mode(config):
        _print("âś… Offline files are cached. Voice Launcher will not contact HF Hub at runtime.")
    else:
        _print("âš ď¸Ź Downloaded files, but offline paths could not be verified. Check voice_launcher.log.")
    return 0


def load_config() -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    candidates = [CONFIG_PATH]
    bundled = BUNDLE_DIR / "config.json"
    if bundled not in candidates:
        candidates.append(bundled)
    # PyInstaller --add-data also puts config inside _MEIPASS.
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass) / "config.json"
        if mp not in candidates:
            candidates.append(mp)
    for path in candidates:
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    config.update(data)
                break
        except Exception as exc:
            logging.warning("Failed to load %s: %s", path, exc)
    aliases = config.get("app_aliases")
    if not isinstance(aliases, dict):
        config["app_aliases"] = dict(DEFAULT_CONFIG["app_aliases"])
    config["_config_path"] = str(CONFIG_PATH)
    return config


def _startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is not set; cannot locate Startup folder.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "VoiceLauncher.lnk"


def _startup_target() -> tuple[str, str, str]:
    """Return (target, arguments, working_dir) for the startup shortcut."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), "", str(exe.parent)
    script = Path(__file__).resolve()
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    target = str(pythonw if pythonw.exists() else Path(sys.executable))
    return target, f'"{script}" ui', str(script.parent)


def cmd_install_startup() -> int:
    """Create a Startup-folder shortcut so Voice Launcher runs at logon."""
    shortcut = _startup_shortcut_path()
    target, arguments, workdir = _startup_target()
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    try:
        import win32com.client  # type: ignore

        shell = win32com.client.Dispatch("WScript.Shell")
        lnk = shell.CreateShortcut(str(shortcut))
        lnk.TargetPath = target
        lnk.Arguments = arguments
        lnk.WorkingDirectory = workdir
        lnk.Description = "Voice Launcher popup (Ctrl+Space)"
        lnk.IconLocation = target
        lnk.Save()
    except Exception:
        # Fallback: PowerShell COM (works without pywin32).
        ps = f"""
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut('{str(shortcut).replace("'", "''")}')
$Shortcut.TargetPath = '{target.replace("'", "''")}'
$Shortcut.Arguments = '{arguments.replace("'", "''")}'
$Shortcut.WorkingDirectory = '{workdir.replace("'", "''")}'
$Shortcut.Description = 'Voice Launcher popup (Ctrl+Space)'
$Shortcut.Save()
"""
        import subprocess

        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            logging.error("Startup shortcut creation failed: %s", r.stderr.strip())
            _print("âťŚ Could not create startup shortcut. See voice_launcher.log.")
            return 1

    _print(f"âś… Startup enabled: {shortcut}")
    _print("   Voice Launcher will start at Windows logon (popup, Ctrl+Space).")
    return 0


def cmd_remove_startup() -> int:
    shortcut = _startup_shortcut_path()
    try:
        if shortcut.exists():
            shortcut.unlink()
            _print(f"âś… Startup removed: {shortcut}")
        else:
            _print("â„ąď¸Ź  Startup shortcut was not installed.")
        return 0
    except Exception as exc:
        logging.exception("Failed to remove startup shortcut")
        _print(f"âťŚ Could not remove startup shortcut: {exc}")
        return 1


def _print(msg: str) -> None:
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        # Last-resort fallback for odd consoles
        try:
            sys.stdout.buffer.write((msg + "\n").encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
        except Exception:
            print(msg.encode("ascii", errors="replace").decode("ascii"), flush=True)


def cmd_apps(index: AppIndex, query: str | None) -> int:
    if query:
        match, score = index.find(query)
        if match:
            _print(f"đź”Ž query: {query!r}")
            _print(f"  -> match: {match['name']} (score {score:.1f})")
            _print(f"     path: {match['path']}")
            target = match.get("target")
            if target and target != match["path"]:
                _print(f"     target: {target}")
        else:
            _print(f"đź”Ž query: {query!r}")
            _print("  -> no confident match")
        suggestions = index.top_matches(query, limit=5)
        if suggestions:
            _print("  closest matches:")
            for app, s in suggestions:
                _print(f"    - {app['name']} ({s:.1f})")
        return 0

    apps = index.apps
    _print(f"đź“¦ Indexed apps: {len(apps)}")
    for app in apps:
        _print(f"  - {app['name']}")
    return 0


def _first_run_check(config: dict[str, Any]) -> None:
    backend = str(config.get("stt_backend") or "faster-whisper").lower()
    if backend not in ("faster-whisper", "whisper", "fw"):
        return
    model = str(config.get("stt_model") or "base.en")
    local = _HERE / "models" / model
    if local.exists() or os.path.exists(model):
        return
    cache = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    if cache.exists():
        return
    _print("⚠️  First run: speech model not found locally. Run `python main.py prepare` once (or place model in ./models/).")


def cmd_refresh(index: AppIndex) -> int:
    index.refresh(force=True)
    _print(f"đź”„ Index refreshed. {len(index.apps)} apps found.")
    return 0


def cmd_say(pipeline: Pipeline, text: str) -> int:
    # Only the reply is shown; the input/echo is available in voice_launcher.log.
    logging.info("say input: %s", text)
    out = pipeline.run_text(text)
    _print(f"â†’ {out['message']}")
    return 0


def _terminal_callbacks() -> dict[str, Any]:
    """Callbacks that keep `listen`/`loop` output identical to before."""

    def on_listening() -> None:
        _print("đźŽ¤ listeningâ€¦")

    def on_heard(text: str) -> None:
        _print(f"â†’ heard: \"{text}\"")

    def on_thinking() -> None:
        pass

    def on_result(ok: bool, message: str) -> None:
        if not ok and "didn't hear anything" in (message or "").lower():
            _print("â†’ (no speech heard)")
        else:
            _print(f"â†’ {message}")

    return {
        "on_listening": on_listening,
        "on_heard": on_heard,
        "on_thinking": on_thinking,
        "on_result": on_result,
    }


def cmd_listen(pipeline: Pipeline) -> int:
    out = pipeline.listen_sync(_terminal_callbacks())
    if out.get("ok") or "didn't hear anything" in str(out.get("message", "")).lower():
        return 0
    return 1


def cmd_loop(pipeline: Pipeline, config: dict[str, Any]) -> int:
    hotkey = str(config.get("hotkey", "ctrl+alt+space"))
    _print(f"đźŽ™ď¸Ź  Voice Launcher running. Hotkey: {hotkey} (Ctrl+C to exit)")
    _print("    Press Enter to trigger manually if the hotkey is unavailable.")

    use_hotkey = False
    try:
        import keyboard  # type: ignore

        def on_hotkey() -> None:
            global _LAST_TRIGGER
            import time as _time
            now = _time.monotonic()
            if pipeline.busy or (now - _LAST_TRIGGER) < 1.5:
                return
            _LAST_TRIGGER = now
            try:
                pipeline.listen_sync(_terminal_callbacks())
            except Exception:
                logging.exception("Error during hotkey cycle")

        keyboard.add_hotkey(hotkey, on_hotkey)
        use_hotkey = True
        _print("âś… Hotkey registered. Waiting for triggerâ€¦")
    except Exception as exc:
        logging.warning("Hotkey unavailable: %s", exc)
        _print("â„ąď¸Ź  Global hotkey unavailable; falling back to Enter-to-talk mode.")

    try:
        if use_hotkey:
            import time

            while True:
                time.sleep(0.5)
        else:
            while True:
                try:
                    line = input()
                except EOFError:
                    break
                if line.strip().lower() in ("q", "quit", "exit"):
                    break
                pipeline.listen_sync(_terminal_callbacks())
                _print("Press Enter to listen again (or type q to quit)â€¦")
    except KeyboardInterrupt:
        _print("\nđź‘‹ Bye.")
    finally:
        if use_hotkey:
            try:
                import keyboard  # type: ignore

                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
    return 0


def cmd_ui(pipeline: Pipeline, config: dict[str, Any]) -> int:
    """PySide6 popup frontend driven entirely by Pipeline callbacks."""
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

        from ui_popup import PopupBridge, PopupWindow
    except Exception as exc:
        logging.warning("PySide6 UI unavailable: %s", exc)
        _print("âťŚ PySide6 is not installed. Run `pip install -r requirements.txt` to use `ui`.")
        return 1

    app = QApplication.instance() or QApplication(sys.argv)
    popup = PopupWindow(config)
    bridge = PopupBridge()

    bridge.trigger.connect(lambda: _ui_start_cycle(popup, bridge, pipeline))
    bridge.listening.connect(lambda: popup.show_listening(bool(pipeline.config.get("_dictation"))))
    bridge.heard.connect(popup.show_heard)
    bridge.thinking.connect(popup.show_thinking)
    bridge.result.connect(popup.show_result)

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(app)
        icon = app.style().standardIcon(QStyle.SP_MediaVolume)
        tray.setIcon(icon)
        menu = QMenu()
        act_listen = QAction("Listen (Ctrl+Space)", menu)
        act_listen.triggered.connect(bridge.trigger.emit)
        menu.addAction(act_listen)
        menu.addSeparator()
        act_quit = QAction("Quit", menu)
        act_quit.triggered.connect(app.quit)
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.setToolTip("Voice Launcher")
        tray.show()

    hotkey = str(config.get("ui_hotkey") or config.get("hotkey") or "ctrl+space")
    _print(f"đźŽ™ď¸Ź  Popup ready. Press {hotkey} anywhere to talk (Ctrl+C to exit).")

    hotkey_handle = None
    poll_timer = None
    try:
        import keyboard  # type: ignore

        hotkey_handle = keyboard.add_hotkey(hotkey, bridge.trigger.emit)
        _print("âś… Global hotkey registered.")
    except Exception as exc:
        logging.warning("UI hotkey unavailable: %s", exc)
        _print(f"â„ąď¸Ź  Global hotkey unavailable ({exc}); using polling fallback.")
        try:
            import keyboard as _kb  # type: ignore

            poll_state = {"pressed": False}

            def poll() -> None:
                try:
                    pressed = bool(_kb.is_pressed(hotkey))
                except Exception:
                    pressed = False
                if pressed and not poll_state["pressed"]:
                    bridge.trigger.emit()
                poll_state["pressed"] = pressed

            poll_timer = QTimer()
            poll_timer.setInterval(60)
            poll_timer.timeout.connect(poll)
            poll_timer.start()
        except Exception:
            _print("âš ď¸Ź  No hotkey backend. Use `python main.py listen` instead.")

    try:
        import signal

        signal.signal(signal.SIGINT, lambda *_: app.quit())
    except Exception:
        pass

    try:
        app.exec()
    except KeyboardInterrupt:
        app.quit()
    finally:
        if poll_timer is not None:
            poll_timer.stop()
        if hotkey_handle is not None:
            try:
                import keyboard  # type: ignore

                remover = getattr(keyboard, "remove_hotkey", None)
                if callable(remover):
                    remover(hotkey_handle)
                else:
                    keyboard.unhook_all_hotkeys()
            except Exception:
                pass
    return 0


_LAST_TRIGGER = 0.0

def _ui_start_cycle(popup: Any, bridge: Any, pipeline: Pipeline) -> None:
    """Runs on the Qt main thread; Pipeline emits signals from its worker."""
    global _LAST_TRIGGER
    import time as _time
    now = _time.monotonic()
    if pipeline.busy or (now - _LAST_TRIGGER) < 1.5:
        return
    _LAST_TRIGGER = now
    pipeline.listen_once(bridge.callbacks(lambda: bool(pipeline.config.get("_dictation"))))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="voice_launcher", description="Offline voice app launcher")
    sub = p.add_subparsers(dest="command", required=False)

    p_listen = sub.add_parser("listen", help="Record once, transcribe, and act")
    p_listen.set_defaults(_cmd="listen")

    p_loop = sub.add_parser("loop", help="Run hotkey loop")
    p_loop.set_defaults(_cmd="loop")

    p_say = sub.add_parser("say", help="Route text directly to the brain")
    p_say.add_argument("text", help="Text to route")
    p_say.set_defaults(_cmd="say")

    p_apps = sub.add_parser("apps", help="List indexed apps or test lookup")
    p_apps.add_argument("query", nargs="?", help="Optional app name to look up")
    p_apps.set_defaults(_cmd="apps")

    p_refresh = sub.add_parser("refresh", help="Rebuild the app index")
    p_refresh.set_defaults(_cmd="refresh")

    p_prepare = sub.add_parser("prepare", help="Cache Cactus engine/weights for offline use")
    p_prepare.set_defaults(_cmd="prepare")

    p_ui = sub.add_parser("ui", help="Run the SkyDive-style popup overlay (default)")
    p_ui.set_defaults(_cmd="ui")

    p_startup = sub.add_parser("install-startup", help="Start Voice Launcher automatically at Windows logon")
    p_startup.set_defaults(_cmd="install-startup")

    p_unstartup = sub.add_parser("remove-startup", help="Remove the Windows logon startup shortcut")
    p_unstartup.set_defaults(_cmd="remove-startup")

    return p


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    setup_logging()
    config = load_config()
    configure_offline_mode(config)

    parser = build_parser()
    args = parser.parse_args(argv)

    cmd = getattr(args, "_cmd", None)
    # `ui` is the default frontend: bare `python main.py` launches the popup.
    if cmd is None:
        cmd = "ui"

    # These commands do not need the shared pipeline (and prepare must work
    # before any model is loaded).
    if cmd == "prepare":
        return cmd_prepare(config)
    if cmd == "install-startup":
        return cmd_install_startup()
    if cmd == "remove-startup":
        return cmd_remove_startup()

    # Build shared index/brain once and wrap them in the UI-free Pipeline.
    try:
        index = AppIndex(config=config)
    except Exception:
        logging.exception("Failed to build app index")
        _print("âťŚ Failed to build app index. See voice_launcher.log for details.")
        return 1

    brain = Brain(index=index, config=config)
    pipeline = Pipeline(index=index, brain=brain, config=config)
    # Preload STT model in background to reduce first-command latency.
    if cmd in ("ui", "listen", "loop"):
        pipeline.warmup(background=True)
        _first_run_check(config)

    try:
        if cmd == "apps":
            return cmd_apps(index, args.query)
        if cmd == "refresh":
            return cmd_refresh(index)
        if cmd == "say":
            return cmd_say(pipeline, args.text)
        if cmd == "listen":
            return cmd_listen(pipeline)
        if cmd == "loop":
            return cmd_loop(pipeline, config)
        if cmd == "ui":
            return cmd_ui(pipeline, config)
        parser.print_help()
        return 2
    except KeyboardInterrupt:
        _print("\nđź‘‹ Bye.")
        return 130
    except Exception:
        logging.exception("Unhandled error")
        _print("âťŚ Something went wrong. See voice_launcher.log for details.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


