import sys
import threading
from unittest.mock import patch

import pytest

pytest.importorskip("win32event")

from desktop_app import _workbench_opener
from src.desktop_instance import DesktopInstance
from src.pet_desktop import PetDesktopApi


def test_duplicate_launch_raises_exact_existing_role_and_releases_on_exit(tmp_path):
    url = "http://127.0.0.1:8765"
    pet = DesktopInstance(tmp_path, url, "pet")
    signal = threading.Event()
    desk = DesktopInstance(tmp_path, url, "workbench")
    duplicate = DesktopInstance(tmp_path, url + "/", "pet")
    assert not duplicate.raise_existing()
    try:
        assert pet.claim() and desk.claim()
        assert not duplicate.claim()
        pet.listen(signal.set)
        assert signal.wait(2)
        signal.clear()
        assert not DesktopInstance(tmp_path / "other", url, "pet").raise_existing()
        assert not DesktopInstance(tmp_path, url + "1", "pet").raise_existing()
        assert not signal.is_set()
        assert duplicate.raise_existing() and signal.wait(2)
    finally:
        pet.close()
        desk.close()
    assert duplicate.claim()
    duplicate.close()


@pytest.mark.parametrize("frozen", [True, False])
def test_native_button_targets_fixed_local_command_once(tmp_path, frozen):
    url = "http://127.0.0.1:18765"
    assert _workbench_opener("https://example.test") is None
    assert _workbench_opener(url + "/anything") is None
    with patch("desktop_app.RUNTIME_ROOT",tmp_path), patch("desktop_app.IS_FROZEN",frozen), \
         patch("desktop_app.subprocess.Popen") as start:
        start.return_value.poll.return_value = None
        api = PetDesktopApi(tmp_path, workbench_opener=_workbench_opener(url))
        assert api.open_workbench()["ok"]
        assert api.open_workbench()["ok"]
        start.assert_called_once()
        command = start.call_args.args[0]
        assert command[0] == sys.executable and command[-3:] == ["--workbench", "--url", url]
        assert len(command) == (4 if frozen else 5)
        assert start.call_args.kwargs["cwd"] == tmp_path
        assert not start.call_args.kwargs.get("shell")
        existing = DesktopInstance(tmp_path, url, "workbench")
        try:
            assert existing.claim()
            start.return_value.poll.return_value = 0
            assert api.open_workbench()["ok"]
            start.assert_called_once()
        finally:
            existing.close()
        assert not PetDesktopApi(tmp_path).open_workbench()["ok"]
