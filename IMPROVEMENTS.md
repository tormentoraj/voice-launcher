# Voice Launcher — Improvement Proposals

Goal: **offline, low resource, smart**. Ratings are "how much better would the program be" (1–10) for this project.

## Ranked proposals

| # | Proposal | Rating | Why | Cost/Risk |
|---|---|---:|---|---|
| 1 | **Silero VAD (ONNX, offline) for speech end detection** — replace RMS/calibration with Silero VAD; keep RMS as fallback. | 9/10 | Biggest quality win: fewer cutoffs/false triggers in noisy rooms; enables shorter silence timeout without losing words. | Small ONNX model + onnxruntime; need clean integration in ears.py. |
| 2 | **whisper.cpp GGUF STT option (	iny.en/ase.en q5) via lightweight local runner** — keep faster-whisper, add GGUF local backend. | 9/10 | Lower RAM/CPU than faster-whisper on many PCs; fully offline model file; good "low resource" path. | Need stable Windows runtime/binding; model download/selection UX. |
| 3 | **Correction/learning loop for aliases** — when result is wrong, user says "no, X" or picks correction; save spoken phrase -> target alias automatically. | 9/10 | Makes it smarter over time with zero cloud and tiny storage; fixes real misheard names. | Needs a small correction command/UI affordance; avoid bad auto-learns. |
| 4 | **Local intent slots (no LLM) for common actions** — extend rule router with slots: open/search/site, volume up/down/mute, timer/alarm, sleep/lock, screenshot, clipboard/open folder. | 9/10 | Much more useful while staying offline/low-resource; deterministic and fast. | More rules/tests; some actions need OS permissions/care. |
| 5 | **Low-confidence disambiguation ("Did you mean…")** — when match score is borderline, show top 3 in popup and accept 1/2/3 or next voice pick. | 9/10 | Prevents wrong launches; feels smart without heavy model. | Small UI/state change; must not slow happy path. |
| 6 | Wake word ("hey launcher") offline (small keyword model) | 8/10 | Hands-free, but always-listening cost/battery/privacy tradeoff. | Extra model + CPU while idle. |
| 7 | Auto mic/noise profile per device | 8/10 | Better recognition across devices. | Needs per-device config storage. |
| 8 | UWP/Store app icons + richer display names | 7/10 | Nicer UI, not core intelligence. | More indexing complexity. |
| 9 | Tray settings window (mic/model/hotkey) | 7/10 | Easier setup, but more UI code. | UI scope creep. |
| 10 | Offline TTS confirmation | 6/10 | Useful feedback, but extra resource/model. | Adds audio output dependency/model. |
| 11 | Plugin system for custom commands | 8/10 | Powerful, but can grow complexity. | API/maintenance burden. |
| 12 | Pack/cached model downloader with checksums | 8/10 | Reliable offline setup. | Release engineering work. |

## Top 5 (9/10+), selected

1. **Silero VAD (ONNX, offline)** — best recognition/latency quality per byte.
2. **whisper.cpp GGUF small-model backend** — best low-resource/offline STT path.
3. **Correction/learning loop** — smartest personalization, offline, tiny.
4. **Local intent slots** — more capability with deterministic low CPU.
5. **Low-confidence disambiguation** — prevents wrong actions; simple and smart.

## Suggested order
1. Silero VAD (fixes input quality)
2. Disambiguation + correction learning (fixes wrong actions fast)
3. Local intent slots (adds useful commands)
4. whisper.cpp GGUF backend (resource win)
