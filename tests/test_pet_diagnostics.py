import json

from src.pet_desktop import PetDesktopApi


def test_performance_report_only_keeps_numeric_and_fixed_labels(tmp_path):
    api = PetDesktopApi(tmp_path)
    sample = {"version": 1, "reason": "complete", "frames": 600, "median_ms": 16.7,
              "chat_text": "must never persist", "before": {"mode": "menu", "nodes": 77,
              "heap": {"used": 1000, "total": 2000, "limit": 3000, "message": "private"},
              "robot_animation": "pet-idle", "eyes_animation": "pet-blink",
              "viewport": [224, 440, 1.25], "contact_name": "private"}, "after": {}}
    assert api.report_pet_diagnostics(sample) == {"ok": True}
    raw = (tmp_path / "output/pet-runtime-performance.json").read_text()
    saved = json.loads(raw)
    assert saved["frames"] == 600 and saved["median_ms"] == 16.7
    assert saved["before"]["heap"] == {"used": 1000, "total": 2000, "limit": 3000}
    assert "private" not in raw and "chat_text" not in raw and "contact_name" not in raw


def test_performance_report_rejects_invalid_measurements_without_echoing_input(tmp_path):
    api = PetDesktopApi(tmp_path)
    assert api.report_pet_diagnostics(None) == {"ok": False}
    assert api.report_pet_diagnostics({"version": 7}) == {"ok": False}
    assert api.report_pet_diagnostics({"version": 1, "frames": float("inf"), "p95_ms": True,
        "before": {"mode": [], "viewport": ["secret", -1, False],
                   "robot_animation": "user-provided text", "nodes": -1}})["ok"]
    saved = json.loads((tmp_path / "output/pet-runtime-performance.json").read_text())
    assert saved["frames"] is None and saved["p95_ms"] is None
    assert saved["before"]["mode"] == "unknown"
    assert saved["before"]["viewport"] == [None, None, None]
    assert saved["before"]["robot_animation"] == "unknown"
