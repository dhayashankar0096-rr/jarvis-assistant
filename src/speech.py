"""High-quality Tanglish voice engine for Jarvis.

Upgrades:
- STT: Gemini multimodal audio (`gemini-3.5-flash-lite` inline WAV) for vastly
  better Tanglish accuracy (movie names, slang, fast speech), with automatic
  fallback to Google Speech Recognition (`en-IN`). Patient 2.0s pause tolerance.
- TTS: Gemini studio voice (`gemini-2.5-flash-preview-tts`, voice `Puck`, 24kHz PCM)
  for genuine Gemini Voice Assistant fluency, with smart cooldown fallback to
  fast `edge-tts` (`en-IN-PrabhatNeural`, `+10%`) and offline `pyttsx3`.
- Streaming pipeline (`SpeechStreamer`): synthesizes sentence N+1 while sentence N
  is playing so replies begin speaking right away with minimal dead air.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import re
import tempfile
import threading
import time
import uuid
import wave
from typing import Callable

from .config import (
    GEMINI_STT_MODEL,
    GEMINI_TTS_MODEL,
    GEMINI_TTS_VOICE,
    SPEECH_LANG,
    TANGLISH_VOICE,
)

_active_mci_lock = threading.Lock()
_active_mci_alias: str | None = None

_gemini_tts_client_lock = threading.Lock()
_gemini_tts_client = None
_gemini_tts_key_used: str = ""
_gemini_tts_cooldown_until: float = 0.0
_gemini_stt_cooldown_until: float = 0.0

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?\n])\s+")


def _get_gemini_v1beta_client():
    """Return a cached `v1beta` Gemini client if `GEMINI_API_KEY` is configured."""
    global _gemini_tts_client, _gemini_tts_key_used
    api_key = (
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )
    if not api_key:
        return None
    with _gemini_tts_client_lock:
        if _gemini_tts_client is not None and _gemini_tts_key_used == api_key:
            return _gemini_tts_client
        from google import genai

        _gemini_tts_client = genai.Client(
            api_key=api_key,
            http_options={"api_version": "v1beta"},
        )
        _gemini_tts_key_used = api_key
        return _gemini_tts_client


def clean_for_speech(text: str) -> str:
    cleaned = re.sub(r"[*_`#]+", "", text)
    cleaned = re.sub(r"https?://\S+", "the link", cleaned)
    cleaned = cleaned.replace("%", " percent")
    cleaned = re.sub(r"[\U00010000-\U0010FFFF]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _mci_send(command: str) -> int:
    try:
        return int(ctypes.windll.winmm.mciSendStringW(command, None, 0, None))
    except Exception:
        return -1


def stop_active_speech() -> None:
    """Immediately halt any active WAV/MP3 playback."""
    global _active_mci_alias
    with _active_mci_lock:
        alias = _active_mci_alias
        _active_mci_alias = None
    if alias:
        _mci_send(f"stop {alias}")
        _mci_send(f"close {alias}")


def _play_audio_windows(audio_path: str, stop_event: threading.Event | None = None) -> bool:
    """Play WAV or MP3 natively via Windows winmm MCI (no visible player window)."""
    global _active_mci_alias
    alias = f"jarvis_{uuid.uuid4().hex[:8]}"
    media_type = "waveaudio" if audio_path.lower().endswith(".wav") else "mpegvideo"
    open_cmd = f'open "{audio_path}" type {media_type} alias {alias}'
    if _mci_send(open_cmd) != 0:
        # Fallback auto-detect
        if _mci_send(f'open "{audio_path}" alias {alias}') != 0:
            return False

    with _active_mci_lock:
        _active_mci_alias = alias

    try:
        if _mci_send(f"play {alias}") != 0:
            return False
        buf = ctypes.create_unicode_buffer(128)
        while True:
            if stop_event is not None and stop_event.is_set():
                _mci_send(f"stop {alias}")
                break
            ctypes.windll.winmm.mciSendStringW(f"status {alias} mode", buf, 128, None)
            mode = buf.value.strip().lower()
            if mode in ("stopped", ""):
                break
            time.sleep(0.04)
        return True
    finally:
        with _active_mci_lock:
            if _active_mci_alias == alias:
                _active_mci_alias = None
        _mci_send(f"close {alias}")


def _synthesize_gemini_tts(text: str, out_wav_path: str) -> bool:
    """Generate expressive Gemini Voice Assistant audio (24kHz mono PCM WAV)."""
    global _gemini_tts_cooldown_until
    if time.monotonic() < _gemini_tts_cooldown_until:
        return False
    client = _get_gemini_v1beta_client()
    if client is None:
        return False

    from google.genai import errors as genai_errors
    from google.genai import types

    style_prompt = (
        "Speak naturally, warmly, and briskly like a lively young Tamil Nadu "
        f"companion in crisp conversational Tanglish: {text}"
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_TTS_MODEL,
            contents=style_prompt,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(
                            voice_name=GEMINI_TTS_VOICE
                        )
                    )
                ),
            ),
        )
        candidates = resp.candidates or []
        if not candidates or not candidates[0].content or not candidates[0].content.parts:
            return False
        inline = getattr(candidates[0].content.parts[0], "inline_data", None)
        pcm = getattr(inline, "data", None)
        if not pcm:
            return False

        with wave.open(out_wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(pcm)
        return True
    except genai_errors.APIError as exc:
        if exc.code == 429:
            _gemini_tts_cooldown_until = time.monotonic() + 90.0
        return False
    except Exception:
        _gemini_tts_cooldown_until = time.monotonic() + 30.0
        return False


def _synthesize_edge_tts(
    text: str,
    out_path: str,
    voice: str = TANGLISH_VOICE,
    rate: str = "+10%",
    pitch: str = "+1Hz",
) -> None:
    import edge_tts

    async def _run() -> None:
        comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
        await comm.save(out_path)

    asyncio.run(_run())


def _synthesize_to_file(text: str) -> str | None:
    """Synthesize `text` to a temp WAV (Gemini TTS) or MP3 (`edge-tts`). Caller deletes."""
    cleaned = clean_for_speech(text)
    if not cleaned:
        return None

    # 1) Gemini Studio Voice (natural Tanglish + expressive prosody)
    fd, wav_path = tempfile.mkstemp(prefix="jarvis_gem_", suffix=".wav")
    os.close(fd)
    if _synthesize_gemini_tts(cleaned, wav_path):
        return wav_path
    try:
        if os.path.exists(wav_path):
            os.remove(wav_path)
    except OSError:
        pass

    # 2) Fast Edge Neural fallback (`en-IN-PrabhatNeural` at brisk +10%)
    fd, mp3_path = tempfile.mkstemp(prefix="jarvis_edge_", suffix=".mp3")
    os.close(fd)
    try:
        _synthesize_edge_tts(cleaned, out_path=mp3_path)
        return mp3_path
    except Exception:
        try:
            if os.path.exists(mp3_path):
                os.remove(mp3_path)
        except OSError:
            pass
        return None


def _speak_pyttsx3_fallback(text: str, rate: int = 195) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    engine.setProperty("rate", rate)
    engine.say(text)
    engine.runAndWait()
    engine.stop()


def speak_text(
    text: str,
    stop_event: threading.Event | None = None,
    fallback_rate: int = 195,
) -> tuple[bool, str | None]:
    """Speak Tanglish reply using Gemini Voice (`Puck`) -> `edge-tts` -> `pyttsx3`."""
    cleaned = clean_for_speech(text)
    if not cleaned:
        return True, None
    if stop_event is not None and stop_event.is_set():
        return True, None

    audio_path = _synthesize_to_file(cleaned)
    if audio_path:
        try:
            if stop_event is not None and stop_event.is_set():
                return True, None
            if _play_audio_windows(audio_path, stop_event=stop_event):
                return True, None
        finally:
            try:
                if os.path.exists(audio_path):
                    os.remove(audio_path)
            except OSError:
                pass

    try:
        _speak_pyttsx3_fallback(cleaned, rate=fallback_rate)
        return True, None
    except Exception as exc:
        return False, str(exc)


class SpeechStreamer:
    """Pipelined sentence-level TTS streamer for instant Gemini-Live-like responsiveness."""

    def __init__(
        self,
        on_speaking: Callable[[bool], None] | None = None,
        fallback_rate: int = 195,
    ) -> None:
        self._on_speaking = on_speaking
        self._fallback_rate = fallback_rate
        self._buffer = ""
        self._text_q: queue.Queue[str | None] = queue.Queue()
        self._audio_q: queue.Queue[tuple[str | None, str] | None] = queue.Queue()
        self._stop = threading.Event()
        self._active = False
        self._lock = threading.Lock()
        self._synth_thread: threading.Thread | None = None
        self._play_thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._active:
                return
            self._stop.clear()
            self._buffer = ""
            self._active = True
            self._text_q = queue.Queue()
            self._audio_q = queue.Queue()
            self._synth_thread = threading.Thread(target=self._synth_worker, daemon=True)
            self._play_thread = threading.Thread(target=self._play_worker, daemon=True)
            self._synth_thread.start()
            self._play_thread.start()

    def feed(self, delta: str) -> None:
        if not delta or self._stop.is_set():
            return
        self._buffer += delta
        # Flush complete sentences as soon as they finish streaming
        parts = _SENTENCE_SPLIT_RE.split(self._buffer)
        if len(parts) > 1:
            ready = parts[:-1]
            self._buffer = parts[-1]
            for seg in ready:
                s = clean_for_speech(seg)
                if s:
                    self._text_q.put(s)

    def finish(self, wait: bool = True) -> None:
        with self._lock:
            if not self._active:
                return
        rem = clean_for_speech(self._buffer)
        self._buffer = ""
        if rem:
            self._text_q.put(rem)
        self._text_q.put(None)
        if wait and self._play_thread is not None:
            self._play_thread.join(timeout=60)
        with self._lock:
            self._active = False

    def cancel(self) -> None:
        self._stop.set()
        self._buffer = ""
        stop_active_speech()
        # Drain queues cleanly
        for q in (self._text_q, self._audio_q):
            while True:
                try:
                    item = q.get_nowait()
                    if isinstance(item, tuple) and item[0] and os.path.exists(item[0]):
                        try:
                            os.remove(item[0])
                        except OSError:
                            pass
                except queue.Empty:
                    break
        self._text_q.put(None)
        self._audio_q.put(None)
        with self._lock:
            self._active = False

    def _synth_worker(self) -> None:
        try:
            while not self._stop.is_set():
                text = self._text_q.get()
                if text is None:
                    break
                if self._stop.is_set():
                    break
                path = _synthesize_to_file(text)
                self._audio_q.put((path, text))
        finally:
            self._audio_q.put(None)

    def _play_worker(self) -> None:
        notified = False
        try:
            while not self._stop.is_set():
                item = self._audio_q.get()
                if item is None:
                    break
                path, fallback_text = item
                if self._stop.is_set():
                    if path and os.path.exists(path):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                    break
                if not notified and self._on_speaking:
                    notified = True
                    self._on_speaking(True)
                if path:
                    try:
                        _play_audio_windows(path, stop_event=self._stop)
                    finally:
                        try:
                            if os.path.exists(path):
                                os.remove(path)
                        except OSError:
                            pass
                else:
                    try:
                        _speak_pyttsx3_fallback(fallback_text, rate=self._fallback_rate)
                    except Exception:
                        pass
        finally:
            if notified and self._on_speaking:
                self._on_speaking(False)


def _transcribe_with_gemini(wav_bytes: bytes) -> str | None:
    """Transcribe Tanglish WAV bytes directly with Gemini multimodal audio."""
    global _gemini_stt_cooldown_until
    if time.monotonic() < _gemini_stt_cooldown_until:
        return None
    client = _get_gemini_v1beta_client()
    if client is None:
        return None

    from google.genai import errors as genai_errors
    from google.genai import types

    prompt = (
        "Transcribe this spoken Tanglish (Tamil + English mix from Tamil Nadu, India) "
        "accurately in English letters ONLY (never Tamil Unicode script). "
        "Recognize colloquial Tanglish verbs (pannu, sollu, anuppu, paru, edukku, irukku, "
        "venum, evlo, eppadi, aprm), Tamil movie/song/person names (like Pattas, Vikram, "
        "Anirudh, Dakshin), and app names (Spotify, WhatsApp, Instagram, YouTube, Chrome, "
        "Notepad, Settings). Return ONLY the exact clean transcript, no quotes or commentary."
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_STT_MODEL,
            contents=[
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                prompt,
            ],
            config=types.GenerateContentConfig(max_output_tokens=160),
        )
        text = (resp.text or "").strip().strip('"').strip("'")
        return text or None
    except genai_errors.APIError as exc:
        if exc.code == 429:
            _gemini_stt_cooldown_until = time.monotonic() + 60.0
        return None
    except Exception:
        return None


def listen_human_once(
    timeout: int = 10,
    pause_threshold: float = 2.0,
    non_speaking_duration: float = 0.7,
    phrase_time_limit: int = 60,
    on_phase: Callable[[str, str], None] | None = None,
) -> tuple[str | None, str | None]:
    """Listen patiently and transcribe Tanglish accurately (Gemini audio -> Google STT fallback)."""
    try:
        import speech_recognition as sr
    except ImportError:
        return None, "Voice requires SpeechRecognition & PyAudio."

    recognizer = sr.Recognizer()
    recognizer.dynamic_energy_threshold = True
    recognizer.pause_threshold = pause_threshold
    recognizer.non_speaking_duration = non_speaking_duration
    recognizer.phrase_threshold = 0.2

    try:
        with sr.Microphone() as source:
            if on_phase:
                on_phase("calibrating", "Mic calibrate panren...")
            recognizer.adjust_for_ambient_noise(source, duration=0.4)
            if on_phase:
                on_phase(
                    "listening",
                    "Kekudhu bro — clear-aa pesunga, pause ~2s vittaa mudichiduven.",
                )
            audio = recognizer.listen(
                source,
                timeout=timeout,
                phrase_time_limit=phrase_time_limit,
            )
    except sr.WaitTimeoutError:
        return None, "Sound ethuvum kekala bro — MIC press panni thirumba sollunga."
    except (OSError, AttributeError) as exc:
        return None, f"Microphone error: {exc}"

    if on_phase:
        on_phase("transcribing", "Tanglish decode panren...")

    # 1) Primary: Gemini multimodal audio STT (far more accurate on Tanglish!)
    try:
        wav_bytes = audio.get_wav_data(convert_rate=16000, convert_width=2)
        gem_text = _transcribe_with_gemini(wav_bytes)
        if gem_text:
            return gem_text, None
    except Exception:
        pass

    # 2) Fallback: Google Web Speech (en-IN)
    try:
        text = recognizer.recognize_google(audio, language=SPEECH_LANG).strip()
        if text:
            return text, None
    except sr.UnknownValueError:
        return None, "Puriyala bro, konjam clear-aa thirumba sollunga illa type pannunga."
    except sr.RequestError as exc:
        return None, f"Speech recognition service error: {exc}"

    return None, "Puriyala bro, thirumba try pannunga."
