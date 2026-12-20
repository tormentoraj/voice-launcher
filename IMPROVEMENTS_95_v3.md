# Voice Launcher — Improvement Proposals v3 (9.5+/10)

Goal: **offline, low resource, smart**.

| # | Proposal | Rating | Why | Smallest change |
|---|---|---:|---|---|
| 1 | **Voice command macros (“do work mode”)** — one phrase runs local sequence (open apps/sites/actions) | 9.7 | Big productivity gain; fully offline, deterministic. | Add macros in config: name -> list of commands; execute sequentially. |
| 2 | **Context-aware follow-up commands** (“open it”, “search that”) | 9.6 | Feels smart with no LLM; uses last transcript/result only. | Store last target/query; resolve pronouns in rain.py. |
| 3 | **Local clipboard/text actions** (“copy that”, “paste”, “type …”) | 9.5 | Useful daily actions, low CPU. | Small whitelist actions via Win32/PowerShell SendKeys/clipboard. |
| 4 | **Timer/reminder intents offline** (“timer 5 minutes”) | 9.6 | High utility; no network/model. | Parse duration slot; spawn local timer thread + popup/notification. |
| 5 | **App window control intents** (“close chrome”, “minimize”, “switch to …”) | 9.5 | Makes launcher control PC, not just open things. | Use pywin32/win32gui or tasklist/taskkill with confirmation gate. |
| 6 | **Smart STT post-correction dictionary** (domain words/names) | 9.7 | Fixes recurring mishears (steam/surge/cs) offline. | Apply configurable replacement rules before routing. |
| 7 | **Portable “models/” bundle + first-run check** | 9.5 | Reliable offline setup on new machine. | Prefer ./models, show missing-model status. |
| 8 | **Adaptive silence timeout by utterance length** | 9.5 | Less cutoff for long commands, faster end for short ones. | Increase timeout after detected speech segments; cap max. |
| 9 | **Local “what can you do?” help + command palette** | 9.5 | Discoverability makes features usable. | Return built-in help text and show top commands in popup. |
| 10 | **Safe action policy (confirm destructive actions)** | 9.6 | Prevents bad voice-triggered actions. | Mark actions safe/confirm; require “yes” follow-up for risky ones. |

## Best order
1. #6 STT post-correction
2. #2 context follow-ups
3. #4 timers
4. #1 macros
5. #3 clipboard/text actions
6. #5 window control
7. #8 adaptive silence
8. #10 safety policy
9. #9 help/palette
10. #7 portable bundle
