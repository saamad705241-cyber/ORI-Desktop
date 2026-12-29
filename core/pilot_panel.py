"""A non-activating ORI status panel. Qt widgets live on the GUI thread only."""

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QTextLayout, QTextOption
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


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
                          font: 600 10pt 'Segoe UI'; padding: 8px 15px; }
            QPushButton:hover { background: #375c4e; }
            #stop { color: #ffb9af; background: #402827; }
            #stop:hover { background: #643530; }
        """)
        self.setFixedWidth(380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        title = QLabel("ORI   /   PILOT")
        title.setObjectName("title")
        layout.addWidget(title)
        self.message = QLabel()
        self.message.setFixedWidth(342)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        buttons = QHBoxLayout()
        self.allow = QPushButton("Allow once")
        self.stop = QPushButton("Stop  ·  Esc")
        self.stop.setObjectName("stop")
        for button in (self.allow, self.stop):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.run = self.approval = None
        self.allow.clicked.connect(self._allow)
        self.stop.clicked.connect(self._stop)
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
        self.adjustSize()
        screen = QApplication.primaryScreen().availableGeometry()
        if self.height() > screen.height() - 40:
            # Never approve a partially hidden preview.
            self._stop()
            return
        self.move(screen.right() - self.width() - 16, screen.top() + 20)
        self.show()

    def _allow(self):
        if self.approval is not None and self.run and not self.run.stopped.is_set():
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
            self.hide()
            self.run = self.approval = None
            self.message.clear()
