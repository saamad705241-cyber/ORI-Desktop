"""Exercise native-access boundaries with synthetic controls and a Windows fixture."""
from types import SimpleNamespace as NS
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from core.pilot import Item, Stop
from core.pilot_windows import WindowsDesktop


def native_node(label, kids=(), **changes):
    children = NS(Length=len(kids), GetElement=kids.__getitem__)
    props = dict(CachedName=label, CachedControlType=50000, CachedAutomationId="",
                 CachedIsPassword=False, CachedIsOffscreen=False, CachedIsEnabled=True,
                 CachedBoundingRectangle=NS(left=1, right=40, top=4, bottom=50),
                 GetCachedChildren=lambda: children)
    props.update(changes)
    return NS(**props)


def adapter(root=None):
    d = WindowsDesktop.__new__(WindowsDesktop)
    d.guard = MagicMock()
    d.handle = 99
    d.client = MagicMock()
    d.u = MagicMock()
    d.u.ControlTypeNames = {50000: "ButtonControl", 50004: "EditControl"}
    win = d.u.ControlFromHandle.return_value
    win.BoundingRectangle = NS(left=0, right=120, top=0, bottom=120)
    win.Element.BuildUpdatedCache.return_value = root
    return d


def test_cache_preserves_order_and_skips_disabled_hidden_and_sensitive_controls():
    d = adapter(native_node("", [
        native_node("First"), native_node("Disabled", CachedIsEnabled=False),
        native_node("Hidden", CachedIsOffscreen=True), native_node("API key"),
        native_node("Search", [native_node("Private field value")], CachedControlType=50004),
        native_node("Last"),
    ]))
    assert [i.label for i in d.snapshot()] == ["First", "Search", "Last"]


def test_password_causes_abort():
    with pytest.raises(Stop, match="protected"):
        adapter(native_node("Never", CachedIsPassword=True)).snapshot()


def target_adapter(**changes):
    d = adapter()
    props = dict(IsPassword=False, IsEnabled=True, IsOffscreen=False,
                 Name="Query", AutomationId="", GetPattern=MagicMock())
    props.update(changes)
    target = NS(**props)
    d.u.Control.CreateControlFromElement.return_value = target
    return d, target.GetPattern.return_value


@pytest.mark.parametrize("flag", ["IsPassword", "IsOffscreen", "IsEnabled", "Name"])
def test_rechecks_control_at_dispatch(flag):
    d, pat = target_adapter(**{flag: {"Name": "Different", "IsEnabled": False}.get(flag, True)})
    pat.Value = ""
    pat.IsReadOnly = False
    with pytest.raises(Stop):
        d.apply("fill", Item("Edit", "Query"), "Delhi", lambda: None)
    pat.SetValue.assert_not_called()


def test_edit_requires_empty_value_and_exact_readback():
    d, pat = target_adapter()
    pat.Value = "Existing"
    pat.IsReadOnly = False
    field = Item("Edit", "Query")
    with pytest.raises(Stop, match="empty"):
        d.apply("fill", field, "Delhi", lambda: None)
    pat.SetValue.assert_not_called()
    pat.Value = ""
    with pytest.raises(Stop, match="verified"):
        d.apply("fill", field, "Delhi", lambda: None)

    def write(value):
        pat.Value = value
        return True

    pat.SetValue.side_effect = write
    d.apply("fill", field, "दिल्ली", lambda: None)
    assert pat.Value == "दिल्ली"


@pytest.mark.parametrize("kind,op,method", [("Button", "click", "Invoke"), ("TabItem", "click", "Select"),
                                             ("CheckBox", "click", "Toggle"), ("Document", "down", "Scroll")])
def test_dispatch_uses_only_the_named_pattern(kind, op, method):
    d, pat = target_adapter()
    d.apply(op, Item(kind, "Query"), "", lambda: None)
    getattr(pat, method).assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows UI Automation")
def test_windows_uia_reads_and_invokes_only_a_disposable_test_button():
    """No focus changes or global input. Bind only to the window created by this test."""
    import ctypes
    import time
    from uiautomation import uiautomation as u

    code = """
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget, QVBoxLayout
from PyQt6.QtCore import QTimer
app = QApplication([])
window = QWidget()
layout = QVBoxLayout(window)
b = QPushButton('Pilot fixture')
layout.addWidget(b)
b.setAccessibleName('Pilot fixture')
b.clicked.connect(lambda: b.setAccessibleName('Pilot verified'))
window.resize(240, 90)
window.show()
app.processEvents()
print(int(window.winId()), flush=True)
QTimer.singleShot(20000, app.quit)
app.exec()
"""
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as child:
        try:
            hwnd = int(child.stdout.readline())
            d = WindowsDesktop.__new__(WindowsDesktop)
            d.u, d.handle, d.pid = u, hwnd, child.pid
            d.client = u._AutomationClient.instance().IUIAutomation

            def fixture_only():
                assert ctypes.windll.user32.IsWindow(ctypes.c_void_p(hwnd))
                assert d._pid() == child.pid

            d.guard = fixture_only
            def wait_for(label):
                for _ in range(30):
                    for item in d.snapshot():
                        if item.kind == "Button" and item.label == label:
                            return item
                    time.sleep(0.1)
                pytest.fail("UIA did not expose the test button")

            item = wait_for("Pilot fixture")
            assert d.same(item, wait_for("Pilot fixture"))
            d.apply("click", item, "", fixture_only)
            wait_for("Pilot verified")
        finally:
            if child.poll() is None:
                child.terminate()
