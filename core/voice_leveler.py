"""Gentle stateful loudness control for streamed ORI speech PCM."""
from __future__ import annotations

import math

import numpy as np


class VoiceLeveler:
    """Smooth chunk-to-chunk speech level without normalising silence.

    The processor operates on little-endian mono int16 PCM. Gain reduction is
    relatively fast, gain recovery is deliberately slower to avoid audible
    pumping. A final peak guard prevents clipping after gain is applied.
    """

    def __init__(
        self,
        sample_rate: int = 24_000,
        target_rms: float = 0.105,
        min_gain: float = 0.70,
        max_gain: float = 1.50,
        attack_seconds: float = 0.08,
        release_seconds: float = 0.45,
        gate_rms: float = 0.012,
        peak_limit: int = 30_000,
    ) -> None:
        self.sample_rate = max(1, int(sample_rate))
        self.target_rms = max(0.001, float(target_rms))
        self.min_gain = max(0.05, float(min_gain))
        self.max_gain = max(self.min_gain, float(max_gain))
        self.attack_seconds = max(0.01, float(attack_seconds))
        self.release_seconds = max(0.02, float(release_seconds))
        self.gate_rms = max(0.0, float(gate_rms))
        self.peak_limit = max(1, min(32767, int(peak_limit)))
        self.gain = 1.0

    def reset(self) -> None:
        self.gain = 1.0

    def process(self, pcm: bytes | bytearray | memoryview) -> bytes:
        raw = bytes(pcm or b"")
        if len(raw) < 2:
            return raw
        usable = raw[: len(raw) - (len(raw) % 2)]
        samples = np.frombuffer(usable, dtype="<i2")
        if samples.size == 0:
            return raw

        audio = samples.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(audio * audio)))
        if math.isfinite(rms) and rms >= self.gate_rms:
            desired = self.target_rms / max(rms, 1e-6)
            desired = min(self.max_gain, max(self.min_gain, desired))
            duration = samples.size / float(self.sample_rate)
            time_constant = (
                self.attack_seconds if desired < self.gain else self.release_seconds
            )
            smoothing = math.exp(-duration / time_constant)
            self.gain = smoothing * self.gain + (1.0 - smoothing) * desired

        processed = audio * self.gain
        peak = float(np.max(np.abs(processed))) if processed.size else 0.0
        limit = self.peak_limit / 32768.0
        if peak > limit:
            processed *= limit / peak
        output = np.clip(processed * 32768.0, -32768, 32767).astype("<i2")
        return output.tobytes() + raw[len(usable):]
