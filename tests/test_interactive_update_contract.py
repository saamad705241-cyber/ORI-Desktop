from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_update_now_opens_setup_without_an_extra_restart_confirmation():
    ui = (ROOT / "ui.py").read_text(encoding="utf-8")
    assert 'self._set_update_action("UPDATE NOW", enabled=True, stage="install")' in ui
    assert "Press UPDATE NOW to open the Windows Setup wizard." in ui
    method = ui.split("def _install_downloaded_update", 1)[1].split("def _finish_update_flow", 1)[0]
    assert "QMessageBox.question" not in method
    assert "schedule_windows_update" in method
    assert "self._quit_for_external_helper()" in method


def test_assistant_runs_the_visible_setup_and_offers_manual_launch():
    assistant = (ROOT / "core" / "update_assistant.ps1").read_text(encoding="utf-8")
    helper = (ROOT / "core" / "install_update.ps1").read_text(encoding="utf-8")
    assert '"-InteractiveSetup"' in assistant
    assert "LAUNCH ORI" in assistant
    assert "[switch]$InteractiveSetup" in helper
    assert "if ($InteractiveSetup)" in helper


def test_helper_closes_stuck_old_process_after_bounded_wait():
    helper = (ROOT / "core" / "install_update.ps1").read_text(encoding="utf-8")
    assert "Waiting up to 20 seconds" in helper
    assert "CloseMainWindow()" in helper
    assert "Stop-Process -Id $AppPid -Force" in helper
    assert "Setup was not started" in helper


def test_installer_does_not_auto_launch_ori():
    installer = (ROOT / "installer" / "ORI.iss").read_text(encoding="utf-8")
    assert "[Run]" not in installer
