"""Desktop features use mock sensors, a temporary local journal and no live accounts."""
from datetime import datetime
from io import BytesIO
from unittest.mock import MagicMock
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image
from fastapi.testclient import TestClient

from core import companion as c
from core import voice_identity as voice
from core.gesture import mark_object
from core.voice_input import NoiseFilter, VoiceStream


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_app_data_dir", lambda: tmp_path)
    c.settings.cache_clear()
    yield
    c.settings.cache_clear()


def test_journal_is_opt_in_bounded_and_idempotent():
    assert not c.record("user", "one")
    c.save_settings(sync=True)
    assert c.record("note", "first")
    assert not c.record("user", "my password is confidential")
    row = dict(id=str(uuid4()), text="second", kind="note")
    c.exchange([row])
    assert [r["text"] for r in c.exchange([row])] == ["first", "second"]
    assert c.exchange([], query="SEC")[0]["source"] == "phone"
    with pytest.raises(ValueError):
        c.exchange([row] * 101)
    with pytest.raises(ValueError):
        c.exchange([dict(row, id="invalid")])
    c.clear_shared()
    assert c.exchange([]) == []


def test_sync_requires_paired_token_opt_in_and_tls(monkeypatch):
    from dashboard import server
    monkeypatch.setattr(server, "_ensure_certs", lambda *args: True)
    monkeypatch.setattr(server, "_local_ip", lambda: "127.0.0.1")
    dashboard = server.DashboardServer()
    token = str(uuid4())
    dashboard._tokens.add(token)
    headers = {"authorization": "Bearer " + token}
    path = "/api/companion/sync"
    with TestClient(dashboard.app, base_url="https://testserver", headers=headers) as client:
        assert client.post(path).status_code == 401
        dashboard._companion_access_tokens.add(token)
        assert client.post(path).status_code == 403
        c.save_settings(sync=True)
        assert client.post("http://testserver" + path).status_code == 403
        assert client.post(path, json={"entries": "invalid"}).status_code == 400
        assert client.post(path, json={"entries": []}).json()["entries"] == []
        dashboard._tokens.clear()
        assert client.post(path).status_code == 401


def test_plan_priorities_breaks_and_routines(monkeypatch):
    c.plan("low", priority=3)
    out = c.plan("high", 40, 1, start=datetime(2026, 1, 1, 9, 0))
    assert out.index("high") < out.index("low") and "09:45" in out
    c.save_settings(offline=True, routines="study = plan, calendar")
    remote = MagicMock()
    monkeypatch.setattr(c, "google_read", remote)
    assert "high" in c.local_command("routine: Study")
    assert "high" not in c.local_command("done: high")
    assert "low" in c.summary("brief")
    remote.assert_not_called()
    with pytest.raises(ValueError):
        c.routine_map("bad = shell")


def test_steady_noise_subtraction():
    samples = np.tile(np.array([100, -100], dtype="<i2"), 512)
    f = NoiseFilter()
    for _ in range(15):
        output = f.process(samples.tobytes(), False)
    assert 0 < np.max(np.frombuffer(output, dtype="<i2")) < 100
    assert len(output) == samples.nbytes


@pytest.mark.parametrize("owner", [False, True])
def test_owner_gate_waits_for_complete_clip(monkeypatch, owner):
    c.save_settings(voice_filter=True)
    stream = VoiceStream.__new__(VoiceStream)
    stream.reset()
    stream.vad = MagicMock()
    stream.vad.is_speech.side_effect = [True, False]
    monkeypatch.setattr(voice, "is_owner", lambda _: owner)
    raw = bytes(32000)
    assert stream.process(raw) == []
    assert stream.process(raw) == ([raw, raw] if owner else [])
    assert not stream.frames


def test_enrollment_and_deletion_without_audio_files(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "DIR", tmp_path)
    monkeypatch.setattr(voice, "PRINT", tmp_path / "owner.npy")
    monkeypatch.setattr(voice, "MODEL", tmp_path / "test.onnx")
    voice.MODEL.touch()
    monkeypatch.setattr(voice, "embed", lambda _: np.array([1.0, 0.0]))
    data = np.ones(32000, dtype=np.float32)
    voice.enroll([data] * 3)
    assert voice.is_owner(data) and not voice.is_owner(np.zeros_like(data))
    assert voice.forget() and not voice.active()
    assert list(tmp_path.iterdir()) == [voice.MODEL]


def test_object_location_rejects_bad_boxes():
    data = BytesIO()
    Image.new("RGB", (128, 96)).save(data, format="JPEG")
    assert mark_object(data.getvalue(), [0, 500, 200, 300]) is None
    assert mark_object(data.getvalue(), [0, 0, 1001, 900]) is None
    result = mark_object(data.getvalue(), [100, 150, 450, 500])
    assert Image.open(BytesIO(result)).size == (128, 96)


def test_telegram_voice_decode_with_generated_opus():
    import soundfile
    from core.voice_relay import pcm_16k
    f = BytesIO()
    signal = np.sin(np.arange(48000) * 0.03) * 0.4
    soundfile.write(f, signal, 48000, format="OGG", subtype="OPUS")
    assert len(pcm_16k(f.getvalue())) == 32000
    with pytest.raises(ValueError):
        pcm_16k(b"not a clip")


def test_telegram_replies_only_to_configured_private_chat(monkeypatch):
    import requests
    c.save_settings(telegram_enabled=True, telegram_chat="12345")
    monkeypatch.setattr(c, "secret", lambda _: "100:" + "x"*18)
    client = MagicMock()
    def event(i, kind, sender):
        return {"update_id": i, "message": {"text": "/plan", "from": {"id": sender},
                                           "chat": {"id": 12345, "type": kind}}}
    client.return_value.json.return_value = {"result": [
        event(1, "group", 12345), event(2, "private", 67890), event(3, "private", 12345)]}
    monkeypatch.setattr(requests, "post", client)
    stopped = MagicMock()
    stopped.is_set.return_value = False
    stopped.wait.side_effect = [False, True]
    c.telegram_worker(stopped, MagicMock())
    assert client.call_count == 2
    assert client.call_args.args[0].endswith("/sendMessage")
    assert client.call_args.kwargs["json"]["chat_id"] == "12345"


def test_quick_and_vision_stay_local(monkeypatch):
    import requests
    from actions import screen_processor
    c.save_settings(offline=True, model="vision")
    assert c.quick_command("volume 120").startswith("Choose")
    assert c.quick_command("open arbitrary command") is None
    assert c.quick_command("time")
    monkeypatch.setattr(screen_processor, "_capture_screen", lambda: (b"test", "image/png"))
    factory = MagicMock()
    client = factory.return_value.__enter__.return_value
    client.post.return_value.status_code = 200
    client.post.return_value.json.return_value = {"response": "photo"}
    monkeypatch.setattr(requests, "Session", factory)
    assert c.local_vision("what?") == "photo"
    assert client.post.call_args.args[0].startswith("http://127.0.0.1:")
    assert not client.trust_env and not client.post.call_args.kwargs["allow_redirects"]


def test_email_draft_is_only_displayed():
    from actions.personal_assistant import personal_assistant
    player = MagicMock()
    assert "Nothing was sent" in personal_assistant({"action": "draft", "text": "Welcome."}, player)
    player.show_content.assert_called_once()
    assert not (c.root() / "journal.sqlite3").exists()


def test_runtime_settings_and_key_refresh(tmp_path, monkeypatch):
    from core import gemini
    import json
    key_path = tmp_path / "profile.json"
    monkeypatch.setattr(gemini, "_KEY_FILE", key_path)
    monkeypatch.setattr(gemini, "_cached_key", None)
    for dummy in ("before", "after"):
        key_path.write_text(json.dumps({"gemini_api_key": dummy}))
        assert gemini.api_key() == dummy
    assert c.settings()["guided"] and c.settings()["glide"]
    assert not c.settings().get("visual") and not c.settings().get("sync")
    c.save_settings(glide=False)
    assert not c.settings()["glide"]
