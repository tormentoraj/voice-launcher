"""Microphone capture and local Whisper transcription."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import wave
from collections import deque
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK_FRAMES = int(SAMPLE_RATE * 0.03)  # 30 ms
_STT_LOCK = threading.Lock()
_STT_MODEL: Any = None
_STT_MODEL_KEY: tuple[Any, ...] | None = None


def _rms_int16(block: np.ndarray) -> float:
    if block.size == 0:
        return 0.0
    data = block.astype(np.float32)
    return float(np.sqrt(np.mean(data * data)))


def record_until_silence(
    energy_threshold: int = 600,
    silence_seconds: float = 0.35,
    max_seconds: float = 9.0,
    wait_for_speech_seconds: float = 7.0,
    pre_roll_seconds: float = 0.4,
) -> np.ndarray | None:
    """Record 16 kHz mono int16 audio until silence, or None if no speech."""
    try:
        import sounddevice as sd
    except Exception as exc:
        raise RuntimeError("sounddevice is not available. Install requirements.") from exc

    pre_roll: deque[np.ndarray] = deque(maxlen=max(1, int(pre_roll_seconds / 0.03)))
    captured: list[np.ndarray] = []
    silence_blocks_needed = max(1, int(silence_seconds / 0.03))
    max_blocks = max(1, int(max_seconds / 0.03))
    wait_blocks = max(1, int(wait_for_speech_seconds / 0.03))
    speech_started = False
    silence_count = speech_blocks = waited_blocks = 0

    stream = None
    try:
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK_FRAMES)
            stream.start()
        except Exception as exc:
            raise RuntimeError(f"Microphone error: {exc}") from exc

        deadline = time.monotonic() + wait_for_speech_seconds + max_seconds + 5
        while time.monotonic() < deadline:
            block, _overflow = stream.read(BLOCK_FRAMES)
            block = np.asarray(block).reshape(-1).astype(np.int16, copy=False)
            voiced = _rms_int16(block) >= energy_threshold
            if not speech_started:
                pre_roll.append(block.copy())
                waited_blocks += 1
                if voiced:
                    speech_started = True
                    captured.extend(b.copy() for b in pre_roll)
                    captured.append(block.copy())
                    speech_blocks = 1
                elif waited_blocks >= wait_blocks:
                    return None
            else:
                captured.append(block.copy())
                speech_blocks += 1
                silence_count = 0 if voiced else silence_count + 1
                if silence_count >= silence_blocks_needed or speech_blocks >= max_blocks:
                    break
    finally:
        if stream is not None:
            try:
                stream.stop(); stream.close()
            except Exception:
                pass

    if not captured:
        return None
    audio = np.concatenate(captured).astype(np.int16, copy=False)
    max_samples = int(max_seconds * SAMPLE_RATE)
    if audio.shape[0] > max_samples:
        audio = audio[:max_samples]
    return audio if audio.size >= BLOCK_FRAMES else None


def save_wav(path: str, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> None:
    data = np.asarray(audio, dtype=np.int16).reshape(-1)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(data.tobytes())


def _get_model(model_name: str, device: str, compute_type: str) -> Any:
    global _STT_MODEL, _STT_MODEL_KEY
    key = (model_name, device, compute_type)
    with _STT_LOCK:
        if _STT_MODEL is None or _STT_MODEL_KEY != key:
            from faster_whisper import WhisperModel  # type: ignore

            log.info("Loading STT model %s (%s/%s)", model_name, device, compute_type)
            _STT_MODEL = WhisperModel(model_name, device=device, compute_type=compute_type)
            _STT_MODEL_KEY = key
        return _STT_MODEL


def preload_stt(*, backend: str | None = None, model: str | None = None,
                compute_type: str | None = None, device: str | None = None) -> None:
    _get_model(model or "base.en", device or "cpu", compute_type or "int8")


def transcribe(audio: np.ndarray, *, keywords: list[str] | None = None, language: str | None = None,
               weights: str | None = None, backend: str | None = None, model: str | None = None,
               compute_type: str | None = None, device: str | None = None) -> str:
    """Transcribe int16 16kHz audio with faster-whisper."""
    if audio is None or np.asarray(audio).size == 0:
        return ""
    audio_f = np.asarray(audio).astype(np.float32) / 32768.0
    stt = _get_model(model or "base.en", device or "cpu", compute_type or "int8")
    kwargs: dict[str, Any] = {
        "beam_size": 1, "temperature": 0.0, "vad_filter": False,
        "condition_on_previous_text": False, "without_timestamps": True,
    }
    if language:
        kwargs["language"] = language
    if keywords:
        sample = [k for k in keywords[:20] if isinstance(k, str) and k.strip()]
        if sample:
            kwargs["initial_prompt"] = "Commands: " + ", ".join(sample)
    segments, _info = stt.transcribe(audio_f, **kwargs)
    parts = []
    for seg in segments:
        text = str(getattr(seg, "text", "") or "").strip()
        if not text:
            continue
        if float(getattr(seg, "no_speech_prob", 0.0) or 0.0) > 0.6 and float(getattr(seg, "avg_logprob", 0.0) or 0.0) < -0.3:
            continue
        parts.append(text)
    result = " ".join(parts).strip()
    return "" if result.lower() in {"you", "thank you.", "thanks for watching.", "bye", "bye."} else result
