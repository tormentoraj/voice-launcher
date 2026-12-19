# Voice Launcher

Offline Windows command-line voice launcher. It listens to your microphone, transcribes speech locally, understands the command with a local tool-calling model, and launches apps or opens web searches.

No cloud APIs. No GPU required.

## What it can do

- Open installed apps by name, even with fuzzy/misheard names (for example: `open krom` -> Google Chrome).
- Search the web: `search for cheapest flights to kosice`.
- Open websites: `go to youtube`.
- Run fully offline after model weights are downloaded.

## Tech stack

- Python 3.10+
- [cactus-compute](https://pypi.org/project/cactus-compute/) (`cactus`)
  - Needle 3 for local tool calling
  - Whistle for local speech-to-text (`cactus.transcribe`)
- `sounddevice` for microphone capture (16 kHz mono)
- `rapidfuzz` for fuzzy app-name matching
- `keyboard` for optional global hotkey
- `PySide6` for the SkyDive-style popup overlay (`ui` command)
- `pywin32` (optional, Windows) to resolve `.lnk` shortcut targets

## Install

```powershell
cd voice_launcher
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Notes:
- First run may download Cactus/Whistle model weights. After that, transcription and routing run locally.
- `pywin32` is optional. If it is missing, shortcut resolution falls back to launching the `.lnk` directly.
- The global hotkey uses the `keyboard` package; if it cannot install a hook on your system, `loop` falls back to Enter-to-talk mode.

## Usage

Popup overlay with a global hotkey (this is the default — bare `python main.py` does the same):

```powershell
python main.py ui
```

Press **Ctrl+Space** anywhere in Windows to talk. A frameless glass card fades in at the top-center of your screen and walks through `Listening…` -> heard text -> `Thinking…` -> a green ✓ / red ✗ result, then fades out. The popup stays out of the taskbar and Alt+Tab and never steals keyboard focus. Change the hotkey with `ui_hotkey` in `config.json`.

Listen once in the terminal (record -> transcribe -> act):

```powershell
python main.py listen
```

Run a hotkey loop (default `ctrl+alt+space`):

```powershell
python main.py loop
```

Send text directly to the brain (no microphone, useful for testing):

```powershell
python main.py say "open krom"
python main.py say "search for cheapest flights to kosice"
```

List indexed apps or test fuzzy lookup:

```powershell
python main.py apps
python main.py apps chrome
```

Rebuild the app index:

```powershell
python main.py refresh
```

Cache the Cactus engine and weights once while online (recommended before going offline):

```powershell
python main.py prepare
```

Start automatically at Windows logon (creates a Startup-folder shortcut):

```powershell
python main.py install-startup
python main.py remove-startup
```

## Configuration

`config.json`:

```json
{
  "hotkey": "ctrl+alt+space",
  "energy_threshold": 600,
  "silence_seconds": 1.1,
  "max_seconds": 9,
  "search_engine": "https://www.google.com/search?q=",
  "app_aliases": { "chrome": "Google Chrome", "edge": "Microsoft Edge" },
  "ui_hotkey": "ctrl+space",
  "popup": {
    "position": "top-center",
    "margin_px": 16,
    "width": 230,
    "height": 75,
    "result_hide_seconds": 1.2
  }
}
```

- `energy_threshold`: RMS threshold for speech detection (raise if noisy room, lower if mic is quiet).
- `silence_seconds`: stop recording after this much continuous silence (default `0.45`; the recorded clip is also trimmed to ~120 ms after the last voiced block, so the "after I stop talking" window is short).
- `max_seconds`: hard cap for one utterance.
- `app_aliases`: manual name fixes (exact alias wins). These are also fed to Whistle as keyword-biasing phrases.
- `audio_mode`: when `true`, a voice clip goes through Needle 3 + Whistle in one native pass (`Cactus.complete(audio=...)`), so the tool call is chosen from the audio itself. Falls back to plain transcription + text routing automatically.
- `transcription_language`: force `en` for short English commands instead of language auto-detection.
- `whistle_weights`: optional path to a tuned `whistle.cact` for a domain-specific model.
- `max_keywords` / `recognition_keywords`: control the keyword-biasing list built from indexed app names and aliases.
- `ui_hotkey`: global hotkey for the popup (default `ctrl+space`). The terminal `loop` keeps its own `hotkey`.
- `popup`: overlay geometry and timing — `position` (currently `top-center`), `margin_px` below the screen top, `width`/`height` of the card, and `result_hide_seconds` before it fades out.

### Recognition accuracy tips

- Keep `silence_seconds` low (0.3–0.5) for short commands; raise it slightly if you pause mid-sentence.
- Add names the model commonly mishears to `app_aliases` or `recognition_keywords` — Whistle raises the probability of those phrases during decoding.
- Run `python main.py refresh` after installing new apps so their names join the bias list.

If `config.json` is missing or invalid, safe defaults are used.

## How it works

- `index.py` scans Start Menu shortcuts and Windows App Paths registry entries, then fuzzy-matches spoken names with RapidFuzz.
- `ears.py` records 16 kHz mono audio with energy-based VAD, trims trailing silence, writes a temp WAV, and transcribes it offline with `cactus.transcribe()` (with optional keyword biasing and forced language).
- `brain.py` gives Needle 3 three tools (`open_app`, `search_web`, `open_website`). With `audio_mode` on, it first tries `agent.complete(audio=clip.wav, keywords=[...])` so Needle 3 and Whistle run together; if that is unavailable it falls back to transcribed text routing, then to rules.
- `main.py` wires the CLI, config, logging, and hotkey loop.

## Offline guarantee

First run needs internet once to cache the Cactus engine and both model weights. After that the app does **not** contact Hugging Face or any cloud API.

Cache everything while online with:

```powershell
python main.py prepare
```

`offline_mode: true` (default) then points Cactus at those local files via `CACTUS_LIB_PATH`, `CACTUS_NEEDLE_WEIGHTS`, and `CACTUS_WHISTLE_WEIGHTS`, and sets `HF_HUB_OFFLINE=1`. This matters because Cactus otherwise performs a Hub registration request even for already-cached weights. If any artifact is missing, the app falls back to a first-run download instead of crashing.

The only network action at runtime is opening the user-requested search/website in the browser.

## Logs

Errors and diagnostics are written to `voice_launcher.log` in the project folder. The CLI shows friendly messages instead of stack traces.

## Windows app / portable release

Build a windowed portable app (`startup.exe`) and a release zip:

```powershell
build_release.cmd
```

Output:
- `dist\startup\startup.exe` — runs the popup overlay (no console). Press Ctrl+Space to talk.
- `dist\VoiceLauncher-portable-win64.zip` — portable release for GitHub.

The packaged app reads `config.json` from the folder next to `startup.exe`. On first run (or after `prepare`), Cactus model files are cached under the user profile for offline use.

## Windows notes

The launcher is Windows-first (`os.startfile`, Start Menu paths, registry App Paths). Windows-only APIs are guarded so the code can still be imported for development on other platforms.
