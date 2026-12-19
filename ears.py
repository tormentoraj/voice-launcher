"""Microphone capture, VAD, WAV writing, and offline transcription."""

from __future__ import annotations

import inspect
import logging
import os
import tempfile
import time
import wave
from collections import deque
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_MS = 30
BLOCK_FRAMES = int(SAMPLE_RATE * BLOCK_MS / 1000)  # 480 frames @ 16kHz
# Keep this much audio after the last voiced block; the rest is trimmed away.
TRAILING_TAIL_SECONDS = 0.12


def _rms_int16(block: np.ndarray) -> float:
    """RMS energy for an int16 mono block."""
    if block.size == 0:
        return 0.0
    # Convert to float32 to avoid overflow
    data = block.astype(np.float32)
    return float(np.sqrt(np.mean(data * data)))


def _trim_trailing_silence(audio: np.ndarray, energy_threshold: int) -> np.ndarray:
    """Remove the dead air after the last voiced 30 ms block.

    VAD stops after a few quiet blocks; trimming them keeps the transcription
    window tight and makes Whistle focus on the words instead of silence.
    """
    if audio.size <= BLOCK_FRAMES:
        return audio
    tail_frames = int(TRAILING_TAIL_SECONDS * SAMPLE_RATE)
    blocks = [
        audio[i:i + BLOCK_FRAMES]
        for i in range(0, audio.size, BLOCK_FRAMES)
    ]
    last_voiced = 0
    for i, block in enumerate(blocks):
        if _rms_int16(block) >= energy_threshold:
            last_voiced = i
    if not last_voiced:
        return audio
    end = min(audio.size, (last_voiced + 1) * BLOCK_FRAMES + tail_frames)
    return audio[:end]


def record_until_silence(
    energy_threshold: int = 600,
    silence_seconds: float = 0.45,
    max_seconds: float = 9.0,
    wait_for_speech_seconds: float = 7.0,
    pre_roll_seconds: float = 0.4,
) -> np.ndarray | None:
    """Record from the default microphone until silence.

    Returns int16 mono numpy audio at 16 kHz, or None if nobody spoke within
    wait_for_speech_seconds.
    """
    try:
        import sounddevice as sd
    except Exception as exc:
        raise RuntimeError(
            "sounddevice is not available. Install dependencies with `pip install -r requirements.txt`."
        ) from exc

    pre_roll_blocks = max(1, int(pre_roll_seconds * 1000 / BLOCK_MS))
    silence_blocks_needed = max(1, int(silence_seconds * 1000 / BLOCK_MS))
    max_blocks = max(1, int(max_seconds * 1000 / BLOCK_MS))
    wait_blocks = max(1, int(wait_for_speech_seconds * 1000 / BLOCK_MS))

    pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_blocks)
    captured: list[np.ndarray] = []

    speech_started = False
    silence_count = 0
    speech_blocks = 0
    waited_blocks = 0

    stream = None
    try:
        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=BLOCK_FRAMES,
            )
            stream.start()
        except Exception as exc:
            # Common sounddevice/PortAudio failures: no device, busy, etc.
            msg = str(exc).strip() or exc.__class__.__name__
            lower = msg.lower()
            if "device" in lower or "portaudio" in lower or "hostapi" in lower or "stream" in lower:
                raise RuntimeError(f"Microphone error: {msg}") from exc
            raise RuntimeError(f"Could not open microphone: {msg}") from exc

        start_time = time.monotonic()
        while True:
            try:
                block, overflowed = stream.read(BLOCK_FRAMES)
            except Exception as exc:
                msg = str(exc).strip() or exc.__class__.__name__
                raise RuntimeError(f"Microphone read error: {msg}") from exc

            if overflowed:
                log.debug("Audio input overflowed")

            # Ensure shape (frames, 1) -> (frames,)
            block = np.asarray(block).reshape(-1).astype(np.int16, copy=False)
            energy = _rms_int16(block)

            if not speech_started:
                pre_roll.append(block.copy())
                waited_blocks += 1
                if energy >= energy_threshold:
                    speech_started = True
                    # include pre-roll so word starts are not clipped
                    captured.extend([b.copy() for b in pre_roll])
                    captured.append(block.copy())
                    speech_blocks += 1
                    silence_count = 0
                elif waited_blocks >= wait_blocks:
                    return None
            else:
                captured.append(block.copy())
                speech_blocks += 1
                if energy >= energy_threshold:
                    silence_count = 0
                else:
                    silence_count += 1

                if silence_count >= silence_blocks_needed:
                    break
                if speech_blocks >= max_blocks:
                    break

            # Safety timeout in case stream timing is odd
            if time.monotonic() - start_time > (wait_for_speech_seconds + max_seconds + 5):
                break

    finally:
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    if not captured:
        return None

    audio = np.concatenate(captured).astype(np.int16, copy=False)
    # Trim the dead air after the last word before anything sees the clip.
    audio = _trim_trailing_silence(audio, energy_threshold)
    # Trim to max_seconds just in case
    max_samples = int(max_seconds * SAMPLE_RATE)
    if audio.shape[0] > max_samples:
        audio = audio[:max_samples]
    # If it was basically empty/silent, treat as no speech
    if audio.size < BLOCK_FRAMES:
        return None
    return audio


def save_wav(path: str, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> None:
    """Write int16 mono audio to a WAV file."""
    data = np.asarray(audio, dtype=np.int16).reshape(-1)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # int16
        wf.setframerate(sample_rate)
        wf.writeframes(data.tobytes())


# Backwards-compatible private name.
_write_wav = save_wav


def transcribe(
    audio: np.ndarray,
    *,
    keywords: list[str] | None = None,
    language: str | None = None,
    weights: str | None = None,
) -> str:
    """Transcribe audio with Cactus/Whistle. Returns text or empty string.

    Keyword biasing nudges Whistle toward app names and aliases, which is the
    strongest accuracy lever exposed by the offline model. `language="en"` also
    avoids mis-detection on short commands.
    """
    if audio is None:
        return ""
    audio = np.asarray(audio)
    if audio.size == 0:
        return ""

    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="voice_launcher_")
        os.close(fd)
        save_wav(tmp_path, audio, sample_rate=SAMPLE_RATE)

        # Import cactus lazily inside the function as required.
        import cactus  # type: ignore

        kwargs: dict[str, Any] = {}
        accepted = set()
        try:
            accepted = set(inspect.signature(cactus.transcribe).parameters)
        except Exception:
            accepted = {"language", "keywords", "word_timestamps", "weights"}

        if language and "language" in accepted:
            kwargs["language"] = language
        if keywords and "keywords" in accepted:
            kwargs["keywords"] = list(keywords)
        if weights and "weights" in accepted and os.path.exists(weights):
            kwargs["weights"] = weights

        result = cactus.transcribe(tmp_path, **kwargs)
        text = ""
        if isinstance(result, dict):
            text = result.get("text", "")
        elif isinstance(result, str):
            text = result
        else:
            # Be defensive about unexpected shapes
            text = str(result.get("text", "")) if hasattr(result, "get") else str(result)
        return str(text).strip()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                log.debug("Failed to remove temp wav: %s", tmp_path)
