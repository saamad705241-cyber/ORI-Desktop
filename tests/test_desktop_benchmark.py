"""The desktop baseline harness must be safe to import and dry-run anywhere."""
import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "desktop_benchmark.py"


def _load():
    spec = importlib.util.spec_from_file_location("desktop_benchmark", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_task_ids_are_unique_and_cover_the_loop():
    bench = _load()
    ids = [task["id"] for task in bench.TASKS]
    assert len(ids) == len(set(ids))
    assert {"screenshot_capture", "focus_notepad",
            "type_and_readback", "grounding_probe"} <= set(ids)


def test_dry_run_lists_tasks_and_executes_nothing(capsys):
    bench = _load()
    assert bench.main([]) == 0
    out = capsys.readouterr().out
    assert "type_and_readback" in out
    assert "dry run" in out


def test_summarize_counts_pass_fail_unavailable():
    bench = _load()
    records = [
        {"success": True}, {"success": True},
        {"success": False}, {"success": None},
    ]
    assert bench.summarize(records) == {
        "total": 4, "passed": 2, "failed": 1, "unavailable": 1}
