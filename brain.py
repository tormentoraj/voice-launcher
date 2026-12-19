"""Needle 3 tool routing and rule-based fallback."""

from __future__ import annotations

import inspect
import logging
import os
import re
import sys
import webbrowser
from typing import Any, Callable
from urllib.parse import quote_plus

from index import AppIndex

log = logging.getLogger(__name__)


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _launch_path(path: str) -> tuple[bool, str]:
    """Launch a path using the platform-appropriate mechanism."""
    try:
        if _is_windows() and hasattr(os, "startfile"):
            os.startfile(path)  # type: ignore[attr-defined]
            return True, ""
        # Fallback for development on non-Windows
        if sys.platform == "darwin":
            import subprocess

            subprocess.Popen(["open", path])
            return True, ""
        import subprocess

        subprocess.Popen(["xdg-open", path])
        return True, ""
    except Exception as exc:
        log.exception("Failed to launch %s", path)
        return False, str(exc)


def _normalize_site(site: str) -> str:
    """Normalize a spoken site name to a URL."""
    s = (site or "").strip().lower()
    if not s:
        return "https://www.google.com"
    # strip common prefixes/suffixes from speech
    s = re.sub(r"^(https?://)", "", s)
    s = re.sub(r"^www\.", "", s)
    s = s.strip().strip("/")
    # If it already looks like a domain with a dot, use it
    if re.search(r"\.[a-z]{2,}(/|$)", s):
        domain = s
    else:
        # take first token-ish as name, add .com
        # e.g. "youtube" -> "youtube.com", "youtube dot com" -> "youtube.com"
        s = re.sub(r"\s+dot\s+", ".", s)
        s = s.replace(" ", "")
        if "." in s:
            domain = s
        else:
            domain = f"{s}.com"
    if not domain.startswith("http"):
        domain = "https://" + domain
    return domain


def _format_close_matches(index: AppIndex, spoken: str, limit: int = 3) -> str:
    matches = index.top_matches(spoken, limit=limit)
    if not matches:
        return "no similar apps were found in the index"
    parts = [f"{app['name']} ({score:.0f}%)" for app, score in matches]
    return ", ".join(parts)


def build_tools(index: AppIndex, config: dict[str, Any]) -> list[Callable[..., str]]:
    """Build Cactus tool functions closed over the shared index/config."""
    import cactus

    search_engine = str(config.get("search_engine") or "https://www.google.com/search?q=")

    @cactus.tool
    def open_app(app_name: str) -> str:
        """Open an installed application on this computer by its name."""

        name = (app_name or "").strip()
        if not name:
            return "I didn't catch which app to open."
        match, score = index.find(name)
        if not match:
            close = _format_close_matches(index, name)
            return f"I couldn't find an app matching '{name}'. Closest matches: {close}."
        if match.get("missing"):
            alias = match.get("alias") or name
            return (
                f"Alias '{alias}' points to '{match['name']}', but that app isn't installed or indexed on this machine. "
                f"Try `python main.py refresh` after installing it."
            )
        ok, err = _launch_path(match["path"])
        if ok:
            return f"Launching {match['name']}."
        close = _format_close_matches(index, name)
        return f"Found {match['name']} but couldn't launch it ({err}). Closest matches: {close}."

    @cactus.tool
    def search_web(query: str) -> str:
        """Search the web in the default browser for the given query."""

        q = (query or "").strip()
        if not q:
            return "I didn't catch what to search for."
        url = search_engine + quote_plus(q)
        try:
            webbrowser.open(url)
            return f"Searching the web for: {q}."
        except Exception as exc:
            log.exception("Failed to open browser for search")
            return f"Couldn't open the browser for the search ({exc})."

    @cactus.tool
    def open_website(site: str) -> str:
        """Open a website in the default browser. Accepts a name or domain like 'youtube' or 'youtube.com'."""

        raw = (site or "").strip()
        if not raw:
            return "I didn't catch which website to open."
        url = _normalize_site(raw)
        try:
            webbrowser.open(url)
            return f"Opening {url}."
        except Exception as exc:
            log.exception("Failed to open website")
            return f"Couldn't open {url} ({exc})."

    return [open_app, search_web, open_website]


def _summarize_results(results: Any) -> str | None:
    """Extract a human-readable summary from Cactus run() results."""
    if not results:
        return None
    if isinstance(results, list):
        # take the last meaningful result
        for item in reversed(results):
            if isinstance(item, str) and item.strip():
                return item.strip()
            if isinstance(item, dict):
                # common shapes: {"result": "..."} or {"output": "..."} or {"return": "..."}
                for key in ("result", "output", "return", "value", "content", "message"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
                # maybe tool name + result nested
                if "name" in item and "arguments" in item:
                    continue
                # fallback: stringify dict compactly
                if item:
                    # try to find any string value
                    for v in item.values():
                        if isinstance(v, str) and v.strip():
                            return v.strip()
        # if we got here, stringify last
        last = results[-1]
        if isinstance(last, dict):
            # last resort
            for v in last.values():
                if isinstance(v, str) and v.strip():
                    return v.strip()
        return str(last)
    if isinstance(results, str):
        return results.strip() or None
    if isinstance(results, dict):
        for key in ("result", "output", "return", "value", "content", "message"):
            val = results.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        # maybe it has "results" nested
        nested = results.get("results")
        if nested is not None:
            return _summarize_results(nested)
    return str(results)


class Brain:
    def __init__(self, index: AppIndex, config: dict[str, Any] | None = None) -> None:
        self.index = index
        self.config = config or {}

    def _try_cactus(self, text: str) -> str | None:
        """Try routing via Cactus/Needle 3. Return result string or None."""
        try:
            import cactus  # noqa: F401
        except Exception as exc:
            log.info("Cactus unavailable: %s", exc)
            return None

        try:
            tools = build_tools(self.index, self.config)
        except Exception:
            log.exception("Failed to build Cactus tools")
            return None

        try:
            import cactus

            with cactus.Cactus(tools=tools) as agent:
                out = agent.run(text)
            if isinstance(out, dict):
                results = out.get("results")
            else:
                results = out
            summary = _summarize_results(results)
            if summary:
                return summary
            # No results came back - fall back
            log.info("Cactus returned no actionable results for: %r", text)
            return None
        except Exception:
            log.exception("Cactus model call failed; falling back to rules")
            return None

    def _fallback(self, text: str) -> str:
        """Rule-based fallback routing."""
        raw = (text or "").strip()
        if not raw:
            return "I didn't catch that. Try something like 'open Chrome' or 'search for weather'."

        text_norm = raw.strip()
        lower = text_norm.lower()

        # search patterns
        m = re.match(r"^(?:search(?:\s+the\s+web)?(?:\s+for)?|google)\s+(.+)$", lower, re.IGNORECASE)
        if m:
            query = text_norm[m.start(1):m.end(1)].strip().strip('"\'')
            return self._do_search(query)

        m = re.match(r"^search\s+(?:for\s+)?(.+)$", lower, re.IGNORECASE)
        if m:
            query = text_norm[m.start(1):m.end(1)].strip().strip('"\'')
            return self._do_search(query)

        # website patterns: "go to ..." or "open <site> .com/website"
        m = re.match(r"^(?:go\s+to|open)\s+(.+)$", lower, re.IGNORECASE)
        if m:
            rest = text_norm[m.start(1):m.end(1)].strip().strip('"\'')
            rest_lower = rest.lower()
            # explicit website cues
            if re.search(r"(\.(com|org|net|io|dev|app|ai|co|edu|gov|cz|sk|uk|de)\b|website\b)", rest_lower):
                site = re.sub(r"\bwebsite\b", "", rest, flags=re.IGNORECASE).strip()
                return self._do_open_website(site)
            # "go to X" is usually a website/navigation intent
            if lower.startswith("go to "):
                # if it looks like an app name we know, prefer app; else website
                match, score = self.index.find(rest)
                if match and score >= 80:
                    return self._do_open_app(rest)
                return self._do_open_website(rest)
            # "open X" - prefer app if it matches well, else website-ish
            match, score = self.index.find(rest)
            if match and score >= 55:
                return self._do_open_app(rest)
            # if single token and no app match, maybe a website
            if re.fullmatch(r"[a-z0-9\-]+(\.[a-z]{2,})?", rest_lower):
                # try as website if it has a dot or is a common bare name
                if "." in rest_lower:
                    return self._do_open_website(rest)
            # fall through to app open attempt (will give suggestions)
            return self._do_open_app(rest)

        # open/launch/start/run <app>
        m = re.match(r"^(?:open|launch|start|run)\s+(.+)$", lower, re.IGNORECASE)
        if m:
            app_name = text_norm[m.start(1):m.end(1)].strip().strip('"\'')
            return self._do_open_app(app_name)

        # No explicit verb - try fuzzy match against app index
        match, score = self.index.find(text_norm)
        if match and score >= 60:
            return self._do_open_app(text_norm)

        return (
            f"I wasn't sure what to do with '{raw}'. "
            "Try 'open <app>', 'search for <query>', or 'go to <website>'."
        )

    def _do_open_app(self, app_name: str) -> str:
        name = (app_name or "").strip()
        if not name:
            return "I didn't catch which app to open."
        match, score = self.index.find(name)
        if not match:
            close = _format_close_matches(self.index, name)
            return f"I couldn't find an app matching '{name}'. Closest matches: {close}."
        if match.get("missing"):
            alias = match.get("alias") or name
            return (
                f"⚠️ Alias '{alias}' points to '{match['name']}', but that app isn't installed or indexed on this machine. "
                f"Try `python main.py refresh` after installing it."
            )
        ok, err = _launch_path(match["path"])
        if ok:
            return f"✅ launching {match['name']}"
        close = _format_close_matches(self.index, name)
        return f"Found {match['name']} but couldn't launch it ({err}). Closest matches: {close}."

    def _do_search(self, query: str) -> str:
        q = (query or "").strip()
        if not q:
            return "I didn't catch what to search for."
        search_engine = str(self.config.get("search_engine") or "https://www.google.com/search?q=")
        url = search_engine + quote_plus(q)
        try:
            webbrowser.open(url)
            return f"🔎 searching the web for: {q}"
        except Exception as exc:
            log.exception("Failed to open browser for search")
            return f"Couldn't open the browser for the search ({exc})."

    def _do_open_website(self, site: str) -> str:
        raw = (site or "").strip()
        if not raw:
            return "I didn't catch which website to open."
        url = _normalize_site(raw)
        try:
            webbrowser.open(url)
            return f"🌐 opening {url}"
        except Exception as exc:
            log.exception("Failed to open website")
            return f"Couldn't open {url} ({exc})."

    def handle(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return "I didn't catch that. Try something like 'open Chrome' or 'search for weather'."

        # Try Cactus/Needle 3 first
        result = self._try_cactus(text)
        if result:
            # Normalize the confirmation prefix for consistency in terminal
            return result

        # Fallback
        return self._fallback(text)

    def handle_audio(
        self,
        wav_path: str,
        *,
        keywords: list[str] | None = None,
        language: str | None = None,
    ) -> tuple[str, str]:
        """Route a voice clip straight through Needle 3's audio path.

        `Cactus.complete(audio=...)` runs Whistle and Needle 3 together in one
        native pass, so the tool call is chosen from the audio itself. Returns
        (transcript, result). An empty transcript means the caller should fall
        back to plain `cactus.transcribe()` plus `handle(text)`.
        """
        transcript = ""
        try:
            import cactus  # type: ignore

            tools = build_tools(self.index, self.config)
            with cactus.Cactus(tools=tools, stateless=True) as agent:
                complete = getattr(agent, "complete", None)
                if not callable(complete):
                    return "", ""
                kwargs: dict[str, Any] = {}
                try:
                    accepted = set(inspect.signature(complete).parameters)
                except Exception:
                    accepted = {"audio", "language", "keywords", "max_new_tokens"}
                if keywords and "keywords" in accepted:
                    kwargs["keywords"] = list(keywords)
                if language and "language" in accepted:
                    kwargs["language"] = language
                response = complete(audio=wav_path, **kwargs)

            if isinstance(response, dict):
                transcript = str(response.get("audio_text") or "").strip()
                calls = response.get("function_calls") or []
                if calls:
                    by_name = {fn.__name__: fn for fn in tools}
                    results: list[Any] = []
                    for call in calls:
                        if not isinstance(call, dict):
                            continue
                        fn = by_name.get(str(call.get("name") or ""))
                        if fn is None:
                            results.append(f"unknown tool: {call.get('name')}")
                            continue
                        args = call.get("arguments") or {}
                        if not isinstance(args, dict):
                            args = {}
                        try:
                            allowed = set(inspect.signature(fn).parameters)
                            clean = {k: v for k, v in args.items() if k in allowed}
                            results.append(fn(**clean))
                        except Exception as exc:
                            log.exception("Audio tool call failed")
                            results.append(f"tool error: {exc}")
                    summary = _summarize_results(results)
                    if summary:
                        return transcript, summary

            if transcript:
                # Needle produced a transcript but no tool call: use normal routing.
                return transcript, self.handle(transcript)
        except Exception:
            log.exception("Needle audio path failed; falling back to transcription")

        return transcript, ""
