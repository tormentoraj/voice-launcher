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
            if self.config.pop("_pending_confirm", None):
                return "Cancelled."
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
            return "Commands: open <app/site>, search <query>, volume up/down, mute/unmute, lock, screenshot, timer 5 minutes, switch to <app>, close <app> (confirm), copy/paste/type, macros. Say 'number 1' to pick suggestion."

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


