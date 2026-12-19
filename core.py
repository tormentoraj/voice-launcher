"""UI-free voice pipeline shared by the CLI and the popup frontend.

This module deliberately imports no Qt or GUI library. Progress is reported
through plain callables so any frontend can render it however it wants.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from typing import Any, Callable, Mapping

from brain import Brain
from index import AppIndex

log = logging.getLogger(__name__)

Callback = Callable[..., None]

_NOOP: Callback = lambda *args, **kwargs: None

# Words that mean "the command did not succeed" when returned by Brain.
_FAILURE_MARKERS = (
    "couldn't",
    "could not",
    "wasn't sure",
    "was not sure",
    "isn't installed",
    "is not installed",
    "failed",
    "error",
    "didn't catch",
    "did not catch",
    "no confident match",
)


def _pick(callbacks: Mapping[str, Callback] | Any, name: str) -> Callback:
    if callbacks is None:
        return _NOOP
    if isinstance(callbacks, Mapping):
        return callbacks.get(name) or _NOOP
    return getattr(callbacks, name, None) or _NOOP


def _emit(callbacks: Mapping[str, Callback] | Any, name: str, *args: Any) -> None:
    """Emit a callback without letting UI/listener errors break the pipeline."""
    try:
        _pick(callbacks, name)(*args)
    except Exception:
        log.exception("Callback %s failed", name)


class Pipeline:
    """Owns ears/index/brain and runs typed or spoken commands."""

    def __init__(
        self,
        index: AppIndex | None = None,
        brain: Brain | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.config = dict(config or {})
        self.index = index if index is not None else AppIndex(config=self.config)
        self.brain = brain if brain is not None else Brain(index=self.index, config=self.config)
        self._ears: Any | None = None
        self._lock = threading.Lock()
        self._busy = False
        self.last_result: dict[str, Any] = {
            "ok": False,
            "type": "none",
            "text": "",
            "message": "",
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def run_text(self, text: str) -> dict[str, Any]:
        """Route typed text through Brain. Safe to call from any thread."""
        typed = str(text or "").strip()
        if not typed:
            out = {
                "type": "text",
                "ok": False,
                "text": "",
                "message": "I didn't catch that. Try 'open Chrome'.",
            }
            self.last_result = out
            return out

        try:
            message = str(self.brain.handle(typed)).strip()
            ok = self._looks_ok(message)
        except Exception:
            log.exception("Text routing failed")
            message = "Something went wrong routing that command. See voice_launcher.log."
            ok = False

        out = {"type": "text", "ok": ok, "text": typed, "message": message}
        self.last_result = out
        return out

    def listen_once(self, callbacks: Mapping[str, Callback] | Any | None = None) -> dict[str, Any]:
        """Start one capture-transcribe-act cycle on a background thread.

        Returns immediately with a small dict containing the thread handle.
        Final state is delivered through callbacks, mainly on_result(ok, message).
        """
        with self._lock:
            if self._busy:
                return {"started": False, "reason": "busy", "thread": None}
            self._busy = True

        thread = threading.Thread(
            target=self._listen_cycle,
            args=(callbacks,),
            name="voice-launcher-listener",
            daemon=True,
        )
        thread.start()
        return {"started": True, "reason": "", "thread": thread}

    def listen_sync(self, callbacks: Mapping[str, Callback] | Any | None = None) -> dict[str, Any]:
        """Convenience for the terminal commands: start a cycle and wait for it."""
        info = self.listen_once(callbacks)
        thread = info.get("thread")
        if thread is not None:
            thread.join()
        return dict(self.last_result)

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _get_ears(self) -> Any:
        if self._ears is None:
            # Lazy so apps/say/prepare work without audio dependencies.
            import ears  # type: ignore

            self._ears = ears
        return self._ears

    def _listen_cycle(self, callbacks: Mapping[str, Callback] | Any | None) -> None:
        result: dict[str, Any] = {
            "type": "voice",
            "ok": False,
            "text": "",
            "message": "",
        }
        try:
            _emit(callbacks, "on_listening")
            ears = self._get_ears()
            audio = ears.record_until_silence(
                energy_threshold=int(self.config.get("energy_threshold", 600)),
                silence_seconds=float(self.config.get("silence_seconds", 0.45)),
                max_seconds=float(self.config.get("max_seconds", 9.0)),
            )
            if audio is None:
                message = "I didn't hear anything. Hold the hotkey and say a command."
                result["message"] = message
                _emit(callbacks, "on_result", False, message)
                return

            text, message = self._recognize(audio, ears)
            result["text"] = text
            if text:
                _emit(callbacks, "on_heard", text)
            _emit(callbacks, "on_thinking")

            ok = self._looks_ok(message)
            result["ok"] = ok
            result["message"] = message
            _emit(callbacks, "on_result", ok, message)
        except Exception as exc:
            log.exception("Listen cycle failed")
            message = self._friendly_error(exc)
            result["message"] = message
            _emit(callbacks, "on_result", False, message)
        finally:
            self.last_result = result
            with self._lock:
                self._busy = False

    def _recognize(self, audio: Any, ears: Any) -> tuple[str, str]:
        """Return (transcript, result_message) using the best available path."""
        keywords = self.recognition_keywords()
        language = str(self.config.get("transcription_language") or "").strip() or None
        weights = str(self.config.get("whistle_weights") or "").strip() or None

        text = ""
        message = ""

        # Preferred: Needle 3 + Whistle in one native audio pass.
        if bool(self.config.get("audio_mode", True)):
            wav_path = None
            try:
                fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="voice_launcher_")
                os.close(fd)
                ears.save_wav(wav_path, audio)
                text, message = self.brain.handle_audio(
                    wav_path, keywords=keywords, language=language
                )
            except Exception:
                log.exception("Audio-mode recognition failed; falling back")
                text, message = "", ""
            finally:
                if wav_path and os.path.exists(wav_path):
                    try:
                        os.remove(wav_path)
                    except Exception:
                        pass

        if not message:
            text = str(
                ears.transcribe(
                    audio,
                    keywords=keywords,
                    language=language,
                    weights=weights,
                )
                or ""
            ).strip()
            if text:
                message = str(self.brain.handle(text)).strip()

        if not text and message:
            # Needle may have produced a call without a usable transcript string.
            text = ""
        return text, message

    def recognition_keywords(self) -> list[str]:
        """App names + aliases fed to Whistle as keyword-bias phrases."""
        keywords: list[str] = []

        extra = self.config.get("recognition_keywords")
        if isinstance(extra, list):
            keywords.extend(str(k) for k in extra if str(k).strip())

        aliases = self.config.get("app_aliases")
        if isinstance(aliases, dict):
            for alias, target in aliases.items():
                keywords.extend([str(alias), str(target)])

        try:
            limit = int(self.config.get("max_keywords", 40))
        except Exception:
            limit = 40

        for app in self.index.apps:
            name = str(app.get("name", "")).strip()
            if name:
                keywords.append(name)

        seen: set[str] = set()
        out: list[str] = []
        for kw in keywords:
            key = " ".join(kw.lower().split())
            useful = (
                2 <= len(key) <= 40
                and any(ch.isalpha() for ch in key)
                and not key[:1].isdigit()
                and key not in seen
            )
            if useful:
                seen.add(key)
                out.append(kw)
            if len(out) >= max(0, limit):
                break
        return out

    @staticmethod
    def _looks_ok(message: str) -> bool:
        low = (message or "").lower()
        if low.startswith("❌") or low.startswith("⚠️"):
            return False
        return not any(marker in low for marker in _FAILURE_MARKERS)

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        text = str(exc).strip()
        low = text.lower()
        if "sounddevice" in low or "portaudio" in low or "microphone" in low or "device" in low:
            return f"Microphone problem: {text}"
        if not text:
            return "Something went wrong. See voice_launcher.log for details."
        return text
