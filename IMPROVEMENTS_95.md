# Voice Launcher — High-Confidence Proposals (9.5+/10)

Goal: **offline, low resource, smart**. Scale: 1–10 = how much better the program becomes for this goal.

## 9.5+/10 proposals (10)

| # | Proposal | Rating | Why it scores high | Smallest implementation |
|---|---|---:|---|---|
| 1 | **Silero VAD ONNX end-of-speech** (RMS fallback) | 9.7 | Fixes false cutoffs/noise triggers; allows shorter silence without lost words. Directly improves recognition and speed. | Load tiny ONNX model in ears.py; use VAD decision per 30ms frame. |
| 2 | **Two-pass STT: tiny.en first, base.en only on low confidence** | 9.6 | Fast common case, better accuracy when needed. Keeps low resource most of the time. | Transcribe with 	iny.en; if no/low-confidence result, retry with ase.en. |
| 3 | **Correction loop (“no, open X”) + alias auto-save** | 9.6 | Learns user vocabulary offline; eliminates repeated misses with near-zero runtime cost. | Detect correction phrase after result; map previous transcript to chosen app/site and save alias. |
| 4 | **Low-confidence disambiguation top-3** (voice/number pick) | 9.5 | Prevents wrong app launches; smart UX with no model. | When score < threshold, show 3 candidates in popup; accept 1/2/3 or spoken name. |
| 5 | **Per-mic noise profile + auto gain/threshold memory** | 9.5 | Stable recognition across mics/rooms without manual tuning. | Store ambient/noise stats by input device in config; reuse as starting threshold. |
| 6 | **Local intent slots (deterministic) for OS actions** | 9.5 | Adds real utility offline: volume, mute, screenshot, lock, sleep, timer, open folder. | Small rule/slot parser + whitelisted Python/Win32 actions. |
| 7 | **whisper.cpp GGUF backend (tiny/base q5) as low-RAM mode** | 9.5 | Better memory/CPU footprint than faster-whisper on weak PCs; fully offline local files. | Add backend adapter in ears.py; config stt_backend=whispercpp. |
| 8 | **Index cache + incremental refresh** (Start Menu/UWP/App Paths) | 9.5 | Faster startup and fresher results; low CPU. | Keep pps_cache.json; background refresh only when stale/changed. |
| 9 | **Command confidence gate before execution** | 9.6 | Avoids accidental opens/searches; smart safety for voice errors. | Execute only above score/conf threshold; otherwise ask to confirm/repeat. |
| 10 | **First-run offline setup checker** (models/mic/hotkey) | 9.5 | Prevents broken installs; clear status, no cloud dependency after setup. | On startup check model/mic/hotkey; show one actionable popup/log message. |

## Other good proposals (below 9.5)

| Proposal | Rating | Reason not 9.5+ |
|---|---:|---|
| Wake word always-listening mode | 8.4 | Useful, but constant CPU/battery/privacy cost. |
| Tray settings GUI | 7.8 | Convenience, not core smart/offline performance. |
| Offline TTS replies | 6.9 | Extra model/resource; limited value. |
| Plugin SDK | 8.2 | Powerful but adds complexity/surface area. |

## Best execution order
1. #1 Silero VAD
2. #9 Confidence gate + #4 Disambiguation
3. #3 Correction/learning loop
4. #2 Two-pass STT
5. #6 Local intent slots
6. #8 Cache/incremental index
7. #5 Per-mic profiles
8. #7 whisper.cpp backend
9. #10 First-run checker
