"""A non-activating ORI status panel. Qt widgets live on the GUI thread only."""

import sys

from PyQt6.QtCore import QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QCursor, QTextLayout, QTextOption
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


def _target_screen(run):
    handle = getattr(getattr(run, "desktop", None), "handle", None)
    if sys.platform == "win32" and handle:
        import ctypes
        from ctypes import wintypes as w

        class Info(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT),
                        ("flags", w.DWORD), ("device", w.WCHAR * 32)]

        api = ctypes.windll.user32
        api.MonitorFromWindow.restype = w.HANDLE
        monitor = api.MonitorFromWindow(w.HWND(handle), 2)
        info = Info()
        info.size = ctypes.sizeof(info)
        if monitor and api.GetMonitorInfoW(w.HANDLE(monitor), ctypes.byref(info)):
            for screen in QApplication.screens():
                if screen.name().casefold() == info.device.casefold():
                    return screen
    return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()


class PilotPanel(QFrame):
    _change = pyqtSignal(object, str, object)
    _finish = pyqtSignal(object)

    def __init__(self):
        flags = Qt.WindowType
        super().__init__(None, flags.Tool | flags.FramelessWindowHint |
                         flags.WindowStaysOnTopHint | flags.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setObjectName("pilot")
        self.setStyleSheet("""
            #pilot { background: #101917; border: 1px solid #386554; border-radius: 12px; }
            QLabel { color: #eff8f5; font: 10pt 'Segoe UI'; }
            #title { color: #74e4b8; font-weight: 600; letter-spacing: 2px; }
            QPushButton { background: #263b35; color: #edf7f4; border-radius: 6px;
                          font: 600 10pt 'Segoe UI'; padding: 8px 8px; }
            QPushButton:hover { background: #375c4e; }
            #stop { color: #ffb9af; background: #402827; }
            #stop:hover { background: #643530; }
        """)
        self.setFixedWidth(420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        title = QLabel("ORI   /   PILOT")
        title.setObjectName("title")
        layout.addWidget(title)
        self.message = QLabel()
        self.message.setFixedWidth(382)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self.history = QLabel()
        self.history.setWordWrap(True)
        self.history.setFixedWidth(382)
        self.history.setTextFormat(Qt.TextFormat.PlainText)
        self.history.setStyleSheet("color: #9fbeb1; font-size: 9pt")
        layout.addWidget(self.history)
        buttons = QHBoxLayout()
        self.allow = QPushButton("Allow  ·  Ctrl+Alt+Y")
        self.allow.setAccessibleName("Allow once, Control Alt Y")
        self.hold = QPushButton("Pause")
        self.stop = QPushButton("Stop  ·  Esc")
        self.stop.setObjectName("stop")
        for button in (self.allow, self.hold, self.stop):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.run = self.approval = None
        self.allow.clicked.connect(self._allow)
        self.stop.clicked.connect(self._stop)
        self.hold.clicked.connect(self._pause)
        self.poll = QTimer(self)
        self.poll.setInterval(50)
        self.poll.timeout.connect(self._tick)
        self.held = False
        self.ring = QFrame(None, flags.Tool | flags.FramelessWindowHint | flags.WindowStaysOnTopHint |
                           flags.WindowTransparentForInput | flags.WindowDoesNotAcceptFocus)
        self.ring.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.ring.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.ring.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.ring.setFixedSize(18, 18)
        self.ring.setStyleSheet("QFrame {background:transparent; border:3px solid #ff655d; border-radius:9px;}")
        self._change.connect(self._render)
        self._finish.connect(self._hide)
        QApplication.instance().aboutToQuit.connect(self._stop)

    def update_run(self, run, text, approval):
        self._change.emit(run, text, approval)

    def finish_run(self, run):
        self._finish.emit(run)

    def _wrap(self, text):
        # QLabel alone clips long, unbroken words. Qt's line offsets use UTF-16.
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        lines = []
        for paragraph in text.split("\n"):
            layout = QTextLayout(paragraph, self.message.font())
            layout.setTextOption(options)
            data = paragraph.encode("utf-16-le")
            layout.beginLayout()
            while (line := layout.createLine()).isValid():
                line.setLineWidth(self.message.width() - 4)
                start = 2 * line.textStart()
                lines.append(data[start:start + 2 * line.textLength()].decode("utf-16-le"))
            layout.endLayout()
        return "\n".join(lines)

    @pyqtSlot(object, str, object)
    def _render(self, run, text, approval):
        if run.stopped.is_set():
            return
        self.run, self.approval = run, approval
        self.message.setText(self._wrap(text))
        self.allow.setVisible(approval is not None)
        self.hold.setVisible(hasattr(run, "paused"))
        self.held = self._keys()
        history = getattr(run, "timeline", ())
        self.history.setText("\n".join(history))
        self.history.setVisible(bool(history))
        self._refresh()
        self.adjustSize()
        screen = _target_screen(run).availableGeometry()
        if self.height() > screen.height() - 40 or self.width() > screen.width() - 32:
            # Never approve a partially hidden preview.
            self._stop()
            return
        self.move(screen.right() - self.width() - 16, screen.top() + 20)
        self.show()
        self.poll.start()

    @staticmethod
    def _keys():
        if sys.platform == "win32":
            import ctypes
            return all(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (17, 18, 89))
        return False

    def _tick(self):
        if getattr(self.run, "pointing", False):
            point = QCursor.pos()
            self.ring.move(point.x() + 7, point.y() + 7)
            self.ring.show()
        else:
            self.ring.hide()
        pressed = self._keys()
        if pressed and not self.held and self.allow.isEnabled() and self.isVisible():
            self._allow()
        self.held = pressed

    def _refresh(self):
        paused = getattr(self.run, "paused", None)
        active = paused is None or not paused.is_set()
        self.hold.setText("Pause" if active else "Resume")
        self.allow.setEnabled(active)

    def _pause(self):
        if self.run and hasattr(self.run, "paused"):
            event = self.run.paused
            if event.is_set():
                event.clear()
            else:
                event.set()
            self._refresh()

    def _allow(self):
        if self.approval is not None and self.run and self.allow.isEnabled() and not self.run.stopped.is_set():
            approval, self.approval = self.approval, None
            self.allow.hide()
            approval.set()

    def _stop(self):
        if self.run:
            self.run.stopped.set()
            self._hide(self.run)

    def closeEvent(self, event):
        self._stop()
        super().closeEvent(event)

    @pyqtSlot(object)
    def _hide(self, run):
        if self.run is run:
            self.poll.stop()
            self.ring.hide()
            self.history.clear()
            self.hide()
            self.run = self.approval = None
            self.message.clear()
