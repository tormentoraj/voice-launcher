"""Command routing: rules + fuzzy app matching."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import subprocess
import threading
import time
import webbrowser


def subprocess_run(cmd: list[str]) -> None:
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        log.debug("command failed: %s", cmd, exc_info=True)


def _type_text(text: str) -> bool:
    txt = (text or "").replace("'", "''")
    if not txt:
        return False
    # Use SendKeys for broad compatibility; clipboard paste would overwrite user's clipboard.
    ps = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('{txt}')"
    try:
        subprocess.Popen(['powershell','-NoProfile','-Command', ps], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        log.debug("type failed", exc_info=True)
        return False


def _send_keys(keys: str) -> None:
    subprocess_run(['powershell','-NoProfile','-Command', f"$w=New-Object -ComObject WScript.Shell;$w.SendKeys(\"{keys}\")"])
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from index import AppIndex

log = logging.getLogger(__name__)


def _launch(path: str) -> tuple[bool, str]:
    try:
        if sys.platform.startswith("win") and hasattr(os, "startfile"):
            if os.path.isfile(path) and path.lower().endswith((".exe", ".bat", ".cmd", ".com")):
                subprocess.Popen([path], cwd=os.path.dirname(path) or None)
            else:
                os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True, ""
    except Exception as exc:
        log.exception("Failed to launch %s", path)
        return False, str(exc)


def _normalize_site(site: str) -> str:
    s = re.sub(r"^https?://", "", (site or "").strip().lower()).strip().strip("/")
    s = re.sub(r"\s+dot\s+", ".", s).replace(" ", "")
    if not s:
        return "https://www.google.com"
    domain = s if re.search(r"\.[a-z]{2,}(/|$)", s) else f"{s}.com"
    return domain if domain.startswith("http") else "https://" + domain


class Brain:
    def __init__(self, index: AppIndex, config: dict[str, Any] | None = None) -> None:
        self.index = index
        self.config = config or {}

    def _post_correct(self, text: str) -> str:
        t = " ".join((text or "").lower().split())
        if not t:
            return ""
        fixes = {
            "surge ": "search ", "serch ": "search ", "serach ": "search ",
            "stím": "steam", "stim ": "steam ", "stym": "steam",
            "sea ess one point six": "cs 1 6", "counter strike one point six": "cs 1 6",
        }
        # config overrides/additions
        cfg = self.config.get("stt_corrections") or {}
        if isinstance(cfg, dict):
            fixes.update({str(k).lower(): str(v).lower() for k, v in cfg.items()})
        for k, v in sorted(fixes.items(), key=lambda kv: -len(kv[0])):
            if k in t:
                t = t.replace(k, v)
        return " ".join(t.split())

    def handle(self, text: str) -> str:
        raw = (text or "").strip()
        if not raw:
            return "I didn't catch that. Try 'open Chrome' or 'search for weather'."
        raw = self._post_correct(raw) or raw
        lower = raw.lower()
        self.config["_correction_from"] = ""
        # confirmation
        if lower in ("yes", "yeah", "confirm", "áno", "ano"):
            pending = self.config.pop("_pending_confirm", None)
            if isinstance(pending, str) and pending.startswith("close:"):
                target = pending.split(":",1)[1]
                raw = f"close {target}"; lower = raw.lower()
                self.config["_pending_confirm"] = pending  # let close handler see it
            elif pending:
                return f"Nothing to confirm for: {pending}"
            else:
                return "Nothing to confirm."
        if lower in ("no", "cancel", "never mind", "zruš"):
            if self.config.get("_dictation"):
                self.config["_dictation"] = False
                self.config["_dictation_started"] = False
                self.config["_dictation_last"] = ""
                return "✅ Dictation off."
            if self.config.pop("_pending_confirm", None):
                return "Cancelled."
        # dictation mode
        dictation = bool(self.config.get("_dictation"))
        start_phrases = ("start dictation", "dictation mode", "typing mode on", "start typing mode", "dictation on", "start typing")
        stop_phrases = ("stop dictation", "stop typing", "typing mode off", "dictation off", "cancel dictation", "end dictation", "exit dictation")
        clean = lower.strip(" .,!?:;\"'")
        if clean in start_phrases or any(clean == p for p in start_phrases):
            self.config["_dictation"] = True
            self.config["_dictation_last"] = ""
            self.config["_dictation_started"] = False
            return "🎙️ Dictation on. I'll type what you say. Say 'stop dictation' to finish."
        if dictation:
            if clean in stop_phrases or any(p in clean for p in stop_phrases):
                self.config["_dictation"] = False
                self.config["_dictation_started"] = False
                self.config["_dictation_last"] = ""
                return "✅ Dictation off."
            if clean in ("new line", "next line", "enter", "nový riadok"):
                _send_keys("{ENTER}")
                self.config["_dictation_last"] = "\n"
                return "↵ new line"
            if clean in ("delete that", "undo that", "scratch that", "zmaž to"):
                last = str(self.config.get("_dictation_last") or "")
                if last:
                    n = len(last)
                    _send_keys("{BACKSPACE}" * min(max(1, n), 300))
                    self.config["_dictation_last"] = ""
                    return "⌫ deleted last dictation"
                return "Nothing to delete."
            # type literal text
            text_to_type = raw.strip()
            if not text_to_type:
                return "..."  # keep listening
            prefix = "" if (not self.config.get("_dictation_started")) or str(self.config.get("_dictation_last") or "").endswith("\n") else " "
            chunk = prefix + text_to_type
            _type_text(chunk)
            self.config["_dictation_last"] = chunk
            self.config["_dictation_started"] = True
            return f"⌨️ {text_to_type}"

        # context follow-ups
        ctx = self.config.setdefault("_ctx", {})
        if isinstance(ctx, dict):
            if lower in ("open it", "launch it", "run it", "open that", "launch that"):
                target = ctx.get("last_app") or ctx.get("last_site") or ctx.get("last_query")
                if target:
                    raw = f"open {target}"; lower = raw.lower()
            elif lower in ("search it", "search that", "google it", "google that"):
                q = ctx.get("last_query") or ctx.get("last_heard")
                if q:
                    raw = f"search {q}"; lower = raw.lower()
            elif lower in ("again", "repeat", "do it again"):
                last = ctx.get("last_command")
                if last:
                    raw = str(last); lower = raw.lower()
        if lower in ("help", "what can you do", "commands", "pomoc"):
            return "Commands: open <app/site>, search <query>, volume up/down, mute/unmute, lock, screenshot, timer 5 minutes, switch to <app>, close <app> (confirm), copy/paste/type, start dictation/stop dictation, macros. Say 'number 1' to pick suggestion."

        # macros
        macros = self.config.get("macros") or {}
        if isinstance(macros, dict):
            cmd = macros.get(lower) or macros.get(" ".join(lower.split()))
            if cmd and int(self.config.get("_macro_depth", 0)) < 3:
                self.config["_macro_depth"] = int(self.config.get("_macro_depth", 0)) + 1
                try:
                    if isinstance(cmd, list):
                        out = [self.handle(str(x)) for x in cmd if str(x).strip()]
                        return " | ".join(out) if out else "Macro had no commands."
                    if isinstance(cmd, str) and cmd.strip():
                        return self.handle(cmd)
                finally:
                    self.config["_macro_depth"] = max(0, int(self.config.get("_macro_depth", 0)) - 1)
        if isinstance(ctx, dict):
            ctx["last_command"] = raw
            ctx["last_heard"] = raw
        m = re.match(r"^(?:no|nie|not that|nope)[,\s]+(.+)$", lower)
        if m:
            correction = str(self.config.get("_last_heard") or "").strip()
            if correction:
                self.config["_correction_from"] = correction
            raw = raw[m.start(1):m.end(1)].strip()
            lower = raw.lower()

        m = re.match(r"^(?:search(?:\s+the\s+web)?(?:\s+for)?|surge(?:\s+for)?|serch(?:\s+for)?|serach(?:\s+for)?|find|google)\s+(.+)$", lower)
        if m:
            return self._search(raw[m.start(1):m.end(1)].strip().strip('"\''))

        m = re.match(r"^(?:go\s+to)\s+(.+)$", lower)
        if m:
            rest = raw[m.start(1):m.end(1)].strip().strip('"\'')
            alias_target = (self.config.get("app_aliases") or {}).get(" ".join(rest.lower().split()))
            if isinstance(alias_target, str) and (alias_target.startswith("http") or re.search(r"\.[a-z]{2,}(/|$)", alias_target)):
                return self._open_site(alias_target)
            if self._looks_like_site(rest.lower()):
                return self._open_site(re.sub(r"\bwebsite\b", "", rest, flags=re.I).strip())
            match, score = self.index.find(rest)
            return self._open_app(rest) if match and score >= 80 else self._open_site(rest)

        # timer/reminder
        m = re.match(r"^(?:timer|remind me)(?: in)?\s+(\d+)\s*(second|seconds|minute|minutes|hour|hours|min|mins|sec|secs|s|m|h)\b(?:\s+(?:to\s+)?(.+))?$", lower)
        if m:
            n = int(m.group(1)); unit = m.group(2); msg = (m.group(3) or "Timer done").strip()
            mult = 1 if unit.startswith('s') else 3600 if unit.startswith('h') else 60
            secs = max(1, n * mult)
            def _fire(message: str) -> None:
                try:
                    import ctypes; ctypes.windll.user32.MessageBoxW(0, str(message), "Voice Launcher timer", 0x40)
                except Exception:
                    pass
            t = threading.Timer(secs, _fire, args=(msg,))
            t.daemon = True
            t.start()
            return f"⏱️ timer set: {n} {unit}" + (f" — {msg}" if m.group(3) else "")

        # clipboard/text actions
        cmd_text = lower
        m = re.match(r"^(?:please\s+)?(?:do\s+)?(?:open|run|do)\s+(paste|copy|select all)$", lower)
        if m:
            cmd_text = m.group(1)
        paste_words = {"paste", "prilep", "vložiť", "paste clipboard", "paste it", "paste text", "clipboard paste", "paste please"}
        copy_words = {"copy", "copy that", "skopíruj", "copy text", "copy it", "copy clipboard"}
        select_words = {"select all", "vyber všetko", "select everything"}
        if cmd_text in paste_words or lower in paste_words or ("paste" in lower.split() and len(lower.split()) <= 3):
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;$w.SendKeys("^v")'])
            return "📋 paste"
        if cmd_text in copy_words or lower in copy_words or ("copy" in lower.split() and len(lower.split()) <= 3):
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;$w.SendKeys("^c")'])
            return "📋 copy"
        if cmd_text in select_words or lower in select_words:
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;$w.SendKeys("^a")'])
            return "📋 select all"
        m = re.match(r"^(?:type|write|dictate)[\s,.:;-]+(.+)$", raw, flags=re.I)
        if m:
            txt = m.group(1).replace("'", "''")
            subprocess_run(['powershell','-NoProfile','-Command', f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('{txt}')"])
            return f"⌨️ typing: {m.group(1)[:60]}"
        if lower in ("type", "write", "dictate"):
            return "Tell me what to type, e.g. 'type hello world'."

        # local OS actions (deterministic)
        if lower in ("mute", "unmute", "mute volume", "unmute volume", "stíšiť", "stlmiť", "odtlmiť"):
            subprocess_run(['powershell','-NoProfile','-Command','(New-Object -ComObject WScript.Shell).SendKeys([char]173)'])
            return "🔇 mute/unmute toggled"
        if lower in ("volume up", "louder", "hlasnejšie"):
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;1..5|%{$w.SendKeys([char]175)}'])
            return "🔊 volume up"
        if lower in ("volume down", "quieter", "tichšie"):
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;1..5|%{$w.SendKeys([char]174)}'])
            return "🔉 volume down"
        if lower in ("lock", "lock screen", "zamkni", "zamknúť"):
            os.system("rundll32.exe user32.dll,LockWorkStation")
            return "🔒 locking screen"
        if lower in ("screenshot", "screen shot", "snímka obrazovky"):
            subprocess_run(['powershell','-NoProfile','-Command','$w=New-Object -ComObject WScript.Shell;$w.SendKeys("{PRTSC}")'])
            return "📸 screenshot key sent"

        m = re.match(r"^(?:open|launch|start|run)\\s+(.+)$", lower)
        if m:
            target = raw[m.start(1):m.end(1)].strip().strip('"\'')
            if self._looks_like_site(target.lower()):
                return self._open_site(re.sub(r"\bwebsite\b", "", target, flags=re.I).strip())
            return self._open_app(target)

        match, score = self.index.find(raw)
        if match and score >= 60:
            return self._open_app(raw)
        # uncertain-STT rescue: look for known action/app inside noisy text
        for w in ("search", "find", "google"):
            if w in lower:
                q = raw.lower().split(w,1)[1].strip(" :,-")
                if q:
                    return self._search(q)
        best = self.index.find(raw)
        if best[0] and best[1] >= 58:
            return self._open_app(raw)
        return f"I wasn't sure what to do with '{raw}'. Try 'open <app>', 'search for <query>', or 'go to <website>'."

    def handle_audio(self, wav_path: str, **_: Any) -> tuple[str, str]:
        # STT is handled by ears.transcribe(); kept for compatibility.
        return "", ""

    @staticmethod
    def _looks_like_site(s: str) -> bool:
        return bool(re.search(r"(\.(com|org|net|io|dev|app|ai|co|edu|gov|cz|sk|uk|de)\b|website\b)", s))

    def _open_app(self, name: str) -> str:
        name = (name or "").strip()
        if not name:
            return "I didn't catch which app to open."
        aliases = self.config.get("app_aliases") or {}
        if isinstance(aliases, dict):
            target = aliases.get(" ".join(name.lower().split()))
            if isinstance(target, str) and target.strip():
                t = target.strip()
                if t.startswith("http://") or t.startswith("https://"):
                    return self._open_site(t)
                if os.path.exists(t):
                    ok, err = _launch(t)
                    return f"✅ launching {os.path.basename(t)}" if ok else f"Found {t} but couldn't launch it ({err})."
                if re.search(r"\.[a-z]{2,}(/|$)", t) and not os.path.exists(t):
                    return self._open_site(t)
                # alias points to an app name; resolve by name
                name = t
        m = re.fullmatch(r"(?:number\s+)?([1-3])", name.lower())
        pending = self.config.get("_pending_apps") or []
        if m and isinstance(pending, list) and pending:
            idx = int(m.group(1)) - 1
            if 0 <= idx < len(pending):
                self.config["_pending_apps"] = []
                return self._open_app(str(pending[idx]))
        match, score = self.index.find(name)
        if not match:
            close = ", ".join(a["name"] for a, _ in self.index.top_matches(name, limit=3)) or "no similar apps found"
            return f"I couldn't find an app matching '{name}'. Closest matches: {close}."
        if match.get("missing"):
            target = str(match.get("name") or "")
            if target.startswith("http") or re.search(r"\.[a-z]{2,}(/|$)", target):
                return self._open_site(target)
            return f"⚠️ Alias '{match.get('alias') or name}' points to '{match['name']}', but that app isn't installed. Try `python main.py refresh`."
            top = [a["name"] for a, _s in self.index.top_matches(name, limit=3)]
            self.config["_pending_apps"] = top
            options = "; ".join(f"{i+1}) {n}" for i, n in enumerate(top)) or "no close matches"
            return f"Did you mean: {options}? Say 'number 1' (or repeat)."
        if score < 95:
            self._remember_alias(name, match["name"])
        correction = str(self.config.get("_correction_from") or "").strip()
        if correction:
            self._remember_alias(correction, match["name"])
            self.config["_correction_from"] = ""
        ok, err = _launch(match["path"])
        if ok:
            try: self.index.bump_usage(match.get("name",""))
            except Exception: pass
            ctx = self.config.setdefault("_ctx", {})
            if isinstance(ctx, dict): ctx["last_app"] = match.get("name","")
            hint = " (low confidence match)" if score < 65 else ""
            learned = " (learned alias)" if correction else ""
            return f"✅ launching {match['name']}{hint}{learned}"
        return f"Found {match['name']} but couldn't launch it ({err})."

    def _remember_alias(self, spoken: str, target: str) -> None:
        key = " ".join((spoken or "").lower().split())
        if not key or key == " ".join(target.lower().split()):
            return
        aliases = self.config.setdefault("app_aliases", {})
        if not isinstance(aliases, dict) or key in aliases:
            return
        aliases[key] = target
        path = self.config.get("_config_path")
        if not path:
            return
        try:
            p = Path(str(path))
            data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            if not isinstance(data, dict):
                data = {}
            saved = data.setdefault("app_aliases", {})
            if isinstance(saved, dict) and key not in saved:
                saved[key] = target
                p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            log.debug("Could not save alias", exc_info=True)

    def _search(self, query: str) -> str:
        q = (query or "").strip()
        if not q:
            return "I didn't catch what to search for."
        url = str(self.config.get("search_engine") or "https://www.google.com/search?q=") + quote_plus(q)
        try:
            webbrowser.open(url)
            ctx = self.config.setdefault("_ctx", {})
            if isinstance(ctx, dict): ctx["last_query"] = q
            return f"🔎 searching the web for: {q}"
        except Exception as exc:
            return f"Couldn't open the browser ({exc})."

    def _open_site(self, site: str) -> str:
        raw = (site or "").strip()
        if not raw:
            return "I didn't catch which website to open."
        url = _normalize_site(raw)
        try:
            webbrowser.open(url)
            ctx = self.config.setdefault("_ctx", {})
            if isinstance(ctx, dict): ctx["last_site"] = url
            return f"🌐 opening {url}"
        except Exception as exc:
            return f"Couldn't open {url} ({exc})."
