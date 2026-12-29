"""Run the real Qt panel offscreen without changing the main test process."""
import os
from pathlib import Path
import subprocess
import sys


def test_approval_panel_stops_and_does_not_reuse_consent():
    code = """
from types import SimpleNamespace
import threading
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
from core.pilot_panel import PilotPanel
app = QApplication([])
panel = PilotPanel()
run = SimpleNamespace(stopped=threading.Event(), paused=threading.Event(), timeline=("1. click",))
first = threading.Event()
second = threading.Event()
def render():
    panel.update_run(run, '<b>untrusted</b>', first)
thread = threading.Thread(target=render)
thread.start()
thread.join()
app.processEvents()
assert panel.isVisible() and panel.allow.isVisible()
assert panel.message.textFormat() == Qt.TextFormat.PlainText
assert panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
text = "W" * 180 + "📁"
wrapped = panel._wrap(text)
assert wrapped.replace(chr(10), "") == text
assert len(wrapped.splitlines()) > 1
assert all(panel.message.fontMetrics().horizontalAdvance(line) <= panel.message.width()
           for line in wrapped.splitlines())
assert not first.is_set()
panel.hold.click()
assert run.paused.is_set() and not panel.allow.isEnabled()
panel.allow.click()
assert not first.is_set()
panel.hold.click()
assert not run.paused.is_set() and panel.allow.isEnabled()
panel.allow.click()
assert first.is_set() and not panel.allow.isVisible()
panel.update_run(run, 'Confirm next step', second)
assert not second.is_set()
panel.stop.click()
assert run.stopped.is_set() and not second.is_set() and not panel.isVisible()
panel.update_run(run, 'Stale event', second)
panel.allow.click()
assert not second.is_set() and not panel.isVisible()
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                   env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, check=True, timeout=25)
