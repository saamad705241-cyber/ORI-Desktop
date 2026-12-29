"""Keep both ORI source paths covered without publishing a release."""
import ast

from scripts.prepare_pilot_build import FILES, ROOT, prepare


def test_pilot_can_stage_the_current_source_for_qa(tmp_path):
    staged = prepare(tmp_path / "qa")
    assert 'APP_VERSION = "3.7.0"' in (staged / "ori_metadata.py").read_text(encoding="utf-8")
    for name in FILES:
        assert (staged / name).read_bytes() == (ROOT / name).read_bytes()
    for source in (staged, ROOT):
        main = (source / "main.py").read_text(encoding="utf-8")
        ast.parse(main)
        assert 'ui.pilot_panel = PilotPanel()' in main and 'mixed_pilot' in main
        assert 'safe_args = "[private]" if name in {"desktop_pilot", "personal_assistant"}' in main
        assert 'uiautomation==' in (source / "requirements.txt").read_text(encoding="utf-8")
        assert '--collect-all uiautomation' in (source / "scripts/build_release.ps1").read_text(encoding="utf-8")
        assert not (staged / "config/api_keys.json").exists()
