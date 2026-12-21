"""UI-free voice pipeline shared by CLI and popup."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Mapping

from brain import Brain
from index import AppIndex

log = logging.getLogger(__name__)
_NOOP: Callable[..., None] = lambda *a, **k: None
_FAIL = ("couldn't", "could not", "wasn't sure", "isn't installed", "is not installed",
         "failed", "error", "didn't catch", "did not catch", "no confident match")


def _emit(callbacks: Mapping[str, Callable[..., None]] | Any, name: str, *args: Any) -> None:
    try:
        fn = callbacks.get(name) if isinstance(callbacks, Mapping) else getattr(callbacks, name, None)
        (fn or _NOOP)(*args)
    except Exception:
        log.exception("Callback %s failed", name)


class Pipeline:
    def __init__(self, index: AppIndex | None = None, brain: Brain | None = None, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}
        self.index = index or AppIndex(config=self.config)
        self.brain = brain or Brain(index=self.index, config=self.config)
        self._ears: Any = None
        self._lock = threading.Lock()
        self._busy = False
        self.last_result: dict[str, Any] = {"ok": False, "type": "none", "text": "", "message": ""}
        self.last_heard: str = ""

    def run_text(self, text: str) -> dict[str, Any]:
        typed = str(text or "").strip()
        if not typed:
            out = {"type": "text", "ok": False, "text": "", "message": "I didn't catch that. Try 'open Chrome'."}
        else:
            try:
                message = str(self.brain.handle(typed)).strip()
                out = {"type": "text", "ok": self._ok(message), "text": typed, "message": message}
            except Exception:
                log.exception("Text routing failed")
                out = {"type": "text", "ok": False, "text": typed, "message": "Something went wrong. See voice_launcher.log."}
        self.last_result = out
        return out

    def listen_once(self, callbacks: Mapping[str, Callable[..., None]] | Any | None = None) -> dict[str, Any]:
        with self._lock:
            if self._busy:
                return {"started": False, "reason": "busy", "thread": None}
            self._busy = True
        t = threading.Thread(target=self._listen_cycle, args=(callbacks,), daemon=True, name="voice-listener")
        t.start()
        return {"started": True, "reason": "", "thread": t}

    def listen_sync(self, callbacks: Mapping[str, Callable[..., None]] | Any | None = None) -> dict[str, Any]:
        info = self.listen_once(callbacks)
        if info.get("thread"):
            info["thread"].join()
        return dict(self.last_result)

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def warmup(self, background: bool = True) -> None:
        def _do() -> None:
            try:
                ears = self._get_ears()
                ears.preload_stt(
                    model=str(self.config.get("stt_model") or "base.en"),
                    compute_type=str(self.config.get("stt_compute_type") or "int8"),
                    device=str(self.config.get("stt_device") or "cpu"),
                )
            except Exception:
                log.debug("STT warmup failed", exc_info=True)
        (threading.Thread(target=_do, daemon=True, name="stt-warmup").start() if background else _do())

    def _get_ears(self) -> Any:
        if self._ears is None:
            import ears  # type: ignore
            self._ears = ears
        return self._ears

    def _listen_cycle(self, callbacks: Mapping[str, Callable[..., None]] | Any | None) -> None:
        result: dict[str, Any] = {"type": "voice", "ok": False, "text": "", "message": ""}
        try:
            while True:
                _emit(callbacks, "on_listening")
                ears = self._get_ears()
                dev = self.config.get("input_device")
                profiles = self.config.get("mic_profiles") or {}
                prof = profiles.get(str(dev)) if isinstance(profiles, dict) else None
                dictating = bool(self.config.get("_dictation"))
                silence = float(self.config.get("silence_seconds", 0.7))
                max_s = float(self.config.get("max_seconds", 9.0))
                if dictating:
                    silence = min(silence, 0.45)
                    max_s = min(max_s, 4.0)
                audio = ears.record_until_silence(
                    energy_threshold=int(self.config.get("energy_threshold", 250)),
                    silence_seconds=silence,
                    max_seconds=max_s,
                    auto_calibrate=bool(self.config.get("auto_calibrate", True)),
                    device=dev,
                    profile_threshold=float(prof) if prof else None,
                )
                lt = getattr(ears, "LAST_THRESHOLD", None)
                if lt and isinstance(profiles, dict):
                    profiles[str(dev)] = round(float(lt), 1)
                    self.config["mic_profiles"] = profiles
                if audio is None:
                    if self.config.get("_dictation"):
                        continue  # keep listening in dictation mode
                    msg = "I didn't hear anything. Hold the hotkey and say a command."
                    result["message"] = msg
                    _emit(callbacks, "on_result", False, msg)
                    return

                text = str(ears.transcribe(
                    audio,
                    keywords=self.recognition_keywords(),
                    language=str(self.config.get("transcription_language") or "en") or None,
                    backend=str(self.config.get("stt_backend") or "faster-whisper"),
                    model=str(self.config.get("stt_model") or "base.en"),
                    fast_model=str(self.config.get("stt_fast_model") or ""),
                    compute_type=str(self.config.get("stt_compute_type") or "int8"),
                    device=str(self.config.get("stt_device") or "cpu"),
                ) or "").strip()
                result["text"] = text
                if text:
                    _emit(callbacks, "on_heard", text)
                _emit(callbacks, "on_thinking")
                self.config["_last_heard"] = self.last_heard
                msg = str(self.brain.handle(text)).strip() if text else ("..." if self.config.get("_dictation") else "I didn't catch that. Try 'open Chrome'.")
                self.last_heard = text
                result.update({"ok": self._ok(msg), "message": msg})
                _emit(callbacks, "on_result", result["ok"], msg)
                if self.config.get("_dictation"):
                    continue
                return
        except Exception as exc:
            log.exception("Listen cycle failed")
            msg = f"Microphone problem: {exc}" if "microphone" in str(exc).lower() else (str(exc).strip() or "Something went wrong. See voice_launcher.log.")
            result["message"] = msg
            _emit(callbacks, "on_result", False, msg)
        finally:
            self.last_result = result
            with self._lock:
                self._busy = False

    def recognition_keywords(self) -> list[str]:
        kws: list[str] = []
        extra = self.config.get("recognition_keywords")
        if isinstance(extra, list):
            kws.extend(str(k) for k in extra if str(k).strip())
        aliases = self.config.get("app_aliases")
        if isinstance(aliases, dict):
            for a, t in aliases.items():
                kws.extend([str(a), str(t)])
        for app in self.index.apps:
            name = str(app.get("name", "")).strip()
            if name:
                kws.append(name)
        seen: set[str] = set()
        out: list[str] = []
        limit = max(0, int(self.config.get("max_keywords", 40) or 40))
        for kw in kws:
            key = " ".join(kw.lower().split())
            if 2 <= len(key) <= 40 and any(ch.isalpha() for ch in key) and key not in seen:
                seen.add(key); out.append(kw)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def _ok(message: str) -> bool:
        low = (message or "").lower()
        return not (low.startswith("❌") or low.startswith("⚠️") or any(m in low for m in _FAIL))


