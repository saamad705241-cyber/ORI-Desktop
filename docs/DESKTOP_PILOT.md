# ORI 3.7.0 test guide

Use **Settings → Profile → Assistant Settings** to choose which features to use. The Windows installer upgrades an existing ORI installation in place. Back up your profile before testing, or use a separate Windows account. A test artifact may expire. GitHub Actions lists the download under **ORI CI → Artifacts → ORI-Setup-Windows-x64**. Extract it and run `ORI-Setup-3.7.0.exe`.

## First two checks

1. Open Windows Calculator in Standard mode. Say “ORI, Pilot mode, calculate 12 plus 30.” In local text mode type `pilot: 12 + 30` and switch to Calculator within ten seconds. Review the panel. Approving clears Calculator, enters the digits and reads the display. Check for 42.
2. Open an app with named tabs. Ask Pilot to select one by name. The panel should follow the display containing the focused window. **Ctrl+Alt+Y** accepts the current preview. **Pause** suspends work and **Resume** continues within the task deadline. **Stop** or **Esc** ends the task. Move the pointer to take over during work. A stopped action can already have affected the target app.

## Pilot

- Desktop Pilot reads Windows UI Automation labels and text. The initial approval names the planner. Standard sessions allow up to 12 actions over two minutes. Extended sessions allow 48 actions over ten minutes. Approvals expire after 30 seconds. A moved control is eligible for a fresh confirmation only if its native identity still matches. Two recoveries are allowed.
- Routine navigation allows scrolling and selecting a named tab after the initial task approval. Switch it off for individual prompts. Smooth pointer movement and a red marker can also be turned off. Browser tabs, links and back/forward buttons depend on the browser's accessibility tree.
- Window switching is opt-in. Approving the first request shares eligible window titles. Each switch and sharing the new window's contents require approval. Windows can reject a focus change.
- Visual help is opt-in. With unlabeled buttons, each request for an image requires separate approval. All visible content in the target window can be included. Avoid personal or sensitive windows. Check the icon under the pointer before clicking. Use a vision-capable model for this mode.
- Drag uses two visible list or tree entries in the same window. Filling allows exact, short text in one empty, labeled field and ends the task. Review actual results. Unsupported controls, hidden targets, changed focus and repeated steps on an unchanged screen can stop Pilot. Password fields, sending, payments and destructive changes remain manual. Labels and model predictions can be wrong.

## Voice and local mode

Gemini Live uses the key configured in ORI. Pilot can try the next configured model when a request hits quota. A model failure can still stop a task.

For a local setup, install Ollama and an appropriate model, then choose **Use local Ollama** or the **Voice** tab and restart ORI. The default is `llama3.2`. Choose the extracted directory of a Vosk speech model for microphone input. Windows voices and the speech rate control local playback. Select a matching recognition language. The local runtime supports typed input without Vosk. Use `screen: describe this diagram` with a vision model to send one primary-display image to loopback Ollama.

Try `time`, `open calculator`, `volume 30`, `brightness 50`, `plan: Revise notes`, `plan`, `done: Revise notes`, `note: Seminar on Tuesday`, `find: Seminar` or `routine: study`. Hardware support varies. Define routines like `study = time, plan, calendar` in **Personal**. Offline mode skips online summary sources.

Voice enrollment downloads a checksum-verified speaker model and prompts for three recordings. Only the voiceprint persists. Use **Remove my voiceprint** to clear it. Speaker filtering can delay, miss or misidentify speech. Never rely on it for authentication. Noise reduction and speaker filtering are optional.

## Camera and integrations

- In **Camera**, download the optional gesture model and enable open-palm detection. Open the preview and hold an open palm for about a second to interrupt. Close the preview before using object finder. That button sends one photo to Gemini and shows the estimated object location.
- In **Personal**, connect your own Google desktop OAuth client with the Gmail and Calendar APIs enabled. The read-only flow requests up to five unread senders and subjects and up to ten primary calendar entries in the next day. Email drafts are local previews. A requested summary may go to the conversation model. Daily brief runs on the first start each day when enabled.
- In **Devices**, the optional Telegram bot responds only to the configured private chat. Use `/plan` or `/ask` with local Ollama running. Opt-in voice notes need Vosk and Windows speech. The limit is 45 seconds and 2 MB. Telegram receives replies. Incoming messages never launch desktop tools.
- Phone sync requires enabling the PC setting, a paired HTTPS Android companion and manual **Sync with PC**. The desktop keeps up to 500 recent shared entries and returns the newest 100. The journal and tasks are local SQLite data. Shared copies persist on each device until cleared there. Avoid sensitive inputs. Read the [Android guide](../android-companion/README.md).
- Installed profiles live in `%LOCALAPPDATA%\ORI`. Optional integration preferences and shared records are under `assistant`. Windows DPAPI protects the Google credentials and bot token. Store the Gemini key only via ORI's settings. Revoke Google access in the provider account if needed.

## Developer verification

Build from the checked-out version. The historical archive is excluded from QA staging. Use Python 3.12 on Windows and a clean working tree.

```powershell
python -m pip install -r requirements.txt pytest ruff pyinstaller
python scripts/compile_sources.py
python -m pytest -q
python -m ruff check --select F main.py ui.py core actions memory dashboard tests
./scripts/build_release.ps1
```

To export tracked sources, run `python scripts/prepare_pilot_build.py ..\ORI-QA` with a new destination outside the checkout. The native Windows test exercises a disposable Qt fixture. Before a stable release test real hardware, different display scales, app switching, microphone, camera, account consent, trusted LAN pairing, offline speech and touch interactions. The debug APK and test installer are evaluation builds.
