"""Stage a Windows QA tree from the same archive and patches used for 3.6.7.

Does not run the release workflow, overwrite a checkout or publish a tag.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "ORI-3.6.5-Source-Publishing-SAFE"
ARCHIVE_SHA256 = "2c4cac15a36520a40f7bec29f892e7c5d9a273d6c59a549983392e1ee02c06ba"
FILES = (
    "actions/desktop_pilot.py", "core/pilot.py", "core/pilot_windows.py",
    "core/pilot_panel.py", "core/licenses/OpenUltron-LICENSE.txt",
    "core/licenses/OpenUltron-NOTICE.txt", "core/local_runtime.py", "core/prompt.txt",
    "tests/test_desktop_pilot.py", "tests/test_pilot_windows.py", "tests/test_pilot_panel.py",
    "docs/DESKTOP_PILOT.md", ".github/workflows/ci.yml", ".github/workflows/release.yml",
)


def replace(path, anchor, replacement):
    text = path.read_text(encoding="utf-8")
    if text.count(anchor) != 1:
        raise RuntimeError(f"Expected one Pilot integration point in {path}: {anchor!r}")
    path.write_text(text.replace(anchor, replacement), encoding="utf-8", newline="\n")


def integrate(source):
    main = source / "main.py"
    ui = "    ui = JarvisUI()  # The central HUD is a waveform-only audio signal display."
    replace(main, ui, ui + '''
    if sys.platform == "win32":
        from core.pilot_panel import PilotPanel
        ui.pilot_panel = PilotPanel()''')
    marker = '        if lowered == "computer_control":'
    replace(main, marker, '''        if lowered == "desktop_pilot":
            active.update({"screen", "mouse"})
            if args.get("literal"):
                active.add("keyboard")
''' + marker)
    replace(main, '        print(f"[ORI] 🔧 {name}  {args}")',
            '''        safe_args = "[private]" if name == "desktop_pilot" else args
        print(f"[ORI] 🔧 {name}  {safe_args}")''')
    replace(main, '        print(f"[ORI] 📤 {name} → {str(result)[:80]}")',
            '''        preview = "[private]" if name == "desktop_pilot" else str(result)[:80]
        print(f"[ORI] 📤 {name} → {preview}")''')
    calls = "                        for fc in response.tool_call.function_calls:"
    replace(main, calls, '''                        calls = response.tool_call.function_calls
                        mixed_pilot = len(calls) > 1 and any(c.name == "desktop_pilot" for c in calls)
                        for fc in calls:
                            if mixed_pilot:
                                RESPONSES.append(types.FunctionResponse(
                                    id=fc.id, name=fc.name,
                                    response={"result": "No action taken. Request Pilot alone in its own turn."},
                                ))
                                continue'''.replace("RESPONSES", "blocking_responses" if
                                                     "blocking_responses = []" in main.read_text(encoding="utf-8")
                                                     else "fn_responses"))
    failed = '        except Exception as e:\n            result = f"Tool \'{name}\' failed: {e}"'
    replace(main, failed, '        except asyncio.CancelledError:\n            if name == "desktop_pilot":\n                request_cancel_current_action()\n            raise\n' + failed)
    requirements = source / "requirements.txt"
    anchor = 'pywinauto;  sys_platform == "win32"'
    replace(requirements, anchor, anchor + '\nuiautomation==2.0.29; sys_platform == "win32"  # Desktop Pilot UIA cache')
    build = source / "scripts/build_release.ps1"
    anchor = "  --collect-all comtypes `"
    replace(build, anchor, anchor + "\n  --collect-all uiautomation `")
    anchor = 'if (!(Test-Path "dist\\ORI\\config"))'
    replace(build, anchor, r'''foreach ($file in @("actions\desktop_pilot.py", "core\pilot.py", "core\pilot_windows.py", "core\pilot_panel.py", "core\licenses\OpenUltron-LICENSE.txt", "core\licenses\OpenUltron-NOTICE.txt")) {
  if (!(Test-Path (Join-Path "dist\ORI" $file))) { throw "Missing Desktop Pilot component: $file" }
}
''' + anchor)
    register = source / "THIRD_PARTY_LICENSES.md"
    with register.open("a", encoding="utf-8") as out:
        out.write("""
## Desktop Pilot

ORI adapts the Pilot loop and UI Automation reader from OpenUltron by Nitish,
archive revision aefdaaf2f5d50901437277d3d75df0621ef87ed4. See the modification
notes in core/pilot.py and core/pilot_windows.py. The Apache 2.0 license and
original notices ship in core/licenses/OpenUltron-LICENSE.txt and
core/licenses/OpenUltron-NOTICE.txt. The optional Windows component uses
Python-UIAutomation-for-Windows by yinkaisheng (Apache 2.0).
""")


def prepare(destination):
    if __package__:
        from .apply_quality_fixes import patch
    else:
        from apply_quality_fixes import patch

    archive = ROOT / "ORI365_SAFE.zip"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise RuntimeError("The uploaded source changed. Review the Pilot overlay before staging.")
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(destination)
    source = destination / BASE
    old = "monitors     = await loop.run_in_executor(self._tool_executor, list_monitors)"
    replace(source / "main.py", old, old.replace("await loop.", "await asyncio.get_running_loop()."))
    patch(source)
    integrate(source)
    for name in FILES:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory outside the source tree")
    args = parser.parse_args()
    dest = args.destination.resolve()
    if dest.is_relative_to(ROOT):
        sys.exit("Choose a new staging directory outside this repository.")
    print(f"Pilot QA source ready at {prepare(dest)}")
