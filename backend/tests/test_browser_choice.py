"""Auto-fill can drive your own Google Chrome (own WayPoint profile)."""

from app.services.auto_apply.browser_manager import BrowserManager, find_chrome


def test_explicit_chrome_path_used(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_text("")
    assert find_chrome(str(exe)) == str(exe)
    mgr = BrowserManager(prefer_chrome=True, chrome_path=str(exe))
    assert mgr.chrome_exe == str(exe)
    assert mgr.user_data_dir.name == "chrome_profile"


def test_falls_back_to_bundled_chromium(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.auto_apply.browser_manager.find_chrome", lambda *_: None)
    mgr = BrowserManager(prefer_chrome=True)
    assert mgr.chrome_exe is None
    assert mgr.user_data_dir.name == "browser_profile"
    assert BrowserManager().user_data_dir.name == "browser_profile"
