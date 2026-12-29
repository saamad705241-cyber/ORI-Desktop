# Desktop Pilot for ORI

Pilot is an opt-in tool for a single Windows window. It uses Windows UI
Automation to discover controls and activate supported patterns by identity.
ORI keeps its Gemini Live conversation, waveform, interruption handlers,
memory, phone dashboard and existing actions.

## Try it

1. Start ORI on Windows 10 or 11 with Python 3.12 and the dependencies in
   `requirements.txt`, or use a build containing this change.
2. Open Calculator in Standard mode and keep it in front. Say
   **“ORI, Pilot mode, calculate 12 plus 30.”** For a typed local session
   enter `pilot: 12 + 30` and switch to Calculator within ten seconds.
3. Check the proposed task in the Pilot panel. **Allow once** clears the
   Calculator display and runs that expression. Look for 42 on the display.
   ORI checks the display independently before reporting a verified value.
4. Try a second task in a window with accessible buttons or tabs, for example
   **“ORI, Pilot mode, select the Details tab.”** Review the app and each
   proposed control. Click **Stop**, press **Esc** or move the mouse by
   40 pixels while Pilot works to take over. Mouse movement is permitted
   while the panel is waiting for a decision. ORI's interrupt also cancels.

Calculator uses local button IDs for two unsigned integers of up to four
digits each and one of +, − (use ASCII -), * or ×. It does not need a
planning request. Voice input still uses the configured Live service.

## What gets shared

- Voice mode uses the existing Gemini key in ORI's per-user configuration.
  After approval, the planner receives the goal, application executable name,
  recent steps and up to 96 visible control labels per view, including some
  static text. Labels can contain personal information. Use a non-sensitive
  window. The planner makes additional API calls that can consume quota.
- Pilot does not capture screenshots or send a raw UI tree. Password controls
  stop the scan when encountered. The filter for sensitive labels is heuristic.
  Never use Pilot for secrets, payments or private accounts. Normal ORI
  transcripts, remote logs and any separately enabled screen watch have their
  own data flows. Turn screen watch off before a private task.
- In ORI's local text runtime only, the explicit `pilot:` prefix sends planning
  requests to Ollama at 127.0.0.1 port 11434 using `llm_model` (default
  `llama3.2`). Start Ollama with a locally installed model first. There is no
  cloud fallback in that route. Ordinary local chat cannot invoke Pilot.
- No separate OpenUltron account, server, Node runtime or NVIDIA key is used.

## Boundaries and failure handling

A run expires after 120 seconds or 12 operations. Approval expires after
30 seconds. Only one run is permitted. The target window, process and
selected control are checked again after planning and before input. Other
than local Calculator sequences, every operation needs an individual click
on the local panel. The planner cannot grant permission, supply keystrokes
or type its own text. It can request the exact user-provided literal for
one empty, writable Edit field. ORI checks the value and stops after filling.
Use the focused app manually to send, save, purchase or delete.

UIA actions include invoking a button or link, selecting a list or tab item,
toggling a checkbox and scrolling a supported region. Unsupported or unnamed
controls, custom games, inaccessible windows, window switches and ambiguous
targets may stop a task. Observed label changes are evidence of a screen
change only. They do not prove a server accepted a transaction. Stopping
prevents subsequent dispatches. It cannot undo an action already dispatched.

## Integration and outstanding work

| Area | Implementation |
| --- | --- |
| ORI voice and typed commands | The action registry discovers `desktop_pilot`. The local text runtime uses an explicit prefix. |
| OpenUltron Pilot | Adapted the bounded observation and action cycle and cached Windows UIA walk. Replaced streamed free-form commands with one checked JSON decision. |
| Ownership and approval | A non-activating Qt panel shows the app, proposed action and Stop. ORI's access indicators remain visible. |
| Build | The dependency is Windows-only. PyInstaller collects UI Automation and verifies that Pilot files and upstream notices exist. |
| Separate future projects | Android accessibility control, voice enrolment, camera gestures, cursor animation, visual targeting of unnamed icons, Gmail and Calendar are outside this desktop integration. |

OpenUltron archive revision `aefdaaf2f5d50901437277d3d75df0621ef87ed4` is
credited in the third-party register. Original notices are bundled under
`core/licenses`. No upstream application data or credentials are needed.

## Build and validation

The checkout identifies itself as 3.6.4. The published 3.6.7 build used
`ORI365_SAFE.zip` plus `scripts/apply_quality_fixes.py`. A separate staging
command reproduces those fixes and adds this Pilot integration without
changing the original archive or invoking the publishing workflow.

From the checkout with Python 3.12, use a **new** directory for staging.

```powershell
python scripts/prepare_pilot_build.py ..\ORI-Pilot-QA
Set-Location ..\ORI-Pilot-QA\ORI-3.6.5-Source-Publishing-SAFE
python -m pip install -r requirements.txt pytest ruff pyinstaller
python scripts/compile_sources.py
python -m pytest -q
python -m ruff check --select F821,F822,F823,F811 main.py ui.py core actions memory dashboard tests
.\scripts\build_release.ps1
```

The QA executable is `dist\ORI\ORI.exe`. It keeps the 3.6.7 base version.
Do not distribute it under the existing release tag. The old uploaded-ZIP
publishing workflow does not invoke this staging command. Select a new
version and the validated source before publishing a future installer.

Before release, check real Windows Calculator, a supported desktop tab,
a cancelled approval, a switched window, a protected input, voice
interruption and Gemini quota failure. Repeat with the packaged executable.
The Windows-only UIA test targets a disposable Qt fixture and never uses
the user's active app. Mock tests do not establish hardware compatibility.
