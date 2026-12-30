#computer_control.py
import io
import json
import platform
import re
import string
import subprocess
import sys

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}
import time
import random
import threading
from pathlib import Path

try:
    import regex as _unicode_regex
except ImportError:
    # Existing installs remain safe: Unicode falls back to a single paste batch.
    _unicode_regex = None

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.05
    _PYAUTOGUI = True
except Exception:
    # Optional desktop automation may fail in headless environments even if installed.
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

# Cooperative cancellation for long computer-input operations. The audio barge-in
# path sets this event; typing checks it between small batches so it can stop
# without waiting for a whole multi-thousand-character paste to finish.
_ACTION_CANCEL = threading.Event()

# Ctrl+V is asynchronous on Windows. Let the target application consume each
# clipboard payload before replacing it with the next batch.
_CLIPBOARD_PASTE_SETTLE_SECONDS = 0.06

def request_cancel_current_action() -> None:
    """Ask a cooperative desktop action (especially typing) to stop promptly."""
    _ACTION_CANCEL.set()

def clear_cancel_request() -> None:
    """Begin a new top-level tool call after the previous action has completed."""
    _ACTION_CANCEL.clear()

def is_action_cancelled() -> bool:
    """Read the shared cooperative-cancellation flag for long-running actions."""
    return _ACTION_CANCEL.is_set()

def _action_cancelled() -> bool:
    return is_action_cancelled()


def _ensure_windows_dpi_awareness() -> None:
    """Best-effort per-monitor DPI awareness. Windows only; never raises.

    Without this, Windows virtualizes display scaling for the process:
    screenshots report *scaled* (logical) pixels while mouse injection uses
    the same scaled space at some scales but not others (notably mixed-DPI
    multi-monitor setups at 125%/150%), so a grounded point can land offset
    from the element the model saw. Declaring per-monitor awareness up front
    makes screenshot pixels and click coordinates the same physical space.

    This must run before the first window is created to take effect; the
    call below happens at import time, before main.py builds its UI. If the
    OS rejects it (e.g. a window already exists), the failure is harmless.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            # PROCESS_PER_MONITOR_DPI_AWARE = 2 (shcore, Windows 8.1+)
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_ensure_windows_dpi_awareness()

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE         = _base_dir()
_CONFIG_PATH  = _BASE / "config" / "api_keys.json"
_MEMORY_PATH  = _BASE / "memory" / "long_term.json"

def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "linux"
    )

def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


def _get_api_key() -> str:
    return _load_config().get("gemini_api_key", "")

_SAFE_SCREENSHOT_ROOTS = (
    Path.home(),
)

def _safe_screenshot_path(requested: str | None) -> Path:
    fallback = Path.home() / "Desktop" / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback

def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")

_FIRST_NAMES = [
    "Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Drew", "Quinn",
    "Avery", "Blake", "Cameron", "Dakota", "Emerson", "Finley", "Harper",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last  = random.choice(_LAST_NAMES).lower()
        num   = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw   = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200,999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num    = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"

def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data     = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}

def _grapheme_chunks(text: str, max_codepoints: int) -> list[str]:
    """Split text without cutting an extended Unicode grapheme cluster.

    Python string slicing counts code points, not user-visible characters.
    That can split Devanagari conjuncts or combining marks and corrupt pasted
    Hindi. The regex matcher follows Unicode grapheme boundaries.
    """
    limit = max(1, int(max_codepoints))
    if _unicode_regex is None:
        if text.isascii():
            return [text[i:i + limit] for i in range(0, len(text), limit)]
        # A safe single batch is preferable to corrupting Unicode text.
        return [text] if text else []

    clusters = _unicode_regex.findall(r"\X", text)
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0
    for cluster in clusters:
        if current and current_length + len(cluster) > limit:
            chunks.append("".join(current))
            current = []
            current_length = 0
        current.append(cluster)
        current_length += len(cluster)
    if current:
        chunks.append("".join(current))
    return chunks


def _type_chunks(text: str, *, interval: float = 0.018, chunk_size: int = 8) -> tuple[int, bool]:
    """Type in cancellable batches; return (codepoints_sent, cancelled).

    Clipboard batches are split only at Unicode grapheme boundaries. Each paste
    is allowed to settle before the clipboard changes again, and the original
    clipboard is restored after the final paste or interruption.
    """
    _require_pyautogui()
    text = str(text or "")
    if not text:
        return 0, False
    sent = 0
    if _PYPERCLIP:
        try:
            previous = pyperclip.paste()
        except Exception:
            previous = None
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        settle = max(_CLIPBOARD_PASTE_SETTLE_SECONDS, max(0.0, float(interval)))
        try:
            for piece in _grapheme_chunks(text, chunk_size):
                if _action_cancelled():
                    return sent, True
                pyperclip.copy(piece)
                pyautogui.hotkey(paste_key, "v", _pause=False)
                sent += len(piece)
                # Do not replace the system clipboard until the target has had
                # time to consume the Ctrl+V event. Check cancellation afterward.
                time.sleep(settle)
                if _action_cancelled():
                    return sent, True
            return sent, False
        finally:
            if previous is not None:
                try:
                    pyperclip.copy(previous)
                except Exception:
                    pass

    # ASCII fallback when no clipboard package is installed. Unicode is
    # deliberately refused rather than silently mangled by typewrite().
    if not text.isascii():
        raise RuntimeError("Unicode typing needs pyperclip; install dependencies and retry.")
    for start in range(0, len(text), 6):
        if _action_cancelled():
            return sent, True
        piece = text[start:start + 6]
        pyautogui.write(piece, interval=max(0.0, float(interval)), _pause=False)
        sent += len(piece)
        if _ACTION_CANCEL.wait(0.008):
            return sent, True
    return sent, False


def _typing_feedback(sent: int, total: int, *, cancelled: bool = False, cleared: bool = False) -> str:
    action = "Clear-and-type" if cleared else "Typing"
    if cancelled:
        return (
            f"{action} was interrupted after {sent}/{total} characters were sent. "
            "The destination field was not read back; its final contents are unverified."
        )
    if sent == 0:
        return "No keyboard text was sent."
    return (
        f"Keyboard input sent: {sent}/{total} characters. "
        "The destination field was not read back, so exact text placement is unverified."
    )


def _type(text: str, interval: float = 0.03) -> str:
    value = str(text or "")
    if not value:
        return "No text was provided; nothing was typed."
    if _action_cancelled():
        return "Typing cancelled before it started; no keyboard text was sent."
    sent, cancelled = _type_chunks(value, interval=interval, chunk_size=32)
    return _typing_feedback(sent, len(value), cancelled=cancelled)


def _smart_type(text: str, clear_first: bool = True) -> str:
    value = str(text or "")
    if not value:
        return "No text was provided; nothing was typed."
    _require_pyautogui()
    if _action_cancelled():
        return "Typing cancelled before it started; no keyboard text was sent."
    if clear_first:
        _clear_field()
        if _ACTION_CANCEL.wait(0.05):
            return (
                "The clear-field shortcut was sent, then typing was cancelled. "
                "The destination contents are unverified."
            )
    sent, cancelled = _type_chunks(value, interval=0.025, chunk_size=28)
    return _typing_feedback(sent, len(value), cancelled=cancelled, cleared=clear_first)


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    _require_pyautogui()
    if x is not None and y is not None:
        pyautogui.click(x, y, button=button, clicks=clicks)
        return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"
    pyautogui.click(button=button, clicks=clicks)
    return f"Clicked at current position [{button}]"


def _hotkey(*keys) -> str:
    _require_pyautogui()
    pyautogui.hotkey(*keys)
    shortcut = "+".join(str(key) for key in keys)
    return (
        f"Keyboard shortcut sent: {shortcut}. The resulting application state "
        "has not been verified; use a state-specific action when confirmation is required."
    )


def _close_window(title: str, timeout: float = 5.0, poll_interval: float = 0.1) -> str:
    """Request a graceful window close and verify that the same window disappears.

    Never terminate a process. A window that remains after WM_CLOSE may be showing
    an unsaved-changes prompt or may have denied the close request.
    """
    target = str(title or "").strip()
    if not target:
        return "No window title was supplied; no window was closed."

    if _get_os() != "windows":
        return (
            "Verified graceful window closing is currently supported only on Windows. "
            "No close action was sent."
        )

    try:
        import pygetwindow as gw
    except Exception as exc:
        return f"Window closing is unavailable because pygetwindow could not load: {type(exc).__name__}: {exc}"

    try:
        matches = [
            window for window in gw.getAllWindows()
            if getattr(window, "title", "").strip()
            and target.casefold() in window.title.casefold()
            and bool(getattr(window, "visible", True))
        ]
    except Exception as exc:
        return f"Could not inspect open windows: {type(exc).__name__}: {exc}"

    if not matches:
        return f"No visible window matched '{target}'. Nothing was closed."

    handles = {
        getattr(window, "_hWnd", None) or getattr(window, "hWnd", None)
        for window in matches
    }
    handles.discard(None)
    errors = []
    for window in matches:
        try:
            window.close()
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    deadline = time.monotonic() + max(0.0, float(timeout))
    remaining = matches
    while time.monotonic() < deadline:
        try:
            current = gw.getAllWindows()
            remaining = [
                window for window in current
                if (
                    (getattr(window, "_hWnd", None) or getattr(window, "hWnd", None)) in handles
                    if handles else target.casefold() in getattr(window, "title", "").casefold()
                )
                and bool(getattr(window, "visible", True))
            ]
        except Exception:
            remaining = matches
        if not remaining:
            return f"Closed '{target}'. Verified: the target window disappeared."
        time.sleep(max(0.01, float(poll_interval)))

    detail = " The close request returned an error: " + "; ".join(errors[:2]) if errors else ""
    return (
        f"Close was requested for '{target}', but its window is still present. "
        "The close is unverified and may be blocked by an unsaved-changes prompt. "
        "No process was force-terminated."
        + detail
    )


def _press(key: str) -> str:
    _require_pyautogui()
    pyautogui.press(key)
    return f"Pressed: {key}"


def _scroll(direction: str = "down", amount: int = 3) -> str:
    _require_pyautogui()
    vertical   = direction in ("up", "down")
    clicks     = amount if direction in ("up", "right") else -amount
    pyautogui.scroll(clicks) if vertical else pyautogui.hscroll(clicks)
    return f"Scrolled {direction} ×{amount}"


def _move(x: int, y: int, duration: float = 0.3) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x, y, duration=duration)
    return f"Mouse → ({x}, {y})"


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x1, y1, duration=0.2)
    pyautogui.dragTo(x2, y2, duration=duration, button="left")
    return f"Dragged ({x1},{y1}) → ({x2},{y2})"


def _clipboard_get() -> str:
    if _PYPERCLIP:
        return pyperclip.paste()
    _hotkey("ctrl", "c")
    time.sleep(0.2)
    return "(copied — pyperclip unavailable for read)"


def _clipboard_paste(text: str) -> str:
    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.1)
        _require_pyautogui()
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return "Paste shortcut sent. The destination contents were not read back, so paste placement is unverified."
    return "pyperclip not available"


def _screenshot(save_path: str | None = None) -> str:
    _require_pyautogui()
    path = _safe_screenshot_path(save_path)
    img  = pyautogui.screenshot()
    img.save(str(path))
    return f"Screenshot saved: {path}"


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"

def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            import pygetwindow as gw
            matches = [
                window for window in gw.getAllWindows()
                if title.casefold() in getattr(window, "title", "").casefold()
                and bool(getattr(window, "visible", True))
            ]
            if not matches:
                return f"No visible window matched '{title}'."
            matches[0].activate()
            time.sleep(0.2)
            try:
                active = gw.getActiveWindow()
            except Exception:
                active = None
            if active and title.casefold() in getattr(active, "title", "").casefold():
                return f"Focused window '{title}'. Verified as the active window."
            return f"Focus was requested for '{title}', but the active window could not be verified."
        except Exception as e:
            return f"focus_window (Windows) failed: {type(e).__name__}: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains "{title}") to true'
        )
        try:
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode != 0 or result.stdout.strip().lower() not in ("true", "1"):
                return f"Could not verify focus for '{title}': {(result.stderr or result.stdout).strip()[:240]}"
            time.sleep(0.3)
            return f"Focused window '{title}'. macOS accepted the activation request."
        except Exception as e:
            return f"focus_window (macOS) failed: {type(e).__name__}: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True, timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"

# ── AI grounding (observe → ground) ─────────────────────────────────────────
# Grounding uses NORMALIZED 0–1000 coordinates (the convention vision models
# are trained on): 0,0 is the top-left corner of the image, 1000,1000 the
# bottom-right. Because the reply is relative, the screenshot can be
# downscaled/compressed for the model call without losing the mapping back to
# physical screen pixels — the mapping is arithmetic, done locally, and every
# value is bounds-checked before it is allowed anywhere near a click.
_GROUNDING_MAX_SIDE       = 1280
_GROUNDING_JPEG_QUALITY   = 82
_CHANGE_THUMB_SIZE        = (160, 90)
_CHANGE_PIXEL_THRESHOLD   = 12      # luma delta that counts as "this pixel changed"
_CHANGE_VERIFIED_MIN      = 0.002   # fraction of thumbnail pixels that must change


def _normalized_to_pixels(nx: float, ny: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    """Map normalized 0–1000 coordinates onto physical screen pixels, clamped."""
    x = round((float(nx) / 1000.0) * max(0, screen_w - 1))
    y = round((float(ny) / 1000.0) * max(0, screen_h - 1))
    return (min(max(x, 0), max(0, screen_w - 1)),
            min(max(y, 0), max(0, screen_h - 1)))


def _parse_grounded_point(text, screen_w: int, screen_h: int) -> tuple[int, int] | None:
    """Parse a grounding model's reply into a validated screen pixel, or None.

    Primary protocol: normalized integers 0–1000. Back-compat: a reply with a
    value above 1000 is treated as raw pixels and must still fall strictly
    inside the screen. NOT_FOUND, unparseable text, negatives and any
    out-of-bounds pair all return None — the caller treats None as "not
    found" and never clicks. A wrong click is worse than no click.
    """
    if not text or screen_w <= 0 or screen_h <= 0:
        return None
    reply = str(text)
    if "NOT_FOUND" in reply.upper():
        return None
    match = re.search(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", reply)
    if not match:
        return None
    try:
        fx, fy = float(match.group(1)), float(match.group(2))
    except ValueError:
        return None
    if fx < 0 or fy < 0:
        return None
    if fx <= 1000 and fy <= 1000:
        return _normalized_to_pixels(fx, fy, screen_w, screen_h)
    x, y = int(round(fx)), int(round(fy))
    if 0 <= x < screen_w and 0 <= y < screen_h:
        return (x, y)
    return None


def _encode_grounding_image(image) -> tuple[bytes, str] | None:
    """Downscale + JPEG a screenshot for the grounding call.

    A full-screen PNG is several megabytes of upload for no grounding
    benefit; the normalized protocol makes the resize lossless for our
    purposes. Returns None (caller falls back to PNG) if PIL is unavailable.
    """
    if image is None:
        return None
    try:
        import PIL.Image as _PILImage

        img = image
        w, h = img.size
        if max(w, h) > _GROUNDING_MAX_SIDE:
            scale = _GROUNDING_MAX_SIDE / max(w, h)
            img = img.resize(
                (max(1, round(w * scale)), max(1, round(h * scale))),
                _PILImage.BILINEAR,
            )
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=_GROUNDING_JPEG_QUALITY)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        print(f"[ComputerControl] ⚠️ Grounding image encode failed: {e}")
        return None


def _capture_pil_screenshot():
    """Current screen as a PIL image, or None when capture is unavailable."""
    try:
        _require_pyautogui()
        return pyautogui.screenshot()
    except Exception as e:
        print(f"[ComputerControl] ⚠️ Screenshot capture failed: {e}")
        return None


def _visual_change_ratio(before, after) -> float | None:
    """Fraction of thumbnail pixels that changed noticeably between two images.

    0.0 = identical, 1.0 = every pixel changed. None when either image is
    missing/unusable. This is a cheap, honest signal — "the screen changed
    after the click" — not proof the intended control activated.
    """
    if before is None or after is None:
        return None
    try:
        a = before.convert("L").resize(_CHANGE_THUMB_SIZE).tobytes()
        b = after.convert("L").resize(_CHANGE_THUMB_SIZE).tobytes()
    except Exception:
        return None
    if not a or len(a) != len(b):
        return None
    changed = sum(1 for x, y in zip(a, b) if abs(x - y) > _CHANGE_PIXEL_THRESHOLD)
    return changed / len(a)


def _active_window_matches(title_fragment: str) -> bool | None:
    """True/False: the active window title contains the fragment (Windows).

    None means "cannot tell" (no fragment, non-Windows, pygetwindow missing)
    — callers must not block on None, only on an explicit False.
    """
    fragment = str(title_fragment or "").strip()
    if not fragment or _get_os() != "windows":
        return None
    try:
        import pygetwindow as gw

        active = gw.getActiveWindow()
        title = getattr(active, "title", "") or ""
        return fragment.casefold() in title.casefold()
    except Exception:
        return None


def _focus_refusal(action: str, expected_window) -> str:
    """Refusal sentence when an expected foreground window is verifiably absent.

    Typing and clicking go to whatever window is focused. When the caller
    names the window it expects, a verifiable mismatch means "stop" — text
    (or a Ctrl+A clear) in the wrong window is how documents get destroyed.
    """
    expected = str(expected_window or "").strip()
    if not expected:
        return ""
    if _active_window_matches(expected) is False:
        return (
            f"Refused '{action}': the expected window containing '{expected}' is not "
            "the active window, so nothing was sent. Focus that window first, "
            "then retry."
        )
    return ""


def _screen_find_with_context(description: str):
    """Ground a description to screen pixels; also return the pre-click frame.

    Returns (coords_or_None, screenshot_image_or_None). The frame is what
    screen_click diffs against after clicking — the observe half of the
    ground → act → verify loop.
    """
    api_key = _get_api_key()
    if not api_key:
        print("[ComputerControl] ⚠️ No API key for screen_find")
        return None, None

    try:
        from google.genai import types as gtypes

        _require_pyautogui()
        w, h  = pyautogui.size()
        shot  = pyautogui.screenshot()

        encoded = _encode_grounding_image(shot)
        if encoded is not None:
            image_bytes, mime_type = encoded
        else:
            buf = io.BytesIO()
            shot.save(buf, format="PNG")
            image_bytes, mime_type = buf.getvalue(), "image/png"

        prompt = (
            f"Locate the UI element described as: '{description}'. "
            "Reply with ONLY the center coordinates as: x,y — two integers, "
            "each from 0 to 1000, relative to the whole image: 0,0 is the "
            "top-left corner, 1000,1000 is the bottom-right corner. "
            "If the element is not visible, reply: NOT_FOUND"
        )

        from core import gemini
        _t0 = time.monotonic()
        response = gemini.call(
            [gtypes.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt],
            tier=gemini.FAST, timeout_ms=20_000,
        )
        print(
            f"[ComputerControl] 🎯 screen_find '{description}' "
            f"grounded in {(time.monotonic() - _t0) * 1000:.0f} ms"
        )
        if response is None:
            return None, shot

        coords = _parse_grounded_point(response.text or "", w, h)
        if coords is None:
            print(
                f"[ComputerControl] ⚠️ screen_find reply rejected "
                f"(not a valid in-bounds point): {(response.text or '')[:80]!r}"
            )
        return coords, shot

    except Exception as e:
        print(f"[ComputerControl] ⚠️ screen_find failed: {e}")

    return None, None


def _screen_find(description: str) -> tuple[int, int] | None:
    coords, _shot = _screen_find_with_context(description)
    return coords

def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      button        : 'left' | 'right' (default: left)
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find/click
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click
      double_click  — double left click
      right_click   — right click
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — AI element finder (returns x,y)
      screen_click  — AI element finder + click + post-click visual-change check
      random_data   — generate fake form data
      user_data     — pull real data from memory
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if player:
        player.write_log(f"[Computer] {action}")

    print(f"[ComputerControl] ▶ {action}  {params}")

    try:

        if action == "type":
            refusal = _focus_refusal("type", params.get("expected_window"))
            if refusal:
                return refusal
            return _type(params.get("text", ""))

        if action == "smart_type":
            refusal = _focus_refusal("smart_type", params.get("expected_window"))
            if refusal:
                return refusal
            return _smart_type(
                params.get("text", ""),
                clear_first=params.get("clear_first", True),
            )

        if action in ("click", "left_click"):
            return _click(params.get("x"), params.get("y"), "left", 1)

        if action == "double_click":
            return _click(params.get("x"), params.get("y"), "left", 2)

        if action == "right_click":
            return _click(params.get("x"), params.get("y"), "right", 1)

        if action == "move":
            return _move(int(params.get("x", 0)), int(params.get("y", 0)))

        if action == "drag":
            return _drag(
                int(params.get("x1", 0)), int(params.get("y1", 0)),
                int(params.get("x2", 0)), int(params.get("y2", 0)),
            )

        if action == "hotkey":
            raw  = params.get("keys", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        if action == "press":
            return _press(params.get("key", "enter"))

        if action == "scroll":
            return _scroll(
                direction=params.get("direction", "down"),
                amount=int(params.get("amount", 3)),
            )

        if action == "copy":
            return _clipboard_get()

        if action == "paste":
            return _clipboard_paste(params.get("text", ""))

        if action == "screenshot":
            return _screenshot(params.get("path"))

        if action == "screen_find":
            coords = _screen_find(params.get("description", ""))
            return f"{coords[0]},{coords[1]}" if coords else "NOT_FOUND"

        if action == "screen_click":
            desc = params.get("description", "")
            refusal = _focus_refusal("screen_click", params.get("expected_window"))
            if refusal:
                return refusal
            coords, before = _screen_find_with_context(desc)
            if not coords:
                return f"Element not found on screen: '{desc}'"
            if _action_cancelled():
                return (
                    f"Grounding found '{desc}' at {coords}, but the action was "
                    "cancelled before the click. Nothing was clicked."
                )
            time.sleep(0.2)
            _click(x=coords[0], y=coords[1])
            time.sleep(0.4)
            ratio = _visual_change_ratio(before, _capture_pil_screenshot())
            if ratio is None:
                return (
                    f"Clicked '{desc}' at {coords}. Visual verification was "
                    "unavailable, so the result is unverified."
                )
            if ratio >= _CHANGE_VERIFIED_MIN:
                return (
                    f"Clicked '{desc}' at {coords}. Verified: the screen changed "
                    f"after the click ({ratio:.1%} of pixels changed); whether the "
                    "intended control activated is not confirmed."
                )
            return (
                f"Clicked '{desc}' at {coords}, but no visual change was detected "
                "afterwards; the click may have missed or the control opened "
                "nothing visible. Treat this as unverified."
            )

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action == "close_window":
            return _close_window(params.get("title", ""))

        if action == "random_data":
            dt     = params.get("type", "name")
            result = _random_data(dt)
            print(f"[ComputerControl] 🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field   = params.get("field", "name")
            profile = _user_profile()
            value   = profile.get(field, "")
            if not value:
                value = _random_data(field)
                print(f"[ComputerControl] ⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        print(f"[ComputerControl] ❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_control",
    "description": "Direct computer control. For type/smart_type/paste, use only literal user-supplied or explicitly confirmed text; never guess or rewrite speech. These actions report keyboard input sent, not verified destination contents. Ask the user to repeat or confirm unclear dictated text before calling them. Window closing is graceful and post-close verified. screen_click grounds the target with the vision model, clicks, then checks whether the screen visibly changed; it reports verified vs unverified honestly. Pass expected_window when the target window is known so input is refused if a different window is focused.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | close_window | screen_find | screen_click | random_data | user_data"
            },
            "text": {
                "type": "STRING",
                "description": "Exact literal text supplied or explicitly confirmed by the user. Preserve wording, spelling and punctuation; do not infer or autocorrect."
            },
            "x": {
                "type": "INTEGER",
                "description": "X coordinate"
            },
            "y": {
                "type": "INTEGER",
                "description": "Y coordinate"
            },
            "keys": {
                "type": "STRING",
                "description": "Key combination e.g. 'ctrl+c'"
            },
            "key": {
                "type": "STRING",
                "description": "Single key e.g. 'enter'"
            },
            "direction": {
                "type": "STRING",
                "description": "up | down | left | right"
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount (default: 3)"
            },
            "seconds": {
                "type": "NUMBER",
                "description": "Seconds to wait"
            },
            "title": {
                "type": "STRING",
                "description": "Window title for focus_window"
            },
            "description": {
                "type": "STRING",
                "description": "Element description for screen_find/screen_click"
            },
            "expected_window": {
                "type": "STRING",
                "description": "Optional title fragment the active window must contain before type/smart_type/screen_click send input; if a different window is focused, the action is refused."
            },
            "type": {
                "type": "STRING",
                "description": "Data type for random_data"
            },
            "field": {
                "type": "STRING",
                "description": "Field for user_data: name|email|city"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Clear field before typing (default: true)"
            },
            "path": {
                "type": "STRING",
                "description": "Save path for screenshot"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": computer_control,
}
