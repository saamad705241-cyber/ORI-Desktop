import time
import subprocess
import platform
import shutil

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

_SYSTEM = platform.system()

_APP_ALIASES: dict[str, dict[str, str]] = {

    "chrome":             {"Windows": "chrome",                  "Darwin": "Google Chrome",        "Linux": "google-chrome"},
    "google chrome":      {"Windows": "chrome",                  "Darwin": "Google Chrome",        "Linux": "google-chrome"},
    "chatgpt":             {"Windows": "https://chatgpt.com",        "Darwin": "https://chatgpt.com",  "Linux": "https://chatgpt.com"},
    "chat gpt":           {"Windows": "https://chatgpt.com",        "Darwin": "https://chatgpt.com",  "Linux": "https://chatgpt.com"},
    "firefox":            {"Windows": "firefox",                 "Darwin": "Firefox",              "Linux": "firefox"},
    "edge":               {"Windows": "msedge",                  "Darwin": "Microsoft Edge",       "Linux": "microsoft-edge"},
    "brave":              {"Windows": "brave",                   "Darwin": "Brave Browser",        "Linux": "brave-browser"},
    "safari":             {"Windows": "msedge",                  "Darwin": "Safari",               "Linux": "firefox"},
    "opera":              {"Windows": "opera",                   "Darwin": "Opera",                "Linux": "opera"},
    "whatsapp":           {"Windows": "WhatsApp",                "Darwin": "WhatsApp",             "Linux": "whatsapp"},
    "telegram":           {"Windows": "Telegram",                "Darwin": "Telegram",             "Linux": "telegram"},
    "discord":            {"Windows": "Discord",                 "Darwin": "Discord",              "Linux": "discord"},
    "slack":              {"Windows": "Slack",                   "Darwin": "Slack",                "Linux": "slack"},
    "zoom":               {"Windows": "Zoom",                    "Darwin": "zoom.us",              "Linux": "zoom"},
    "teams":              {"Windows": "msteams",                 "Darwin": "Microsoft Teams",      "Linux": "teams"},
    "skype":              {"Windows": "skype",                   "Darwin": "Skype",                "Linux": "skype"},
    "signal":             {"Windows": "signal",                  "Darwin": "Signal",               "Linux": "signal"},
    "spotify":            {"Windows": "Spotify",                 "Darwin": "Spotify",              "Linux": "spotify"},
    "vlc":                {"Windows": "vlc",                     "Darwin": "VLC",                  "Linux": "vlc"},
    "netflix":            {"Windows": "Netflix",                 "Darwin": "Netflix",              "Linux": "firefox"},
    "vscode":             {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "visual studio code": {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "code":               {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "terminal":           {"Windows": "wt",                      "Darwin": "Terminal",             "Linux": "x-terminal-emulator"},
    "cmd":                {"Windows": "cmd.exe",                 "Darwin": "Terminal",             "Linux": "bash"},
    "powershell":         {"Windows": "powershell.exe",          "Darwin": "Terminal",             "Linux": "bash"},
    "postman":            {"Windows": "Postman",                 "Darwin": "Postman",              "Linux": "postman"},
    "git":                {"Windows": "git-bash",                "Darwin": "Terminal",             "Linux": "bash"},
    "figma":              {"Windows": "Figma",                   "Darwin": "Figma",                "Linux": "figma"},
    "blender":            {"Windows": "blender",                 "Darwin": "Blender",              "Linux": "blender"},
    "word":               {"Windows": "winword",                 "Darwin": "Microsoft Word",       "Linux": "libreoffice --writer"},
    "excel":              {"Windows": "excel",                   "Darwin": "Microsoft Excel",      "Linux": "libreoffice --calc"},
    "powerpoint":         {"Windows": "powerpnt",                "Darwin": "Microsoft PowerPoint", "Linux": "libreoffice --impress"},
    "libreoffice":        {"Windows": "soffice",                 "Darwin": "LibreOffice",          "Linux": "libreoffice"},
    "notepad":            {"Windows": "notepad.exe",             "Darwin": "TextEdit",             "Linux": "gedit"},
    "textedit":           {"Windows": "notepad.exe",             "Darwin": "TextEdit",             "Linux": "gedit"},
    "explorer":           {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "file explorer":      {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "finder":             {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "task manager":       {"Windows": "taskmgr.exe",             "Darwin": "Activity Monitor",     "Linux": "gnome-system-monitor"},
    "settings":           {"Windows": "ms-settings:",            "Darwin": "System Preferences",   "Linux": "gnome-control-center"},
    "calculator":         {"Windows": "calc.exe",                "Darwin": "Calculator",           "Linux": "gnome-calculator"},
    "paint":              {"Windows": "mspaint.exe",             "Darwin": "Preview",              "Linux": "gimp"},
    "instagram":          {"Windows": "Instagram",               "Darwin": "Instagram",            "Linux": "firefox"},
    "tiktok":             {"Windows": "TikTok",                  "Darwin": "TikTok",               "Linux": "firefox"},
    "notion":             {"Windows": "Notion",                  "Darwin": "Notion",               "Linux": "notion"},
    "obsidian":           {"Windows": "Obsidian",                "Darwin": "Obsidian",             "Linux": "obsidian"},
    "capcut":             {"Windows": "CapCut",                  "Darwin": "CapCut",               "Linux": "capcut"},
    "steam":              {"Windows": "steam",                   "Darwin": "Steam",                "Linux": "steam"},
    "epic":               {"Windows": "EpicGamesLauncher",       "Darwin": "Epic Games Launcher",  "Linux": "legendary"},
    "epic games":         {"Windows": "EpicGamesLauncher",       "Darwin": "Epic Games Launcher",  "Linux": "legendary"},
}


def _normalize(raw: str) -> str:
    key = raw.lower().strip()

    if key in _APP_ALIASES:
        return _APP_ALIASES[key].get(_SYSTEM, raw)

    for alias_key, os_map in _APP_ALIASES.items():
        if alias_key in key or key in alias_key:
            return os_map.get(_SYSTEM, raw)

    return raw  

_WINDOWS_PROCESS_ALIASES = {
    "notepad": {"notepad.exe"},
    "chrome": {"chrome.exe"},
    "msedge": {"msedge.exe"},
    "firefox": {"firefox.exe"},
    "brave": {"brave.exe"},
    "code": {"code.exe"},
    "spotify": {"spotify.exe"},
    "vlc": {"vlc.exe"},
    "discord": {"discord.exe"},
    "telegram": {"telegram.exe"},
    "whatsapp": {"whatsapp.exe"},
    "slack": {"slack.exe"},
    "zoom": {"zoom.exe"},
    "msteams": {"ms-teams.exe", "teams.exe"},
    "steam": {"steam.exe"},
    "explorer": {"explorer.exe"},
    "taskmgr": {"taskmgr.exe"},
    "calc": {"calculatorapp.exe", "calc.exe"},
    "mspaint": {"mspaint.exe"},
    "systemsettings": {"systemsettings.exe"},
}


def _windows_expected_process_names(app_name: str) -> set[str]:
    basename = app_name.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    stem = basename.rsplit(".", 1)[0]
    return set(_WINDOWS_PROCESS_ALIASES.get(stem, {basename if basename.endswith(".exe") else stem + ".exe"}))


def _windows_running_process_ids(app_name: str) -> set[int]:
    if not _PSUTIL:
        return set()
    expected = _windows_expected_process_names(app_name)
    found = set()
    try:
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                name = str(proc.info.get("name") or "").lower()
                if name in expected:
                    found.add(int(proc.info["pid"]))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, KeyError, TypeError, ValueError):
                continue
    except Exception:
        pass
    return found


def _windows_visible_process_ids() -> set[int]:
    """Collect PIDs that own visible, titled top-level Windows windows."""
    try:
        import win32gui
        import win32process
    except Exception:
        return set()

    found: set[int] = set()

    def collect(hwnd, _extra):
        try:
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd).strip():
                _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
                found.add(int(pid))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        return set()
    return found


def _windows_app_visible(app_name: str) -> bool:
    """Require a running process that owns a visible top-level window."""
    running = _windows_running_process_ids(app_name)
    visible = _windows_visible_process_ids()
    if running and visible:
        return bool(running & visible)

    # Best-effort title fallback for system apps and environments without pywin32.
    title_hints = {
        "ms-settings:": "Settings",
        "taskmgr.exe": "Task Manager",
        "notepad.exe": "Notepad",
        "calc.exe": "Calculator",
    }
    hint = title_hints.get(app_name.lower(), app_name.rsplit(".", 1)[0])
    try:
        import pygetwindow
        return any(
            hint.casefold() in str(window.title).casefold()
            and bool(getattr(window, "visible", True))
            for window in pygetwindow.getAllWindows()
        )
    except Exception:
        return False


def _wait_for_windows_app(app_name: str, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if _windows_app_visible(app_name):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def _windows_chrome_executable() -> str | None:
    """Find Chrome from common Windows install paths and the App Paths registry."""
    import os
    from pathlib import Path

    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    key = winreg.OpenKey(
                        hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
                        0, winreg.KEY_READ | view,
                    )
                    with key:
                        value, _kind = winreg.QueryValueEx(key, "")
                    if value and Path(value).is_file():
                        return str(value)
                except OSError:
                    continue
    except Exception:
        pass
    return None


def _launch_windows(app_name: str) -> bool:
    if app_name.lower().startswith(("https://", "http://")):
        try:
            import os
            os.startfile(app_name)
            return True
        except Exception as exc:
            print(f"[open_app] URL launch failed: {exc}")
            return False

    if app_name.lower() in {"chrome", "chrome.exe", "google chrome"}:
        chrome = _windows_chrome_executable()
        if chrome:
            try:
                subprocess.Popen(
                    [chrome], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                if _wait_for_windows_app("chrome.exe", timeout=12.0):
                    return True
            except Exception as exc:
                print(f"[open_app] Chrome path launch failed: {exc}")

    executable = shutil.which(app_name) or shutil.which(app_name.split(".")[0])
    if executable:
        try:
            subprocess.Popen(
                [executable],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return _wait_for_windows_app(app_name)
        except Exception as exc:
            print(f"[open_app] executable launch failed: {exc}")

    if ":" in app_name:
        try:
            import os
            os.startfile(app_name)  # Windows ShellExecute for URI/app protocols
            return _wait_for_windows_app(app_name)
        except Exception as exc:
            print(f"[open_app] URI/app launch failed: {exc}")

    try:
        import pyautogui
        pyautogui.PAUSE = 0.1
        pyautogui.press("win")
        time.sleep(0.7)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.9)
        pyautogui.press("enter")
        if _wait_for_windows_app(app_name, timeout=5.0):
            return True
    except Exception as exc:
        print(f"[open_app] Start Menu search failed: {exc}")

    return False


def _launch_macos(app_name: str) -> bool:

    try:
        result = subprocess.run(
            ["open", "-a", app_name],
            capture_output=True, timeout=8
        )
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["open", "-a", f"{app_name}.app"],
            capture_output=True, timeout=8
        )
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen(
                [binary],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        import pyautogui
        pyautogui.hotkey("command", "space")
        time.sleep(0.6)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.8)
        pyautogui.press("enter")
        time.sleep(1.5)
        return True
    except Exception as e:
        print(f"[open_app] Spotlight failed: {e}")

    return False


_LINUX_TERMINAL_FALLBACKS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]

def _launch_linux(app_name: str) -> bool:

    # terminal emulators: try common ones in order
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINAL_FALLBACKS:
            if shutil.which(term):
                try:
                    subprocess.Popen([term], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(1.0)
                    return True
                except Exception:
                    continue

    binary = (
        shutil.which(app_name) or
        shutil.which(app_name.lower()) or
        shutil.which(app_name.lower().replace(" ", "-")) or
        shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen(
                [binary],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        subprocess.run(
            ["xdg-open", app_name],
            capture_output=True, timeout=5
        )
        return True
    except Exception:
        pass

    for desktop_name in [
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ]:
        try:
            result = subprocess.run(
                ["gtk-launch", desktop_name],
                capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    return False


_OS_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin":  _launch_macos,
    "Linux":   _launch_linux,
}

def open_app(
    parameters=None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    app_name = (parameters or {}).get("app_name", "").strip()

    if not app_name:
        return "No application name provided."

    launcher = _OS_LAUNCHERS.get(_SYSTEM)
    if launcher is None:
        return f"Unsupported operating system: {_SYSTEM}"

    normalized = _normalize(app_name)
    print(f"[open_app] Launching: '{app_name}' → '{normalized}' ({_SYSTEM})")

    if player:
        player.write_log(f"[open_app] {app_name}")

    try:
        if launcher(normalized):
            return f"Opened {app_name}."
        if normalized.lower() != app_name.lower():
            if launcher(app_name):
                return f"Opened {app_name}."
        return (
            f"A launch request was sent for {app_name}, but ORI could not verify "
            "that a visible application window opened. It will not report this as success."
        )
    except Exception as e:
        print(f"[open_app] Error: {e}")
        return f"Failed to open {app_name}: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    "description": (
        "Opens an application, website or program on the computer. Always call this "
        "tool when asked to open or launch something, then report only the verified "
        "result. Use app_name='Chrome' to launch installed Google Chrome (searched "
        "by common Windows install paths and App Paths registry), and "
        "app_name='ChatGPT' to open https://chatgpt.com in the default browser. "
        "Do not interpret vague 'chat' as an app unless context clearly means ChatGPT."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": "Application or website to open, e.g. 'Chrome', 'ChatGPT', 'WhatsApp' or 'Spotify'. Use 'ChatGPT' for https://chatgpt.com."
            }
        },
        "required": [
            "app_name"
        ]
    },
    "handler": open_app,
}
