"""
Repeatable desktop-task baseline for ORI's computer-control loop.

This is the measurement half of "observe → ground → act → verify": a small
set of representative Windows tasks, each scored success/failure with its
wall-clock time, written to JSON so runs can be compared across changes
instead of argued about from memory.

Usage:
    python scripts/desktop_benchmark.py
        Dry run (default): list the tasks, run nothing, exit 0.
    python scripts/desktop_benchmark.py --run
        Run every task on THIS desktop and write desktop-baseline-results.json.
    python scripts/desktop_benchmark.py --run --task type_and_readback \\
        --out results.json
        Run one task; choose the output file.

WARNING: --run is live automation. It opens Notepad, steals keyboard focus,
types, takes screenshots and (for grounding_probe) spends one FAST-tier
Gemini call. Run it on a test desktop/VM or after closing work you care
about — never over an unsaved document.

Each result record: {task, success (true/false/null=unavailable), seconds,
detail, platform, timestamp}. "Unavailable" is reported honestly instead of
being scored as a failure or a pass.
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

TASKS = (
    {
        "id": "screenshot_capture",
        "title": "Capture the screen as an image",
        "description": "control._capture_pil_screenshot() returns a PIL image with a size.",
    },
    {
        "id": "focus_notepad",
        "title": "Focus Notepad and verify it is foreground",
        "description": "Launch Notepad (Windows), then focus_window must verify the active window.",
    },
    {
        "id": "type_and_readback",
        "title": "Type a marker into Notepad and read it back",
        "description": "Type a unique marker, select-all + copy, clipboard must contain the marker.",
    },
    {
        "id": "grounding_probe",
        "title": "Ground the Windows Start button",
        "description": "One FAST-tier vision call; screen_find must return in-bounds pixels. Costs API quota.",
    },
)

_TASK_IDS = tuple(task["id"] for task in TASKS)


def _launch_notepad():
    if platform.system() != "Windows":
        return "Notepad launch is Windows-only in this baseline."
    subprocess.Popen(["notepad.exe"])
    time.sleep(1.0)
    return ""


def _task_screenshot_capture(control):
    shot = control._capture_pil_screenshot()
    if shot is None:
        return False, "screenshot capture unavailable (pyautogui/display missing)"
    return True, f"captured {shot.size[0]}x{shot.size[1]}"


def _task_focus_notepad(control):
    blocked = _launch_notepad()
    if blocked:
        return None, blocked
    try:
        result = control._focus_window("Notepad")
    finally:
        control._close_window("Notepad", timeout=1.0)
    return "Verified" in result, result[:240]


def _task_type_and_readback(control):
    blocked = _launch_notepad()
    if blocked:
        return None, blocked
    marker = f"ORI-BASELINE-{int(time.time())}"
    ok, detail = False, "readback did not contain the typed marker"
    try:
        focused = control._focus_window("Notepad")
        if "Verified" not in focused:
            return False, f"could not verify Notepad focus: {focused[:160]}"
        control._type(marker)
        control._hotkey("ctrl", "a")
        control._hotkey("ctrl", "c")
        time.sleep(0.2)
        readback = control._clipboard_get()
        ok = marker in (readback or "")
        detail = f"marker {marker!r} {'found' if ok else 'missing'} in readback"
    finally:
        # Clear the text so Notepad closes without an unsaved-changes prompt.
        try:
            control._hotkey("ctrl", "a")
            control._press("delete")
        except Exception:
            pass
        control._close_window("Notepad", timeout=1.0)
    return ok, detail


def _task_grounding_probe(control):
    if not control._get_api_key():
        return None, "no Gemini API key configured — probe skipped"
    coords = control._screen_find("the Windows Start button")
    if coords is None:
        return False, "grounding returned no in-bounds point"
    return True, f"Start button grounded at {coords}"


_DISPATCH = {
    "screenshot_capture": _task_screenshot_capture,
    "focus_notepad": _task_focus_notepad,
    "type_and_readback": _task_type_and_readback,
    "grounding_probe": _task_grounding_probe,
}


def run_task(task_id: str) -> dict:
    """Run one baseline task; never raises. Returns a JSON-ready record."""
    from actions import computer_control as control

    started = time.monotonic()
    try:
        success, detail = _DISPATCH[task_id](control)
    except Exception as exc:  # a crashed task is a failed task, not a crashed run
        success, detail = False, f"{type(exc).__name__}: {exc}"
    return {
        "task": task_id,
        "success": success,
        "seconds": round(time.monotonic() - started, 3),
        "detail": str(detail)[:240],
        "platform": platform.platform(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def summarize(records: list) -> dict:
    """Count pass/fail/unavailable over a list of run_task records."""
    passed = sum(1 for r in records if r.get("success") is True)
    failed = sum(1 for r in records if r.get("success") is False)
    unavailable = sum(1 for r in records if r.get("success") is None)
    return {
        "total": len(records),
        "passed": passed,
        "failed": failed,
        "unavailable": unavailable,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true",
                        help="actually run the tasks (live automation; see warnings)")
    parser.add_argument("--task", action="append", choices=_TASK_IDS,
                        help="run only this task (repeatable; default: all)")
    parser.add_argument("--out", default="desktop-baseline-results.json",
                        help="JSON results file (default: %(default)s)")
    args = parser.parse_args(argv)

    if not args.run:
        print("Desktop baseline tasks (dry run — nothing executed):")
        for task in TASKS:
            print(f"  {task['id']:<22} {task['title']}")
            print(f"  {'':<22} {task['description']}")
        print("\nRe-run with --run on a test Windows desktop to measure them.")
        return 0

    selected = args.task or list(_TASK_IDS)
    records = []
    for task_id in selected:
        record = run_task(task_id)
        records.append(record)
        verdict = {True: "PASS", False: "FAIL", None: "UNAVAILABLE"}[record["success"]]
        print(f"[{verdict}] {task_id} ({record['seconds']:.2f}s) — {record['detail']}")

    summary = summarize(records)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "results": records,
        "summary": summary,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\n{summary['passed']} passed, {summary['failed']} failed, "
          f"{summary['unavailable']} unavailable. Wrote {args.out}")
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
