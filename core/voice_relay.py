"""Optional Telegram voice notes. Audio and transcripts never invoke an action."""
import io
import json
import re
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

_LIMIT = 2_000_000


def pcm_16k(ogg):
    import soundfile as sf
    if not ogg.startswith(b"OggS") or len(ogg) > _LIMIT:
        raise ValueError("Unsupported voice message")
    with sf.SoundFile(io.BytesIO(ogg)) as src:
        if src.channels not in (1, 2) or src.samplerate not in (8000, 12000, 16000, 24000, 48000):
            raise ValueError("Unsupported audio format")
        rate = src.samplerate
        frames = src.read(rate * 45 + 1, dtype="float32", always_2d=True)
        if not 0 < len(frames) <= rate * 45:
            raise ValueError("Voice notes must be 45 seconds or less.")
    mono = frames.mean(axis=1)
    resampled = np.interp(np.arange(0, len(mono), rate / 16000), np.arange(len(mono)), mono)
    return (np.clip(resampled, -1, 1) * 32767).astype("<i2").tobytes()


@lru_cache(maxsize=1)
def _model(folder):
    from vosk import Model
    return Model(folder)


def hear(base, voice, folder):
    import requests
    from vosk import KaldiRecognizer
    if not folder or voice.get("duration", 46) > 45 or voice.get("file_size", 0) > _LIMIT:
        return ""
    r = requests.post(base + "getFile", json={"file_id": voice["file_id"]}, timeout=10,
                      allow_redirects=False)
    r.raise_for_status()
    path = r.json()["result"]["file_path"]
    if not re.fullmatch(r"voice/[a-zA-Z0-9_-]+\.(oga|ogg)", path):
        return ""
    url = base.replace("telegram.org/bot", "telegram.org/file/bot") + path
    with requests.get(url, stream=True, allow_redirects=False, timeout=15) as download:
        download.raise_for_status()
        data = bytearray()
        for chunk in download.iter_content(32768):
            data.extend(chunk)
            if len(data) > _LIMIT:
                return ""
    recognizer = KaldiRecognizer(_model(folder), 16000)
    words = []
    audio = pcm_16k(bytes(data))
    for i in range(0, len(audio), 8000):
        if recognizer.AcceptWaveform(audio[i:i+8000]):
            words.append(json.loads(recognizer.Result()).get("text", ""))
    words.append(json.loads(recognizer.FinalResult()).get("text", ""))
    return " ".join(words).strip()


def speak(text):
    import pythoncom
    import soundfile as sf
    from win32com.client import Dispatch
    from core.local_tts import clean_text_for_speech

    pythoncom.CoInitialize()
    try:
        with tempfile.TemporaryDirectory() as folder:
            target = str(Path(folder) / "reply.wav")
            output = Dispatch("SAPI.SpFileStream")
            output.Open(target, 3, False)
            try:
                speaker = Dispatch("SAPI.SpVoice")
                speaker.AudioOutputStream = output
                speaker.Speak(clean_text_for_speech(text)[:650], 16)  # SVSFIsNotXML
                del speaker
            finally:
                output.Close()
            audio, rate = sf.read(target, dtype="float32", always_2d=True)
            samples = np.interp(np.arange(0, len(audio), rate / 24000),
                                np.arange(len(audio)), audio.mean(axis=1))
            data = io.BytesIO()
            sf.write(data, samples, 24000, format="OGG", subtype="OPUS")
            return data.getvalue()
    finally:
        pythoncom.CoUninitialize()
