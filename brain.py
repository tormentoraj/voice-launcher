"""Command routing: rules + fuzzy app matching."""

from __future__ import annotations

import logging
import os
import re
import sys
import webbrowser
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

        m = re.match(r"^(?:search(?:\s+the\s+web)?(?:\s+for)?|google)\s+(.+)$", lower)
        if m:
            return self._search(raw[m.start(1):m.end(1)].strip().strip('"\''))

        m = re.match(r"^(?:go\s+to)\s+(.+)$", lower)
        if m:
            rest = raw[m.start(1):m.end(1)].strip().strip('"\'')
            if self._looks_like_site(rest.lower()):
                return self._open_site(re.sub(r"\bwebsite\b", "", rest, flags=re.I).strip())
            match, score = self.index.find(rest)
            return self._open_app(rest) if match and score >= 80 else self._open_site(rest)

        m = re.match(r"^(?:open|launch|start|run)\s+(.+)$", lower)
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
        match, _score = self.index.find(name)
        if not match:
            close = ", ".join(a["name"] for a, _ in self.index.top_matches(name, limit=3)) or "no similar apps found"
            return f"I couldn't find an app matching '{name}'. Closest matches: {close}."
        if match.get("missing"):
            return f"⚠️ Alias '{match.get('alias') or name}' points to '{match['name']}', but that app isn't installed. Try `python main.py refresh`."
        ok, err = _launch(match["path"])
        return f"✅ launching {match['name']}" if ok else f"Found {match['name']} but couldn't launch it ({err})."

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
