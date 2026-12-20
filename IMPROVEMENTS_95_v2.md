# Voice Launcher — Improvement Proposals v2 (9.5+/10)

Goal: **offline, low resource, smart**.

| # | Proposal | Rating | Why | Smallest change |
|---|---|---:|---|---|
| 1 | **Whisper keyword/prompt bias from live app index** (top N names + aliases) per listen | 9.7 | Directly improves STT for the exact apps user has; no extra model/runtime. | Build prompt/keywords from index.apps + aliases at record time (already partly done; make per-command and size-limited). |
| 2 | **Phonetic alias auto-suggest** (offline, e.g. Soundex/Metaphone) for missed names | 9.6 | Catches “steam/stim”, “chrome/krom” style misses without cloud. | When STT text fails to match, compare phonetic key against app/alias keys before giving up. |
| 3 | **Command confirmation only on risky/ambiguous actions** (score gate) | 9.6 | Prevents wrong launches/searches; keeps fast path for confident commands. | Execute when score>=threshold; otherwise ask "Did you mean..." (already partial). |
| 4 | **Tiny local command parser DSL** (open/search/site/volume/timer/lock) | 9.5 | More capabilities, deterministic, near-zero CPU. | Extend rain.py rules with strict slots + small whitelist of OS actions. |
| 5 | **On-device usage stats for ranking** (most-used apps/sites) | 9.5 | Learns habits offline; improves top match ordering. | Store launch counts in config/cache; boost score by small usage factor. |
| 6 | **Fast model warm cache + preload at idle** | 9.5 | Lower perceived latency; no extra network. | Keep model loaded; preload after startup/logon and after long idle. |
| 7 | **Noise-profile per microphone device** (saved threshold/VAD stats) | 9.5 | Better quiet-room/loud-room behavior automatically. | Persist calibration per input_device (partial) and reuse on next run. |
| 8 | **Offline "did you mean" with number/voice pick memory** | 9.6 | Fewer repeats; learns chosen correction. | Pending candidates + 
umber 1..3 (partial) + save correction alias. |
| 9 | **Portable offline bundle mode** (models + app in one folder) | 9.5 | Reliable offline install on new PCs. | Resolve models from ./models first; prepare script copies artifacts. |
| 10 | **Deterministic fallback when STT uncertain** (keyword rescue) | 9.5 | Recovers commands from noisy transcriptions using known app/action words. | If transcript low confidence, re-score against known commands/apps and pick safe match. |

## Best order
1. #1 keyword bias
2. #2 phonetic rescue
3. #3/#8 confidence + disambiguation
4. #5 usage ranking
5. #4 intent slots
6. #6 warm preload
7. #7 per-mic profiles
8. #10 uncertain-STT rescue
9. #9 portable bundle
