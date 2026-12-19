# AGENTS.md

## What this is
- Small Windows-first offline voice launcher (Python). Entry point: `main.py` (`python main.py` / `python main.py ui` launches the PySide6 popup; Ctrl+Space default via `config.json -> ui_hotkey`).
- Core modules: `core.py` (UI-free `Pipeline`, no Qt), `ears.py` (mic VAD + faster-whisper STT), `brain.py` (rule/fuzzy command routing), `index.py` (Start Menu/App Paths app index), `ui_popup.py` (PySide6 overlay), `main.py` (CLI wiring/config/startup/build entry).

## Commands
- Run: `python main.py ui` (popup), `python main.py listen` (one-shot terminal), `python main.py loop` (terminal hotkey loop), `python main.py say "..."` (text routing), `python main.py apps [query]`, `python main.py refresh`.
- Offline/model prep (needs internet once): `python main.py prepare` (downloads faster-whisper model; also attempts Cactus artifact download because `main.py` still contains Cactus offline/prep code).
- Windows startup shortcut: `python main.py install-startup` / `python main.py remove-startup`.
- Build portable app: `build_release.cmd` (PyInstaller onedir, windowed, `dist\startup\startup.exe`; copies `config.json` next to exe). Build installer: `ISCC.exe installer.iss` (Inno Setup; outputs `dist\VoiceLauncher-Setup.exe`).
- No automated tests/lint/typecheck/CI configured.

## Gotchas
- STT is `faster-whisper` only (`ears.py`); config defaults are `stt_backend=faster-whisper`, `stt_model=base.en`, `stt_compute_type=int8`, `stt_device=cpu`. `brain.handle()` is rules/fuzzy routing (no Cactus model routing path now).
- `main.py` still has Cactus/HF offline env wiring (`configure_offline_mode` sets `HF_HUB_OFFLINE=1` and Cactus env vars when artifacts exist). This is intentional for offline use but affects HF-backed model loading; `prepare` temporarily clears `HF_HUB_OFFLINE` while downloading.
- Config/log paths: source runs use the project folder; frozen exe uses `%LOCALAPPDATA%\VoiceLauncher\` for writable `config.json`/`voice_launcher.log` and falls back to bundled `config.json` (next to exe / PyInstaller `_MEIPASS`).
- PyInstaller gotchas seen here: `--add-data "config.json;."` resolves oddly when `--specpath/--workpath` point at a custom dir (keep `config.json` available where spec expects or avoid custom spec/work dirs); a running `dist\startup\startup.exe` locks `_internal` and breaks rebuilds (stop process/use a fresh dist path).
- Inno Setup installer registers uninstall in Control Panel/Settings; the "start at logon" task uses a per-user Startup shortcut (warning when installed as admin).
- Don't commit runtime/build artifacts (`voice_launcher.log`, `__pycache__/`, `build*/`, `dist*/`, `*.spec` are ignored).
