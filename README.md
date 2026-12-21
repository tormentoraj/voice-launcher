<p align="center">
  <img src="logo.png" alt="Voice Launcher logo" width="180" />
</p>

# Voice Launcher

Offline Windows voice launcher. Press a hotkey, speak, and it runs local commands (open apps/sites, search, timers, media/volume/screen actions) without cloud APIs.

## What it can do

- **Open apps** by voice (fuzzy matching): `open chrome`, `launch steam`, `open cs 1.6`.
- **Open websites**: `open youtube`, `go to ponor.sk`.
- **Web search**: `search for weather in kosice` (also handles mishears like `surge ...`).
- **Local PC actions**: `mute` / `unmute`, `volume up`, `volume down`, `lock`, `screenshot`.
- **Clipboard/text actions**: `copy`, `paste`, `select all`, `type hello world`.
- **Dictation mode**: `start dictation` -> types everything you say into the focused app; the popup stays visible and keeps listening without more Ctrl+Space. Say `stop dictation` to end (`new line`, `delete that` supported).
- **Window/app control**: `switch to chrome`, `minimize window`, `close notepad` (asks for confirmation).
- **Timers/reminders (offline)**: `timer 5 minutes`, `remind me in 10 seconds take a break`.
- **Context follow-ups**: `open it`, `search that`, `again`.
- **Did-you-mean + learning**: suggests close matches (`number 1/2/3`), learns aliases from corrections (`no, open steam`).
- **Macros** (config): one phrase can run multiple commands.
- **Offline-first**: speech model runs locally (faster-whisper). No cloud API at runtime; only requested website/search opens in browser.
- **Low-resource tuning**: Silero VAD (ONNX) when available, adaptive silence, per-mic noise profile, local STT post-corrections.

## Tech stack

- Python 3.10+
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) for local speech-to-text (default: `base.en`, int8 CPU)
- `sounddevice` for microphone capture (16 kHz mono)
- Silero VAD ONNX (`onnxruntime`) for speech endpointing (with RMS fallback)
- `rapidfuzz` for fuzzy app-name matching
- `PySide6` popup overlay UI + `keyboard` global hotkey
- Optional: `pywin32` for `.lnk` shortcut resolution on Windows

## Install

```powershell
cd voice_launcher
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Notes:
- First run may download the faster-whisper model. For fully offline use, run `python main.py prepare` once while online.
- `pywin32` is optional. If missing, `.lnk` shortcuts may still launch directly.
- Global hotkey uses `keyboard`; if hook install fails, `loop` falls back to Enter-to-talk.

## Usage

Popup overlay (default):

```powershell
python main.py ui
```

Press **Ctrl+Space** (configurable via `ui_hotkey`). The popup shows Listening -> Heard -> Thinking -> Result.

Terminal listen once:

```powershell
python main.py listen
```

Terminal hotkey loop:

```powershell
python main.py loop
```

Text command (no microphone):

```powershell
python main.py say "open chrome"
python main.py say "search for cheapest flights to kosice"
python main.py say "timer 5 minutes"
```

App index / alias refresh:

```powershell
python main.py apps
python main.py apps chrome
python main.py refresh
```

Prepare models for offline use:

```powershell
python main.py prepare
```

Windows startup shortcut:

```powershell
python main.py install-startup
python main.py remove-startup
```

## Configuration

`config.json` (main options):

```json
{
  "ui_hotkey": "ctrl+space",
  "hotkey": "ctrl+alt+space",
  "stt_backend": "faster-whisper",
  "stt_model": "base.en",
  "stt_compute_type": "int8",
  "stt_device": "cpu",
  "energy_threshold": 250,
  "silence_seconds": 0.7,
  "max_seconds": 9,
  "auto_calibrate": true,
  "app_aliases": { "steam": "Steam", "yt": "https://youtube.com" },
  "macros": { "work mode": ["open chrome", "open vscode"] },
  "stt_corrections": { "surge": "search" },
  "search_engine": "https://www.google.com/search?q="
}
```

Useful settings:
- `energy_threshold`: lower = more sensitive (try `150-350`).
- `silence_seconds`: pause length before command ends.
- `auto_calibrate`: adjusts noise floor per mic.
- `app_aliases`: map spoken names to app names, exe paths, or URLs.
- `macros`: phrase -> command(s).
- `stt_corrections`: fix common misheard words before routing.
- `recognition_keywords`: extra STT hint words.

## How it works

- `index.py` scans Start Menu shortcuts and Windows App Paths, caches results, and fuzzy-matches spoken names.
- `ears.py` records 16 kHz mono audio, detects speech end (Silero VAD/RMS), trims silence, and transcribes locally.
- `brain.py` applies STT corrections and routes commands with rules/fuzzy matching (apps, sites, search, local actions, timers, context).
- `core.py` runs listen/transcribe/route in a UI-free pipeline; `ui_popup.py` shows the popup.
- `main.py` wires CLI/config/startup/offline setup.

## Offline notes

- Run `python main.py prepare` once while online to cache the speech model.
- `offline_mode: true` keeps HF/Cactus lookups local when artifacts exist.
- Runtime network use is only what you ask for (opening a website/search in browser).

## Logs / troubleshooting

- Logs: `%LOCALAPPDATA%\VoiceLauncher\voice_launcher.log` (packaged) or `voice_launcher.log` (source).
- If it doesn't hear you: lower `energy_threshold`, keep `auto_calibrate` true, check the correct mic/input device.
- If a name is misheard: add an `app_aliases` entry or `stt_corrections` entry.

## Windows build

Build portable app:

```powershell
build_release.cmd
```

Build installer (Inno Setup):

```powershell
"C:\Users\a\AppData\Local\Programs\Inno Setup 6\ISCC.exe" installer.iss
```

Outputs:
- `dist_build2\startup\startup.exe` (portable app)
- `dist\VoiceLauncher-Setup.exe` (installer)
