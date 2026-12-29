import platform as _platform
import subprocess as _subprocess

# ── Nuclear: force CREATE_NO_WINDOW on EVERY subprocess call on Windows ───────
# This patches Popen itself, so no per-file flag is needed anywhere.
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | _subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **                       kw)

    _subprocess.Popen = _Popen


# ── Console must survive non-UTF-8 code pages ────────────────────────────────
# Every status line in this file carries an emoji, and on a legacy Windows
# console the active code page is the system one — cp1254 in Turkey, cp1251 in
# Russia, cp932 in Japan. Printing an emoji there raises UnicodeEncodeError, and
# because most of these prints sit inside the receive loop it takes the session
# down on startup. Reconfiguring to UTF-8 with a replacement fallback costs
# nothing and makes the app launch the same way in every locale.
import sys as _sys

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(_sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass          # pythonw / redirected pipes / anything exotic — never fatal

# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import os
import re
import threading
import time
import json
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from datetime import datetime
from pathlib import Path

from ori_metadata import APP_VERSION

import sounddevice as sd
import numpy as np
from google import genai
from google.genai import types
from ui import JarvisUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
    search_memory, set_trim_notifier,
)

# The file-backed tools (open_app, web_search, browser_control, …) are no longer
# imported or declared here — they self-describe via a TOOL dict in their own
# actions/*.py file and are auto-discovered by core.action_loader at startup.
# Only tools that are tied to live-session state stay inline in this file
# (screen_process, close_camera, save_memory, manage_monitor, shutdown_jarvis,
# system_status).
from actions.screen_processor  import _capture_camera, _capture_screen
from actions.computer_control import request_cancel_current_action, clear_cancel_request
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from actions.web_search        import _news as _fetch_news_sync
from memory.config_manager     import (
    get_brief_enabled, get_media_resolution,
    get_push_to_talk_enabled, get_turn_tuning, get_voice,
    get_wake_word_enabled, save_wake_word_enabled, get_input_device, get_output_device,
    get_voice_interrupt_enabled, save_voice_interrupt_enabled,
)
from core.app_paths            import get_app_data_dir
from core.crash_diagnostics    import install_crash_diagnostics, log_diagnostic
from core.audio_stream         import (
    append_transcript_fragment, collect_audio_batch, enqueue_audio_bytes, extract_audio_parts,
)
from core.voice_leveler        import VoiceLeveler
from core.live_tool_policy     import (
    behavior_for_tool, scheduling_for_tool, function_response_payload,
    supports_async_live_tools,
)
from core                     import gemini as _gemini
from core.plugin_loader        import discover_plugins
from core                      import undo as undo_stack
from core                      import confirm as confirm_gate
from core                      import audio_devices
from core.action_loader        import discover_actions
from core import companion
from core.audio_spectrum        import pcm_spectrum as _pcm_spectrum
from core.echo                 import EchoGuard
from core.voice_activity      import VoiceActivityGate
from core.wake_word            import (
    WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install,
)

# How long the assistant stays awake with no user speech before it auto-sleeps
# again (wake-word mode only).
WAKE_SLEEP_TIMEOUT = 120.0   # seconds (2 minutes)

def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR        = get_base_dir()
APP_DATA_DIR    = get_app_data_dir()
API_CONFIG_PATH = APP_DATA_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
# The conversation's model. A NAME, not a decision: the ladder lives in
# core/gemini.py and this is only whichever rung is currently in use, kept here
# as a module attribute because plugins read it (chat_takeover asks main for it
# so that upgrading the assistant upgrades the plugin too).
#
# It is reassigned on every connect, so a model that runs out of quota is
# stepped over and the assistant keeps talking instead of failing to start.
LIVE_MODEL          = "gemini-3.8-live"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000 
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

# RMS below which 16-bit PCM is treated as room silence; above _LEVEL_FULL it
# reads as a full-height waveform. Tuned so ordinary speech lands mid-range and
# the bars still move for a quiet talker — language- and device-independent.
_LEVEL_FLOOR = 60.0
_LEVEL_FULL  = 2600.0


def _pcm_level(samples) -> float:
    """Map a block of int16 PCM samples to a 0.0–1.0 loudness level for the HUD
    waveform. Returns 0.0 on empty/invalid input so it can never raise."""
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(x * x)))
    except Exception:
        return 0.0
    if rms <= _LEVEL_FLOOR:
        return 0.0
    return min(1.0, (rms - _LEVEL_FLOOR) / (_LEVEL_FULL - _LEVEL_FLOOR))



# Keep the microphone gated for the measured output latency plus room decay.
_TAIL_MARGIN = 0.25

def _describe_tools(declarations) -> str:
    """One line per capability, straight from the live tool declarations.

    Derived rather than written down: the action and plugin registries are
    discovered at startup, so whatever the user has installed is what the model
    is told it can do. Adding a plugin extends this by itself, and removing one
    stops the model from claiming an ability it no longer has.
    """
    lines = []
    for d in declarations or ():
        try:
            name = d.get("name") if isinstance(d, dict) else getattr(d, "name", None)
            desc = (d.get("description") if isinstance(d, dict)
                    else getattr(d, "description", "")) or ""
        except Exception:
            continue
        if not name:
            continue
        desc = " ".join(str(desc).split())
        lines.append(f"- {name}: {desc[:150]}" if desc else f"- {name}")
    return "\n".join(lines)


def _describe_limits(has_vision: bool, has_mic: bool) -> str:
    """The other half of self-knowledge: what is out of reach, and why.

    Derived from how the program is actually built, not from a list of refusals.
    A model that knows its boundaries stops improvising around them, and stating
    them as architecture rather than as rules keeps the answer honest in any
    language.
    """
    out = [
        "- Anything not listed above is outside your reach. Say so in one clause "
        "and offer the nearest thing you can actually do — never mime an action "
        "you cannot take, and never report a result you did not get.",
        "- You act on this machine only. You cannot reach the user's other "
        "devices, accounts or hardware except through the tools listed above.",
        "- You remember what is in the memory block and what has been said this "
        "session. Anything else you were told before is gone unless it was saved.",
    ]
    if has_vision:
        out.append(
            "- You can inspect a single screen/camera snapshot when requested. "
            "Continuous screen monitoring is available only after the user explicitly "
            "asks you to start screen watching; it runs at at most 1 frame per second "
            "and continues until the user asks you to stop. Never imply the screen is "
            "being watched when that mode is off.")
    else:
        out.append("- You have no sight at all in this build.")
    if has_mic:
        out.append(
            "- You hear nothing while the microphone is muted, and you cannot "
            "unmute it yourself.")
    return "\n".join(out)


def _render_prompt(template: str, values: dict) -> str:
    """Fill {tokens} in the prompt template.

    A plain replace rather than str.format: the file is meant to be edited by
    hand, and a stray brace in someone's own wording must never take the app
    down at startup.
    """
    out = template or ""
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are ORI, a helpful personal desktop assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

# Transcript chunks shorter than this may legitimately repeat ("evet, evet"),
# so only longer ones are treated as duplicates.
_REPEAT_MIN = 12


def _clean_transcript(text: str) -> str:    
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()

TOOL_DECLARATIONS = [
    # ── Inline tools ─────────────────────────────────────────────────────────
    # These stay here (rather than in an actions/*.py TOOL dict) because their
    # handling is woven into live-session state — vision capture/injection,
    # camera stream, memory writes, the monitor engine, and shutdown. All other
    # tools live in their own action file and are auto-discovered by
    # core.action_loader (see JarvisLive.__init__).
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "start_screen_watch",
        "description": (
            "Start an explicit continuous screen-monitoring session. Call only when "
            "the user clearly asks you to keep watching/monitoring their computer screen. "
            "The app sends at most one current desktop frame per second to the active "
            "Gemini Live session. A visible SCREEN access indicator remains on while "
            "this is active. The user can stop it at any time by saying stop watching "
            "my screen or by using the Stop Watch action."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "stop_screen_watch",
        "description": (
            "Stop the active continuous screen-monitoring session immediately. "
            "Call when the user says stop watching, stop screen share, don't watch my "
            "screen, or otherwise revokes continuous screen access."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "screen_process",
        "description": (
            "Captures the screen or webcam image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "look at camera, analyze my screen, etc. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you — describe what you see and answer the user's question. "
            "When using camera: the live view stays open until user says close it or calls close_camera."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "close_camera",
        "description": (
            "Closes the live camera view shown on screen. "
            "Call when the user says (in ANY language): close camera, stop camera, "
            "turn off camera, that's creepy, etc."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "ORI checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop ORI. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "recall_memory",
        "description": (
            "Look up a fact you have stored about the user but which is NOT in "
            "the memory block of your system prompt. "
            "The prompt lists the keys it did not have room for under "
            "'[ALSO REMEMBERED]' — if the user asks about anything named there, "
            "call this FIRST. "
            "Also call it before saying you do not know something personal, and "
            "when the user asks what you remember about them (leave query empty "
            "for everything). "
            "This is a local file search: it is instant and costs nothing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Keyword to search for — a name, a topic, a category "
                        "(e.g. 'ayse', 'coffee', 'projects'). "
                        "Leave empty to list everything stored."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": (
            "Reverse the last change YOU made to this computer — a file you "
            "moved, renamed, created or wrote, or a setting you changed such as "
            "volume, brightness, dark mode or WiFi. "
            "Call this whenever the user says undo, revert, take it back, put it "
            "back, cancel that, or tells you that you did the wrong thing, in ANY "
            "language. "
            "Use action='list' when they ask what can be undone. "
            "This only covers your own actions — it is not the Ctrl+Z of whatever "
            "application is on screen (that is computer_settings with action 'undo')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "undo (default) — reverse the last change | list — show what can be undone",
                },
            },
            "required": [],
        },
    },
]

class _ReconnectSignal(Exception):
    """Raised inside the session TaskGroup to force a clean, voluntary reconnect
    (e.g. the user picked a new voice — the voice is fixed at connect time, so
    the session must be rebuilt).

    Carries `keep_context`: True for an ordinary rebuild, where the stored
    resumption handle is replayed and the conversation continues; False when the
    new session must genuinely start clean (see the voice-change note in
    _on_voice_change)."""

    def __init__(self, keep_context: bool = True):
        super().__init__()
        self.keep_context = keep_context


def _is_reconnect_signal(exc: BaseException) -> bool:
    """True if `exc` is a _ReconnectSignal, or a(n) (Base)ExceptionGroup that
    wraps one — TaskGroup bundles child exceptions into a group."""
    if isinstance(exc, _ReconnectSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnect_signal(sub) for sub in exc.exceptions)
    return False


def _keep_context_of(exc: BaseException) -> bool:
    """Read `keep_context` off a reconnect signal, unwrapping the group the
    TaskGroup put it in. Defaults to True: an unexpected shape must not silently
    wipe the conversation."""
    if isinstance(exc, _ReconnectSignal):
        return getattr(exc, "keep_context", True)
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if _is_reconnect_signal(sub):
                return _keep_context_of(sub)
    return True


class JarvisLive:
    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self._voice_stream = None
        self._asst_name     = "ORI"   # updated each session from config
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                     = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._phone_active        = False   # True while phone mic is streaming; pauses PC mic
        self._pending_vision       = None    # (img_bytes, mime_type, question, angle) to inject after tool response
        self._pending_vision_access: str | None = None
        self._vision_cam_active    = False   # True if camera was opened for vision → auto-close after response
        self._vision_close_pending = False   # True after vision injected; next turn_complete closes camera
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._screen_watch_enabled = False   # explicit continuous screen sharing to Gemini Live
        self._screen_watch_task: asyncio.Task | None = None
        self._live_input_lock = asyncio.Lock()
        # All writes to the Live WebSocket are serialized. Audio, tool responses,
        # and occasional text/image updates must never race on one connection.
        self._session_send_lock = asyncio.Lock()
        self._active_tool_running = False
        self._active_tool_count = 0
        self._blocking_tool_count = 0
        self._tool_indicator_counts: dict[str, int] = {}
        self._tool_task_group: asyncio.TaskGroup | None = None
        self._tool_session = None
        self._tool_slots: asyncio.Semaphore | None = None
        self._tool_executor = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="ori-action"
        )
        # Audio writes have a dedicated thread so slow browser/filesystem tasks
        # can never starve the speaker output path.
        self._audio_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="ori-audio"
        )
        self._tool_behaviors: dict[str, str] = {}
        self._tool_schedules: dict[str, str | None] = {}
        self._action_voice_run = 0
        self._tool_voice_buffer = deque(maxlen=20)
        self._interrupted          = False   # True while draining audio after user interrupt
        self._barge_in_lock        = threading.Lock()
        self._barge_in_triggered   = False
        self._barge_in_last        = 0.0
        self._last_out_logged      = ""      # de-dupes a re-sent transcript tail
        self._mic_queue_drops      = 0
        self._last_mic_queue_warning = 0.0
        self._audio_output_primed  = False
        # Incremented on every interruption so an in-flight producer cannot
        # enqueue stale audio after the playback queue has been flushed.
        self._audio_generation = 0
        self._last_audio_warning   = 0.0
        # Push-to-talk
        self._ptt_enabled          = False
        self._ptt_held             = False
        self._voice_interrupt_enabled = get_voice_interrupt_enabled()
        self._ptt                  = None    # core.hotkey.PushToTalk
        self._out_level            = 0.0     # level of the audio being played right now
        self._echo                 = EchoGuard()
        self._voice_gate           = VoiceActivityGate(aggressiveness=2)
        self._barge_audio_buffer   = deque(maxlen=20)
        # `stream.write()` returns when the buffer accepts the audio, not when the
        # speaker has finished with it, so sound is still in the room after the
        # speaking flag drops. Streaming the microphone during that gap is how an
        # assistant ends up answering itself. Measured from the device rather than
        # guessed; see _play_audio.
        self._out_latency          = 0.20    # seconds, replaced with the real value
        self._tail_until           = 0.0     # monotonic time the echo tail expires
        self.ui.on_push_to_talk   = self.set_push_to_talk
        self.ui.on_voice_interrupt_change = self.set_voice_interrupt_enabled
        self.ui.ptt_hold          = self._on_ptt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt      = self.interrupt
        self.ui.on_voice_change   = self._on_voice_change     # voice picker → rebuild session
        self.ui.on_audio_device_change = self._on_audio_device_change
        self.ui.on_api_key_change = lambda: self.request_reconnect(
            keep_context=False, reason="Gemini API key changed"
        )
        self.ui.on_state_change = self._publish_activity_state
        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True   # False → next rebuild drops the resumption handle

        # ── Session resumption ─────────────────────────────────────────
        # The server issues a resumption handle every few seconds and reissues
        # it as the conversation moves on. Before this, session_resumption was
        # switched ON in the config and the update was never read, so the handle
        # was thrown away and EVERY reconnect — a dropped packet, a voice change,
        # switching microphone — started an empty session. "Unlimited sessions"
        # leaked through exactly this hole.
        #
        # Deliberately in RAM only, never written to disk. Persisting it would
        # make a fresh launch continue yesterday's conversation, which sounds
        # appealing but breaks the session-summary flow: _save_session_summary
        # runs at shutdown and the morning briefing pops it the next day. A
        # conversation that never ends never produces a summary, and the
        # "yesterday we talked about…" line silently disappears.
        self._resume_handle: str | None = None
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self._briefing_sent    = False          # morning briefing fires once per process
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._session_log: list[str] = []          # conversation turns for end-of-session summary

        self._enhanced_live = False  # Gemini 3.8 Live has proactive audio built in; use stable v1beta config
        self._tuned_live    = True  # turn-taking / media / thinking knobs; same fallback

        _base_dir = Path(__file__).resolve().parent
        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}

        # File-backed tools: every actions/*.py with a TOOL dict, discovered the
        # same way plugins are. Reserved names = the inline tools above, so an
        # action can never shadow one.
        self._action_registry = discover_actions(
            actions_dir=_base_dir / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )

        # Plugins must not collide with either an inline tool or a discovered action.
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=_base_dir / "plugins",
            core_tool_names=_core_names,
            # Console gets the full boot transcript; the activity log gets only
            # what the user has to know about. Every plugin loading correctly is
            # the expected case and does not belong in their conversation.
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.ui.write_log(f"SYS: {msg}"),
        )
        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas  # ⚙ settings tab
        self.ui.request_say = self.plugin_say   # plugins: mid-task speech channel

        # ── Wake word ────────────────────────────────────────────────────────
        # _awake gates the mic (see _listen_audio) and the background speakers.
        # It is True whenever wake word is OFF, so default behaviour is unchanged.
        self._wake_enabled     = get_wake_word_enabled()
        self._awake            = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT

        # Restore the saved push-to-talk preference. Doing it here rather than
        # in __init__ means the hotkey thread only exists once there is a
        # session to talk to.
        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as e:
                print(f"[ORI] ⚠ Push-to-talk unavailable: {e}")
        # UI control surface for the Wake Word settings section.
        self.ui.wake_is_ready    = wake_is_ready          # () -> bool
        self.ui.wake_get_state   = self._wake_state       # () -> dict
        self.ui.on_wake_toggle   = self._ui_wake_toggle   # (enable: bool) -> str
        self.ui.on_wake_manual   = self._ui_wake_manual   # () -> toggle awake/asleep
        self.ui.on_wake_install  = self._ui_wake_install  # () -> (ok, msg)

    def _publish_activity_state(self, state: str) -> None:
        """Mirror real desktop runtime states to the authenticated phone dashboard."""
        loop = self._loop
        dashboard = self._dashboard
        if loop is None or dashboard is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(
                lambda: asyncio.create_task(dashboard.broadcast(
                    {"type": "activity_state", "state": str(state).upper()}, remember=False
                ))
            )
        except Exception:
            pass

    # ── Wake word: state machine ─────────────────────────────────────────────

    def _wake_state(self) -> dict:
        # A loaded, running detector is definitively ready; otherwise fall back
        # to the cheap on-disk model-file check (no Model construction).
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        """Load the detector once (model loads on first start). Idempotent."""
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=self._on_wake_detected,
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.ui.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def _on_wake_detected(self) -> None:
        """Called from the detector thread when 'Hey Jarvis' is heard."""
        self.wake(reason="wake word")

    def wake(self, reason: str = "wake word") -> None:
        if self._awake:
            return
        self._awake = True
        self._last_user_speech = time.monotonic()   # start the auto-sleep clock now
        if not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        self.set_speaking(False)
        self.ui.set_state("SLEEPING")
        log_diagnostic(f"Wake-word sleep transition: {reason}")
        self.ui.write_log(f"SYS: Sleeping — {reason}. Say 'Hey Jarvis' to wake me.")

    async def _run_sleep_watch(self) -> None:
        """Auto-sleep after the configured silence window (wake-word mode only)."""
        while True:
            await asyncio.sleep(5)
            if not self._wake_enabled or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            if (time.monotonic() - self._last_user_speech) > self._wake_sleep_timeout:
                self.sleep(reason="no speech for 2 minutes")

    # ── Wake word: UI callbacks (called from the Qt thread) ──────────────────

    def _ui_wake_toggle(self, enable: bool) -> str:
        """Enable/disable wake word from the settings UI. Returns a status token:
        'enabled' | 'disabled' | 'need_download'."""
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            self._ensure_wake_detector()
            self.sleep(reason="wake word enabled")
            return "enabled"
        else:
            self._wake_enabled = False
            save_wake_word_enabled(False)
            self.wake(reason="wake word disabled")
            return "disabled"

    def _ui_wake_manual(self) -> None:
        """Manual sleep/wake button in the UI."""
        if not self._wake_enabled:
            return
        if self._awake:
            self.sleep(reason="you tapped sleep")
        else:
            self.wake(reason="you tapped wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        """Download openwakeword + the model (runs in a UI worker thread)."""
        # Triggered by the user pressing the button, so its progress is exactly
        # what they are waiting to see.
        return wake_install(logger=lambda m: print(f"[Wake] {m}"),
                            notify=lambda m: self.ui.write_log(f"SYS: {m}"))

    def plugin_say(self, instruction: str) -> None:
        """Show task progress without injecting a second model turn mid-action.

        Sending client content while a function call is still running can overlap
        Live audio generation and produce voice glitches. The final function result
        is returned to Gemini, which then speaks once using the configured voice.
        """
        self._report_tool_progress(instruction)

    def _report_tool_progress(self, message: str) -> None:
        text = " ".join(str(message or "").split()).strip()
        if not text:
            return
        try:
            self.ui.write_log(f"SYS: {text[:240]}")
        except Exception:
            pass

    async def _send_client_content(self, *, session=None, **payload) -> bool:
        """Serialize turn-based sends against audio and tool-response writes."""
        target = session or self.session
        if target is None:
            return False
        async with self._session_send_lock:
            if self.session is not target:
                return False
            await target.send_client_content(**payload)
        return True

    async def _send_realtime_input(self, *, session=None, **payload) -> bool:
        """Serialize PCM/video packets with all other writes on the Live socket."""
        target = session or self.session
        if target is None:
            return False
        async with self._live_input_lock:
            async with self._session_send_lock:
                if self.session is not target:
                    return False
                await target.send_realtime_input(**payload)
        return True

    async def _send_tool_response(self, function_responses, *, session=None) -> bool:
        target = session or self.session
        if target is None:
            return False
        async with self._session_send_lock:
            if self.session is not target:
                return False
            await target.send_tool_response(function_responses=function_responses)
        return True

    def _behavior_for_tool(self, name: str) -> str:
        return self._tool_behaviors.get(str(name), behavior_for_tool(name))

    def _scheduling_for_tool(self, name: str) -> str | None:
        return self._tool_schedules.get(
            str(name), scheduling_for_tool(name, behavior=self._behavior_for_tool(name))
        )

    def _append_session_log(self, line: str) -> None:
        """Keep a bounded recent conversation history for long-running sessions."""
        self._session_log.append(str(line)[:4000])
        if len(self._session_log) > 500:
            del self._session_log[:-500]

    def _tool_started(self, access: set[str], behavior: str) -> None:
        if self._active_tool_count == 0:
            clear_cancel_request()
            with self._barge_in_lock:
                self._barge_in_triggered = False
        self._active_tool_count += 1
        if behavior == "BLOCKING":
            self._blocking_tool_count += 1
        self._active_tool_running = self._blocking_tool_count > 0
        for indicator in access:
            count = self._tool_indicator_counts.get(indicator, 0) + 1
            self._tool_indicator_counts[indicator] = count
            if count == 1:
                self.ui.set_access_indicator(indicator, True)

    def _tool_finished(self, access: set[str], behavior: str) -> None:
        self._active_tool_count = max(0, self._active_tool_count - 1)
        if behavior == "BLOCKING":
            self._blocking_tool_count = max(0, self._blocking_tool_count - 1)
        self._active_tool_running = self._blocking_tool_count > 0
        for indicator in access:
            count = max(0, self._tool_indicator_counts.get(indicator, 0) - 1)
            if count:
                self._tool_indicator_counts[indicator] = count
            else:
                self._tool_indicator_counts.pop(indicator, None)
                self.ui.set_access_indicator(indicator, False)
        if self._active_tool_count == 0:
            self._action_voice_run = 0
            self._tool_voice_buffer.clear()

    async def _complete_background_tool_call(self, fc, session) -> None:
        """Execute one NON_BLOCKING tool and deliver its result when ready."""
        try:
            response = await self._execute_tool(fc)
            if self.session is not session:
                return
            await self._send_tool_response([response], session=session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_diagnostic(
                f"Background tool completion failed: {getattr(fc, 'name', 'unknown')}: {exc}",
                exc_info=sys.exc_info(),
            )
            self.ui.write_log(
                f"ERR: {getattr(fc, 'name', 'Tool')} could not return its result: {type(exc).__name__}."
            )

    def request_reconnect(self, keep_context: bool = True, reason: str = ""):
        """Thread-safe: ask the run loop to tear down and rebuild the Live
        session. Called from the Qt thread. No-op until the async loop and
        reconnect event exist.

        `keep_context=False` drops the resumption handle so the new session
        starts empty — only for changes the server cannot apply to a resumed
        session."""
        loop = getattr(self, "_loop", None)
        ev   = self._reconnect_event
        self._reconnect_keep   = keep_context
        self._reconnect_reason = reason
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def _on_voice_change(self):
        """Voice picker applied.

        The voice is baked into the session at connect time, so a rebuild is
        required. It is rebuilt WITHOUT the resumption handle on purpose:
        resuming restores the server's own session state, and the safe reading
        is that it restores the voice with it — which would make the picker
        appear to do nothing. Losing context here is acceptable because changing
        voice is a deliberate, rare act; losing it on a dropped packet was not."""
        self.request_reconnect(keep_context=False, reason="new voice")

    def _on_audio_device_change(self):
        """Microphone or speaker changed. Both streams are opened inside the
        session TaskGroup, so they can only be re-opened by rebuilding it —
        but the conversation is kept, which is the whole reason resumption
        landed before this feature did."""
        self.request_reconnect(keep_context=True, reason="audio device")

    async def _watch_reconnect(self):
        """Session-scoped task: when a voluntary reconnect is requested, raise a
        signal that unwinds the TaskGroup so the run loop rebuilds the session."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        keep   = self._reconnect_keep
        reason = getattr(self, "_reconnect_reason", "") or "settings"
        self.ui.write_log(
            f"SYS: Applying {reason} — reconnecting"
            + ("..." if keep else " (starting a fresh conversation)...")
        )
        raise _ReconnectSignal(keep_context=keep)

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control."""
        if self._dashboard is None:
            self.ui.write_log(
                "SYS: Dashboard unavailable. "
                "Run: pip install fastapi \"uvicorn[standard]\" cryptography qrcode[pil]"
            )
            return None
        if not self._dashboard.is_running:
            detail = getattr(self._dashboard, "_startup_error", "")
            if detail:
                self.ui.write_log(f"SYS: Phone dashboard is unavailable: {detail}")
            else:
                self.ui.write_log(
                    "SYS: Phone dashboard is still starting. Wait until Settings shows "
                    "LOCAL DASHBOARD READY, then try again."
                )
            return None
        ip = str(getattr(self._dashboard, "_ip", "") or "")
        if ip.startswith("127.") or not ip:
            self.ui.write_log(
                "SYS: Phone remote needs a LAN IPv4 address. Connect this PC and phone "
                "to the same trusted Wi-Fi or Ethernet network."
            )
            return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _on_text_command(self, text: str):
        if not self._loop or not self.session:
            return
        # Respect wake-word sleep: a typed command must not be answered while
        # asleep either (the sleep gate is not just for the mic). Wake first with
        # "Hey Jarvis" or the WAKE NOW button.
        if self._wake_enabled and not self._awake:
            self.ui.write_log("SYS: I'm asleep — say 'Hey Jarvis' or tap WAKE NOW first.")
            return
        companion.log_turn("user", text)
        asyncio.run_coroutine_threadsafe(
            self._send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True,
            ),
            self._loop,
        )

    def _tail_active(self) -> bool:
        """True while the speakers may still be finishing our last sentence."""
        return time.monotonic() < self._tail_until

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self._tail_until = 0.0
        else:
            # Hold the guard open across the device's own output latency plus a
            # margin for the room. The microphone is NOT muted during it — the
            # guard still lets a genuine reply through, so answering instantly
            # still works. Only our own echo is dropped.
            self._tail_until = time.monotonic() + self._out_latency + _TAIL_MARGIN
        if not value:
            # The echo history is deliberately NOT cleared here: the tail above
            # still needs it to recognise our own voice. It is dropped when the
            # tail expires. What the guard learned about the room always stays.
            self._out_level = 0.0
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def set_push_to_talk(self, enabled: bool) -> str:
        """Turn hold-to-talk on or off. Returns the scope actually achieved."""
        from core.hotkey import PushToTalk

        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"

        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        # A window-scoped chord is a real limitation, not a detail — say it once
        # in the log so nobody wonders why it does nothing while another app is
        # focused. Reporting it must never be able to undo the thing it reports.
        try:
            self.ui.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global"
                   else " (works while this window is focused)."))
        except Exception:
            pass
        return scope

    def set_voice_interrupt_enabled(self, enabled: bool) -> None:
        """Persist the voice barge-in preference without reconnecting Gemini."""
        self._voice_interrupt_enabled = bool(enabled)
        save_voice_interrupt_enabled(self._voice_interrupt_enabled)
        self.ui.write_log(
            "SYS: Voice interruption enabled." if enabled
            else "SYS: Voice interruption disabled. Use the interrupt key/button."
        )

    def _on_ptt(self, held: bool) -> None:
        """Chord pressed or released — may arrive on the hotkey thread."""
        self._ptt_held = held
        if held:
            # Holding the key is also a way to wake it, so push-to-talk works
            # without having to say the wake word first.
            if self._wake_enabled and not self._awake:
                self._awake = True
                self._last_user_speech = time.monotonic()
        try:
            self.ui.set_state("LISTENING" if held else "SLEEPING")
        except Exception:
            pass

    def _accept_voice_barge_in(self, buffered_audio: list[bytes]) -> None:
        """Stop current output/action and forward only the confirmed speech pre-roll."""
        self.interrupt()
        loop = asyncio.get_running_loop()
        def unlock_barge_gate():
            with self._barge_in_lock:
                self._barge_in_triggered = False
        loop.call_later(1.5, unlock_barge_gate)
        if self.ui.muted or self._phone_active or not self.out_queue:
            return
        # Any microphone packets already waiting upstream pre-date the confirmed
        # interruption. Remove them before replaying the captured pre-roll, or
        # Gemini can hear the same opening words twice.
        while True:
            try:
                self.out_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        for audio_chunk in buffered_audio:
            if self._voice_stream is not None:
                self._voice_stream.push(audio_chunk)
                continue
            try:
                self.out_queue.put_nowait({
                    "data": audio_chunk,
                    "mime_type": "audio/pcm;rate=16000",
                })
            except asyncio.QueueFull:
                break

    def _drain_audio_output_queue(self) -> int:
        """Drain speaker PCM on the asyncio thread and reset playback state."""
        queue = self.audio_in_queue
        drained = 0
        if queue is not None:
            while True:
                try:
                    queue.get_nowait()
                    drained += 1
                except asyncio.QueueEmpty:
                    break
        self._audio_output_primed = False
        if self._turn_done_event:
            self._turn_done_event.clear()
        self.set_speaking(False)
        self.ui.set_access_indicator("speaker", False)
        return drained

    def interrupt(self) -> None:
        """Stop ORI mid-speech without touching asyncio queues from the UI thread."""
        self._interrupted = True
        self._audio_generation += 1  # invalidate any producer waiting for queue space
        # Stop cooperative desktop actions immediately (typing, waits, chunked
        # clipboard entry) as well as draining pending speech output.
        try:
            request_cancel_current_action()
        except Exception:
            pass
        self._barge_audio_buffer.clear()
        self._tool_voice_buffer.clear()
        self._action_voice_run = 0
        self._audio_output_primed = False
        self.set_speaking(False)
        self.ui.set_state("INTERRUPTED")
        self.ui.write_log("SYS: Interrupted — listening...")

        # asyncio.Queue is not thread-safe. UI clicks arrive on the Qt thread,
        # so marshal the actual drain to the Live event loop.
        loop = self._loop
        if loop is not None and loop.is_running() and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._drain_audio_output_queue)
            except Exception:
                pass
        else:
            self._drain_audio_output_queue()

        # Keep an explicit interrupted acknowledgement briefly, then return to
        # LISTENING if nothing else has changed the state in the meantime.
        if loop is not None and loop.is_running() and not loop.is_closed():
            def _schedule_restore():
                async def _restore_listening():
                    await asyncio.sleep(0.85)
                    with self._speaking_lock:
                        still_speaking = self._is_speaking
                    if not still_speaking and not self.ui.muted:
                        self.ui.set_state("LISTENING")
                asyncio.create_task(_restore_listening())
            try:
                loop.call_soon_threadsafe(_schedule_restore)
            except Exception:
                pass

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self._send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True,
            ),
            self._loop,
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        # The tool response itself carries the error back to Gemini. Starting
        # a second user-text turn here can overlap the current voice response.
        self._report_tool_progress(f"{tool_name} encountered an error: {short}")

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        # Load customization from config
        try:
            with open(API_CONFIG_PATH, encoding="utf-8") as _cfg_file:
                _cfg = json.load(_cfg_file)
            # Canonical product identity is developer-controlled, not an ordinary preference.
            self._asst_name = "ORI"
            _user_name = (_cfg.get("user_name") or "").strip()
            _user_salutation = str(_cfg.get("user_salutation") or "").strip()
            _preferred_language = str(_cfg.get("preferred_language") or "Auto detect")
            _conversation_style = str(_cfg.get("conversation_style") or "Natural & friendly")
        except Exception:
            self._asst_name = "ORI"
            _user_name = ""
            _user_salutation = ""
            _preferred_language = "Auto detect"
            _conversation_style = "Natural & friendly"

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        # Identity injection — overrides any hardcoded name in prompt.txt
        # Hardware identity is read-only OS data provided by the HUD when available.
        # Never infer or invent a model if Windows has not exposed one.
        _device_info = getattr(self.ui, "device_identity", None)
        device_ctx = ""
        if isinstance(_device_info, dict) and _device_info.get("ok"):
            device_ctx = (
                "[THIS COMPUTER — DETECTED HARDWARE]\n"
                f"Form factor: {_device_info.get('form_factor') or 'PC'}\n"
                f"Manufacturer: {_device_info.get('manufacturer') or 'Unavailable'}\n"
                f"Model: {_device_info.get('model') or 'Unavailable'}\n"
                "These are read-only OS-reported details. Do not guess missing specifications. "
                "Use the hardware_inventory tool for a fresh full inventory.\n\n"
            )
        # Address form is a property of the language being spoken, so it is
        # stated as a principle rather than a two-language lookup — the model
        # already knows the respectful register of whatever language it is in.
        _addr_parts = []
        if _user_name:
            _addr_parts.append(f"Use the user's preferred name '{_user_name}' naturally when it helps.")
        if _user_salutation in {"Sir", "Ma'am"}:
            native_title = "सर" if _user_salutation == "Sir" else "मैम"
            _addr_parts.append(
                f"Address the user respectfully as '{_user_salutation}' in English or '{native_title}' in Hindi, "
                "using the natural equivalent in other languages. Use it naturally, not in every sentence."
            )
        if not _addr_parts:
            _addr_parts.append(
                "Use a natural, respectful tone in the user's language. Do not invent a name or honorific."
            )
        _addr = "ADDRESS: " + " ".join(_addr_parts)
        identity_ctx = (
            device_ctx
            + f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_addr}\n"
            f"USER PREFERENCES: Preferred language = {_preferred_language}. "
            f"Conversation style = {_conversation_style}. "
            "If language is Auto detect, respond in the language the user is currently speaking. "
            "Treat these as preferences, not rigid commands when the user asks otherwise. "
            "Do not repeatedly use the user's name or volunteer developer/profile details.\n\n"
        )

        # Product identity and application knowledge are a protected application
        # resource, separate from ordinary user preferences. They are injected into
        # every live session so ORI can explain features and settings consistently.
        from ori_metadata import ASSISTANT_KNOWLEDGE_TEXT as _ORI_KNOWLEDGE
        product_ctx = "[ORI PRODUCT KNOWLEDGE]\n" + _ORI_KNOWLEDGE + "\n"

        # Everything the model is told about *itself* is derived here, not
        # written into prompt.txt: the name comes from config, the platform from
        # the host, the capability list from the registries that were just
        # discovered. Rename the assistant, add a plugin or move to another OS
        # and this follows without anyone editing a prompt.
        _all_decls = (TOOL_DECLARATIONS
                      + self._action_registry.get_tool_declarations()
                      + self._plugin_registry.get_tool_declarations())
        _names = {(d.get("name") if isinstance(d, dict) else getattr(d, "name", ""))
                  for d in _all_decls}
        # Keep read-only lookups and safe launches non-blocking. The receiver
        # dispatches them to background tasks, so Gemini can keep listening and
        # speaking while the desktop action executes. Mutating tools remain
        # blocking until the backend has a verified result.
        _live_tool_decls = []
        self._tool_behaviors = {}
        self._tool_schedules = {}
        for _decl in _all_decls:
            if not isinstance(_decl, dict):
                continue
            _copy = dict(_decl)
            _name = str(_copy.get("name", ""))
            _behavior = behavior_for_tool(_name, _copy.get("behavior"))
            if not supports_async_live_tools(str(LIVE_MODEL)):
                _behavior = "BLOCKING"
            _copy["behavior"] = _behavior
            _live_tool_decls.append(_copy)
            self._tool_behaviors[_name] = _behavior
            _declared_schedule = (
                self._action_registry.scheduling(_name)
                or self._plugin_registry.scheduling(_name)
            )
            self._tool_schedules[_name] = scheduling_for_tool(
                _name, explicit=_declared_schedule, behavior=_behavior
            )
        sys_prompt = _render_prompt(sys_prompt, {
            "assistant_name": self._asst_name,
            "platform": f"{_platform.system()} {_platform.release()}".strip(),
            "capabilities": _describe_tools(_all_decls),
            "limits": _describe_limits(
                has_vision="screen_process" in _names,
                has_mic=True,
            ),
        })

        parts = [time_ctx, identity_ctx, product_ctx]
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": _live_tool_decls}],
            # Asks the server to issue session-resumption handles. Enabled but
            # NOT yet used: no handle is captured from the resumption update and
            # none is passed back here, so a reconnect starts a fresh session
            # rather than continuing the old one. Left on because the handles
            # cost nothing and are the prerequisite for doing it properly.
            # Hand back the handle captured from the last session_resumption
            # update. `handle=None` is exactly the old behaviour (ask for
            # handles, start fresh), so the first connect of a run is unchanged.
            session_resumption=types.SessionResumptionConfig(
                handle=self._resume_handle
            ),
            # Sliding-window compression: session never dies from a full context
            # window — ORI can stay in one conversation for hours
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=get_voice()
                    )
                )
            ),
        )
        if self._tuned_live:
            cfg.update(self._tuning_config())

        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        """The optional knobs, kept apart so one bad field can be dropped wholesale.

        Every one of these is a preview-API field. If a future model release
        stops accepting any of them the connection fails at setup, so the run
        loop turns `_tuned_live` off and reconnects on the plain config rather
        than leaving the user with an assistant that will not start.
        """
        out: dict = {}

        # How long the server waits through a pause before deciding your turn is
        # over. This — not the size of the prompt — is what most of the delay
        # before a reply actually is, and the default has to suit everybody, so
        # it is necessarily cautious.
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=detect)

        # Screenshots and camera frames are tokenised at this resolution and then
        # stay in the session's context. 'medium' keeps on-screen text legible
        # for a fraction of a full-resolution frame.
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low":    types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high":   types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]

        # gemini-3.8-live rejects thinking_config; use its server default.

        return out

    async def _start_screen_watch(self) -> str:
        """Capture one initial frame, then stream at most 1 JPEG/PNG frame per second."""
        if self._screen_watch_task and not self._screen_watch_task.done():
            return "Continuous screen monitoring is already active."
        if not self.session:
            return "Screen monitoring cannot start because the Gemini Live session is not connected."
        img, mime = await asyncio.get_running_loop().run_in_executor(None, _capture_screen)
        if not img:
            return "Screen monitoring could not start because the desktop capture returned no image."
        # The first frame is sent before reporting success. Google Gemini Live's
        # realtime video input is a sequence of JPEG/PNG image blobs (max 1 FPS).
        await self._send_realtime_input(
            video=types.Blob(data=img, mime_type=mime or "image/jpeg")
        )
        self._screen_watch_enabled = True
        self.ui.set_access_indicator("screen", True)
        self._screen_watch_task = asyncio.create_task(
            self._screen_watch_loop(), name="ori-continuous-screen-watch"
        )
        return "Continuous screen monitoring is active. One desktop frame per second is shared with this Gemini Live session until the user asks to stop."

    async def _screen_watch_loop(self) -> None:
        """Send one frame per second; never record or persist captured frames."""
        try:
            while self._screen_watch_enabled and self.session:
                await asyncio.sleep(1.0)
                if not self._screen_watch_enabled or not self.session:
                    break
                frame, mime = await asyncio.get_running_loop().run_in_executor(
                    None, _capture_screen
                )
                if not frame:
                    continue
                await self._send_realtime_input(
                    video=types.Blob(data=frame, mime_type=mime or "image/jpeg")
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Vision] Continuous screen watch stopped: {type(exc).__name__}: {exc}")
            try:
                self.ui.write_log(
                    f"SYS: Screen monitoring stopped — {type(exc).__name__}: {str(exc)[:120]}"
                )
            except Exception:
                pass
        finally:
            self._screen_watch_enabled = False
            self.ui.set_access_indicator("screen", False)
            current = asyncio.current_task()
            if self._screen_watch_task is current:
                self._screen_watch_task = None

    async def _stop_screen_watch(self) -> str:
        task = self._screen_watch_task
        was_active = self._screen_watch_enabled or (task is not None and not task.done())
        self._screen_watch_enabled = False
        self._screen_watch_task = None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.ui.set_access_indicator("screen", False)
        return "Continuous screen monitoring stopped. No further screen frames are being captured or sent." if was_active else "Screen monitoring was already off. No screen frames are being sent."

    def _tool_access_indicators(self, name: str, args: dict) -> set[str]:
        """Map a real tool invocation to concise on-screen access indicators."""
        lowered = str(name or "").lower()
        active: set[str] = set()
        camera_snapshot = lowered == "screen_process" and str(args.get("angle", "screen")).lower() == "camera"
        if any(k in lowered for k in ("screen", "vision", "screenshot")) and not camera_snapshot:
            active.add("screen")
        if "camera" in lowered or camera_snapshot:
            active.add("camera")
        if lowered in {"system_status", "desktop_overview", "windows_update", "computer_settings"}:
            active.add("system")
        if any(k in lowered for k in ("browser", "web_search", "youtube")):
            active.add("browser")
        if any(k in lowered for k in ("file", "document", "pdf", "spreadsheet", "presentation")):
            active.add("files")
        if lowered == "desktop_pilot":
            active.update({"screen", "mouse"})
            if args.get("literal"):
                active.add("keyboard")
        if lowered == "computer_control":
            action = str(args.get("action", "")).lower()
            if action in {"type", "smart_type", "hotkey", "press", "clear_field", "paste"}:
                active.add("keyboard")
            if action in {"click", "left_click", "double_click", "right_click", "move", "drag", "scroll", "screen_click"}:
                active.add("mouse")
            if action == "screenshot":
                active.add("screen")
        if lowered == "computer_settings":
            active.add("keyboard")
        return active

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = str(getattr(fc, "name", "") or "")
        args = dict(getattr(fc, "args", None) or {})
        access = self._tool_access_indicators(name, args)
        behavior = self._behavior_for_tool(name)
        self._tool_started(access, behavior)
        try:
            if self._tool_slots is None:
                return await self._execute_tool_impl(fc, access)
            async with self._tool_slots:
                return await self._execute_tool_impl(fc, access)
        finally:
            self._tool_finished(access, behavior)

    async def _execute_tool_impl(self, fc, access: set[str]) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        safe_args = "[private]" if name in {"desktop_pilot", "personal_assistant"} else args
        print(f"[ORI] 🔧 {name}  {safe_args}")
        lowered_name = str(name or "").lower()
        if any(token in lowered_name for token in ("search", "news", "weather", "flight", "research", "browse")):
            activity_state, activity_label = "SEARCHING", "Searching available sources"
        elif any(token in lowered_name for token in ("file", "document", "upload", "download", "read_pdf", "process_document")):
            activity_state, activity_label = "READING FILE", "Working with a file or document"
        elif any(token in lowered_name for token in ("screen", "camera", "vision", "screenshot")):
            activity_state, activity_label = "ANALYZING SCREEN", "Analyzing the requested view"
        else:
            activity_state, activity_label = "EXECUTING", "Executing a desktop action"
        _is_non_blocking = self._behavior_for_tool(name) == "NON_BLOCKING"
        if not _is_non_blocking:
            self.ui.set_state(activity_state)
        self.ui.write_log(f"SYS: {activity_label} — {name}")
        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = (
            f"Tool '{name}' did not produce a result. "
            "The outcome is unverified; do not report the action as successful."
        )

        try:
            if name == "recall_memory":
                # Local file search: no network, no second model. Kept out of
                # the executor deliberately — it is a dictionary scan over a few
                # hundred short strings, and a thread hop would cost more than
                # the work itself.
                result = search_memory(args.get("query", ""), limit=8)

            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    result = ("Things I can undo, most recent first:\n"
                              + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                              ) if items else "I have not changed anything I can undo yet."
                else:
                    result = await loop.run_in_executor(self._tool_executor, undo_stack.undo_last)

            elif name == "start_screen_watch":
                result = await self._start_screen_watch()
                if self._screen_watch_enabled:
                    # Keep the SCREEN indicator on beyond the lifetime of this tool call.
                    access.discard("screen")

            elif name == "stop_screen_watch":
                result = await self._stop_screen_watch()

            elif name == "screen_process":
                import time as _t_mod
                _now = _t_mod.monotonic()
                _cooldown = 4.0  # seconds — covers echo window after speaking ends
                if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - self._vision_last_time))
                    print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
                    result = "Vision is still processing the previous request. I will not call this again."
                else:
                    self._vision_busy      = True
                    self._vision_last_time = _now
                    angle     = args.get("angle", "screen").lower()
                    user_text = args.get("text", "What do you see?")
                    if angle == "camera":
                        img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                        self.ui.start_camera_stream()
                        self._vision_cam_active = True
                        print(f"[Vision] 📷 Camera: {len(img_b):,} bytes")
                        _stall = "camera"
                    else:
                        img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                        print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                        _stall = "screen"
                    self._pending_vision = (img_b, mime_t, user_text, angle)
                    self._pending_vision_access = "camera" if angle == "camera" else "screen"
                    # Keep the indicator active until the image has actually been
                    # sent to Gemini; webcam preview stays active until auto-close.
                    access.discard(self._pending_vision_access)
                    # The image is attached to this same exchange, so there is
                    # nothing to stall for and nothing to announce. Asking for an
                    # acknowledgement here is what produced two spoken answers —
                    # the model filled that turn by answering the question from
                    # imagination, then answered it again once it could see.
                    result = (
                        f"[VISION_ACTIVE] {_stall.capitalize()} captured and attached to this "
                        f"same exchange. Do not acknowledge and do not answer yet — the image "
                        f"is arriving with this result. Reply once, from what you actually see "
                        f"in it."
                    )

            elif name == "close_camera":
                self.ui.stop_camera_stream()
                self.ui.set_access_indicator("camera", False)
                self._pending_vision_access = None
                result = "Camera closed."

            elif name == "system_status":
                r = await loop.run_in_executor(self._tool_executor, get_system_status)
                result = str(r)

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic  = args.get("topic", "").strip()
                if action == "add" and topic:
                    result = await loop.run_in_executor(self._tool_executor, add_monitor, topic)
                elif action == "remove" and topic:
                    result = await loop.run_in_executor(self._tool_executor, remove_monitor, topic)
                elif action == "list":
                    topics = await loop.run_in_executor(self._tool_executor, list_monitors)
                    result = ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
                else:
                    result = "Specify action (add/remove/list) and a topic."

            elif name == "shutdown_jarvis":
                self.ui.write_log("SYS: Shutdown requested.")
                async def _do_shutdown():
                    await self._save_session_summary()
                    if self.session:
                        try:
                            await self._send_client_content(
                                turns={"role": "user", "parts": [{"text": "Say a brief natural goodbye to the user."}]},
                                turn_complete=True,
                            )
                        except Exception:
                            pass
                    await asyncio.sleep(1.5)
                    import os as _os
                    _os._exit(0)
                asyncio.create_task(_do_shutdown())

            elif self._action_registry.has(name):
                # file_processor: fall back to the currently-uploaded file when none is given
                if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                _ctx = {"player": self.ui, "speak": self._report_tool_progress,
                        "response": None, "session_memory": None}
                r = await loop.run_in_executor(self._tool_executor, lambda: self._action_registry.run(name, args, _ctx))
                result = r
                # web_search: mirror results to the on-screen content panel
                if (name == "web_search" and r
                        and not r.startswith("No results")
                        and not r.startswith("Search failed")):
                    _mode  = args.get("mode", "search")
                    _query = args.get("query") or ", ".join(args.get("items", []))
                    _label = f"{_mode.upper()} — {_query[:38]}" if _query else _mode.upper()
                    self.ui.show_content(_label, r)

            else:
                if self._plugin_registry.has(name):
                    r = await loop.run_in_executor(
                        self._tool_executor,
                        lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                    )
                    result = r
                else:
                    result = f"Unknown tool: {name}"

        except asyncio.CancelledError:
            if name == "desktop_pilot":
                request_cancel_current_action()
            raise
        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        if not _is_non_blocking:
            self.ui.set_state("THINKING")
        preview = "[private]" if name in {"desktop_pilot", "personal_assistant"} else str(result)[:80]
        print(f"[ORI] 📤 {name} → {preview}")

        # A tool that declared itself NON_BLOCKING also says when its answer may
        # re-enter the conversation. Without this the model finishes whatever it
        # was saying and then reads the result out on top of it — which, for
        # something like a phone call already ringing, is exactly the noise the
        # non-blocking call was meant to avoid. Tools that declared nothing get
        # the API default and behave as they always have.
        _sched = self._scheduling_for_tool(name)
        return types.FunctionResponse(
            id=fc.id, name=name,
            response=function_response_payload(result, _sched),
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            # Gemini 3.x Live rejects the old realtime_input.media_chunks field
            # (what `media=...` maps to) and closes the socket with a 1007. Send
            # mic / phone PCM through the new `audio` field instead. Queue items
            # are {"data": <bytes>, "mime_type": <str>} from _listen_audio and
            # the phone relay.
            await self._send_realtime_input(
                audio=types.Blob(
                    data=msg["data"],
                    mime_type=msg.get("mime_type", "audio/pcm"),
                )
            )

    def _queue_live_mic_audio(self, data: bytes) -> None:
        """Queue microphone PCM in order; never trim normal speech under load."""
        queue = self.out_queue
        if queue is None:
            return
        item = {"data": data, "mime_type": "audio/pcm"}
        try:
            queue.put_nowait(item)
            return
        except asyncio.QueueFull:
            pass

        # The queue is sized for many seconds of audio. Only if the network has
        # stopped accepting input long enough to fill it do we discard one oldest
        # frame as a last-resort recovery measure.
        try:
            queue.get_nowait()
            queue.put_nowait(item)
        except (asyncio.QueueEmpty, asyncio.QueueFull):
            pass
        self._mic_queue_drops += 1
        now = time.monotonic()
        if now - self._last_mic_queue_warning >= 15.0:
            self._last_mic_queue_warning = now
            self.ui.write_log(
                "SYS: Microphone network buffer reached its safety limit; one oldest audio frame was discarded."
            )

    async def _listen_audio(self):
        print("[ORI] 🎤 Mic started")
        loop = asyncio.get_event_loop()
        from core.voice_input import VoiceStream
        if self._voice_stream is not None:
            self._voice_stream.closed.set()
        queue_owner = self.out_queue

        def active():
            return (self.out_queue is queue_owner and not self.ui.muted and not self._phone_active
                    and (not self._wake_enabled or self._awake)
                    and (not self._ptt_enabled or self._ptt_held))

        def enqueue(block):
            if active():
                self._queue_live_mic_audio(block)

        stream = self._voice_stream = VoiceStream(
            lambda block: loop.call_soon_threadsafe(enqueue, block),
            self.ui.write_log, active)
        last_input_status_log = [0.0]
        last_input_meter_update = [0.0]

        def callback(indata, frames, time_info, status):
            # Sounddevice reports input overflows when the callback cannot keep
            # up with the device. Throttle warnings so they remain useful rather
            # than flooding the user's activity log.
            if status:
                now = time.monotonic()
                if now - last_input_status_log[0] >= 15.0:
                    last_input_status_log[0] = now
                    detail = str(status).strip()[:180]
                    if detail:
                        loop.call_soon_threadsafe(
                            self.ui.write_log,
                            f"SYS: Microphone stream warning: {detail}. Audio transcription may be affected.",
                        )
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking

            # The waveform measures actual microphone PCM even while ORI is
            # waiting for its wake phrase. Never let the quiet PC mic overwrite
            # the real output envelope while ORI is speaking.
            if not jarvis_speaking:
                # The input HUD is visual feedback, not part of the audio path.
                # 10 updates/second are smooth enough and keep FFT + dashboard
                # work from eating CPU on low-power machines.
                meter_now = time.monotonic()
                if meter_now - last_input_meter_update[0] >= 0.10:
                    last_input_meter_update[0] = meter_now
                    try:
                        is_open = not self.ui.muted and not self._phone_active
                        input_level = _pcm_level(indata) if is_open else 0.0
                        input_spectrum = _pcm_spectrum(indata, SEND_SAMPLE_RATE) if is_open else [0.0] * 64
                        self.ui.set_audio_level(input_level)
                        self.ui.set_audio_spectrum(input_spectrum, "input")
                        dashboard = self._dashboard
                        if dashboard is not None:
                            loop.call_soon_threadsafe(
                                lambda level=input_level, bands=input_spectrum, dash=dashboard: asyncio.create_task(
                                    dash.broadcast({"type": "audio_level", "source": "input", "level": level, "spectrum": bands}, remember=False)
                                )
                            )
                    except Exception:
                        pass

            # ── Wake-word gate ───────────────────────────────────────────────
            # While asleep, the mic audio NEVER goes to Gemini (nothing is
            # streamed, so ORI can't respond to speech not addressed to it and
            # nothing leaves the machine). Frames are instead handed to the local
            # detector, which runs its model in ITS OWN thread — the cost here is
            # only a queue push, so the audio path is never slowed. When wake word
            # is off (default) or we're awake, this is a single boolean check.
            if self._wake_enabled and not self._awake:
                det = self._wake_detector
                if det is not None:
                    det.feed(indata)
                return
            # ── Barge-in ─────────────────────────────────────────────────────
            # While ORI talks the mic is not streamed, but it is still worth
            # listening to locally: if the user starts speaking, cut the answer
            # short the way a person would stop when interrupted.
            #
            # The whole difficulty is echo — on speakers the mic hears ORI.
            # So the test is not "is the mic loud" but "is the mic louder than
            # the echo of what we are playing right now", sustained long enough
            # that a cough or a keystroke cannot trigger it.
            if jarvis_speaking or self._active_tool_running:
                if not self._voice_interrupt_enabled:
                    self._barge_audio_buffer.clear()
                    self._tool_voice_buffer.clear()
                    return
                # When ORI is speaking, WebRTC VAD must agree with EchoGuard's
                # speaker-echo subtraction. During a long-running desktop action
                # with no ORI output, sustained WebRTC VAD speech is enough. This
                # rejects short noises and avoids waiting for a 1,000-word action
                # to finish before accepting an explicit spoken interruption.
                try:
                    raw = indata.tobytes()
                    vad_voice = self._voice_gate.is_speech(raw, SEND_SAMPLE_RATE)
                    confirmed = False
                    buffered: list[bytes] = []
                    if jarvis_speaking:
                        echo_voice = self._echo.is_user_speech(
                            indata, SEND_SAMPLE_RATE, _pcm_level(indata)
                        )
                        if vad_voice and echo_voice:
                            self._barge_audio_buffer.append(raw)
                        else:
                            self._barge_audio_buffer.clear()
                            if not vad_voice:
                                self._echo.reset_candidate()
                        confirmed = bool(
                            vad_voice and echo_voice
                            and getattr(self._echo, "_run", 0) >= self._echo.required_blocks
                            and len(self._barge_audio_buffer) >= 3
                        )
                        if confirmed:
                            buffered = list(self._barge_audio_buffer)
                            self._barge_audio_buffer.clear()
                    else:
                        if vad_voice:
                            self._tool_voice_buffer.append(raw)
                            self._action_voice_run += 1
                        else:
                            self._tool_voice_buffer.clear()
                            self._action_voice_run = 0
                        confirmed = self._action_voice_run >= 4 and len(self._tool_voice_buffer) >= 4
                        if confirmed:
                            buffered = list(self._tool_voice_buffer)
                            self._tool_voice_buffer.clear()
                            self._action_voice_run = 0

                    now = time.monotonic()
                    if confirmed:
                        with self._barge_in_lock:
                            if (not self._barge_in_triggered
                                    and now - self._barge_in_last > 1.2):
                                self._barge_in_triggered = True
                                self._barge_in_last = now
                                loop.call_soon_threadsafe(
                                    self._accept_voice_barge_in, buffered
                                )
                except Exception:
                    self._barge_audio_buffer.clear()
                    self._tool_voice_buffer.clear()
                    self._action_voice_run = 0
                return

            # ── Echo tail ────────────────────────────────────────────────────
            # The speaking flag has dropped but the speakers have not finished.
            # Sending this to the model is how an assistant hears itself, decides
            # it was addressed, and answers its own last sentence. The microphone
            # stays OPEN — the guard only drops blocks that are our own voice, so
            # replying the instant it stops still works.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            indata, SEND_SAMPLE_RATE, _pcm_level(indata)):
                        return
                    self._tail_until = 0.0      # a real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            if self._ptt_enabled and not self._ptt_held:
                return
            
            if not self.ui.muted and not self._phone_active:
                data = indata.tobytes()
                stream.push(data)

        def _open_mic(dev):
            return sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=dev,
                callback=callback,
            )

        # Resolve the selected microphone once. If it vanishes later, retry it
        # and fall back to the Windows default without tearing down Live.
        _mic_name = get_input_device()
        _mic_dev = audio_devices.resolve(_mic_name, "input")
        if _mic_dev is not None:
            print(f"[ORI] 🎤 Input device: {_mic_name}")
        retry_delay = 1.0
        while True:
            try:
                try:
                    _mic_stream = _open_mic(_mic_dev)
                except Exception as _e:
                    if _mic_dev is None:
                        raise
                    print(f"[ORI] ⚠️ Mic '{_mic_name}' failed: {_e} — using default")
                    self.ui.write_log(
                        f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                    )
                    _mic_stream = _open_mic(None)

                with _mic_stream:
                    print("[ORI] 🎤 Mic stream open")
                    self.ui.set_access_indicator("mic", not self.ui.muted)
                    retry_delay = 1.0
                    while True:
                        await asyncio.sleep(0.25)
                        if not _mic_stream.active:
                            raise RuntimeError("Microphone stream stopped unexpectedly.")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.ui.set_access_indicator("mic", False)
                now = time.monotonic()
                if now - last_input_status_log[0] >= 10.0:
                    last_input_status_log[0] = now
                    self.ui.write_log(
                        f"SYS: Microphone disconnected or stopped ({type(exc).__name__}). Retrying…"
                    )
                # Discard stale user audio so it is never sent seconds late.
                if self.out_queue is not None:
                    while not self.out_queue.empty():
                        try:
                            self.out_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                await asyncio.sleep(retry_delay)
                retry_delay = min(10.0, retry_delay * 2.0)

    async def _flush_pending_vision(self) -> bool:
        """Send a captured frame immediately after its tool response.

        The frame is already in hand by the time `screen_process` returns — the
        capture happened inside the tool call. The old flow still made the model
        speak a turn first and only injected the image on that turn's
        turn_complete, which cost a whole extra round trip AND produced two
        spoken answers: one improvised without the picture, then the real one.
        Sending it here means the model has the tool result and the image before
        it generates anything, so the user gets one answer, sooner.
        """
        if not (self._pending_vision and self.session):
            return False

        import base64 as _b64
        img_b, mime_t, question, angle = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        print(f"[Vision] 📤 {len(img_b):,} bytes (angle={angle}) → main session")

        # Label source images so the model can distinguish webcam frames from
        # screen captures without inferring the source from visual content.
        src = ("[IMAGE SOURCE: WEBCAM]" if angle == "camera"
               else "[IMAGE SOURCE: SCREEN CAPTURE]")
        await self._send_client_content(
            turns={"role": "user", "parts": [
                {"inline_data": {"mime_type": mime_t, "data": b64}},
                {"text": f"{src}\n\n{question}"},
            ]},
            turn_complete=True,
        )

        if angle != "camera":
            self.ui.set_access_indicator("screen", False)
            self._pending_vision_access = None

        if self._vision_cam_active:
            # Camera: stay busy until ORI has finished speaking the answer,
            # then close the preview.
            self._vision_cam_active    = False
            self._vision_close_pending = True
        else:
            self._vision_busy = False
        return True

    async def _queue_audio_output(self, audio_bytes: bytes, generation: int) -> bool:
        """Queue every speech sample in order, applying backpressure instead of clipping words."""
        queue = self.audio_in_queue
        if queue is None or not audio_bytes:
            return True
        return await enqueue_audio_bytes(
            queue,
            audio_bytes,
            chunk_bytes=2400,  # about 50 ms of mono 24 kHz int16 PCM
            is_current=lambda: self._audio_generation == generation,
        )

    async def _receive_audio(self):
        print("[ORI] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    # ── Session resumption ───────────────────────────────────
                    # The server sends this periodically. `resumable` goes false
                    # while a turn is mid-flight — replaying a handle from that
                    # moment is what the flag exists to prevent — so only
                    # resumable handles are kept. This is three lines and it is
                    # the entire fix for "every reconnect forgets everything".
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[ORI] 🔗 Session resumption armed")
                            self._resume_handle = _sru.new_handle

                    if response.server_content:
                        sc = response.server_content

                        # Gemini can interrupt a spoken turn when the user starts
                        # talking. Flush every not-yet-played sample immediately;
                        # otherwise old output continues over the new response and
                        # sounds doubled or chopped. The server event may itself
                        # contain the final stale audio part, so it is not enqueued.
                        if getattr(sc, "interrupted", False):
                            self._audio_generation += 1
                            self._drain_audio_output_queue()
                            out_buf.clear()

                        if not self._interrupted and not getattr(sc, "interrupted", False):
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            generation = self._audio_generation
                            for audio_part in extract_audio_parts(sc):
                                if not await self._queue_audio_output(audio_part, generation):
                                    break

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            if txt:
                                append_transcript_fragment(out_buf, txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                append_transcript_fragment(in_buf, txt)
                                self._last_user_speech = time.monotonic()

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # If this turn_complete ends an interrupted response, clear the
                            # flag and skip all further processing for that turn.
                            if self._interrupted:
                                self._interrupted = False
                                in_buf  = []
                                out_buf = []
                                continue

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self._last_out_logged = ""   # new exchange
                                self.ui.write_log(f"You: {full_in}")
                                companion.log_turn("user", full_in)
                                self._append_session_log(f"User: {full_in}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            # Second line of defence: even if a repeat slips
                            # into a *fresh* buffer after a flush, never log the
                            # same answer (or a tail of it) twice in a row.
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                self.ui.write_log(f"{self._asst_name}: {full_out}")
                                companion.log_turn("assistant", full_out)
                                self._append_session_log(f"{self._asst_name}: {full_out}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "ori",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            out_buf = []

                            if self._vision_close_pending:
                                # This turn_complete IS the vision answer — close camera + release busy flag
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                    self.ui.set_access_indicator("camera", False)
                                    self._pending_vision_access = None
                                asyncio.create_task(_cam_close())

                    if response.tool_call:
                        blocking_responses = []
                        call_session = self.session
                        calls = response.tool_call.function_calls
                        mixed_pilot = len(calls) > 1 and any(c.name == "desktop_pilot" for c in calls)
                        for fc in calls:
                            if mixed_pilot:
                                blocking_responses.append(types.FunctionResponse(
                                    id=fc.id, name=fc.name,
                                    response={"result": "No action taken. Request Pilot alone in its own turn."},
                                ))
                                continue
                            print(f"[ORI] 📞 {fc.name}")
                            if self._behavior_for_tool(fc.name) == "NON_BLOCKING":
                                group = self._tool_task_group
                                if group is not None:
                                    group.create_task(
                                        self._complete_background_tool_call(fc, call_session),
                                        name=f"ori-tool-{fc.name}",
                                    )
                                    continue
                            blocking_responses.append(await self._execute_tool(fc))
                        if blocking_responses:
                            await self._send_tool_response(
                                blocking_responses, session=call_session
                            )
                            await self._flush_pending_vision()
        except Exception as e:
            print(f"[ORI] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[ORI] 🔊 Play started")
        voice_leveler = VoiceLeveler(sample_rate=RECEIVE_SAMPLE_RATE)

        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output")
        if _spk_dev is not None:
            print(f"[ORI] 🔊 Output device: {_spk_name}")

        def _open_spk(dev):
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=dev,
            )
            st.start()
            return st

        try:
            stream = _open_spk(_spk_dev)
        except Exception as _e:
            # A chosen output that the host API accepts by name but refuses to
            # open (exclusive mode, wrong sample rate, device asleep) must not
            # cost the user their voice. Fall back to the default and say so.
            if _spk_dev is None:
                raise
            print(f"[ORI] ⚠️  Output device '{_spk_name}' failed: {_e} — using default")
            self.ui.write_log(f"SYS: Speaker '{_spk_name}' unavailable — using system default.")
            stream = _open_spk(None)

        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            lat = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < lat < 1.0:
                self._out_latency = lat
            print(f"[ORI] Output latency {self._out_latency*1000:.0f} ms; "
                  f"echo protection {(self._out_latency + _TAIL_MARGIN)*1000:.0f} ms")
        except Exception:
            pass

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self.ui.set_access_indicator("speaker", False)
                        self._turn_done_event.clear()
                        self._audio_output_primed = False
                    continue

                self.set_speaking(True)
                self.ui.set_access_indicator("speaker", True)

                # Give the Live stream a small, bounded jitter buffer. Its PCM
                # arrives in ~50 ms slices; writing each immediately available
                # slice on its own can leave the speaker with gaps between writes.
                # Prime to ~200 ms once per response, then collect shorter batches
                # while the previous write is being consumed by the device.
                max_wait = 0.18 if not self._audio_output_primed else 0.07
                if self._turn_done_event and self._turn_done_event.is_set():
                    max_wait = 0.0
                batch = await collect_audio_batch(
                    self.audio_in_queue,
                    chunk,
                    target_bytes=9600,
                    max_wait_seconds=max_wait,
                )
                self._audio_output_primed = True
                # Stabilise speech loudness with a bounded, stateful leveler.
                # Echo cancellation observes the exact processed PCM sent to speakers.
                batch = voice_leveler.process(batch)

                # Feed the same waveform from the actual PCM being sent to speakers.
                # The HUD uses a loudness envelope to animate the signal waveform.
                try:
                    pcm = np.frombuffer(bytes(batch), dtype=np.int16)
                    lvl = _pcm_level(pcm)
                    bands = _pcm_spectrum(pcm, RECEIVE_SAMPLE_RATE)
                    self.ui.set_audio_level(lvl)
                    self.ui.set_audio_spectrum(bands, "output")
                    self._out_level = lvl
                    if self._dashboard:
                        asyncio.create_task(self._dashboard.broadcast(
                            {"type": "audio_level", "source": "output", "level": lvl, "spectrum": bands},
                            remember=False,
                        ))
                    self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                except Exception:
                    pass

                try:
                    await asyncio.get_running_loop().run_in_executor(self._audio_executor, stream.write, batch)
                except sd.PortAudioError as exc:
                    now = time.monotonic()
                    detail = str(exc)
                    if now - self._last_audio_warning >= 15.0:
                        self._last_audio_warning = now
                        self.ui.write_log(
                            f"SYS: Speaker output reported an audio-buffer/device error: {detail[:180]}"
                        )
                    if "underflow" in detail.lower() or getattr(exc, "code", None) == -9980:
                        # The previous path discarded the current speech batch.
                        # Reopen the endpoint and retry this batch once instead.
                        try:
                            stream.stop()
                            stream.close()
                        except Exception:
                            pass
                        try:
                            stream = _open_spk(_spk_dev)
                            await asyncio.get_running_loop().run_in_executor(
                                self._audio_executor, stream.write, batch
                            )
                        except Exception:
                            try:
                                stream = _open_spk(None)
                                await asyncio.get_running_loop().run_in_executor(
                                    self._audio_executor, stream.write, batch
                                )
                            except Exception as fallback_exc:
                                self.ui.write_log(
                                    f"SYS: Speaker recovery could not replay one audio batch: "
                                    f"{type(fallback_exc).__name__}. Continuing with the next chunk."
                                )
                        continue
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
                    try:
                        stream = _open_spk(_spk_dev)
                    except Exception:
                        stream = _open_spk(None)
                    await asyncio.get_running_loop().run_in_executor(self._audio_executor, stream.write, batch)
                except (RuntimeError, asyncio.CancelledError):
                    break   # executor shutting down — exit cleanly
                except Exception as exc:
                    now = time.monotonic()
                    if now - self._last_audio_warning >= 15.0:
                        self._last_audio_warning = now
                        self.ui.write_log(
                            f"SYS: Speaker stream interrupted ({type(exc).__name__}). Reopening audio output…"
                        )
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
                    try:
                        stream = _open_spk(_spk_dev)
                    except Exception:
                        try:
                            stream = _open_spk(None)
                        except Exception as reopen_exc:
                            self.ui.write_log(
                                f"ERR: Speaker output could not restart ({type(reopen_exc).__name__})."
                            )
                            await asyncio.sleep(1.0)
                            break
        except Exception as e:
            print(f"[ORI] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            self.ui.set_access_indicator("speaker", False)
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    # ── Morning briefing ────────────────────────────────────────────────────────

    async def _send_startup_briefing(self) -> None:
        """
        Two-phase briefing optimized for speed:
          Phase 1 — instant greeting (no tools) → speech starts in <1s
          Phase 2 — news pre-fetched in a background thread while Phase 1 plays,
                    delivered as ready text (no Gemini tool-call round-trip) and
                    shown on the UI content panel. Waits for turn_complete event
                    instead of a fixed sleep so there is no unnecessary gap.
        """
        memory   = load_memory()
        identity = memory.get("identity", {})

        def _val(k: str) -> str:
            e = identity.get(k, {})
            return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

        lang = _val("language")
        name = _val("name")
        time_str = datetime.now().strftime("%H:%M")

        # Start fetching news immediately — runs in parallel while phase 1 plays
        loop = asyncio.get_event_loop()
        news_future = loop.run_in_executor(None, _fetch_news_sync, "top world news today")

        await asyncio.sleep(0.3)
        if not self.session:
            return

        # ── Phase 1: instant greeting ─────────────────────────────────────────
        # The briefing fires before the user has said anything, so the
        # remembered language is the only signal there is. It is a starting
        # point, not a setting: the moment they reply, their language wins.
        lang_clause = (f" Speak this greeting in {lang}, then follow the "
                       f"user's own language from their first reply onward."
                       if lang else "")
        name_clause = f" Address the user as {name}." if name else ""

        # Inject last session context if available — pop removes it so it's never repeated
        last = await asyncio.to_thread(pop_last_session)
        session_clause = ""
        if last:
            try:
                _delta = (datetime.now() - datetime.strptime(last["date"], "%Y-%m-%d")).days
                _when  = "earlier today" if _delta == 0 else ("yesterday" if _delta == 1 else f"{_delta} days ago")
            except Exception:
                _when = "last time"
            session_clause = (
                f" Also briefly and naturally mention that {_when}: {last['summary']}"
            )

        p1 = (
            f"Greet the user warmly, mention it is {time_str}, and say you are fetching today's news now.{session_clause} "
            f"Keep it to 2 short sentences max. Do not call any tools.{lang_clause}{name_clause}"
        )

        # Clear the turn-done event so we can wait for Phase 1 to finish
        if self._turn_done_event:
            self._turn_done_event.clear()

        await self._send_client_content(
            turns={"role": "user", "parts": [{"text": p1}]},
            turn_complete=True,
        )
        print("[ORI] Briefing phase 1 (greeting) sent.")

        # ── Phase 2: fire as soon as Phase 1 audio is done ───────────────────
        async def _deliver_news():
            try:
                lang_str = (f" Speak in {lang} unless the user has since "
                            f"spoken another language, in which case use theirs."
                            if lang else "")

                # Wait for news fetch (already running) and Phase 1 turn-complete
                # in parallel — whichever takes longer determines the wait time
                news_done   = asyncio.wrap_future(news_future)
                turn_waited = False
                if self._turn_done_event:
                    try:
                        await asyncio.wait_for(self._turn_done_event.wait(), timeout=6.0)
                        turn_waited = True
                    except asyncio.TimeoutError:
                        pass

                # Extra buffer: turn_complete fires when Gemini finishes *generating*
                # Phase 1, but audio may still be playing.  Waiting a beat here
                # prevents Phase 2 audio from arriving while Phase 1 is mid-sentence
                # (which sounds like a "repeated first response" to the user).
                if turn_waited:
                    await asyncio.sleep(0.8)
                else:
                    await asyncio.sleep(1.0)

                try:
                    news_text = await asyncio.wait_for(news_done, timeout=8.0)
                except Exception as e:
                    self.ui.write_log(f"SYS: News fetch timed out/failed: {e!r}")
                    news_text = ""

                if not self.session:
                    return

                failed = (not news_text) or news_text.startswith(
                    ("No news found", "Search failed", "Please provide")
                )
                if not failed:
                    # Show on UI content panel immediately
                    self.ui.show_content("NEWS — top world news today", news_text)

                    p2 = (
                        f"[BRIEFING] Here are today's top news headlines:\n{news_text}\n\n"
                        "Pick ONE headline, summarise it in one sentence, then say the full list "
                        f"is displayed on screen. Do not call any tools.{lang_str}"
                    )
                else:
                    self.ui.write_log(
                        f"SYS: News unavailable — backend returned: {news_text[:120]!r}"
                    )
                    p2 = (
                        "News headlines could not be fetched right now. "
                        f"Let the user know briefly.{lang_str}"
                    )

                await self._send_client_content(
                    turns={"role": "user", "parts": [{"text": p2}]},
                    turn_complete=True,
                )
                print("[ORI] Briefing phase 2 (news) sent.")
            except Exception as e:
                print(f"[Briefing] Phase 2 error: {e}")
                print(f"[ORI] Briefing phase 2 failed: {e}")
                self.ui.write_log("SYS: Could not fetch the news for the briefing.")

        asyncio.create_task(_deliver_news())

    # ── Session memory ──────────────────────────────────────────────────────────

    async def _save_session_summary(self) -> None:
        """Summarise the current session in 1-2 sentences and save to long_term.json."""
        log = self._session_log
        if len(log) < 3:          # need at least one exchange to be worth saving
            return
        self._session_log = []    # reset immediately so the next session starts clean

        memory = load_memory()
        lang_entry = memory.get("identity", {}).get("language", {})
        lang = (lang_entry.get("value", "") if isinstance(lang_entry, dict) else str(lang_entry)).strip()
        lang = lang or "English"

        convo = "\n".join(log[-40:])   # cap at last 40 turns to stay within token budget
        prompt = (
            f"Summarize this conversation in 1-2 sentences in {lang}. "
            "Focus on what the user accomplished or discussed. "
            "Output ONLY the summary text, nothing else:\n\n" + convo
        )
        try:
            from core import gemini
            summary = await asyncio.to_thread(
                gemini.text, prompt, gemini.SMART, None, 30_000,
            )
            if summary:
                save_session_summary(summary, lang)
        except Exception as e:
            print(f"[Memory] ⚠️ Session summary failed: {e}")

    # ── System monitor ──────────────────────────────────────────────────────────

    async def _run_system_monitor(self) -> None:
        """Background task: voice alerts when metrics exceed thresholds."""
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            # Don't interrupt an active conversation
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self._send_client_content(
                    turns={"role": "user", "parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[Monitor] ⚠️ Could not send alert: {e}")

    # ── Background monitor ──────────────────────────────────────────────────────

    async def _run_background_monitor(self) -> None:
        """Check user-configured topics once per day; speak alerts when new headlines appear."""
        await asyncio.sleep(300)          # wait 5 min after startup before first check
        while True:
            if self.session and self._awake:
                # Don't interrupt if user spoke recently or ORI is mid-sentence
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        memory = load_memory()
                        lang_e = memory.get("identity", {}).get("language", {})
                        lang   = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self._send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[ORI] Monitor alert sent.")
                            await asyncio.sleep(6)   # gap between consecutive alerts
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)     # check every 30 minutes

    # ── Proactive mode ──────────────────────────────────────────────────────────

    async def _run_proactive_mode(self) -> None:
        """
        Background task: periodically checks if the user has been silent long enough,
        then hands time + memory context to Gemini so it can decide what (if anything)
        to say proactively. No hardcoded rules — Gemini makes the call.
        """
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue

            self._proactive.mark_triggered()

            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.get_running_loop().run_in_executor(self._tool_executor, list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors or None,
                    recent_turns = recent_turns or None,
                )
                await self._send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print("[ORI] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    # ── Phone audio relay ────────────────────────────────────────────────────────

    async def _relay_phone_audio(self) -> None:
        """Forward phone mic PCM chunks from dashboard queue into the Gemini Live session."""
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # No audio for 1 s → phone mic inactive, give PC mic back
                self._phone_active = False
                continue
            if companion.settings().get("voice_filter"):
                # Do not bypass the PC speaker filter with raw remote microphone chunks.
                self._phone_active = False
                continue
            self._phone_active = True   # phone is streaming — silence PC mic
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    async def _process_phone_screen_requests(self) -> None:
        """Send a user-requested phone screen frame into the existing Gemini Live session."""
        if not self._dashboard:
            return
        queue = self._dashboard._phone_screen_queue
        while True:
            item = await queue.get()
            # Wait briefly for Live to reconnect rather than silently discarding a frame.
            for _ in range(100):
                if self.session:
                    break
                await asyncio.sleep(0.1)
            if not self.session:
                print("[Remote] Phone screen analysis deferred: Gemini Live session is not ready.")
                continue
            try:
                self.ui.set_access_indicator("screen", True)
                import base64 as _b64
                encoded = _b64.b64encode(item["data"]).decode("ascii")
                prompt = str(item.get("prompt") or "Describe the shared phone screen.")
                request_text = (
                    "[PHONE SCREEN SHARE — USER APPROVED]\n"
                    "The user explicitly shared a current frame of their own phone screen. "
                    "Analyze only what is visible in this image. Do not assume access to "
                    "other phone data or applications. Answer the user's request naturally.\n\n"
                    + prompt
                )
                await self._send_client_content(
                    turns={"role": "user", "parts": [
                        {"inline_data": {"mime_type": item.get("mime_type", "image/jpeg"), "data": encoded}},
                        {"text": request_text},
                    ]},
                    turn_complete=True,
                )
                self.ui.write_log("SYS: Shared phone screen sent to ORI for visual analysis.")
                print(f"[Remote] Phone screen frame sent to Gemini ({len(item['data']):,} bytes).")
            except Exception as exc:
                print(f"[Remote] Phone screen analysis failed: {type(exc).__name__}: {exc}")
                try:
                    await self._dashboard.broadcast({
                        "type": "sys",
                        "text": f"Phone screen analysis failed: {type(exc).__name__}.",
                    })
                except Exception:
                    pass
            finally:
                self.ui.set_access_indicator("screen", False)

    # ── dashboard command relay ─────────────────────────────────────────────

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue
                # Wait up to 8s for session to become ready after a wake
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    # A remote command is deliberate control and the phone user
                    # has no desktop WAKE button — so it wakes ORI if asleep.
                    if self._wake_enabled and not self._awake:
                        self.wake(reason="remote command")
                    await self._send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                else:
                    print(f"[Dashboard] Dropped command (no session): {text}")
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[Dashboard] Command error: {e}")
                await asyncio.sleep(0.5)

    # ── main loop ───────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Release dedicated worker pools on normal application exit."""
        if self._voice_stream:
            self._voice_stream.closed.set()
        for executor in (self._tool_executor, self._audio_executor):
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    async def run(self):
        self._loop = asyncio.get_event_loop()
        self._reconnect_event = asyncio.Event()
        self._tool_slots = asyncio.Semaphore(4)

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show = self.ui.show_confirm,
            hide = self.ui.hide_confirm,
            log  = self.ui.write_log,
        )
        set_trim_notifier(self.ui.write_log)

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

        # Start the phone dashboard before waiting for Gemini Live.  Yield the event
        # loop until Uvicorn has really bound its socket; never leave Settings with
        # a stale "Dashboard is starting" status.
        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(self._on_phone_connected)
            self._dashboard.set_wake_callback(lambda: self.wake(reason="remote phone"))
            self._dashboard.set_interrupt_callback(self.interrupt)
            self._dashboard.set_desktop_mute_callback(self.ui.set_muted_from_remote)
            self._dashboard.set_access_callback(self.ui.set_access_indicator)
            self._dashboard.set_status_callback(self.ui.update_remote_settings_status)
            asyncio.create_task(self._dashboard.serve(), name="ori-phone-dashboard")
            asyncio.create_task(self._process_dashboard_commands(), name="ori-phone-commands")
            for _ in range(100):  # up to 10 seconds for TLS + local bind
                if self._dashboard.is_running:
                    break
                error = str(getattr(self._dashboard, "_startup_error", "") or "")
                if error and not error.lower().startswith(("starting", "dashboard starting")):
                    break
                await asyncio.sleep(0.1)
            if self._dashboard.is_running:
                print(f"[Dashboard] Ready at {self._dashboard.get_url()}")
            else:
                detail = str(getattr(self._dashboard, "_startup_error", "") or "Dashboard did not report ready within 10 seconds.")
                print(f"[Dashboard] Not ready: {detail}")
                self.ui.update_remote_settings_status("", False, detail)
        except Exception as e:
            print(f"[Dashboard] Disabled: {type(e).__name__}: {e}")
            self._dashboard = None
            self.ui.update_remote_settings_status("", False, f"{type(e).__name__}: {e}")

        while True:
            try:
                print("[ORI] Connecting...")
                self.ui.set_state("THINKING")
                # Pick the rung to open the conversation on. A model resting
                # off a quota limit is skipped; the name is published back to
                # LIVE_MODEL so plugins follow whatever is actually in use.
                global LIVE_MODEL
                LIVE_MODEL = _gemini.live_model()
                live_model = LIVE_MODEL
                print(f"[ORI] Live model: {live_model}")

                _resumed_with = self._resume_handle is not None
                config = self._build_config()

                # Fresh client on every reconnect — avoids stale HTTP session state.
                # Gemini 3.8 Live uses the stable model ID with the v1beta Live API.
                # The async-tool policy is enabled only on compatible Live models.
                client = genai.Client(
                    api_key=_get_api_key(),
                    http_options={"api_version": "v1beta"}
                )

                async with (
                    client.aio.live.connect(model=live_model, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session          = session
                    self._tool_task_group = tg
                    self._tool_session    = session
                    self.audio_in_queue   = asyncio.Queue(maxsize=240)  # up to ~12 seconds; no normal speech chunk dropping
                    self.out_queue        = asyncio.Queue(maxsize=250)  # ~16 seconds of mic PCM before emergency overflow handling
                    self._turn_done_event = asyncio.Event()
                    self._audio_output_primed = False
                    self._audio_generation += 1

                    # Reset transient state that must not carry over from a previous session
                    self._pending_vision       = None
                    self._vision_cam_active    = False
                    self._vision_close_pending = False
                    self._vision_busy          = False
                    self._vision_last_time     = 0.0
                    self._interrupted          = False

                    print("[ORI] Connected.")
                    self.ui.set_access_indicator("network", True)
                    if _resumed_with:
                        # Say it plainly: the difference between "it reconnected"
                        # and "it reconnected and still knows what we were doing"
                        # is the whole point, and it is invisible otherwise.
                        self.ui.write_log("SYS: Reconnected — conversation restored.")

                    # Wake word: if enabled, come up ASLEEP (mic gated, silent)
                    # until the user says "Hey Jarvis" or taps wake in the UI.
                    if self._wake_enabled:
                        self._ensure_wake_detector()
                        self._awake = False
                        self.ui.set_state("SLEEPING")
                        self.ui.write_log("SYS: ORI online — sleeping. Say 'Hey Jarvis' to wake me.")
                    else:
                        self._awake = True
                        self.ui.set_state("LISTENING")
                        self.ui.write_log("SYS: ORI online.")

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    self._reconnect_event.clear()  # ignore requests from before this session
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._run_system_monitor())
                    tg.create_task(self._run_background_monitor())
                    tg.create_task(self._run_proactive_mode())
                    tg.create_task(self._run_sleep_watch())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())
                        tg.create_task(self._process_phone_screen_requests())

                    # Morning briefing — fires once per process launch (if enabled).
                    # Skipped in wake-word mode: it comes up asleep, and a briefing
                    # would mean talking while "asleep".
                    if not self._briefing_sent and get_brief_enabled() and self._awake:
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except KeyboardInterrupt:
                raise
            except SystemExit:
                raise
            except BaseException as e:
                # A dropped Live session must not leave a background screen watcher
                # capturing frames or blinking an access indicator after disconnect.
                self._screen_watch_enabled = False
                if self._screen_watch_task and not self._screen_watch_task.done():
                    self._screen_watch_task.cancel()
                self.ui.set_access_indicator("screen", False)
                self.ui.set_access_indicator("network", False)
                # Catches both Exception and BaseExceptionGroup (Python 3.11+
                # TaskGroup raises BaseExceptionGroup when tasks are cancelled
                # externally, which `except Exception` would miss, letting the
                # exception escape the while-loop and causing asyncio.run() to
                # start shutdown — resulting in "executor after shutdown" errors).
                # Voluntary reconnect (voice change) — not an error. Rebuild the
                # session immediately with no backoff and no scary logs.
                if _is_reconnect_signal(e):
                    print("[ORI] Voluntary reconnect requested.")
                    if not _keep_context_of(e):
                        # A deliberate clean slate (voice change) — drop the
                        # handle so the next connect really does start empty.
                        self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                # A resumption handle the server will not accept — expired, or
                # belonging to a session it has since dropped. Without this, the
                # same dead handle would be replayed on every retry and the
                # assistant would never come back at all: the feature meant to
                # survive a reconnect would be the thing preventing one. Drop it
                # once and let the next attempt start clean.
                if _resumed_with and (
                    "resum" in str(e).lower()
                    or "handle" in str(e).lower()
                    or "INVALID_ARGUMENT" in str(e)
                    or "NOT_FOUND" in str(e)
                ):
                    print("[ORI] 🔗 Resumption handle rejected — starting a fresh session")
                    self.ui.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                err_str = str(e)
                log_diagnostic(
                    f"Live session failure; reconnecting: {type(e).__name__}: {err_str}",
                    exc_info=(type(e), e, e.__traceback__),
                )
                print(f"[ORI] Error ({type(e).__name__}): {e}")
                traceback.print_exc()

                # Out of quota, or this model is not available to this key —
                # step down the ladder and reconnect straight away. This is the
                # difference between "ORI is quieter today" and "ORI does
                # not start today": one model means one daily limit, and the
                # limit always arrives mid-conversation.
                if _gemini.note_live_failure(live_model, err_str):
                    nxt = _gemini.live_model()
                    self.ui.write_log(
                        f"SYS: Switching to {nxt.split('/')[-1]} — the previous "
                        f"model is out of quota."
                        if nxt != live_model else
                        "SYS: Every live model is rate-limited — retrying.")
                    self._conn_backoff = 0 if nxt != live_model else 15
                    if nxt == live_model:
                        await asyncio.sleep(self._conn_backoff)
                    continue

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first, because they are the
                # newest fields and the cheapest to lose. Proactive audio is
                # tried again on the next pass if the error persists.
                if self._tuned_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                    or "realtime_input" in err_str.lower()
                    or "media_resolution" in err_str.lower()
                    or "thinking" in err_str.lower()
                ):
                    self._tuned_live = False
                    print("[ORI] Live tuning rejected — reconnecting without it.")
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain config.
                if self._enhanced_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "proactiv" in err_str.lower()
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                ):
                    self._enhanced_live = False
                    self.ui.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    continue

                # Invalid API key — stop hammering the API, prompt re-configuration
                if "API key not valid" in err_str or "1007" in err_str:
                    self.ui.write_log("ERR: API key invalid — please re-enter your key.")
                    self.ui.set_state("SLEEPING")
                    self.ui.prompt_reconfig()
                    while not self.ui._win._ready:
                        await asyncio.sleep(1)
                    print("[ORI] New API key saved — reconnecting...")
                    _conn_backoff = 3
                    continue

                # Network / timeout errors — log clearly and back off
                is_net_err = any(k in err_str for k in (
                    "TimeoutError", "timed out", "getaddrinfo", "CancelledError",
                    "ConnectionRefusedError", "OSError", "Cannot connect",
                ))
                if is_net_err:
                    _conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 60)
                    self._conn_backoff = _conn_backoff
                    self.ui.write_log(
                        f"NET: Connection failed — retrying in {_conn_backoff}s. "
                        "(a VPN may be required)"
                    )
                else:
                    self._conn_backoff = 3
            finally:
                self.session = None
                self._tool_task_group = None
                self._tool_session = None
                # Only save if there was a real conversation (≥3 turns)
                if len(self._session_log) >= 3:
                    asyncio.create_task(self._save_session_summary())

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

            delay = getattr(self, "_conn_backoff", 3)
            print(f"[ORI] Reconnecting in {delay}s...")
            await asyncio.sleep(delay)

def _ensure_first_run_config() -> None:
    """Create or safely migrate config metadata for the current ORI version."""
    if API_CONFIG_PATH.exists():
        try:
            data = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
            changed = False
            # Canonical product name is protected by the application; stale/custom labels are ignored.
            if data.get("assistant_name") != "ORI":
                data["assistant_name"] = "ORI"
                changed = True
            if data.get("product_version") != APP_VERSION:
                data["product_version"] = APP_VERSION
                changed = True
            if data.get("product_name") != "ORI":
                data["product_name"] = "ORI"
                changed = True
            if changed:
                API_CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            print(f"[ORI] Config migration skipped: {type(exc).__name__}: {exc}")
        return
    API_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    os_name = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        _platform.system(), "linux"
    )
    data = {
        "assistant_name": "ORI",
        "product_name": "ORI",
        "product_version": APP_VERSION,
        "assistant_mode": "cloud",
        "os_system": os_name,
        "preferred_language": "Auto detect",
        "conversation_style": "Natural & friendly",
        "metrics_display_mode": "both",
        "guest_mode": False,
        "onboarding_completed": False,
        "gemini_key_verified": False,
        "llm_provider": "ollama",
        "llm_url": "http://localhost:11434",
        "llm_model": "llama3.2",
        "tts_enabled": True,
        "tts_engine": "system",
        "tts_rate": 180,
        "wake_word_enabled": False,
        "push_to_talk_enabled": False,
        "voice_interrupt_enabled": True,
        "github_repository": "saamad705241-cyber/ORI-Desktop",
    }
    API_CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _selected_runtime_mode() -> str:
    # Only the new explicit switch enables local mode. Ignore legacy preview flags.
    return "local" if companion.settings().get("offline") else "cloud"


def _mark_update_startup_ready() -> None:
    """Acknowledge that the freshly installed GUI has reached its event loop."""
    prefix = "--ori-update-token="
    token = next(
        (arg[len(prefix):] for arg in sys.argv if arg.startswith(prefix)),
        "",
    )
    if not token or not re.fullmatch(r"[a-fA-F0-9]{32}", token):
        return
    try:
        ready = APP_DATA_DIR / "updates" / "startup" / f"{token}.ready"
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "version": APP_VERSION,
                    "executable": os.path.normcase(os.path.abspath(sys.executable)),
                    "ready_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[ORI] Update startup marker could not be written: {type(exc).__name__}: {exc}")


def _arm_exit_watchdog(grace_seconds: float) -> None:
    """Hard-exit if normal interpreter shutdown has not finished in time."""
    def _force_exit() -> None:
        time.sleep(max(1.0, float(grace_seconds)))
        log_diagnostic("Normal shutdown did not finish; forcing process exit.")
        os._exit(0)

    threading.Thread(target=_force_exit, name="ori-exit-watchdog", daemon=True).start()


def main():
    # Keep a durable local record of Python/thread failures and fatal native
    # exceptions. This is especially useful for Qt Multimedia driver crashes,
    # which may close the process without reaching the normal UI error handler.
    install_crash_diagnostics(APP_DATA_DIR / "logs")
    _ensure_first_run_config()
    ui = JarvisUI()  # The central HUD is a waveform-only audio signal display.
    if sys.platform == "win32":
        from core.pilot_panel import PilotPanel
        ui.pilot_panel = PilotPanel()

    ui.assistant_stop = threading.Event()
    ui._app.aboutToQuit.connect(ui.assistant_stop.set)

    def services():
        if companion.settings().get("daily"):
            today = datetime.now().date().isoformat()
            if companion.settings().get("last_brief") != today:
                try:
                    ui.show_content("ORI · MORNING BRIEF", companion.summary("brief"))
                    companion.save_settings(last_brief=today)
                except Exception:
                    ui.write_log("SYS: Morning brief unavailable.")
        companion.telegram_worker(ui.assistant_stop, ui.write_log)

    def runner():
        ui.wait_for_api_key()
        threading.Thread(target=services, daemon=True, name="ori-services").start()
        try:
            if _selected_runtime_mode() == "local":
                from core.local_runtime import LocalAssistantRuntime
                runtime = LocalAssistantRuntime(ui)
                runtime.start()
                return
            assistant = JarvisLive(ui)
            try:
                asyncio.run(assistant.run())
            finally:
                assistant.shutdown()
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")
        except Exception as exc:
            message = f"Startup failed: {type(exc).__name__}: {exc}"
            log_diagnostic(message, exc_info=sys.exc_info())
            print(message)
            ui.write_log("ERR: " + message)

    threading.Thread(target=runner, daemon=True, name="ori-runtime").start()
    startup_timer = threading.Timer(1.0, _mark_update_startup_ready)
    startup_timer.daemon = True
    startup_timer.start()
    ui.root.mainloop()
    # The window is closed. Do not let a lingering worker thread or a native
    # audio/media teardown keep a "ghost" ORI.exe alive: that blocks the
    # installer/updater, which must replace files ORI.exe has open.
    _arm_exit_watchdog(8.0)

if __name__ == "__main__":
    main()