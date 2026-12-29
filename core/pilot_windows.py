"""Windows adapter adapted from OpenUltron's server/desktop_control.py.

Copyright 2026 Nitish. Apache-2.0, see core/licenses/OpenUltron-{LICENSE,NOTICE}.txt.
ORI changes: bind to foreground HWND and PID, skip sensitive content, avoid
snapshot reuse, UIA dispatch and tightly scoped same-window pointer drags.
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes

from core.pilot import Item, RESTRICTED, SENSITIVE, Stop, clean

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

    def _pid(self, hwnd=None):
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(
            ctypes.c_void_p(hwnd or self.handle), ctypes.byref(pid))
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
        self.image_allowed = True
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
                    self.image_allowed = False
                    continue
                if (not name and kind == "Button" and getattr(self, "visual", False)
                        and not RESTRICTED.search(aid)):
                    items.append(Item("Icon", f"Icon {len(items)+1}", aid,
                                      (r.left, r.top, r.right, r.bottom), e))
                if name and len(name) <= 100 and clean(name):
                    items.append(Item(kind, name, aid, (r.left, r.top, r.right, r.bottom), e))
            # Edit descendants may contain the field's current value.
            if kind == "Edit":
                continue
            kids = e.GetCachedChildren()
            if kids:
                stack.extend(kids.GetElement(i) for i in range(min(kids.Length, 1200) - 1, -1, -1))
        self.image_allowed = self.image_allowed and not stack
        return items

    def same(self, old, new):
        if old.kind == "Window":
            return old == new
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
                or (target.Name or "").strip() != ("" if item.kind == "Icon" else item.label)
                or (target.AutomationId or "") != item.aid
                or (op == "fill" and pattern.Value != "")):
            raise Stop("Target changed before the action.")
        check()
        if not method(*args):
            raise Stop("Windows did not confirm dispatch.")
        if op == "fill" and (target.IsPassword or pattern.Value != literal):
            raise Stop("Field text could not be verified.")

    def windows(self):
        import psutil

        self.guard()
        api = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            handle = wintypes.HWND(hwnd)
            if hwnd == self.handle or not api.IsWindowVisible(handle) or api.GetWindow(handle, 4):
                return True
            try:
                pid = self._pid(hwnd)
                if pid in {os.getpid(), 0}:
                    return True
                title = self.u.GetWindowText(hwnd).strip()
                app = psutil.Process(pid).name()
                if (not title or not clean(title) or _BLOCKED.match(app)
                        or SENSITIVE.search(title + " " + app)
                        or re.search(r"incognito|inprivate|private browsing", title, re.I)):
                    return True
                found.append(Item("Window", f"{app} · {title[:90]}", f"{hwnd}:{pid}", native=hwnd))
            except (psutil.Error, OSError):
                pass
            return len(found) < 16

        api.EnumWindows(visit, 0)
        return found

    def switch(self, item):
        if item.kind != "Window" or item not in self.windows():
            raise Stop("The target window changed.")
        api = ctypes.windll.user32
        handle = wintypes.HWND(item.native)
        if api.IsIconic(handle):
            api.ShowWindow(handle, 9)
        api.SetForegroundWindow(handle)
        time.sleep(0.12)
        if self.u.GetForegroundWindow() != item.native or item.aid != f"{item.native}:{self._pid(item.native)}":
            raise Stop("Windows declined the switch. Focus that app and try again.")
        self.__init__(self.u)
        if self.handle != item.native or item.aid != f"{self.handle}:{self.pid}":
            raise Stop("Focus changed during the switch.")

    def capture(self, items):
        import io
        from PIL import ImageGrab, ImageDraw, ImageFont
        self.guard()
        if not self.image_allowed:
            raise Stop("Window contains sensitive or uninspected content.")
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(self.handle), ctypes.byref(rect)):
            raise Stop("Cannot locate this window.")
        # Window-only PrintWindow capture. Never fall back to a screen rectangle.
        image = ImageGrab.grab(window=self.handle)
        self.guard()
        if image.size != (rect.right - rect.left, rect.bottom - rect.top):
            raise Stop("Window geometry changed during capture.")
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=16)
        for number, item in enumerate(items, 1):
            if item.kind != "Icon":
                continue
            l, t, r, b = item.bounds
            x, y = l - rect.left, t - rect.top
            draw.rectangle((x, y, r - rect.left, b - rect.top), outline="#ffba26", width=3)
            y = max(0, y - 20)
            draw.rectangle((x, y, x + 30, y + 19), fill="#ffba26")
            draw.text((x + 2, y), str(number), font=font, fill="black")
        image.thumbnail((1800, 1200))
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    @staticmethod
    def center(item):
        left, top, right, bottom = item.bounds
        return (left + right) // 2, (top + bottom) // 2

    def _inside(self, point):
        api = ctypes.windll.user32
        api.WindowFromPoint.restype = wintypes.HWND
        api.GetAncestor.restype = wintypes.HWND
        hwnd = api.WindowFromPoint(wintypes.POINT(*point))
        if not hwnd or api.GetAncestor(wintypes.HWND(hwnd), 2) != self.handle:
            raise Stop("Target is covered or outside the approved window.")

    def glide(self, item, check, dragging=False):
        start = previous = self.cursor()
        end = self.center(item)
        self._inside(end)
        for frame in range(1, 21):
            check()
            if max(abs(a-b) for a, b in zip(self.cursor(), previous)) > 12:
                raise Stop("Mouse takeover detected.")
            t = frame / 20
            fraction = t*t*(3 - 2*t)
            previous = tuple(round(a + (b-a)*fraction) for a, b in zip(start, end))
            if dragging:
                self._inside(previous)
            if not ctypes.windll.user32.SetCursorPos(*previous):
                raise Stop("Windows declined pointer movement.")
            time.sleep(0.013)
        self._inside(end)
        if tuple(self.cursor()) != end:
            raise Stop("Pointer moved away from the target.")

    def drag(self, source, destination, check):
        api = ctypes.windll.user32
        if source == destination or not all("drag" in item.actions for item in (source, destination)):
            raise Stop("Unsupported drag targets.")
        self.glide(source, check)
        self._inside(self.center(destination))
        check()
        if api.GetAsyncKeyState(1) & 0x8000 or api.GetSystemMetrics(23):
            raise Stop("Release the mouse or use standard mouse buttons.")
        for item in (source, destination):
            element = self.u.Control.CreateControlFromElement(item.native)
            r = element.BoundingRectangle
            if (element.IsOffscreen or not element.IsEnabled or element.IsPassword
                    or (element.Name or "").strip() != item.label
                    or (r.left, r.top, r.right, r.bottom) != item.bounds):
                raise Stop("Drag target moved.")
        self._inside(self.center(source))
        if tuple(self.cursor()) != self.center(source):
            raise Stop("Pointer moved before dragging.")
        api.mouse_event(2, 0, 0, 0, 0)
        try:
            self.glide(destination, check, dragging=True)
            check()
        except Exception:
            if self.u.GetForegroundWindow() == self.handle:
                # Escape cancels the current Windows drag before releasing the button.
                api.keybd_event(27, 0, 0, 0)
                api.keybd_event(27, 0, 2, 0)
            raise
        finally:
            api.mouse_event(4, 0, 0, 0, 0)
