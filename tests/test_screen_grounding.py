"""Ground → act → verify loop for computer_control.screen_click.

Covers the safety-critical pure logic (normalized-coordinate parsing with
bounds validation) and the dispatcher's honest verified/unverified
reporting, using fakes — no display, model call, or real click involved.
"""
import io

from PIL import Image

from actions import computer_control as control

SCREEN_W, SCREEN_H = 1920, 1080


def _img(color, size=(320, 180)):
    return Image.new("RGB", size, color)


# ── coordinate parsing ──────────────────────────────────────────────────────

def test_parse_normalized_center_and_edges():
    assert control._parse_grounded_point("500,500", SCREEN_W, SCREEN_H) == (960, 540)
    assert control._parse_grounded_point("0,0", SCREEN_W, SCREEN_H) == (0, 0)
    assert control._parse_grounded_point("1000,1000", SCREEN_W, SCREEN_H) == (1919, 1079)
    assert control._parse_grounded_point("250,750", SCREEN_W, SCREEN_H) == (480, 809)


def test_parse_pixel_fallback_when_values_exceed_1000():
    # Back-compat: a reply in raw pixels is accepted only inside the screen.
    assert control._parse_grounded_point("1500,900", SCREEN_W, SCREEN_H) == (1500, 900)


def test_parse_accepts_floats_whitespace_and_surrounding_prose():
    assert control._parse_grounded_point("512.0, 256.0", SCREEN_W, SCREEN_H) == (983, 276)
    assert control._parse_grounded_point("  500 , 500\n", SCREEN_W, SCREEN_H) == (960, 540)
    assert control._parse_grounded_point("The button is at 500,500.", SCREEN_W, SCREEN_H) == (960, 540)


def test_parse_rejects_not_found_garbage_and_out_of_bounds():
    assert control._parse_grounded_point("NOT_FOUND", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("not found anywhere", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point(None, SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("no numbers here", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("-5,10", SCREEN_W, SCREEN_H) is None
    # Raw-pixel replies outside the physical screen must never reach a click.
    assert control._parse_grounded_point("99999,10", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("10,99999", SCREEN_W, SCREEN_H) is None
    assert control._parse_grounded_point("1920,540", SCREEN_W, SCREEN_H) is None


def test_normalized_mapping_is_resolution_independent():
    # Same relative point on a 1366x768 laptop panel and a 2560x1440 monitor.
    assert control._parse_grounded_point("500,500", 1366, 768) == (682, 384)
    assert control._parse_grounded_point("500,500", 2560, 1440) == (1280, 720)


# ── grounding image ─────────────────────────────────────────────────────────

def test_encode_grounding_image_downscales_and_jpegs():
    data, mime = control._encode_grounding_image(_img((10, 20, 30), (2560, 1440)))
    assert mime == "image/jpeg"
    assert data[:2] == b"\xff\xd8"  # JPEG magic
    decoded = Image.open(io.BytesIO(data))
    assert max(decoded.size) <= control._GROUNDING_MAX_SIDE


def test_encode_grounding_image_rejects_none():
    assert control._encode_grounding_image(None) is None


# ── visual-change verification ──────────────────────────────────────────────

def test_visual_change_ratio_identical_and_opposite():
    black = _img((0, 0, 0))
    assert control._visual_change_ratio(black, _img((0, 0, 0))) == 0.0
    assert control._visual_change_ratio(black, _img((255, 255, 255))) == 1.0


def test_visual_change_ratio_partial_change():
    before = _img((0, 0, 0), (200, 100))
    after = _img((0, 0, 0), (200, 100))
    for x in range(100, 200):
        for y in range(100):
            after.putpixel((x, y), (255, 255, 255))
    ratio = control._visual_change_ratio(before, after)
    assert ratio is not None and 0.45 < ratio < 0.55


def test_visual_change_ratio_unavailable_without_images():
    assert control._visual_change_ratio(None, _img((0, 0, 0))) is None
    assert control._visual_change_ratio(_img((0, 0, 0)), None) is None


# ── screen_click dispatch: ground → act → verify ────────────────────────────

def _stub_click_path(monkeypatch, *, after, cancelled=False):
    """Fake grounding/click/capture so the dispatcher runs headlessly."""
    clicks = []
    monkeypatch.setattr(
        control, "_screen_find_with_context",
        lambda desc: ((960, 540), _img((0, 0, 0))),
    )
    monkeypatch.setattr(control, "_click", lambda **kw: clicks.append(kw) or "clicked")
    monkeypatch.setattr(control, "_capture_pil_screenshot", lambda: after)
    monkeypatch.setattr(control, "_action_cancelled", lambda: cancelled)
    monkeypatch.setattr(control.time, "sleep", lambda _s: None)
    return clicks


def test_screen_click_reports_verified_when_screen_changes(monkeypatch):
    clicks = _stub_click_path(monkeypatch, after=_img((255, 255, 255)))
    result = control.computer_control(
        {"action": "screen_click", "description": "Save button"})
    assert clicks == [{"x": 960, "y": 540}]
    assert "Verified: the screen changed" in result


def test_screen_click_reports_unverified_when_nothing_changes(monkeypatch):
    _stub_click_path(monkeypatch, after=_img((0, 0, 0)))
    result = control.computer_control(
        {"action": "screen_click", "description": "Save button"})
    assert "no visual change" in result
    assert "unverified" in result


def test_screen_click_unverified_when_verification_unavailable(monkeypatch):
    _stub_click_path(monkeypatch, after=None)
    result = control.computer_control(
        {"action": "screen_click", "description": "Save button"})
    assert "unverified" in result


def test_screen_click_honours_cancellation_before_clicking(monkeypatch):
    clicks = _stub_click_path(monkeypatch, after=_img((255, 255, 255)), cancelled=True)
    result = control.computer_control(
        {"action": "screen_click", "description": "Save button"})
    assert clicks == []
    assert "cancelled before the click" in result


def test_screen_click_not_found_never_clicks(monkeypatch):
    clicks = []
    monkeypatch.setattr(control, "_screen_find_with_context", lambda desc: (None, None))
    monkeypatch.setattr(control, "_click", lambda **kw: clicks.append(kw))
    result = control.computer_control(
        {"action": "screen_click", "description": "Missing thing"})
    assert clicks == []
    assert "not found" in result


def test_screen_find_dispatch_returns_validated_pixels(monkeypatch):
    monkeypatch.setattr(
        control, "_screen_find_with_context", lambda desc: ((960, 540), None))
    result = control.computer_control(
        {"action": "screen_find", "description": "Save button"})
    assert result == "960,540"


# ── focus guard ─────────────────────────────────────────────────────────────

def test_type_refused_when_expected_window_is_not_foreground(monkeypatch):
    sent = []
    monkeypatch.setattr(control, "_active_window_matches", lambda frag: False)
    monkeypatch.setattr(control, "_type", lambda text: sent.append(text))
    result = control.computer_control(
        {"action": "type", "text": "hello", "expected_window": "Notepad"})
    assert "Refused 'type'" in result
    assert sent == []


def test_type_allowed_when_expected_window_matches(monkeypatch):
    monkeypatch.setattr(control, "_active_window_matches", lambda frag: True)
    monkeypatch.setattr(control, "_type", lambda text: f"sent {text}")
    result = control.computer_control(
        {"action": "type", "text": "hello", "expected_window": "Notepad"})
    assert result == "sent hello"


def test_type_allowed_when_focus_cannot_be_determined(monkeypatch):
    # None = cannot tell (pygetwindow missing / non-Windows): do not block.
    monkeypatch.setattr(control, "_active_window_matches", lambda frag: None)
    monkeypatch.setattr(control, "_type", lambda text: "sent")
    result = control.computer_control(
        {"action": "type", "text": "hello", "expected_window": "Notepad"})
    assert result == "sent"


def test_smart_type_refused_on_focus_mismatch(monkeypatch):
    monkeypatch.setattr(control, "_active_window_matches", lambda frag: False)
    monkeypatch.setattr(control, "_smart_type", lambda *a, **kw: "must not run")
    result = control.computer_control(
        {"action": "smart_type", "text": "hello", "expected_window": "Word"})
    assert "Refused 'smart_type'" in result


# ── DPI awareness ───────────────────────────────────────────────────────────

def test_dpi_awareness_is_noop_off_windows(monkeypatch):
    monkeypatch.setattr(control.sys, "platform", "linux")
    assert control._ensure_windows_dpi_awareness() is None
