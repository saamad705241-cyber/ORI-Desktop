"""Optional services, consent and model controls inside the existing ORI desktop."""
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QFormLayout,
                             QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                             QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget)

from core import companion as c


class AssistantSettings(QDialog):
    notice = pyqtSignal(str)
    finished_job = pyqtSignal()
    picture = pyqtSignal(bytes)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("ORI · Assistant")
        self.resize(640, 525)
        self.setStyleSheet("""
            QDialog,QWidget { color:#e6f6f1; background:#101a18; font:10pt 'Segoe UI'; }
            QTabBar::tab {padding:10px; color:#adbdba;}
            QTabBar::tab:selected {color:#74ebba; border-bottom:2px solid #74ebba;}
            QTabWidget::pane {border:1px solid #2b4840;}
            QLineEdit,QPlainTextEdit {background:#0b1211; padding:6px; border:1px solid #3a534d; border-radius:4px;}
            QPushButton {border-radius:5px; background:#254139; padding:8px 12px;}
            QPushButton:hover {background:#31594c;}
            QPushButton#save {background:#75e3b4; color:#0b1914; font-weight:600;}
            QCheckBox {padding:4px; spacing:8px;}
            QCheckBox::indicator {width:16px; height:16px; border:1px solid #759989; border-radius:4px; background:#0c1412;}
            QCheckBox::indicator:checked {background:#74ebba; border:2px solid #2b6a53;}
            QCheckBox:focus {color:#74ebba;}
            QScrollArea {border:0px;}
            QTabBar::tab:!selected {background:#14251f; border:none;}
        """)
        self.busy = False
        self.fields = {}
        values = c.settings()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        tabs = QTabWidget()
        outer.addWidget(tabs)
        self.status = QLabel("Save changes and restart ORI to apply voice and runtime settings.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.notice.connect(self.status.setText)
        self.finished_job.connect(self._done)
        outer.addWidget(self.status)

        def page(name):
            body = QWidget()
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(body)
            tabs.addTab(scroll, name)
            form = QFormLayout(body)
            form.setContentsMargins(18, 18, 18, 18)
            form.setSpacing(9)
            return form

        def hint(text):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setStyleSheet("color:#a5bcb5;")
            form.addRow(label)

        def toggle(name, text):
            box = QCheckBox(text)
            box.setChecked(bool(values.get(name)))
            form.addRow(box)
            self.fields[name] = box

        def edit(name, label, default=""):
            box = QLineEdit(str(values.get(name) or default))
            self.fields[name] = box
            form.addRow(label, box)
            return box

        def button(text, callback):
            btn = QPushButton(text)
            btn.clicked.connect(lambda: callback())
            form.addRow(btn)
            return btn

        form = page("Pilot")
        hint("Start with “Pilot mode” and focus the app. The panel follows the active monitor. "
             "Use Ctrl+Alt+Y for Allow once, Pause to review, or Esc to stop.")
        toggle("guided", "Allow routine navigation for the approved task")
        hint("This covers scrolling and named tab selection only. Other actions still show their target.")
        toggle("windows", "Offer switching between open application windows")
        toggle("visual", "Offer marked window images for unlabeled icons")
        hint("Each new window and image needs approval. A window image can contain personal information.")
        toggle("long", "Extended tasks  ·  up to 48 steps or 10 minutes")
        toggle("glide", "Move the system pointer smoothly to each target")
        form = page("Voice")
        toggle("offline", "Use local Ollama and Windows speech on next start")
        edit("model", "Ollama model", "llama3.2")
        edit("sapi_voice", "Windows voice name")
        edit("tts_rate", "Speech rate (120–240)", "180")
        self.vosk = edit("vosk_dir", "Vosk model folder")
        button("Choose extracted speech model", self._choose)
        toggle("noise_filter", "Reduce steady background noise")
        toggle("voice_filter", "Filter microphone input using my enrolled voice")
        hint("Enrollment downloads the speaker model and records three short clips. Only a voiceprint stays on this PC. This filter can misidentify speakers.")
        button("Enroll my voice", self._enroll)
        button("Remove my voiceprint", self._forget)
        form = page("Personal")
        hint("Your morning brief can include unread mail subjects, upcoming meetings, local tasks and weather. Google access is read-only.")
        button("Connect Google using a desktop OAuth JSON file", self._google)
        button("Disconnect Google on this PC", lambda: self._remove("google"))
        hint("Define named routines, one per line. Available steps are time, plan, mail, calendar, weather and brief.")
        self.routines = QPlainTextEdit(values.get("routines", ""))
        self.routines.setPlaceholderText("study time = time, plan, calendar")
        self.routines.setMaximumHeight(90)
        form.addRow(self.routines)
        toggle("daily", "Show my brief once a day when ORI starts")
        form = page("Devices")
        toggle("sync", "Save recent chat and exchange notes with paired phones")
        hint("Opt-in sync stores chat on this PC. Any paired companion can sync over HTTPS. "
             "Clear both devices separately. Existing phone copies are not recalled.")
        button("Clear the PC shared journal", self._clear)
        toggle("telegram_enabled", "Reply to one private Telegram chat")
        hint("The bot replies to /plan and /ask. Telegram receives replies. Chat and bot setup are optional.")
        toggle("telegram_voice", "Answer private voice notes using Vosk, Ollama and Windows speech")
        edit("telegram_chat", "Private chat ID")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Leave blank to keep the saved bot token")
        form.addRow("New bot token", self.token)
        button("Remove saved bot token", lambda: self._remove("telegram"))
        form = page("Camera")
        hint("While ORI's camera preview is open, hold up an open palm for about a second to interrupt speech and stop Pilot. Gesture detection runs locally. Camera questions still use your selected assistant.")
        button("Download the MediaPipe gesture model", self._gesture)
        toggle("palm", "Detect open palm during camera preview")
        button("Open local camera preview", lambda: self.parent().start_camera_stream())
        button("Stop camera preview", lambda: self.parent().stop_camera_stream())
        hint("Close the preview first. Object finder sends one new camera photo and the object name to Gemini.")
        self.object_name = QLineEdit()
        self.object_name.setMaxLength(90)
        form.addRow("Find object", self.object_name)
        button("Take one photo and find with Gemini", self._find)
        self.picture.connect(self._show_photo)
        footer = QHBoxLayout()
        footer.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        save = QPushButton("Save preferences")
        save.setObjectName("save")
        save.clicked.connect(self._save)
        footer.addWidget(save)
        outer.addLayout(footer)

    def _find(self):
        from core.gesture import locate
        query = self.object_name.text().strip()
        if not query or c.settings().get("offline"):
            self.notice.emit("Enter an object name and use cloud mode for the finder.")
            return

        def find():
            image = locate(query)
            if image:
                self.picture.emit(image)
            else:
                self.notice.emit("Could not locate that object in the photo.")
        self._work(find, "")

    def _show_photo(self, image):
        from PyQt6.QtGui import QPixmap
        self.notice.emit("Check the highlighted area. Object location is an estimate.")
        dialog = QDialog(self)
        dialog.setWindowTitle("ORI · Object finder")
        pixmap = QPixmap()
        pixmap.loadFromData(image)
        label = QLabel()
        label.setPixmap(pixmap.scaled(690, 460, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation))
        QVBoxLayout(dialog).addWidget(label)
        dialog.exec()

    def _choose(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose a local Vosk model")
        if folder:
            self.vosk.setText(folder)

    def _clear(self):
        if QMessageBox.question(self, "Clear shared history", "Delete the shared journal on this PC?") == QMessageBox.StandardButton.Yes:
            c.clear_shared()
            self.notice.emit("PC journal cleared.")

    def _done(self):
        self.busy = False

    def _work(self, fn, message):
        if self.busy:
            return
        self.busy = True
        self.status.setText("Working…")
        def job():
            try:
                fn()
                if message:
                    self.notice.emit(message)
            except Exception as exc:
                self.notice.emit(f"Setup failed ({type(exc).__name__}). Check your model, device or account.")
            finally:
                self.finished_job.emit()
        threading.Thread(target=job, daemon=True).start()

    def _google(self):
        path, _ = QFileDialog.getOpenFileName(self, "Google OAuth desktop client", "", "JSON (*.json)")
        if path:
            self._work(lambda: c.connect_google(path), "Google account connected for read-only access.")

    def _remove(self, name):
        if self.busy:
            return
        c.store_secret(name, "")
        if name == "telegram":
            self.token.clear()
            self.fields["telegram_enabled"].setChecked(False)
            c.save_settings(telegram_enabled=False)
        self.notice.emit("Saved credentials removed from this PC.")

    def _enroll(self):
        from core.voice_input import enroll
        self._work(lambda: enroll(self.notice.emit), "")

    def _forget(self):
        if self.busy:
            return
        from core.voice_identity import forget
        forget()
        self.fields["voice_filter"].setChecked(False)
        c.save_settings(voice_filter=False)
        self.notice.emit("Voiceprint removed.")

    def _gesture(self):
        from core.gesture import install
        self._work(install, "Gesture model ready. Enable open palm and save.")

    def _save(self):
        if self.busy:
            return
        values = {k: (v.isChecked() if isinstance(v, QCheckBox) else v.text().strip())
                  for k, v in self.fields.items()}
        try:
            from core.voice_identity import active
            if not values["tts_rate"].isdecimal() or not 120 <= int(values["tts_rate"]) <= 240:
                raise ValueError("Choose a Windows speech rate between 120 and 240.")
            if values["voice_filter"] and not active():
                raise ValueError("Enroll your voice before enabling the filter.")
            if values["palm"] and not (c.root() / "gesture_recognizer.task").is_file():
                raise ValueError("Download the gesture model first.")
            if values["vosk_dir"] and not (Path(values["vosk_dir"]) / "am").is_dir():
                raise ValueError("Select the extracted Vosk model directory.")
            raw = self.routines.toPlainText()
            c.routine_map(raw)
            if values["telegram_voice"] and not values["vosk_dir"]:
                raise ValueError("Select a Vosk speech folder before enabling Telegram voice.")
            token = self.token.text().strip()
            if values["telegram_enabled"] and (not (token or c.secret("telegram")) or not values["telegram_chat"].isdigit()):
                raise ValueError("Enter your private chat ID and bot token.")
            if token:
                c.store_secret("telegram", token)
                self.token.clear()
            c.save_settings(**values, routines=raw)
            self.notice.emit("Saved. Restart ORI for runtime and voice changes.")
        except ValueError as exc:
            self.notice.emit(str(exc))
        except Exception:
            self.notice.emit("Could not save these preferences on this device.")
