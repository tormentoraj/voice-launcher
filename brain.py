"""Command routing: rules + fuzzy app matching."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import subprocess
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
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            import subprocess; subprocess.Popen(["open", path])
        else:
            import subprocess; subprocess.Popen(["xdg-open", path])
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

    def handle(self, text: str) -> str:
        raw = (text or "").strip()
        if not raw:
            return "I didn't catch that. Try 'open Chrome' or 'search for weather'."
        lower = raw.lower()
        self.config["_correction_from"] = ""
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
            if isinstance(target, str) and (target.startswith("http://") or target.startswith("https://") or re.search(r"\.[a-z]{2,}(/|$)", target)) and os.path.exists(target) is False:
                # URL/domain alias (not a local path)
                if target.startswith("http") or "." in target.split("/")[0]:
                    return self._open_site(target)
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
            return f"🌐 opening {url}"
        except Exception as exc:
            return f"Couldn't open {url} ({exc})."
