from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_video_player_is_the_route_for_music_and_song_requests():
    declaration = (ROOT / "actions" / "video_player.py").read_text(encoding="utf-8")
    assert "Plays MUSIC, SONGS and VIDEOS" in declaration
    assert "PLAY or HEAR music/songs" in declaration
    assert "Do NOT use 'youtube_video' for playback" in declaration


def test_browser_only_youtube_tool_is_not_described_as_the_playback_route():
    declaration = (ROOT / "actions" / "youtube_video.py").read_text(encoding="utf-8")
    assert "Do NOT use this tool to play music, songs or videos" in declaration
    assert "use video_player" in declaration



def test_legacy_youtube_play_action_delegates_to_managed_media_player(monkeypatch):
    from actions import youtube_video, video_player as video_player_module

    calls = []
    monkeypatch.setattr(
        video_player_module,
        "video_player",
        lambda params, player=None: calls.append((params, player)) or "status=opening",
    )
    fake_player = object()
    result = youtube_video._handle_play({"query": "Arijit Singh songs"}, fake_player)

    assert result == "status=opening"
    assert calls == [({"action": "play", "source": "Arijit Singh songs"}, fake_player)]
