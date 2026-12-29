"""Optional local PCM processing. No model work on the microphone callback thread."""
from __future__ import annotations

import json
import queue
import threading
from collections import deque
from pathlib import Path

import numpy as np

from core import voice_identity
from core.companion import settings
from core.voice_activity import VoiceActivityGate

_enrolling = threading.Event()


def enroll(notify):
    import sounddevice as sd
    from core import audio_devices
    from memory.config_manager import get_input_device
    if _enrolling.is_set():
        return
    _enrolling.set()
    try:
        notify("Preparing the speaker model…")
        if not voice_identity.ensure_model():
            raise RuntimeError("Could not verify or download the speaker model.")
        samples = []
        device = audio_devices.resolve(get_input_device(), "input")
        for line in ("ORI, show my plan for the day.", "What is the time in Delhi?",
                     "Please remind me to take a break after class."):
            notify("Read aloud now  ·  " + line)
            clip = sd.rec(4 * 16000, samplerate=16000, channels=1, dtype="float32",
                          device=device, blocking=True).ravel()
            samples.append(clip)
        voice_identity.enroll(samples)
        notify("Voice enrolled on this PC. Enable speaker filtering and save.")
    finally:
        _enrolling.clear()


class NoiseFilter:
    """Gentle adaptive spectral subtraction. Keep at least half of each band."""
    def __init__(self):
        self.floor = None

    def process(self, pcm, speech):
        samples = np.frombuffer(pcm, dtype="<i2").astype(float)
        spectrum = np.fft.rfft(samples - samples.mean())
        energy = np.abs(spectrum)
        if self.floor is None or len(energy) != len(self.floor):
            self.floor = np.zeros_like(energy)
        if not speech:
            self.floor = self.floor * 0.91 + 0.09 * energy
        spectrum *= np.maximum(0.5, 1 - self.floor / (energy + 1))
        return np.clip(np.fft.irfft(spectrum, n=len(samples)), -32768, 32767).astype("<i2").tobytes()


class VoiceStream:
    def __init__(self, deliver, notify, active=lambda: True):
        self.deliver, self.notify, self.active = deliver, notify, active
        self.q = queue.Queue(maxsize=120)
        self.closed = threading.Event()
        self.generation = 0
        self.filter = NoiseFilter()
        self.vad = VoiceActivityGate()
        self.reset()
        threading.Thread(target=self._work, daemon=True, name="ori-voice-filter").start()

    def reset(self):
        self.frames = []
        self.before = deque(maxlen=4)
        self.quiet = 0

    def discard(self):
        self.generation += 1

    def push(self, data):
        if self.closed.is_set() or _enrolling.is_set() or not self.active():
            self.discard()
            return
        try:
            self.q.put_nowait((self.generation, data))
        except queue.Full:
            self.discard()

    def _work(self):
        last = None
        while not self.closed.is_set():
            try:
                gen, raw = self.q.get(timeout=0.3)
            except queue.Empty:
                self.reset()
                continue
            if gen != last:
                self.reset()
                last = gen
            if gen != self.generation or not self.active() or _enrolling.is_set():
                continue
            try:
                for block in self.process(raw):
                    if self.closed.is_set() or gen != self.generation or not self.active() or _enrolling.is_set():
                        break
                    self.deliver(block)
            except Exception as exc:
                self.reset()
                self.notify(f"SYS: Voice filter stopped a clip ({type(exc).__name__}).")

    def process(self, raw):
        prefs = settings()
        if not prefs.get("voice_filter") and not prefs.get("noise_filter"):
            self.reset()
            return [raw]
        speech = self.vad.is_speech(raw)
        if prefs.get("noise_filter"):
            raw = self.filter.process(raw, speech)
        if not prefs.get("voice_filter"):
            self.reset()
            return [raw]
        if not self.frames:
            if not speech:
                self.before.append(raw)
                return []
            self.frames.extend(self.before)
            self.before.clear()
        self.frames.append(raw)
        self.quiet = 0 if speech else self.quiet + len(raw)
        if self.quiet < 14400 and sum(map(len, self.frames)) < 320000:
            return []
        frames = self.frames
        self.reset()
        signal = np.frombuffer(b"".join(frames), dtype="<i2").astype(np.float32) / 32768
        if voice_identity.is_owner(signal):
            return frames
        return []


def offline_listen(runtime, stop):
    import sounddevice as sd
    from vosk import Model, KaldiRecognizer
    from core import audio_devices
    from memory.config_manager import get_input_device
    from actions.computer_control import request_cancel_current_action

    ui = runtime.ui
    model_dir = Path(settings().get("vosk_dir", ""))
    if not (model_dir / "am").is_dir():
        ui.write_log("SYS: Offline voice needs a Vosk model folder. Text chat is available.")
        return
    stream = None
    try:
        recognizer = KaldiRecognizer(Model(str(model_dir)), 16000)
        def deliver(data):
            if recognizer.AcceptWaveform(data):
                spoken = json.loads(recognizer.Result()).get("text", "").strip()
                if spoken and not runtime._busy and not ui.muted:
                    if spoken.casefold() in {"stop", "cancel"}:
                        request_cancel_current_action()
                        return
                    if spoken.lower().startswith("pilot "):
                        spoken = "pilot: " + spoken[6:]
                    runtime.handle_text(spoken)
        stream = VoiceStream(deliver, ui.write_log, lambda: not ui.muted and not runtime._busy)
        def callback(data, *_):
            stream.push(bytes(data))
        with sd.RawInputStream(samplerate=16000, blocksize=1024, channels=1, dtype="int16",
                               device=audio_devices.resolve(get_input_device(), "input"), callback=callback):
            ui.write_log("SYS: Offline voice ready.")
            while not stop.wait(0.3):
                ui.set_access_indicator("mic", not ui.muted)
    except Exception as exc:
        ui.write_log(f"SYS: Local voice unavailable ({type(exc).__name__}). Check model and microphone.")
    finally:
        if stream:
            stream.closed.set()
        ui.set_access_indicator("mic", False)
