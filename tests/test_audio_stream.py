import asyncio

from core.audio_stream import collect_audio_batch


def test_collect_audio_batch_waits_for_adjacent_pcm_slices():
    async def run():
        queue = asyncio.Queue()
        queue.put_nowait(b"BBBB")
        batch = await collect_audio_batch(
            queue, b"AAAA", target_bytes=8, max_wait_seconds=0.05
        )
        return batch

    assert asyncio.run(run()) == b"AAAABBBB"


def test_collect_audio_batch_returns_partial_audio_after_bounded_wait():
    async def run():
        queue = asyncio.Queue()
        return await collect_audio_batch(
            queue, b"first", target_bytes=20, max_wait_seconds=0.01
        )

    assert asyncio.run(run()) == b"first"


def test_collect_audio_batch_does_not_wait_when_response_is_complete():
    async def run():
        queue = asyncio.Queue()
        return await collect_audio_batch(
            queue, b"last", target_bytes=32, max_wait_seconds=0
        )

    assert asyncio.run(run()) == b"last"


def test_enqueue_latest_drops_oldest_when_output_queue_is_full():
    from core.audio_stream import enqueue_latest

    queue = asyncio.Queue(maxsize=2)
    queue.put_nowait(b"old-1")
    queue.put_nowait(b"old-2")

    assert enqueue_latest(queue, b"new") is True
    assert queue.get_nowait() == b"old-2"
    assert queue.get_nowait() == b"new"


def test_enqueue_latest_does_not_drop_when_queue_has_capacity():
    from core.audio_stream import enqueue_latest

    queue = asyncio.Queue(maxsize=2)
    assert enqueue_latest(queue, b"first") is False
    assert queue.get_nowait() == b"first"


def test_trim_queue_to_discards_oldest_audio_backlog():
    from core.audio_stream import trim_queue_to

    queue = asyncio.Queue(maxsize=100)
    for i in range(40):
        queue.put_nowait(i)
    assert trim_queue_to(queue, 12) == 28
    assert queue.qsize() == 12
    assert queue.get_nowait() == 28


def test_playback_watchdog_detects_a_frozen_audio_clock():
    from core.media_sync import PlaybackProgressWatchdog

    watch = PlaybackProgressWatchdog(stall_after_s=8.0)
    assert watch.stalled(100, 1.0, playing=True) is False
    assert watch.stalled(100, 8.9, playing=True) is False
    assert watch.stalled(100, 9.1, playing=True) is True


def test_playback_watchdog_resets_after_progress_or_pause():
    from core.media_sync import PlaybackProgressWatchdog

    watch = PlaybackProgressWatchdog(stall_after_s=8.0)
    watch.stalled(100, 1.0, playing=True)
    assert watch.stalled(200, 7.0, playing=True) is False
    assert watch.stalled(200, 14.0, playing=False) is False
    assert watch.stalled(200, 15.0, playing=True) is False


def test_voice_leveler_smooths_loudness_and_limits_peaks():
    import numpy as np
    from core.voice_leveler import VoiceLeveler

    leveler = VoiceLeveler(sample_rate=24_000)
    t = np.arange(4800, dtype=np.float32)
    quiet = (np.sin(2 * np.pi * 440 * t / 24_000) * 1200).astype("<i2")
    loud = (np.sin(2 * np.pi * 440 * t / 24_000) * 18_000).astype("<i2")
    quiet_out = np.frombuffer(leveler.process(quiet.tobytes()), dtype="<i2")
    gain_after_quiet = leveler.gain
    loud_out = np.frombuffer(leveler.process(loud.tobytes()), dtype="<i2")

    quiet_rms = float(np.sqrt(np.mean(quiet.astype(np.float32) ** 2)))
    loud_rms = float(np.sqrt(np.mean(loud.astype(np.float32) ** 2)))
    quiet_out_rms = float(np.sqrt(np.mean(quiet_out.astype(np.float32) ** 2)))
    loud_out_rms = float(np.sqrt(np.mean(loud_out.astype(np.float32) ** 2)))

    assert gain_after_quiet > 1.0
    assert quiet_out_rms > quiet_rms
    assert loud_out_rms < loud_rms
    assert int(np.max(np.abs(loud_out.astype(np.int32)))) <= 30_000


def test_voice_leveler_does_not_amplify_silence():
    import numpy as np
    from core.voice_leveler import VoiceLeveler

    leveler = VoiceLeveler(sample_rate=24_000)
    silence = np.zeros(2400, dtype="<i2").tobytes()
    leveler.gain = 1.25
    assert leveler.process(silence) == silence
    assert leveler.gain == 1.25
