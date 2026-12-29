"""Deterministic tests. No model key, desktop access or external network."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from actions import desktop_pilot as tool
from core import pilot
from core.action_loader import discover_actions
from core.pilot import Item, Run, Stop


class Panel:
    def __init__(self, deny=0):
        self.deny = deny
        self.requests = []
        self.finished = False

    def update_run(self, run, text, approved):
        if approved is None:
            return
        self.requests.append(text)
        if self.deny == len(self.requests):
            run.stopped.set()
        else:
            approved.set()

    def finish_run(self, run):
        self.finished = True


class Desktop:
    app = "example.exe"
    pos = (0, 0)
    changed = False
    esc = False
    identity = True

    def __init__(self):
        self.items = [Item("Button", "Next")]
        self.actions = []
        self.reads = 0

    def snapshot(self):
        self.reads += 1
        return list(self.items)

    def guard(self):
        if self.changed:
            raise Stop("Window changed.")

    def cursor(self):
        return self.pos

    def escape(self):
        return self.esc

    def same(self, a, b):
        return self.identity

    def apply(self, op, target, literal, check):
        check()
        self.actions.append((op, target.label, literal))

    def is_calculator(self):
        return self.app == "CalculatorApp.exe"


def session(*steps, panel=None, planner=None):
    seq = iter(steps)
    run = Run(Desktop(), panel or Panel(), lambda: False,
              planner or (lambda _: json.dumps({"action": next(seq), "id": 1})), "test")
    run.pause = lambda _: run.check()
    return run


def test_real_action_discovery_and_headless_failure(tmp_path, monkeypatch):
    path = Path(tool.__file__)
    (tmp_path / path.name).write_bytes(path.read_bytes())
    registry = discover_actions(tmp_path)
    decl, = registry.get_tool_declarations()
    assert decl["behavior"] == "BLOCKING"
    assert decl["name"] == "desktop_pilot"
    monkeypatch.setattr(tool, "sys", SimpleNamespace(platform="win32"))
    assert "approval panel" in registry.run("desktop_pilot", {"goal": "next"})
    assert "approval panel" not in registry.run("desktop_pilot", {"goal": "next", "confirmed": True})
    assert "non-sensitive" in registry.run("desktop_pilot", {"goal": "type password"})
    assert "non-sensitive" in registry.run("desktop_pilot", {"goal": "search", "literal": "OTP 1234"})


def test_parallel_run_rejected(monkeypatch):
    monkeypatch.setattr(tool, "sys", SimpleNamespace(platform="win32"))
    with tool._LOCK:
        assert "already busy" in tool.desktop_pilot({"goal": "next"}, SimpleNamespace(pilot_panel=Panel()))


@pytest.mark.parametrize("raw", [
    'click #1', '[]', '{}', '{"action":"click","id":0}', '{"action":"click","id":true}',
    '{"action":"click","id":-1}', '{"action":"click","id":2}',
    '{"action":"press","id":1}', '{"action":"click","id":1,"confirmed":true}',
    '{"action":"click","id":1}\n{"action":"click","id":1}',
])
def test_strict_decision(raw):
    with pytest.raises(Stop):
        pilot.decide(raw, [Item("Button", "Next")])


@pytest.mark.parametrize("label", ["Delete file", "Send", "Buy", "Post", "Confirm", "भेजें", "Sign in"])
def test_manual_actions_are_not_dispatched(label):
    run = session("click")
    run.desktop.items = [Item("Button", label)]
    assert "manual" in run.execute("next")
    assert not run.desktop.actions


def test_no_access_before_consent_or_after_denial():
    planner = MagicMock()
    run = session(panel=Panel(1), planner=planner)
    assert "Stopped by user" in run.execute("next")
    assert run.panel.finished and not run.desktop.reads and not planner.called
    run = session("click", panel=Panel(2))
    assert "Stopped by user" in run.execute("next")
    assert not run.desktop.actions and run.panel.finished


def test_approval_timeout(monkeypatch):
    run = session()
    run.panel.update_run = lambda *_: None
    monkeypatch.setattr(pilot, "APPROVAL_SECONDS", 0)
    assert "expired" in run.execute("next")
    assert run.desktop.reads == 0


@pytest.mark.parametrize("case", ["mouse", "window", "escape", "stale", "ambiguous", "identity", "cancel"])
def test_change_during_planning_stops_before_input(case):
    def planner(_):
        if case == "mouse":
            run.desktop.pos = (50, 0)
        elif case == "window":
            run.desktop.changed = True
        elif case == "escape":
            run.desktop.esc = True
        elif case == "cancel":
            run.cancelled = lambda: True
        elif case == "identity":
            run.desktop.identity = False
        elif case == "stale":
            run.desktop.items = [Item("Button", "Other")]
        else:
            run.desktop.items *= 2
        return '{"action":"click","id":1}'

    run = session(planner=planner)
    assert "stopped" in run.execute("next")
    assert run.panel.finished and not run.desktop.actions


def test_busy_planner_cannot_act_after_stop():
    release = threading.Event()

    def planner(_):
        run.stopped.set()
        release.wait(2)
        return '{"action":"click","id":1}'

    run = session(planner=planner)
    try:
        assert "Stopped by user" in run.execute("next")
    finally:
        release.set()
    assert not run.desktop.actions and run.panel.finished


def test_no_false_success_on_stale_result_or_repeated_step():
    run = session("done")
    assert "No new visible evidence" in run.execute("next")
    run = session("click", "done")
    assert "unverified" in run.execute("next")
    run = session("click", "click")
    assert "Repeated action" in run.execute("next")
    assert len(run.desktop.actions) == 1


def test_observation_checked_after_each_step():
    run = session("click", "click", "done")
    original = run.desktop.apply
    screens = iter([[Item("Button", "Continue")], [Item("Text", "Welcome")]])

    def apply(*args):
        original(*args)
        run.desktop.items = next(screens)

    run.desktop.apply = apply
    assert "Welcome" in run.execute("open welcome tab")
    assert len(run.panel.requests) == 3
    assert run.desktop.reads == 6
    assert [i[1] for i in run.desktop.actions] == ["Next", "Continue"]


def test_literal_only_confirmed_and_not_given_to_planner():
    planner = MagicMock(return_value='{"action":"fill","id":1}')
    run = session(planner=planner)
    run.desktop.items = [Item("Edit", "Search")]
    assert "verified" in run.execute("Fill the search field", "दिल्ली 2026")
    assert run.desktop.actions == [("fill", "Search", "दिल्ली 2026")]
    assert "दिल्ली" not in planner.call_args.args[0]
    assert "दिल्ली" in run.panel.requests[-1]


@pytest.mark.parametrize("expression,value,verified", [
    ("12 + 30", "42", True), ("7 × 8", "56", True), ("7 - 8", "−1", True),
    ("12+30", "142", False), ("12+30", "4.2", False),
])
def test_calculator_does_not_call_model_and_checks_display(expression, value, verified):
    planner = MagicMock()
    run = session(planner=planner)
    run.desktop.app = "CalculatorApp.exe"
    keys, _ = pilot.calculation(run.desktop.app, expression)
    run.desktop.items = [Item("Button", key, key) for key in set(keys)]
    run.desktop.items.append(Item("Text", "Display is " + value, "CalculatorResults"))
    result = run.execute(expression)
    assert ("Verified on" in result) is verified
    assert [a[1] for a in run.desktop.actions] == keys
    assert not planner.called and len(run.panel.requests) == 1


def test_ollama_request_is_local_and_never_redirected(monkeypatch):
    import requests
    client = MagicMock()
    client.post.return_value.status_code = 200
    client.post.return_value.json.return_value = {"message": {"content": "result"}}
    monkeypatch.setattr(requests, "Session", lambda: MagicMock(__enter__=lambda _: client))
    monkeypatch.setattr(tool, "_settings", lambda: {"llm_model": "mine", "gemini_api_key": "unused"})
    assert tool._ollama("sample") == "result"
    args, kwargs = client.post.call_args
    assert args[0] == "http://127.0.0.1:11434/api/chat"
    assert not kwargs["allow_redirects"] and not client.trust_env
    assert "unused" not in str(kwargs)


def test_quota_failure_does_not_leak_internal_errors(monkeypatch):
    from core import gemini
    client = MagicMock()
    client.models.generate_content.side_effect = RuntimeError("429 private detail")
    monkeypatch.setattr(tool, "_settings", lambda: {"gemini_api_key": "example"})
    monkeypatch.setattr(gemini, "client", lambda **kw: MagicMock(__enter__=lambda _: client))
    run = session(planner=tool._gemini)
    result = run.execute("next")
    assert "quota" in result and "private detail" not in result and not run.desktop.actions


def test_local_typed_prefix_stays_out_of_history_and_cloud(monkeypatch):
    from core.local_runtime import LocalAssistantRuntime
    ui = MagicMock()
    launch = MagicMock(return_value="Stopped")
    monkeypatch.setattr(tool, "run_pilot", launch)
    runtime = LocalAssistantRuntime(ui)
    runtime._lock.acquire()
    runtime._answer("Pilot: 12 + 30")
    launch.assert_called_once_with({"goal": "12 + 30"}, ui, local=True)
    assert not runtime._history
    ui.show_content.assert_called_once_with("ORI · DESKTOP PILOT", "Stopped")


def test_guided_tabs_keep_initial_consent_and_history():
    run = session("click", "done")
    run.prefs = {"guided": True}
    run.desktop.items = [Item("TabItem", "Notes")]
    run.desktop.apply = lambda *args: setattr(run.desktop, "items", [Item("Text", "Reading")])
    assert "Reading" in run.execute("open notes")
    assert len(run.panel.requests) == 1 and "Notes" in run.timeline[-1]


def test_switch_requires_new_consent_before_reading():
    run = session(panel=Panel(deny=3), planner=lambda _: '{"action":"switch","id":2}')
    run.prefs = {"windows": True}
    run.desktop.windows = lambda: [Item("Window", "Documents", "1:3")]
    run.desktop.switch = MagicMock()
    run.execute("switch to documents")
    run.desktop.switch.assert_called_once()
    assert len(run.panel.requests) == 3 and run.desktop.reads == 2


def test_visual_requires_consent_before_capture():
    run = session("click", panel=Panel(deny=2))
    run.desktop.items = [Item("Icon", "Icon 1")]
    run.desktop.capture = MagicMock()
    run.execute("identify this icon")
    run.desktop.capture.assert_not_called()


@pytest.mark.parametrize("destination", [1, 2, 3, False])
def test_drag_requires_two_fresh_approved_list_items(destination):
    run = session(planner=lambda _: json.dumps({"action": "drag", "id": 1, "to": destination}))
    run.desktop.items = [Item("ListItem", "Page one"), Item("TreeItem", "Chapter one")]
    run.desktop.drag = MagicMock()
    run.execute("move page")
    assert run.desktop.drag.call_count == int(destination == 2)
    if destination == 2:
        assert "Chapter one" in run.panel.requests[-1]


def test_recovery_requires_same_native_identity_and_confirmation():
    run = session()
    item = Item("Button", "Next", "forward", (0, 0, 30, 30))
    run.desktop.items = [Item("Button", "Next", "forward", (10, 10, 40, 40))]
    run.perform("click", item)
    assert "moved" in run.panel.requests[-1] and run.recoveries == 1


def test_quota_uses_next_model_without_replaying_action(monkeypatch):
    from core import gemini
    client = MagicMock()
    client.models.generate_content.side_effect = [RuntimeError("429"), SimpleNamespace(text="ok")]
    monkeypatch.setattr(tool, "_settings", lambda: {"gemini_api_key": "example"})
    monkeypatch.setattr(gemini, "client", lambda **kw: MagicMock(__enter__=lambda _: client))
    monkeypatch.setattr(gemini, "_cooling", lambda m: False)
    cool = MagicMock()
    monkeypatch.setattr(gemini, "_cool", cool)
    assert tool._gemini("test") == "ok"
    cool.assert_called_once()
    assert client.models.generate_content.call_count == 2
