"""Local, opt-in shared notebook and chat store. No account credentials or raw audio."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta
from functools import lru_cache
from threading import RLock

from core.app_paths import get_app_data_dir
from core.pilot import SENSITIVE

_LOCK = RLock()
KINDS = ("user", "assistant", "note")


def root():
    path = get_app_data_dir() / "assistant"
    path.mkdir(parents=True, exist_ok=True)
    return path


@lru_cache(maxsize=1)
def settings():
    try:
        result = json.loads((root() / "preferences.json").read_text(encoding="utf8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**values):
    with _LOCK:
        target = root() / "preferences.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({**settings(), **values}, ensure_ascii=False), encoding="utf8")
        tmp.replace(target)
        settings.cache_clear()


def store_secret(name, value):
    import win32crypt
    path = root() / (name + ".bin")
    if value:
        encrypted = win32crypt.CryptProtectData(value.encode(), "ORI", None, None, None, 1)
        path.write_bytes(encrypted)
    else:
        path.unlink(missing_ok=True)


def secret(name):
    path = root() / (name + ".bin")
    if not path.is_file():
        return ""
    import win32crypt
    return win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1].decode()


def safe(text):
    return (isinstance(text, str) and 0 < len(text) <= 900 and bool(text.strip())
            and not SENSITIVE.search(text) and "\x00" not in text)


def _db():
    db = sqlite3.connect(root() / "journal.sqlite3", timeout=4)
    db.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, kind TEXT, text TEXT, source TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS tasks (title TEXT PRIMARY KEY, minutes INTEGER, priority INTEGER)")
    return db


def exchange(entries, source="phone", query=""):
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError("Invalid batch")
    rows = []
    for row in entries:
        if not isinstance(row, dict) or row.get("kind") not in KINDS or not isinstance(row.get("id"), str):
            raise ValueError("Invalid entry")
        uid = str(uuid.UUID(row["id"]))
        if safe(row.get("text")):
            rows.append((uid, row["kind"], row["text"], source))
    with closing(_db()) as db, db:
        db.executemany("INSERT OR IGNORE INTO entries VALUES (?,?,?,?)", rows)
        db.execute("DELETE FROM entries WHERE rowid NOT IN (SELECT rowid FROM entries ORDER BY rowid DESC LIMIT 500)")
        data = db.execute("SELECT id,kind,text,source FROM entries WHERE instr(lower(text),lower(?)) > 0 "
                          "ORDER BY rowid DESC LIMIT 100", (query[:120],)).fetchall()
        return [dict(zip(("id", "kind", "text", "source"), row)) for row in reversed(data)]


def record(kind, text):
    if not settings().get("sync") or not safe(text):
        return False
    exchange([{"id": str(uuid.uuid4()), "kind": kind, "text": text}], source="pc")
    return True


def log_turn(kind, text):
    # Logging must never interrupt live conversation.
    try:
        record(kind, text)
    except (OSError, sqlite3.Error, ValueError):
        pass


def clear_shared():
    with closing(_db()) as db, db:
        db.execute("DELETE FROM entries")


def plan(title="", minutes=30, priority=2, done=False, start=None):
    with closing(_db()) as db, db:
        if title:
            if not safe(title) or len(title) > 120:
                return "Use a short task name without secrets."
            if done:
                if not db.execute("DELETE FROM tasks WHERE title=?", (title,)).rowcount:
                    return "Task not found. The list is unchanged."
            else:
                if not 5 <= minutes <= 240 or not 1 <= priority <= 3:
                    return "Use 5–240 minutes and priority 1 (high) to 3."
                db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?)", (title, minutes, priority))
        tasks = db.execute("SELECT title,minutes FROM tasks ORDER BY priority, rowid LIMIT 20").fetchall()
    t = start or datetime.now().replace(second=0, microsecond=0)
    result = []
    for task, length in tasks:
        end = t + timedelta(minutes=length)
        result.append(f"{t:%a %H:%M}–{end:%H:%M}  {task}")
        t = end + timedelta(minutes=5)
    return "\n".join(result) or "No pending tasks."


def local_command(text):
    action, _, arg = text.partition(":")
    name = action.casefold().strip()
    arg = arg.strip()
    if name == "plan":
        return plan(arg)
    if name == "done" and arg:
        return plan(arg, done=True)
    if name == "note":
        return "Note added to sync." if record("note", arg) else "Enable sync first and use non-sensitive text."
    if name == "find" and arg:
        return search(arg)
    if name == "routine":
        return run_routine(arg)
    return None


def search(query):
    from memory.memory_manager import search_memory
    matches = exchange([], query=query) if settings().get("sync") else []
    lines = [f"[{r['source']}] {r['text']}" for r in matches[-8:]]
    return "\n".join([search_memory(query, limit=5), *lines])[:4000]


def routine_map(raw):
    mapping = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        name, _, actions = line.partition("=")
        steps = [x.strip().lower() for x in actions.split(",")]
        if (not name.strip() or len(name) > 60 or len(steps) > 6 or
                not set(steps) <= {"plan", "weather", "mail", "calendar", "time", "brief"}):
            raise ValueError("Use name = plan, weather, mail, calendar, time or brief")
        mapping[name.strip().casefold()] = steps
    return mapping


def run_routine(name):
    steps = routine_map(settings().get("routines", "")).get(name.casefold())
    if not steps:
        return "No routine found. Define one in Assistant settings."
    return "\n".join(summary(step) for step in steps)


def summary(kind):
    if kind == "brief":
        steps = ["time", "plan"]
        if not settings().get("offline"):
            steps.append("weather")
            if (root() / "google.bin").exists():
                steps += ["calendar", "mail"]
        return "\n".join(summary(step) for step in steps)
    if kind == "time":
        return datetime.now().strftime("%A, %d %B · %H:%M")
    if kind == "plan":
        return plan()
    if settings().get("offline"):
        return "Online services are disabled in offline mode."
    try:
        if kind == "weather":
            from actions.current_weather import current_weather_action
            return current_weather_action({})
        if kind in {"mail", "calendar"}:
            return google_read(kind)
    except Exception as exc:
        return f"{kind} unavailable ({type(exc).__name__}). Check Assistant settings."
    return "Unsupported summary."


SCOPES = ["https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/calendar.readonly"]


def connect_google(client_path):
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(client_path, SCOPES)
    credentials = flow.run_local_server(host="localhost", port=0, timeout_seconds=150,
                                        open_browser=True, prompt="consent")
    store_secret("google", credentials.to_json())


def google_read(kind):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import AuthorizedSession
    token = secret("google")
    if not token:
        return "Connect Google in Assistant settings to read this account."
    credentials = Credentials.from_authorized_user_info(json.loads(token), SCOPES)
    with AuthorizedSession(credentials) as session:
        def get(url, **params):
            response = session.get(url, params=params, timeout=10)
            response.raise_for_status()
            return response.json()
        if kind == "mail":
            base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
            messages = get(base, q="in:inbox is:unread", maxResults=5).get("messages", [])
            lines = []
            for message in messages:
                data = get(base + "/" + message["id"], format="metadata", metadataHeaders=["Subject", "From"])
                headers = {h["name"].lower(): h["value"] for h in data["payload"]["headers"]}
                lines.append(f"{headers.get('from','')[:70]} · {headers.get('subject','')[:140]}")
            empty = "No unread inbox messages."
        else:
            now = datetime.now().astimezone()
            events = get("https://www.googleapis.com/calendar/v3/calendars/primary/events",
                         timeMin=now.isoformat(), timeMax=(now+timedelta(days=1)).isoformat(),
                         orderBy="startTime", singleEvents="true", maxResults=10)
            lines = [str(e["start"].get("dateTime") or e["start"].get("date")) + " · " +
                     e.get("summary", "Event")[:120] for e in events.get("items", [])]
            empty = "No events in the next 24 hours."
        if credentials.token and secret("google") == token:
            store_secret("google", credentials.to_json())
        return "\n".join(lines) or empty


def telegram_worker(stop, notify):
    """Opt-in private chat relay. Incoming text is never passed to the desktop action registry."""
    import requests
    offset = None
    warned = False
    while not stop.wait(1):
        prefs = settings()
        if not prefs.get("telegram_enabled") or prefs.get("offline"):
            continue
        try:
            chat = str(prefs.get("telegram_chat", ""))
            token = secret("telegram")
            if not re.fullmatch(r"[1-9]\d{3,19}", chat) or not re.fullmatch(r"\d+:[\w-]{15,}", token):
                raise ValueError
            base = "https://api.telegram.org/bot" + token + "/"
            response = requests.post(base + "getUpdates", json={
                "offset": offset, "timeout": 12, "allowed_updates": ["message"]}, timeout=20)
            response.raise_for_status()
            for update in response.json()["result"]:
                offset = update["update_id"] + 1
                m = update.get("message", {})
                if (m.get("chat", {}).get("type") != "private" or str(m["chat"]["id"]) != chat
                        or str(m.get("from", {}).get("id")) != chat):
                    continue
                prompt = m.get("text", "").strip()
                if not safe(prompt) or prefs != settings() or stop.is_set():
                    continue
                if prompt == "/plan":
                    reply = plan()
                elif prompt.startswith("/ask "):
                    with requests.Session() as session:
                        session.trust_env = False
                        answer = session.post("http://127.0.0.1:11434/api/generate",
                            json={"model": prefs.get("model") or "llama3.2", "prompt": prompt[5:],
                                  "stream": False}, timeout=50, allow_redirects=False)
                        answer.raise_for_status()
                        reply = answer.json()["response"]
                else:
                    reply = "ORI · /plan for your schedule or /ask followed by a local AI question."
                if prefs == settings() and not stop.is_set():
                    requests.post(base + "sendMessage", json={"chat_id": chat, "text": reply[:3600]},
                                  timeout=12).raise_for_status()
            warned = False
        except Exception:
            if not warned:
                notify("SYS: Telegram is unavailable. Check the bot, private chat ID and local model.")
            warned = True
            stop.wait(15)
