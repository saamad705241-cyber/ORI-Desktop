"""Windows adapter adapted from OpenUltron's server/desktop_control.py.

Copyright 2026 Nitish. Apache-2.0, see core/licenses/OpenUltron-{LICENSE,NOTICE}.txt.
ORI changes: bind to foreground HWND and PID, skip sensitive content, avoid
snapshot reuse, dispatch via UIA patterns instead of global input injection.
"""

from __future__ import annotations

import ctypes
import os
import re

from core.pilot import Item, SENSITIVE, Stop, clean

# Name, ControlType, BoundingRectangle, IsOffscreen, IsPassword, IsEnabled, AutomationId
_PROPS = (30005, 30003, 30001, 30022, 30019, 30010, 30011)
_KINDS = {"Button", "Hyperlink", "MenuItem", "TabItem", "ListItem", "CheckBox",
          "RadioButton", "TreeItem", "SplitButton", "Edit", "Document", "Pane",
          "List", "Tree", "Text", "HeaderItem"}
_BLOCKED = re.compile(
    r"^(?:cmd|powershell(?:_ise)?|pwsh|windowsterminal|conhost|regedit|taskmgr|"
    r"consent|credentialui(?:broker)?|logonui|keepass.*|bitwarden|1password|"
    r"mstsc|mmc|msiexec|wscript|cscript|code|devenv|pythonw?|bash|wsl|wt)\.exe$",
    re.I,
)


class WindowsDesktop:
    def __init__(self, automation):
        import psutil

        self.u = automation
        self.handle = automation.GetForegroundWindow()
        if not self.handle:
            raise Stop("Focus the app you want to use first.")
        self.pid = self._pid()
        if self.pid == os.getpid():
            raise Stop("Bring the target app to the front before starting Pilot.")
        self.app = psutil.Process(self.pid).name()
        if _BLOCKED.match(self.app) or SENSITIVE.search(self.app):
            raise Stop("This app requires manual control.")
        self.guard()
        self.client = automation._AutomationClient.instance().IUIAutomation
        self.escape()  # discard a past key transition

    def _pid(self):
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(
            ctypes.c_void_p(self.handle), ctypes.byref(pid))
        return pid.value

    def guard(self):
        if self.u.GetForegroundWindow() != self.handle or self._pid() != self.pid:
            raise Stop("The foreground app changed.")
        title = self.u.GetWindowText(self.handle)
        if SENSITIVE.search(title) or re.search(r"incognito|inprivate|private browsing", title, re.I):
            raise Stop("Sensitive or private window. Continue manually.")

    def escape(self):
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8001)

    def cursor(self):
        return self.u.GetCursorPos()

    def is_calculator(self):
        # A generic ApplicationFrameHost process can also host other apps.
        if self.app.casefold() == "applicationframehost.exe":
            return self.u.GetWindowText(self.handle).strip().casefold() == "calculator"
        return self.app.casefold() in {"calculatorapp.exe", "calculator.exe", "calc.exe"}

    def snapshot(self):
        """One fresh native cache per read. Unnamed, hidden and disabled items stay local."""
        self.guard()
        win = self.u.ControlFromHandle(self.handle)
        req = self.client.CreateCacheRequest()
        for prop in _PROPS:
            req.AddProperty(prop)
        req.TreeScope = 7
        req.TreeFilter = self.client.CreateAndCondition(
            self.client.RawViewCondition, self.client.CreatePropertyCondition(30022, False)
        )
        box = win.BoundingRectangle
        stack = [win.Element.BuildUpdatedCache(req)]
        items = []
        visited = 0
        while stack and visited < 1200 and len(items) < 96:
            e = stack.pop()
            visited += 1
            if e.CachedIsPassword:
                raise Stop("A protected field is visible. Continue manually.")
            kind = self.u.ControlTypeNames.get(e.CachedControlType, "").removesuffix("Control")
            r = e.CachedBoundingRectangle
            visible = (r.right > r.left and r.bottom > r.top and not e.CachedIsOffscreen
                       and box.left <= (r.left + r.right) // 2 <= box.right
                       and box.top <= (r.top + r.bottom) // 2 <= box.bottom)
            if visible and e.CachedIsEnabled and kind in _KINDS:
                name = (e.CachedName or "").strip()
                aid = e.CachedAutomationId or ""
                if SENSITIVE.search(name + " " + aid):
                    continue
                if name and len(name) <= 100 and clean(name):
                    items.append(Item(kind, name, aid, (r.left, r.top, r.right, r.bottom), e))
            # Edit descendants may contain the field's current value.
            if kind == "Edit":
                continue
            kids = e.GetCachedChildren()
            if kids:
                stack.extend(kids.GetElement(i) for i in range(min(kids.Length, 1200) - 1, -1, -1))
        return items

    def same(self, old, new):
        return bool(self.client.CompareElements(old.native, new.native))

    def apply(self, op, item, literal, check):
        target = self.u.Control.CreateControlFromElement(item.native)
        if not target or op not in item.actions:
            raise Stop("Unsupported control.")
        patterns = self.u.PatternId
        if op == "fill":
            if target.IsPassword or item.kind != "Edit":
                raise Stop("Protected field.")
            pattern = target.GetPattern(patterns.ValuePattern)
            if not pattern or pattern.IsReadOnly or pattern.Value != "":
                raise Stop("Only an empty editable field can be filled.")
            method, args = pattern.SetValue, (literal,)
        elif op in {"up", "down"}:
            pattern = target.GetPattern(patterns.ScrollPattern)
            if not pattern or not pattern.VerticallyScrollable:
                raise Stop("This region cannot scroll.")
            amount = self.u.ScrollAmount
            method = pattern.Scroll
            args = (amount.NoAmount, amount.LargeIncrement if op == "down" else amount.LargeDecrement)
        else:
            pattern_id, action = {
                "CheckBox": (patterns.TogglePattern, "Toggle"),
                "RadioButton": (patterns.SelectionItemPattern, "Select"),
                "TabItem": (patterns.SelectionItemPattern, "Select"),
                "ListItem": (patterns.SelectionItemPattern, "Select"),
                "TreeItem": (patterns.SelectionItemPattern, "Select"),
            }.get(item.kind, (patterns.InvokePattern, "Invoke"))
            pattern = target.GetPattern(pattern_id)
            if not pattern:
                raise Stop("No supported action on this control.")
            method, args = getattr(pattern, action), ()
        check()
        if (target.IsPassword or target.IsOffscreen or not target.IsEnabled
                or (target.Name or "").strip() != item.label or target.AutomationId != item.aid
                or (op == "fill" and pattern.Value != "")):
            raise Stop("Target changed before the action.")
        check()
        if not method(*args):
            raise Stop("Windows did not confirm dispatch.")
        if op == "fill" and (target.IsPassword or pattern.Value != literal):
            raise Stop("Field text could not be verified.")
