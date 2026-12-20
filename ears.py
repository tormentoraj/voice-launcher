"""Microphone capture and local Whisper transcription."""

from __future__ import annotations

import logging
import os
import tempfile
import subprocess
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
_VAD_LOCK = threading.Lock()
_VAD_SESSION: Any = None
LAST_THRESHOLD: float | None = None


def _silero_model_path() -> str | None:
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "models", "silero_vad.onnx"), os.path.join(os.getcwd(), "models", "silero_vad.onnx")):
        if os.path.isfile(p):
            return p
    return None


class _SileroVAD:
    def __init__(self, path: str):
        import onnxruntime as ort  # type: ignore
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.sess = ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.sr = np.array([SAMPLE_RATE], dtype=np.int64)

    def is_speech(self, block: np.ndarray, threshold: float = 0.45) -> bool:
        audio = block.astype(np.float32) / 32768.0
        # Silero expects 512 samples for 16k.
        if audio.shape[0] < 512:
            audio = np.pad(audio, (0, 512 - audio.shape[0]))
        probs = []
        for i in range(0, len(audio), 512):
            chunk = audio[i:i+512]
            if len(chunk) < 512:
                chunk = np.pad(chunk, (0, 512 - len(chunk)))
            out, self.state = self.sess.run(None, {"input": chunk.reshape(1, -1), "state": self.state, "sr": self.sr})
            probs.append(float(out[0][0]))
        return max(probs) >= threshold


def _get_vad():
    global _VAD_SESSION
    with _VAD_LOCK:
        if _VAD_SESSION is not None:
            return _VAD_SESSION
        path = _silero_model_path()
        if not path:
            _VAD_SESSION = False
            return None
        try:
            _VAD_SESSION = _SileroVAD(path)
        except Exception:
            log.debug("Silero VAD unavailable, using RMS", exc_info=True)
            _VAD_SESSION = False
        return _VAD_SESSION if _VAD_SESSION is not False else None


def _rms_int16(block: np.ndarray) -> float:
    if block.size == 0:
        return 0.0
    data = block.astype(np.float32)
    return float(np.sqrt(np.mean(data * data)))


def _trim_trailing_silence(audio: np.ndarray, threshold: float) -> np.ndarray:
    if audio.size <= BLOCK_FRAMES:
        return audio
    blocks = [audio[i:i + BLOCK_FRAMES] for i in range(0, audio.size, BLOCK_FRAMES)]
    last_voiced = 0
    for i, block in enumerate(blocks):
        if _rms_int16(block) >= threshold:
            last_voiced = i
    end = min(audio.size, (last_voiced + 1) * BLOCK_FRAMES + int(0.12 * SAMPLE_RATE))
    return audio[:end]


def record_until_silence(
    energy_threshold: int = 250,
    silence_seconds: float = 0.7,
    max_seconds: float = 9.0,
    wait_for_speech_seconds: float = 7.0,
    pre_roll_seconds: float = 0.4,
    auto_calibrate: bool = True,
    device: int | str | None = None,
    profile_threshold: float | None = None,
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
    ambient: list[float] = []
    threshold = float(max(1, energy_threshold, float(profile_threshold or 0)))
    vad = _get_vad()
    if vad is not None:
        vad.reset()

    stream = None
    try:
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK_FRAMES, device=device)
            stream.start()
        except Exception as exc:
            raise RuntimeError(f"Microphone error: {exc}") from exc

        deadline = time.monotonic() + wait_for_speech_seconds + max_seconds + 5
        while time.monotonic() < deadline:
            block, _overflow = stream.read(BLOCK_FRAMES)
            block = np.asarray(block).reshape(-1).astype(np.int16, copy=False)
            level = _rms_int16(block)
            if auto_calibrate and not speech_started and waited_blocks < 10:
                ambient.append(level)
                if len(ambient) >= 5:
                    noise = float(np.median(ambient))
                    threshold = max(float(energy_threshold), noise * 2.0, noise + 120.0)
            if vad is not None:
                voiced = vad.is_speech(block, threshold=0.25) or level >= threshold
            else:
                voiced = level >= threshold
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
                # adaptive: allow slightly longer pause for longer utterances, cap
                needed = silence_blocks_needed + min(8, speech_blocks // 60)
                if silence_count >= needed or speech_blocks >= max_blocks:
                    break
    finally:
        if stream is not None:
            try:
                stream.stop(); stream.close()
            except Exception:
                pass

    if not captured:
        return None
    global LAST_THRESHOLD
    LAST_THRESHOLD = float(threshold)
    audio = np.concatenate(captured).astype(np.int16, copy=False)
    audio = _trim_trailing_silence(audio, threshold)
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


def _resolve_device(device: str) -> str:
    if device != "auto":
        return device
    try:
        import ctranslate2  # type: ignore
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


def _resolve_model_path(model_name: str) -> str:
    name = str(model_name or "").strip()
    if not name:
        return "base.en"
    if os.path.exists(name):
        return name
    here = os.path.dirname(os.path.abspath(__file__))
    local = os.path.join(here, "models", name)
    if os.path.exists(local):
        return local
    return name


def _get_model(model_name: str, device: str, compute_type: str) -> Any:
    global _STT_MODEL, _STT_MODEL_KEY
    model_name = _resolve_model_path(model_name)
    device = _resolve_device(device)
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


def _transcribe_once(audio_f: np.ndarray, model_name: str, device: str, compute_type: str, language: str | None, keywords: list[str] | None) -> tuple[str, float]:
    stt = _get_model(model_name, device, compute_type)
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
    scores = []
    for seg in segments:
        text = str(getattr(seg, "text", "") or "").strip()
        if not text:
            continue
        no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
        avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
        if no_speech > 0.6 and avg_logprob < -0.3:
            continue
        parts.append(text)
        scores.append(avg_logprob)
    result = " ".join(parts).strip()
    if result.lower() in {"you", "thank you.", "thanks for watching.", "bye", "bye."}:
        return "", -1.0
    conf = (sum(scores) / len(scores)) if scores else -1.0
    return result, conf


def _transcribe_whispercpp(audio: np.ndarray, model: str, language: str | None) -> str:
    exe = os.environ.get("WHISPER_CPP_EXE") or "whisper-cli"
    if not model or not os.path.exists(model):
        return ""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="vl_")
        os.close(fd)
        save_wav(tmp, audio)
        cmd = [exe, "-m", model, "-f", tmp, "-nt"]
        if language:
            cmd += ["-l", language]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return (r.stdout or "").strip()
    except Exception:
        log.debug("whisper.cpp failed", exc_info=True)
        return ""
    finally:
        if tmp and os.path.exists(tmp):
            try: os.remove(tmp)
            except Exception: pass


def transcribe(audio: np.ndarray, *, keywords: list[str] | None = None, language: str | None = None,
               weights: str | None = None, backend: str | None = None, model: str | None = None,
               compute_type: str | None = None, device: str | None = None,
               fast_model: str | None = None) -> str:
    """Transcribe int16 16kHz audio with faster-whisper/whisper.cpp."""
    if audio is None or np.asarray(audio).size == 0:
        return ""
    backend_name = str(backend or "faster-whisper").lower()
    if backend_name in ("whispercpp", "whisper.cpp", "gguf"):
        return _transcribe_whispercpp(np.asarray(audio), model or "", language)
    audio_f = np.asarray(audio).astype(np.float32) / 32768.0
    main_model = model or "base.en"
    dev = device or "cpu"
    ct = compute_type or "int8"
    fast = (fast_model or "").strip()
    if fast and fast != main_model:
        text, conf = _transcribe_once(audio_f, fast, dev, ct, language, keywords)
        if text and conf > -0.8:
            return text
    text, _conf = _transcribe_once(audio_f, main_model, dev, ct, language, keywords)
    return text

